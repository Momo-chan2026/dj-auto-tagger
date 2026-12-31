#!/usr/bin/env python3
"""
DJ Tomomy Mac Auto-Tagger
- Reads MP3 / M4A (AAC) / AIFF files from a target folder
- Uses Gemini API (Google AI Studio free tier friendly, batched) to:
  1. Convert Artist name to English / Romaji
  2. Classify Genre from Tomomy's exact genre list
  3. Fill Grouping (subgenre #tags, Salsa country/subgenre tags)
  4. Fill Comment (sampling source "Artist - Track", mood emojis, comma-space separated)
- Logs all changes to tag_log.csv and supports --dry-run
"""

import argparse
import base64
import csv
import difflib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import confirm_prompt
from snstrend_match import (
    SNSTREND_TAG,
    ensure_snstrend_tag,
    has_snstrend_tag,
    load_trend_matcher,
)

try:
    from mutagen import File as MutagenFile
    from mutagen.id3 import ID3, TIT2, TPE1, TPE2, TCON, TIT1, COMM, TDRC
    from mutagen.mp4 import MP4
    from mutagen.aiff import AIFF
except ImportError:
    print("エラー: mutagen がインストールされていません。先に install_tools.command を実行してください。")
    sys.exit(1)

ALLOWED_GENRES = [
    "Main Stream", "Cumbia", "Reggaeton", "Hip Hop", "R & B", "Merengue",
    "Dance", "House", "Transition", "Bachata", "Salsa", "Reggae", "Afrobeats",
    "K-Pop", "EDM", "Guaracha", "J Rap", "Dancehall", "J-Pop",
    "Latin House", "Rock", "Moombahton", "Sound Effect", "Chacha",
    "Funki", "Latin Afro", "French", "Spanish Reggae", "Disco",
    "Dembow", "Latin Trap", "Soca", "World", "Spanish Rap", "Soundtrack",
    "Kids", "Instrumental", "Jazz"
]

SUPPORTED_EXTS = {".mp3", ".m4a", ".aac", ".aiff", ".aif"}
HASHTAGS_DB_PATH = Path(__file__).parent / "hashtags_db.csv"
ARTIST_DICT_PATH = Path(__file__).parent / "artist_dict.csv"
TREND_TRACKS_PATH = Path(__file__).parent / "pickle_trend_tracks.json"

# --- 途中再開用の解析キャッシュ（2026-12-19〜） ---
# 1バッチごとに解析結果を保存し、同じフォルダを再実行したときは Gemini を呼び直さず再利用する。
CACHE_PATH = Path(__file__).parent / ".dj_tagger_cache.json"
CACHE_VERSION = 1

# --- Gemini API の混雑(429/503)・タイムアウト対策（2026-12-19〜） ---
DEFAULT_MODEL = "gemini-3.8-flash"
FALLBACK_MODELS = ("gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash")
API_TIMEOUT_SEC = 120              # 1回のHTTP読み取りタイムアウト（秒）
MODEL_COOLDOWN_429_SEC = 120        # 429(レート制限)を踏んだモデルを後回しにする秒数
MODEL_COOLDOWN_TRANSIENT_SEC = 45   # 503/タイムアウトが続いたモデルを一時的に後回しにする秒数
MAX_ATTEMPTS_PER_MODEL = 3          # 1モデルにつき1パスで試す最大回数
MAX_TIMEOUT_RETRIES_PER_MODEL = 1   # タイムアウト時の同モデル再試行は1回まで
SECOND_PASS_WAIT_SEC = 25           # 全モデルが失敗した後に長めに待って再挑戦する秒数
CALL_TOTAL_DEADLINE_SEC = 240        # 1回の call_gemini で粘る最大時間（秒）
BATCH_TOTAL_DEADLINE_SEC = 360       # 1バッチ（分割再試行込み）で粘る最大時間（秒）
MIN_SPLIT_BATCH_SIZE = 2             # バッチ分割の下限（8→4→2。2曲でもだめならその曲は失敗扱い）
MAX_CONSECUTIVE_BATCH_FAILURES = 2   # 全滅バッチがこの回数続いたら、残りは次回に回す


def load_artist_dict() -> list[tuple[str, str]]:
    if not ARTIST_DICT_PATH.exists():
        return []
    pairs = []
    with ARTIST_DICT_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        for i, row in enumerate(reader):
            if not row or len(row) < 2:
                continue
            src = row[0].strip()
            dst = row[1].strip()
            if i == 0 and ("表記" in src or "artist" in src.lower()):
                continue
            if src and dst:
                pairs.append((src, dst))
    return pairs


def load_hashtags_db() -> list[dict]:
    if not HASHTAGS_DB_PATH.exists():
        return []
    rows = []
    with HASHTAGS_DB_PATH.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            tag = (row.get("hashtag") or "").strip()
            if tag:
                rows.append({
                    "hashtag": tag,
                    "description": (row.get("description") or "").strip(),
                    "example_genres": (row.get("example_genres") or "").strip(),
                })
    return rows


def append_new_hashtags(db_rows: list[dict], new_tags: list[dict]) -> int:
    existing = {r["hashtag"].lower() for r in db_rows}
    added = []
    for item in new_tags:
        if not isinstance(item, dict):
            continue
        tag = (item.get("hashtag") or "").strip()
        if not tag.startswith("#") or tag.lower() in existing:
            continue
        # Hip Hop の都市名・州名レベルの地域タグ（#Philadelphia / #Atlanta 等）は登録させない
        if is_blocked_city_region_hashtag(tag):
            continue
        existing.add(tag.lower())
        row = {
            "hashtag": tag,
            "description": (item.get("description") or "").strip(),
            "example_genres": (item.get("example_genres") or "").strip(),
        }
        db_rows.append(row)
        added.append(row)
    if not added:
        return 0
    db_rows.sort(key=lambda r: r["hashtag"].lstrip("#").lower())
    with HASHTAGS_DB_PATH.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["hashtag", "description", "example_genres"], lineterminator="\n")
        writer.writeheader()
        writer.writerows(db_rows)
    return len(added)


def build_system_prompt(db_rows: list[dict], artist_dict=None) -> str:
    tag_lines = "\n".join(
        f"     - {r['hashtag']}: {r['description']}" for r in db_rows
    ) or "     - #Nu-Funk, #NeoSoul, #DancePop, #Soul, #UKGarage, #Drill, #Sensual, #Nu-Disco, #NJS"
    artist_lines = "\n".join(
        f"     - {src} -> {dst}" for src, dst in (artist_dict or [])
    ) or "     (登録なし)"
    return f"""あなたはプロDJ（Serato + iTunes運用）のライブラリ整理アシスタントです。
渡された楽曲リスト（ファイル名・既存タイトル・既存アーティスト）それぞれについて、以下のJSON配列のみを返してください（マークダウンや説明文は不要）。

【ルール】
1. artist_en:
   - **日本のアーティスト（邦楽アーティスト）の名前はローマ字にせず、元の日本語表記のまま残してください**（例: 宇多田ヒカル -> 宇多田ヒカル、清水翔太 -> 清水翔太）。
   - **海外のアーティスト**がカタカナ表記になっている場合のみ、正しい英語・アルファベット表記に直してください（例: ファルッコ -> Farruko、バッド・バニー -> Bad Bunny）。
   - 【アーティスト表記辞書】に一致・該当するアーティスト名がある場合は、必ず指定どおりの表記を使ってください:
{artist_lines}
   - 【アルバムアーティスト（album_artist_en）】入力の `album_artist` も artist_en と同じルールで英語化し、`album_artist_en` に書いてください:
     - `album_artist` が空 → `album_artist_en` も空文字 `""`
     - `album_artist` が `Various Artists` / `V.A.` などのコンピレーション表記 → そのまま同じ表記
     - `album_artist` が artist_en と同じアーティスト → `artist_en` と同じ表記
     - `album_artist` が別の海外アーティストのカタカナ表記 → artist_en と同じルールで英語表記
     - `album_artist` が日本のアーティスト → 日本語のまま（J-Pop / J Rap の曲は album_artist も変えない）
2. genre:
   - 必ず以下の許可リストの中から最も適切な1つを完全一致で選んでください:
     {", ".join(ALLOWED_GENRES)}
   - 洋楽ポップス・Top40系の純粋なポップ楽曲は「Pop」ではなく「Main Stream」にしてください。ただし、Hip Hop や R & B ベースのクロスオーバー曲（例: Arizona Zervas「ROXANNE」など）は無理に「Main Stream」にせず、土台のジャンル（「Hip Hop」や「R & B」）を選び、ポップ要素があれば grouping に `#Pop` を付けてください。
   - **`Latin Pop` は廃止（使用禁止）**: `Latin Pop` は許可リストから廃止したので、`genre` には絶対に使わないでください。これまで `Latin Pop` に分類していた曲（スペイン語・ラテン圏のポップス／歌モノ／バラード／ラテン・クロスオーバーのポップスなど）は、曲調に合わせて既存のラテンジャンル／許可ジャンルへ振り分けてください（例: ダンス・ポップ調 -> `Main Stream` または `Dance`、R&B寄り -> `R & B`、レゲエトン／デンボウ調 -> `Reggaeton` / `Dembow`、ラテン・トラップ -> `Latin Trap`、ラテン・アフロ -> `Latin Afro`、ラテン・ハウス -> `Latin House`、グアラチャ -> `Guaracha`、ムーンバートン -> `Moombahton`、チャチャ -> `Chacha`、バチャータ -> `Bachata`、サルサ -> `Salsa`、メレンゲ -> `Merengue`、クンビア -> `Cumbia`、スペイン語ラップ -> `Spanish Rap`、スペイン語レゲエ -> `Spanish Reggae`、その他のラテン歌モノ・伝統系 -> `Main Stream` / `Dance` / `R & B` など）。**ラテン・スペイン語の曲は絶対に `World` に入れないでください**。そして、ラテンポップス／スペイン語ポップスに該当する曲の `grouping` には **必ず `#LatinPop`** を含めてください。
   - **Salsa / Bachata / Merengue / Cumbia 優先ルール（絶対）**: ラテン界のポップス的知名度があるアーティスト（例: Marc Anthony, Gilberto Santa Rosa, Victor Manuelle, Romeo Santos, Aventura, Juan Luis Guerra, Elvis Crespo 等）の楽曲であっても、曲調・リズムが **Salsa**（クラベ、ピアノのモントゥーノ、コンガ／ティンバレス、ホーンセクションのサルサリズム。例: Marc Anthony「Palabras Del Alma」等）、**Bachata**（レキントギター＋ボンゴ／グイラ）、**Merengue**、**Cumbia** である場合は、絶対に `#LatinPop` や `World` / `Main Stream` に逃げず、必ず `genre` に **`Salsa` / `Bachata` / `Merengue` / `Cumbia`** を選んでください。`#LatinPop` はあくまで純粋なラテン・ポップス／バラード／クロスオーバー曲のみに使い、**Salsa や Bachata（Merengue / Cumbia も）の楽曲には `#LatinPop` を付けないでください**。
   - **World ジャンルのルール**: ラテン・スペイン語の曲は、基本的に **`World` には絶対に入れないでください**。必ず上記の既存ラテンジャンル（またはポップ／ダンス調なら `Main Stream` / `Dance` / `R & B`）のいずれかに分類してください。`World` は、**スペイン語・英語・日本語以外の言語・地域の楽曲で、かつ他の許可ジャンル（`K-Pop`, `French`, `Afrobeats`, `Funki`, `Reggae`, `Dancehall`, `Soca` 等）に明確な受け皿がない場合のみ**使用してください。
   - **K-Pop ジャンルのルール（必須）**: 韓国のポップグループ・ソロアーティストの楽曲（例: BTS, BLACKPINK, NewJeans, Stray Kids, TWICE, aespa, SEVENTEEN, LE SSERAFIM, IVE, (G)I-DLE, NCT, Red Velvet, ITZY, ATEEZ, ENHYPEN, TXT, Jungkook, Jennie, Lisa, Rosé 等）は、歌詞が英語・日本語であっても、また世界的なヒット曲・英語版リリースであっても、必ず `genre` を **`K-Pop`** にしてください（`Main Stream` / `World` / `Hip Hop` / `R & B` / `Dance` などには絶対に分類しないでください）。ただし `Transition` の曲は従来どおり `genre` を `Transition` にし、`transition_genre` に `K-Pop` を入れてください。
   - **Transition ジャンルの特別ルール**:
     - `genre` が `Transition` の場合は、その曲自体の元ジャンル（例: `Latin`, `Reggaeton`, `Hip Hop`, `Main Stream`, `House`, `Dancehall`, `R & B` など）を `transition_genre` に必ず出力してください（`Transition` 以外の曲は空文字 `""`）。
     - `Transition` の元ジャンルは `comment` に入れず、**`grouping` に `#` タグとして入れてください**（例: `Hip Hop` -> `#HipHop`、`Main Stream` -> `#Pop`、`R & B` -> `#R&B`、`Reggaeton` -> `#Reggaeton`、`Latin` -> `#Latin`、`House` -> `#House`、`Dancehall` -> `#Dancehall`）。ただし `Main Stream` のときは **`#Pop`** を使ってください（Transition で Main Stream の曲は `#Pop` を使うルール）。ジャンル名の中の空白は詰め、`#` は1つだけにしてください。
   - **House / Latin House の厳格ルール（必須）**: `House` / `Latin House` は、明確な four-on-the-floor のハウスビート（目安 BPM 118〜132）がある曲、または曲名・ファイル名に `(House Edit)` / `(House Remix)` が明記されている曲にのみ使ってください。R&B グルーヴのポップス・ボーイバンド系ポップ（目安 BPM 90〜110、例: JYT「Which One」）は絶対に `House` に分類しないでください。その場合は `R & B`（ポップ寄りなら grouping に `#Pop` を付ける）または `Main Stream` を選んでください。
   - **`EDM` の厳格ルール（必須）**: `EDM` は、本物のエレクトロニック・ダンス・ミュージック（Big Room、Festival EDM、Dubstep、Future Bass、Progressive House 等の明確な EDM サウンド）か、曲名・ファイル名に `(EDM Remix)` と明記されている曲にのみ使ってください。Hip Hop や R & B の曲を DJ リミックス／エディットしたもの（例: Kanye West「Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix」や、元のグルーヴが Hip Hop / R & B の DJ Intro / Club Remix 等）は、たとえダンス向けのリミックスであっても絶対に `EDM` に分類しないでください（土台のジャンル `Hip Hop` / `R & B` を選んでください）。
   - **日本のアーティストの特別ルール**:
     - 子供向けの曲（`Kids`）以外は、必ず **`J Rap`** または **`J-Pop`** のどちらかに分類してください（他の洋楽ジャンルには入れない）。
     - **J Rap**: 日本語のヒップホップ・R&B・レゲエが対象。
       - 日本語R&B（例: 清水翔太など）の場合は `genre` を `J Rap` にし、`grouping` に `#Jap-R&B` を必ず入れる。
       - 日本語レゲエの場合は `genre` を `J Rap` にし、`grouping` に `#Jap-Reggae` を必ず入れる。
     - **J-Pop**: `Kids` でも `J Rap` でもない日本のアーティスト曲。
       - 日本語シティポップの場合は `genre` を `J-Pop` にし、`grouping` に `#CityPop` を必ず入れる。
   - 曲名やファイル名に `(House Edit)`, `(Reggaeton Remix)`, `(Afrobeats Bootleg)`, `Transition` のようなジャンル・用途を示す語が含まれている場合は、そのジャンルを許可リストから優先して選んでください（日本のアーティスト特例より優先してOK）。
   - **【音声（試聴クリップ）の聴き分けルール】**:
     - 楽曲のサビ付近30秒の試聴音声が添付されている場合は、アーティスト名や先入観だけで決めず、**実際のビート・リズム・サウンドを聴いてジャンルと雰囲気を判定してください**。
     - 特に **Reggaeton と Latin Trap の区別**:
       - **Reggaeton**: 「ド・チャッ・ドド・チャッ」という **Dembow（デムボウ）リズム** が鳴っている曲（アーティストが普段トラップ系でも、この曲のビートがデムボウなら必ず `Reggaeton`）。
       - **Latin Trap**: 重い808ベースと細かく刻むトラップのハイハット（チチチチ…）が中心で、デムボウではない曲。
     - 音声が添付されていない曲のみ、テキスト情報から判定してください。
3. year:
   - その曲（原曲）のリリース年を西暦4桁の文字列（例: "2024"）で返してください。分からない場合は空文字 "" にしてください。
4. grouping:
   - iTunesの「グループ」欄用。サブジャンルや特徴の #タグ を ", "（カンマ＋半角スペース）区切りで1〜3個入れてください。
   - 表記ゆれを防ぐため、まず以下の【登録済みハッシュタグDB】から当てはまるものを優先して使ってください:
{tag_lines}
   - どうしても既存タグに当てはまらない特徴がある場合のみ新しい #タグ を作ってよく、その場合は `new_hashtags` 配列に `{{"hashtag": "#新タグ", "description": "どんな曲に付けるかの簡潔な日本語説明", "example_genres": "主なジャンル"}}` として必ず出力してください。
   - **Transition のグループタグ（必須）**: `genre` が `Transition` の場合は、元ジャンル（`transition_genre`）をスペースなしの `#` タグ（例: `Hip Hop` -> `#HipHop`, `Main Stream` -> `#Pop`, `R & B` -> `#R&B`, `Reggaeton` -> `#Reggaeton`, `Latin` -> `#Latin`, `House` -> `#House`, `Dancehall` -> `#Dancehall`）にして `grouping` に必ず含めてください。ただし元ジャンルが `Main Stream` のときは `#Pop` を使ってください。元ジャンルは `comment` には書かないでください。
   - **Hip Hop ジャンルの必須ルール**:
     - `genre` が `Hip Hop` の場合は、アーティストの出身・拠点に基づいて **必ず地域タグを1つ** を `grouping` に含めてください。
     - アメリカのアーティストは **4大エリア** の `#EastCoast`, `#WestCoast`, `#South`, `#Midwest` のみを使います（米国以外はカナダなら `#Canada`、英国なら `#UK`。その他の国は明確に分かる場合のみ国名タグ1つ。米国の都市名・州名タグは不可）。
     - **都市名・州名レベルの地域タグは作らないでください**（`grouping` にも `new_hashtags` にも含めない。例: `#Philadelphia`, `#Philly`, `#Atlanta`, `#ATL`, `#Chicago`, `#Detroit`, `#Houston`, `#Miami`, `#Memphis`, `#NewOrleans`, `#NewYork`, `#NYC`, `#LA`, `#BayArea`, `#DMV`, `#Texas`, `#California` など）。`#Atlanta` は使用禁止です。
     - 4大エリアへの割り当て例:
       - NY / NJ / Philadelphia / Boston / DC / Baltimore / DMV / Virginia / Pennsylvania -> `#EastCoast`
       - Atlanta / Houston / Miami / Memphis / New Orleans / Texas / Florida / Georgia / Louisiana / North Carolina -> `#South`
       - Chicago / Detroit / St. Louis / Cleveland / Minneapolis / Ohio / Illinois / Michigan -> `#Midwest`
       - LA / Compton / Long Beach / Bay Area / Oakland / San Francisco / San Diego / Seattle / California -> `#WestCoast`
   - **K-Pop の曲調（スタイル）タグ（2026-12-31〜）**: `genre` が `K-Pop` の曲（および `Transition` で元ジャンルが `K-Pop` の曲）は、その曲の音楽的な曲調・スタイルを表す #タグ を `grouping` に1つ入れてください（例: `#HipHop`, `#Pop`, `#R&B`, `#EDM`, `#House`, `#Dance`, `#Trap`, `#Ballad`, `#Funk`, `#Afrobeats`, `#JerseyClub`, `#UKGarage`）。ポップ系は `Main Stream` のタグと同じく `#Pop` を使ってください。`genre` が `K-Pop` のときは `#K-Pop` / `#KPop` タグを `grouping` に入れないでください（`genre` 欄が `K-Pop` なので不要）。`Transition` で元ジャンルが `K-Pop` のときは、元ジャンルタグ `#K-Pop` に加えて曲調タグを入れてください（例: `#K-Pop, #HipHop`）。Hip Hop の地域タグ（`#EastCoast` 等）は K-Pop の曲には付けないでください。曲調が判断できない場合は無理に付けず空のままにしてください（`#SNSTrend` / `#Christmas` などの必須タグとは併用してOK、1〜3個の枠内で）。
   - **`#LatinPop` の必須ルール**:
     - `genre` の `Latin Pop` は廃止したので、ラテンポップス／スペイン語圏のポップス・歌モノ（以前 `Latin Pop` に分類していた曲）は、`genre` を既存のラテンジャンル／許可ジャンル（`Main Stream` / `Dance` / `R & B` / `Reggaeton` / `Dembow` / `Salsa` / `Bachata` / `Merengue` / `Cumbia` / `Chacha` / `Latin Trap` / `Spanish Rap` / `Spanish Reggae` / `Latin Afro` / `Latin House` / `Guaracha` / `Moombahton` など。**`World` は不可**）に振り分けたうえで、`grouping` に **必ず `#LatinPop`** を含めてください。
     - ただし **Salsa / Bachata / Merengue / Cumbia の楽曲には `#LatinPop` を絶対に付けないでください**。知名度の高いラテン系アーティストでも、曲調が Salsa / Bachata / Merengue / Cumbia なら `genre` を `Salsa` / `Bachata` / `Merengue` / `Cumbia` にし（例: Marc Anthony「Palabras Del Alma」-> `genre: Salsa`、`grouping` は `[PR🇵🇷]` 等の国タグ＋ `Dura` / `Romantica` などのサブジャンル）、`grouping` に `#LatinPop` を入れないでください。
   - **クリスマスソングの必須ルール**:
     - 英語のクリスマスソング（英語で歌われるクリスマス・ホリデー曲）の場合は、**必ず** `#Christmas` を `grouping` に含めてください。
     - スペイン語のクリスマスソング（`Navidad` / `Villancico` など、ラテン・スペイン語圏のクリスマス曲）の場合は、**必ず** `#Navidad` を `grouping` に含めてください。
     - クリスマス曲でも `genre` は曲調に合わせて通常の許可ジャンルから選んでください（`Holiday` は廃止なので絶対に使わない。例: 洋楽ポップス -> `Main Stream`、R&B系 -> `R & B`、サルサ -> `Salsa`、バチャータ -> `Bachata`、メレンゲ -> `Merengue`、クンビア -> `Cumbia`、レゲエトン／デンボウ -> `Reggaeton`、ラテンポップス -> `Main Stream` または `Dance`（＋ grouping に `#LatinPop`）、その他ラテン系 -> 既存のラテンジャンル（`Salsa` / `Bachata` / `Merengue` / `Cumbia` / `Chacha` / `Reggaeton` / `Main Stream` など）から選択。**スペイン語のクリスマス曲も `World` には入れないでください**）。
     - `#Christmas` / `#Navidad` は上の1〜3個の枠の中で、他のサブジャンルタグ（Hip Hopの地域タグや `#Pop` など）と併用して構いません（例: `#Christmas, #Pop`）。
     - 英語・スペイン語以外（日本語など）のクリスマス曲は、今までどおり通常のジャンル・グループルール（`J-Pop` / `J Rap` など）に従ってください。
   - **#SNSTrend について**:
     - `#SNSTrend` はピクルが毎朝配信するDJ向けトレンド曲専用のタグです。AIの判断では付けず、`grouping` や `new_hashtags` に含めないでください（プログラムが配信リスト `pickle_trend_tracks.json` との照合で自動的に追記します）。
   - Salsaの場合は国タグとサブジャンルを入れてください:
     国タグ例: [CUB🇨🇺], [VEZ🇻🇪], [PER🇵🇪], [COL🇨🇴], [PR🇵🇷], [MEX🇲🇽], [BRZ🇧🇷], [PAN🇵🇦], [PR🇵🇷NY🗽], [DOM🇩🇴]
     サブジャンル例: Dura, Romantica
     ※国タグの注意: Orquesta Salas はペルー [PER🇵🇪] ではなくコロンビア [COL🇨🇴] 出身です。
   - 分からなければ空文字 "" にしてください。
5. comment:
   - iTunesの「コメント」欄用。複数ある場合は ", "（カンマ＋半角スペース）で繋いでください。
   - ※サンプリング元ネタの自動記載は誤判定防止のため行いません（元ネタは書かないでください）。
   - **Transition の元ジャンルは `comment` に入れないでください**: `Transition` ジャンルの元ジャンル（`Hip Hop` / `Main Stream` など）は `grouping` に `#HipHop` のようなハッシュタグとして入れるルールです（`Main Stream` は `#Pop`）。`comment` には書かないでください。
   - **雰囲気絵文字は厳格に精査し、100%明確に当てはまる場合だけ記載してください（迷ったら必ず付けない・全曲に付ける必要はありません。当てはまるものがなければ空文字 `""` にしてください。最大1〜2個まで）**:
     - `🌱`: TikTok等での最新バイラル曲・Z世代/若者向けトレンド曲と明確に分かるもののみ（定番曲・過去曲には付けない）
     - `🍑`: TwerkやPerreoなど、明確にお尻を振る系・セクシーなフロア曲のみ
     - `✂️`: 曲構成上、明確にカットイン向き（冒頭の決めフレーズやアカペラ/ブレイク等が特徴的）な場合のみ（通常のIntro Editや普通の曲には付けない）
     - `☀️`: 明確に太陽・夏・底抜けに明るく晴れやかな曲のみ（切ない曲・ダークな曲・普通のアップテンポには付けない）
     - `⛅️`: 明確にメロウ・チル・レイドバックしたゆるい曲のみ
   - **Dancehall / Reggae の Riddim 名は、この通常解析では絶対に書かないでください**:
     - Riddim（リディム）名は記憶から書かず、`comment` には入れずに必ず空のままにしてください（Riddim 名は後段の Google 検索による裏取りでのみ追記します）。
     - 推測・記憶だけでの Riddim 名の回答は禁止です（誤った Riddim 名を大量に書いてしまう原因になります）。
     - `Dancehall` / `Reggae` 以外のジャンルにも Riddim を書かないでください。
   - 不明な項目を無理に捏造しないでください。

【出力JSON形式】
[
  {{
    "index": 0,
    "title": "曲名",
    "artist_en": "English Artist Name",
    "album_artist_en": "",
    "genre": "許可リストから1つ",
    "transition_genre": "",
    "year": "2024",
    "grouping": "#Tag1, #Tag2",
    "comment": "",
    "new_hashtags": []
  }}
]
"""

POOL_NOISE_RE = re.compile(
    r"\s*[\(\[]([^)\]]*(?:intro|outro|dirty|clean|quick\s*hit|short\s*edit|extended|acapella|instrumental|redrum|transition|bootleg|mashup|edit|remix|bpm|\d{2,3}\s*-\s*\d{2,3})[^)\]]*)[\)\]]",
    re.IGNORECASE,
)


def clean_title_for_lookup(raw_title: str, filename: str) -> str:
    base = raw_title or Path(filename).stem
    cleaned = POOL_NOISE_RE.sub("", base)
    cleaned = re.sub(r"\s*-\s*(?:intro|outro|dirty|clean|extended|quick\s*hit|short\s*edit).*$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -_")
    return cleaned or base


TRANSITION_BPM_RE = re.compile(
    r"(?<![\d.])(\d{2,3})\s*(?:bpm)?\s*[-–~→/]\s*(\d{2,3})\s*(?:bpm)?(?![\d.])",
    re.IGNORECASE,
)


def format_transition_title(raw_title: str, filename: str) -> str:
    base = (raw_title or Path(filename).stem).strip()
    if not base:
        return base
    for m in TRANSITION_BPM_RE.finditer(base):
        b1, b2 = int(m.group(1)), int(m.group(2))
        if 50 <= b1 <= 220 and 50 <= b2 <= 220 and b1 != b2:
            bpm_prefix = f"{b1}-{b2}"
            before = base[:m.start()]
            after = base[m.end():]
            rest = (before + " " + after)
            rest = re.sub(r"([(\[])\s+", r"\1", rest)
            rest = re.sub(r"\s+([)\]])", r"\1", rest)
            rest = re.sub(r"\(\s*\)|\[\s*\]", "", rest)
            rest = re.sub(r"\(\s*[-–/,:;]+\s*", "(", rest)
            rest = re.sub(r"\s*[-–/,:;]+\s*\)", ")", rest)
            rest = re.sub(r"\[\s*[-–/,:;]+\s*", "[", rest)
            rest = re.sub(r"\s*[-–/,:;]+\s*\]", "]", rest)
            rest = re.sub(r"\s{2,}", " ", rest).strip(" -–/,:;")
            return f"{bpm_prefix} {rest}".strip() if rest else bpm_prefix
    return base


MAINSTREAM_TRANSITION_TAG = "#Pop"


def is_mainstream_name(value: str) -> bool:
    """Main Stream の表記ゆれ（"MainStream" / "#MainStream" / 大文字小文字・空白の違い）を吸収して判定する。"""
    text = unicodedata.normalize("NFKC", value or "").strip().lstrip("#").strip()
    return _compact_slug(text) == "mainstream"


def strip_mainstream_tag(grouping: str) -> str:
    """grouping から `#MainStream` 系タグを取り除く（Transition 元ジャンルが Main Stream のとき `#Pop` に置き換える用）。"""
    parts = []
    for raw in (grouping or "").split(","):
        s = raw.strip()
        if not s or is_mainstream_name(s):
            continue
        if s not in parts:
            parts.append(s)
    return ", ".join(parts)


def format_transition_genre_tag(trans_genre: str) -> str:
    """Transition の元ジャンル名を grouping 用の #タグに整形する（Python 3.9 互換）。

    - 前後の空白を除去し、空なら "" を返す
    - ジャンル名の中の空白を詰める（"Hip Hop" -> "#HipHop",
      "R & B" -> "#R&B", "J Rap" -> "#JRap", "Latin House" -> "#LatinHouse",
      "J-Pop" -> "#J-Pop", "K-Pop" -> "#K-Pop", "Reggaeton" -> "#Reggaeton"）
    - Main Stream のときは "#Pop" を返す（"Main Stream" / "MainStream" / "#MainStream"、
      大文字小文字・空白の違いを問わない。2026-12-22 仕様変更）
    - AI がすでに "#" を付けていても二重にならないようにする
    """
    text = unicodedata.normalize("NFKC", trans_genre or "").strip()
    if not text:
        return ""
    text = text.lstrip("#").strip()
    compact = re.sub(r"\s+", "", text)
    if not compact:
        return ""
    if is_mainstream_name(compact):
        return MAINSTREAM_TRANSITION_TAG
    return "#" + compact


# ====================================================================
# Transition の元ジャンル補完（2026-12-29〜・Python 3.9 互換）
# ====================================================================
# Gemini が transition_genre を空で返した場合（出力漏れ・旧キャッシュ等）でも、
# Transition 曲の grouping に元ジャンルの #タグが入るように次の優先順で補う:
#   1. Gemini の transition_genre
#   2. 元ファイルの genre タグ（iTunes / DJプールが付けたジャンル。"Pop" は Main Stream 扱い）
#   3. 曲名・ファイル名に含まれるジャンル語（例: "100-126 Dembow - Luis R Transition" -> Dembow）
#   4. 旧仕様（2026-12-21まで）で comment に入っていた元ジャンル（完全一致のみ）
#   5. 既存 grouping のタグ（#EastCoast 等 -> Hip Hop）
#   6. アーティスト名のヒント（TRANSITION_ARTIST_GENRE_HINTS。例: Drake -> Hip Hop）

# 許可リスト（ALLOWED_GENRES）には無いが、Transition の元ジャンルとして使える名前（プロンプトの例に合わせる）
TRANSITION_EXTRA_GENRE_NAMES = ("Latin",)

# 表記ゆれ・iTunes/DJプールの表記 -> 正式なジャンル名（キーは _transition_compact_genre した形）
TRANSITION_GENRE_ALIASES = {
    "pop": "Main Stream",
    "koreanpop": "K-Pop",
    "korean": "K-Pop",
    "hiphoprap": "Hip Hop",
    "rap": "Hip Hop",
    "rnb": "R & B",
    "r&bsoul": "R & B",
    "rnbsoul": "R & B",
    "randb": "R & B",
    "rhythmandblues": "R & B",
    "afrobeat": "Afrobeats",
    "funky": "Funki",
}

# 曲名・ファイル名からジャンル語を拾うときの一覧（(正式名, 正規表現)）。
# 一致した文字列が一番長いものを採用するので、順序に関係なく "Latin House" が "House" / "Latin" より
# 優先される。短い・紛らわしい語（Pop / Dance / Rock 等）は誤爆しやすいので入れていない。
TRANSITION_GENRE_KEYWORDS = (
    ("Latin House", r"latin[\s\-_]*house"),
    ("Latin Trap", r"latin[\s\-_]*trap"),
    ("Latin Afro", r"latin[\s\-_]*afro"),
    ("Spanish Reggae", r"spanish[\s\-_]*reggae"),
    ("Spanish Rap", r"spanish[\s\-_]*rap"),
    ("Main Stream", r"main[\s\-_]*stream"),
    ("Hip Hop", r"hip[\s\-_]*hop"),
    ("R & B", r"r\s*&\s*b|r\s+and\s+b|rnb"),
    ("Dancehall", r"dance[\s\-_]*hall"),
    ("Afrobeats", r"afro[\s\-_]*beats?"),
    ("Moombahton", r"moombahton"),
    ("Guaracha", r"guaracha"),
    ("Reggaeton", r"reggaeton"),
    ("Merengue", r"merengue"),
    ("Bachata", r"bachata"),
    ("Cumbia", r"cumbia"),
    ("Dembow", r"dembow"),
    ("Salsa", r"salsa"),
    ("Soca", r"soca"),
    ("Reggae", r"reggae"),
    ("House", r"house"),
    ("Disco", r"disco"),
    ("Funki", r"funky|funki"),
    ("Chacha", r"cha[\s\-_]*cha"),
    ("EDM", r"edm"),
    ("J-Pop", r"j[\s\-_]*pop"),
    ("K-Pop", r"(?:k|korean)[\s\-_]*pop"),
    ("J Rap", r"j[\s\-_]*rap"),
    ("Latin", r"latin"),
)

# 既存 grouping のタグから元ジャンルが推測できるもの（曖昧なタグ #Pop 等は入れない）
TRANSITION_GROUPING_TAG_GENRES = {
    "eastcoast": "Hip Hop",
    "westcoast": "Hip Hop",
    "south": "Hip Hop",
    "midwest": "Hip Hop",
    "citypop": "J-Pop",
    "jap-r&b": "J Rap",
    "jap-reggae": "J Rap",
    "k-pop": "K-Pop",
    "kpop": "K-Pop",
}

# 最後の手がかり: アーティスト名 -> よく知られたジャンル（キーは小文字・英数字のみ）。
# 「Transition なのに曲名・元ジャンル・コメントのどれにも手がかりが無い」ときだけ使う。
# 例: "100-130 Hoe Phase - Tall Boys Transition (Dirty)　Drake" -> Hip Hop (#HipHop)
# 例: "100-124 Don't Start Now - Tall Boys Transition　Dua Lipa" -> Main Stream (#Pop)
# 必要に応じて追記してよい（アーティストの曲でもジャンルが揺れることはあるので、あくまで最後の補助）。
TRANSITION_ARTIST_GENRE_HINTS = {
    # Hip Hop
    "drake": "Hip Hop",
    "kendricklamar": "Hip Hop",
    "kanyewest": "Hip Hop",
    "ye": "Hip Hop",
    "jayz": "Hip Hop",
    "eminem": "Hip Hop",
    "nickiminaj": "Hip Hop",
    "travisscott": "Hip Hop",
    "megantheestallion": "Hip Hop",
    "lilwayne": "Hip Hop",
    "lilbaby": "Hip Hop",
    "jcole": "Hip Hop",
    "cardib": "Hip Hop",
    "gunna": "Hip Hop",
    "youngthug": "Hip Hop",
    "playboicarti": "Hip Hop",
    "asaprocky": "Hip Hop",
    "50cent": "Hip Hop",
    "future": "Hip Hop",
    "tyga": "Hip Hop",
    "quavo": "Hip Hop",
    "offset": "Hip Hop",
    # R & B
    "theweeknd": "R & B",
    "sza": "R & B",
    "chrisbrown": "R & B",
    "usher": "R & B",
    "beyonce": "R & B",
    "rihanna": "R & B",
    "brysontiller": "R & B",
    "summerwalker": "R & B",
    "jheneaiko": "R & B",
    "neyo": "R & B",
    "treysongz": "R & B",
    "danielcaesar": "R & B",
    "giveon": "R & B",
    "partynextdoor": "R & B",
    "brentfaiyaz": "R & B",
    # Main Stream
    "dualipa": "Main Stream",
    "taylorswift": "Main Stream",
    "arianagrande": "Main Stream",
    "edsheeran": "Main Stream",
    "brunomars": "Main Stream",
    "billieeilish": "Main Stream",
    "ladygaga": "Main Stream",
    "harrystyles": "Main Stream",
    "justinbieber": "Main Stream",
    "mileycyrus": "Main Stream",
    "sabrinacarpenter": "Main Stream",
    "oliviarodrigo": "Main Stream",
    "katyperry": "Main Stream",
    # Afrobeats
    "burnaboy": "Afrobeats",
    "wizkid": "Afrobeats",
    "davido": "Afrobeats",
    "tems": "Afrobeats",
}

# 元ジャンルとして使えないゴミ値（_transition_compact_genre した形）
TRANSITION_JUNK_GENRE_KEYS = (
    "other", "others", "unknown", "unsorted", "none", "null", "na", "nan",
    "不明", "なし", "その他", "未設定", "未分類", "ジャンル不明",
)


def _transition_compact_genre(value) -> str:
    """ジャンル名・タグ比較用のキー（アクセント・全角・記号・大文字小文字の違いを吸収）。"""
    text = normalize_latin_accents(unicodedata.normalize("NFKC", str(value or "")))
    text = text.strip().lstrip("#").strip()
    return re.sub(r"[\s_\-./]+", "", text).casefold()


def is_transition_name(value) -> bool:
    """値が Transition そのもの（表記ゆれ・#付き含む）か。Transition は元ジャンルとして使わない。"""
    return _transition_compact_genre(value) == "transition"


def is_transition_junk_genre(value) -> bool:
    """元ジャンルとして使えない空・ゴミ値（Other / Unknown / Transition など）か。"""
    key = _transition_compact_genre(value)
    if not key:
        return True
    if key in TRANSITION_JUNK_GENRE_KEYS:
        return True
    return is_transition_name(value)


def _transition_genre_lookup(allowed_genres) -> dict:
    """正規化キー -> 正式なジャンル名 の対応表を作る。"""
    lookup = {}
    for name in TRANSITION_EXTRA_GENRE_NAMES:
        lookup[_transition_compact_genre(name)] = name
    for g in (allowed_genres or []):
        if not isinstance(g, str):
            continue
        name = g.strip()
        if not name or is_transition_junk_genre(name):
            continue
        lookup[_transition_compact_genre(name)] = name
    for key, name in TRANSITION_GENRE_ALIASES.items():
        if key not in lookup:
            lookup[key] = name
    return lookup


# --- K-Pop ジャンル対応（2026-12-31〜・Python 3.9 互換） ---
# 許可リストの正式名は "K-Pop"。AI や元ファイルの genre タグが "KPop" / "Kpop" /
# "KPOP" / "K-POP" / "Korean Pop" 等の表記ゆれでも K-Pop に統一する。
KPOP_GENRE = "K-Pop"
KPOP_GENRE_ALIAS_KEYS = frozenset(("kpop", "koreanpop", "korean"))


def is_kpop_genre(value) -> bool:
    """K-Pop ジャンルか（KPop / Kpop / KPOP / K-POP / Korean Pop 等の表記ゆれを含む）。"""
    return _transition_compact_genre(value) in KPOP_GENRE_ALIAS_KEYS


def _canonical_allowed_genre(value) -> str:
    """ALLOWED_GENRES のどれかと表記ゆれ込みで一致すればその正式名を返す（別名・追加ジャンルは見ない）。

    resolve_genre() 用（"Pop" を Main Stream に寄せたりはしない）。
    """
    key = _transition_compact_genre(value)
    if not key:
        return ""
    for g in ALLOWED_GENRES:
        if _transition_compact_genre(g) == key:
            return g
    # "Korean Pop" / "Korean" 等の K-Pop 表記ゆれは正式名 K-Pop に寄せる
    if key in KPOP_GENRE_ALIAS_KEYS:
        return KPOP_GENRE
    return ""


def canonical_transition_genre(value, allowed_genres=None) -> str:
    """Transition の元ジャンル名を正式表記へ寄せる（許容リスト・別名に無ければ ""）。

    例: "hip hop" -> "Hip Hop", "Hip-Hop/Rap" -> "Hip Hop", "R&B" -> "R & B",
        "Pop" -> "Main Stream", "reggaetón" -> "Reggaeton", "Latin" -> "Latin"。
    "Transition" / "Other" / "Unknown" / 空 は ""。
    """
    if value is None:
        return ""
    if is_transition_junk_genre(value):
        return ""
    allowed = ALLOWED_GENRES if allowed_genres is None else allowed_genres
    return _transition_genre_lookup(allowed).get(_transition_compact_genre(value), "")


def _find_transition_genre_keyword(text) -> str:
    """曲名・ファイル名から既知のジャンル語を探す（一致した文字列が一番長いものを優先）。"""
    if not text:
        return ""
    norm = normalize_latin_accents(unicodedata.normalize("NFKC", str(text))).lower()
    best = ""
    best_len = 0
    for canonical, pattern in TRANSITION_GENRE_KEYWORDS:
        m = re.search(r"(?<![a-z0-9])(?:%s)(?![a-z0-9])" % pattern, norm)
        if m:
            length = m.end() - m.start()
            if length > best_len:
                best, best_len = canonical, length
    return best


def _find_transition_genre_in_comment(comment, allowed_genres=None) -> str:
    """旧仕様（〜2026-12-21）で comment に入っていた元ジャンル名を拾う。

    カンマ区切りの各要素がジャンル名と完全に一致するときだけ採用する
    （自由文のコメントや絵文字をタグにしてしまわないため）。
    comment は文字列でも文字列のリストでも受け付ける。
    """
    items = comment if isinstance(comment, (list, tuple, set)) else [comment]
    allowed = ALLOWED_GENRES if allowed_genres is None else allowed_genres
    lookup = _transition_genre_lookup(allowed)
    for text in items:
        if not text:
            continue
        for part in re.split(r"[,、;；\n]+", str(text)):
            key = _transition_compact_genre(part)
            if key and key in lookup:
                return lookup[key]
    return ""


def _find_transition_genre_in_grouping(grouping) -> str:
    """既存 grouping のタグから元ジャンルが分かるときだけ返す（#EastCoast -> Hip Hop 等）。"""
    if not grouping:
        return ""
    for raw in str(grouping).split(","):
        slug = raw.strip().lstrip("#").strip().casefold()
        if slug in TRANSITION_GROUPING_TAG_GENRES:
            return TRANSITION_GROUPING_TAG_GENRES[slug]
    return ""


def _transition_artist_key(artist) -> str:
    """アーティスト名の照合キー（小文字・英数字のみ。feat. 等の共演者は先頭だけ見る）。"""
    text = normalize_latin_accents(unicodedata.normalize("NFKC", str(artist or ""))).lower()
    primary = re.split(r"\s*(?:feat\.?|ft\.?|featuring|with\b|and\b|&|×|,|/)\s*", text)[0]
    return re.sub(r"[^a-z0-9]+", "", primary)


def _find_transition_genre_from_artist(artist) -> str:
    key = _transition_artist_key(artist)
    if not key:
        return ""
    return TRANSITION_ARTIST_GENRE_HINTS.get(key, "")


def infer_transition_genre(trans_genre="", meta_genre="", title="", filename="", comment="",
                           allowed_genres=None, artist="", grouping="") -> str:
    """Transition 曲の元ジャンル名を決める（見つからなければ "" を返す・Python 3.9 互換）。

    優先順:
      1. Gemini の transition_genre（空・"Transition"・ゴミ値は無視し、正式表記に寄せる）
      2. 元ファイルの genre タグ（許可ジャンル・別名に一致するものだけ。"Pop" は Main Stream）
      3. 曲名・ファイル名に含まれるジャンル語（"100-126 Dembow - ... Transition" -> Dembow）
      4. 旧仕様で comment に入っていた元ジャンル（カンマ区切りの要素が完全一致したときだけ）
      5. 既存 grouping のタグ（#EastCoast -> Hip Hop 等）
      6. アーティスト名のヒント（TRANSITION_ARTIST_GENRE_HINTS。Drake -> Hip Hop 等）
    返り値は format_transition_genre_tag() にそのまま渡せるジャンル名。
    """
    allowed = ALLOWED_GENRES if allowed_genres is None else allowed_genres

    # 1. Gemini の transition_genre
    raw = unicodedata.normalize("NFKC", str(trans_genre or "")).strip()
    if raw and not is_transition_junk_genre(raw):
        canonical = canonical_transition_genre(raw, allowed)
        if canonical:
            return canonical
        # 許可リストに無い名前でも、明らかな失敗値でなければ AI の判断をそのまま使う
        cleaned = raw.lstrip("#").strip()
        if cleaned and len(cleaned) <= 30 and "," not in cleaned:
            return cleaned

    # 2. 元ファイルの genre タグ
    canonical = canonical_transition_genre(meta_genre, allowed)
    if canonical:
        return canonical

    # 3. 曲名・ファイル名のジャンル語
    keyword = _find_transition_genre_keyword(title) or _find_transition_genre_keyword(filename)
    if keyword:
        return keyword

    # 4. 旧仕様（〜2026-12-21）の comment
    legacy = _find_transition_genre_in_comment(comment, allowed)
    if legacy:
        return legacy

    # 5. 既存 grouping のタグ
    from_grouping = _find_transition_genre_in_grouping(grouping)
    if from_grouping:
        return from_grouping

    # 6. アーティスト名のヒント
    return _find_transition_genre_from_artist(artist)


def normalize_valid_year(val) -> str:
    """タグやAI応答から受け取った年表記を、妥当な4桁西暦（19xx / 20xx）に正規化する。

    NoteBurner等の変換ツールはリリース年を "0" で書き込むことがあり、
    そのまま扱うと「Year: 0」になったりAIの推定年が無視されたりする。
    "0" / "0000" / "201" / 空文字 などは無効として "" を返す（Python 3.9 互換）。
    """
    if val is None:
        return ""
    s = str(val).strip()
    if not s:
        return ""
    leading = s[:4]
    if re.fullmatch(r"(19|20)\d{2}", leading):
        return leading
    m = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", s)
    if m:
        return m.group(1)
    return ""


# ====================================================================
# リリース年の iTunes Search API 自動補完（2026-12-29〜）
# ====================================================================
# 元ファイルの年タグも Gemini の推定年も空欄の曲だけ、iTunes Search API
# （無料・APIキー不要）で曲を検索し、releaseDate からリリース年を補完する。
# - 曲名・アーティスト名が十分一致する候補だけを採用（カラオケ・トリビュート等は除外）
# - ベスト盤・再発盤に引っ張られないよう、一致した候補の中で一番古い年を採用
# - 見つからない・通信エラー等のときは "" を返し、タグ付け処理は止めない

ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
ITUNES_TIMEOUT_SEC = 8
ITUNES_COUNTRIES = ("US", "JP")  # USストアで見つからなければJPストアも確認（J-Pop等のため）
_ITUNES_YEAR_MEMO = {}

ITUNES_REJECT_ARTIST_RE = re.compile(
    r"\b(?:karaoke|tributes?|lullab(?:y|ies)|made famous by|made popular by|in the style of|"
    r"originally performed by|cover versions?|hits of)\b|cover band",
    re.IGNORECASE,
)
ITUNES_REJECT_TITLE_RE = re.compile(
    r"\b(?:karaoke|tribute version|originally performed by|made famous by|made popular by|"
    r"in the style of)\b",
    re.IGNORECASE,
)
_ITUNES_TITLE_NOISE_PAREN_RE = re.compile(
    r"\s*[\(\[]([^)\]]*(?:\bfeat\.?\b|\bft\.?\b|\bfeaturing\b|\bremaster(?:ed)?\b|"
    r"\bradio edit\b|\bsingle version\b|\balbum version\b|\bexplicit\b|\bclean\b|\bdirty\b|"
    r"\bdeluxe\b|\bmono\b|\bstereo\b|\bedit\b|\bremix\b|\bmix\b|\blive\b|\bacoustic\b|"
    r"\bversion\b|\bdjcity\b|\bintro\b|\bacap(?:p?ella)?\b|\bhype\b|\bshort edit\b|\bquick edit\b|"
    r"\bbootleg\b|\bmashup\b|\btransition\b|\brework\b|\bflip\b|\bvip\b|\bextended\b|"
    r"\binst(?:rumental)?\b)[^)\]]*)[\)\]]",
    re.IGNORECASE,
)
_ITUNES_TITLE_NOISE_DASH_RE = re.compile(
    r"\s*[-–—]\s*(?:remaster(?:ed)?(?:\s+\d{4})?|\d{4}\s*remaster(?:ed)?|radio edit|single version|"
    r"album version|explicit|clean|deluxe(?:\s+edition)?|mono|stereo|live|acoustic|"
    r"edit|remix|mix|version).*$",
    re.IGNORECASE,
)
# 「曲名 - DJ xxx Acap Intro」「曲名 - xxx Remix」「曲名 - xxx Club Edit」「曲名 - xxx Bootleg」など、
# ダッシュのあとが DJ エディット語で終わる末尾（レコードプール特有の表記。2026-12-29 強化）。
# 区切りは前後に空白のあるダッシュだけにする（"DJ-X" のような名前の途中のハイフンでは切らない）。
_ITUNES_DASH_SEP_RE = re.compile(r"(?:\s+[-–—]\s*|\s*[-–—]\s+)")
_ITUNES_DJ_TAIL_END_RE = re.compile(
    r"(?:\b(?:remaster(?:ed)?(?:\s+\d{4})?|\d{4}\s+remaster(?:ed)?|radio\s+edit|single\s+version|"
    r"album\s+version|explicit|clean|dirty|deluxe(?:\s+edition)?|mono|stereo|live|acoustic|djcity|"
    r"intro|acapella|acappella|acap|hype|short\s+edit|quick\s+edit|remix|edit|mix|version|bootleg|"
    r"mashup|transition|rework|flip|vip|extended|instrumental|inst|dub|cut))\s*$",
    re.IGNORECASE,
)
# 曲名の最後に単語で付く「Remix」（"Monalisa Remix" → "Monalisa"）
_ITUNES_TITLE_TRAILING_REMIX_RE = re.compile(r"\s*\b(?:remix|rmx)\b\s*$", re.IGNORECASE)
_ITUNES_TITLE_FEAT_TAIL_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.IGNORECASE)
_ITUNES_ARTIST_FEAT_RE = re.compile(r"\s*(?:[\(\[]\s*)?\b(?:feat\.?|ft\.?|featuring)\b.*$", re.IGNORECASE)
_ITUNES_ARTIST_PRIMARY_RE = re.compile(
    r"\s*(?:[\(\[]\s*)?(?:\bfeat(?:uring)?\b\.?|\bft\b\.?|&|,|/|×|\bx\b|\band\b|\bwith\b).*$",
    re.IGNORECASE,
)
_ITUNES_ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:[\(\[]\s*)?(?:\bfeat(?:uring)?\b\.?|\bft\b\.?|&|,|/|×|\bx\b|\band\b|\bwith\b)\s*[\)\]]?\s*",
    re.IGNORECASE,
)


def _normalize_itunes_match_text(value: str) -> str:
    """曲名・アーティスト名の一致判定用に、大小文字・アクセント・記号の違いを吸収する。"""
    s = unicodedata.normalize("NFKC", value or "").casefold()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^\w]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def _strip_itunes_title_noise(title: str) -> str:
    """曲名から Remaster / Radio Edit / feat. に加え、DJcity等のレコードプール特有の表記を除く。

    - 括弧ノイズ: `(DJcity Intro)` / `(DJcity Intro - Dirty)` / `(Dirty)` / `(Clean)` / `(Intro - Dirty)` など
    - ダッシュ以降のDJエディット表記: `CHAMPION - DJ Bizzon Champion Acap Intro` /
      `Las Solteras - DJ Tek One & DJ-X Remix` / `Punto G - DJ Blayox Club Edit (Dirty)` /
      `La Colegiala - Lincoln Baio Estoy De Tu Parte Bootleg` など
    - 末尾の単語 Remix: `Monalisa Remix` → `Monalisa`
    """
    s = unicodedata.normalize("NFKC", title or "").strip()
    if not s:
        return ""
    prev = None
    while prev != s:
        prev = s
        s = _ITUNES_TITLE_NOISE_PAREN_RE.sub("", s).strip()
        s = _ITUNES_TITLE_NOISE_DASH_RE.sub("", s).strip()
        # ダッシュ以降がDJエディット語で終わる場合は、そのダッシュ以降を落とす
        for m in _ITUNES_DASH_SEP_RE.finditer(s):
            tail = s[m.end():].strip()
            if tail and _ITUNES_DJ_TAIL_END_RE.search(tail):
                s = s[:m.start()].strip()
                break
    s = _ITUNES_TITLE_FEAT_TAIL_RE.sub("", s).strip()
    stripped_remix = _ITUNES_TITLE_TRAILING_REMIX_RE.sub("", s).strip()
    if stripped_remix:
        s = stripped_remix
    return s


def _clean_title_for_itunes_match(title: str) -> str:
    """比較用に、曲名から Remaster / Radio Edit / feat. / DJエディット表記 等を除いて正規化する。"""
    return _normalize_itunes_match_text(_strip_itunes_title_noise(title))


def _strip_trailing_artist_punct(name: str) -> str:
    """検索語用に、アーティスト名の末尾のピリオド・カンマ等を除く（例: "HAVEN." → "HAVEN"）。"""
    s = unicodedata.normalize("NFKC", name or "").strip()
    trimmed = re.sub(r"[\s\.,;:]+$", "", s).strip()
    return trimmed or s


def _itunes_input_artist_pieces(artist: str) -> list:
    """入力アーティスト名を共演者ごとに分け、それぞれの表記バリエーション（リスト）のリストにして返す。"""
    base = unicodedata.normalize("NFKC", artist or "").strip()
    if not base:
        return []
    pieces = [p.strip() for p in _ITUNES_ARTIST_SPLIT_RE.split(base) if p.strip()]
    out = []
    for p in pieces:
        v = _itunes_artist_variants(p)
        if v:
            out.append(v)
    return out


def _itunes_query_variants(artist: str, title: str) -> list:
    """iTunes検索で試す (artist, title) の組み合わせを優先順に返す（重複なし）。

    1. feat. 以降を除いたアーティスト + DJ表記を除いた曲名（従来の検索語）
    2. 共演者を最初の1人に絞ったアーティスト + 同じ曲名（例: "HAVEN. & Kaitlin Aragon" → "HAVEN"）
    """
    artist_nfkc = unicodedata.normalize("NFKC", artist or "").strip()
    raw_title = unicodedata.normalize("NFKC", title or "").strip()
    title_clean = _strip_itunes_title_noise(raw_title) or raw_title
    search_artist = _ITUNES_ARTIST_FEAT_RE.sub("", artist_nfkc).strip() or artist_nfkc
    primary_artist = _ITUNES_ARTIST_PRIMARY_RE.sub("", artist_nfkc).strip() or artist_nfkc
    plans = []
    seen = set()
    for cand_artist in (search_artist, primary_artist):
        a = _strip_trailing_artist_punct(cand_artist)
        if not a or not title_clean:
            continue
        key = (a.casefold(), title_clean.casefold())
        if key in seen:
            continue
        seen.add(key)
        plans.append((a, title_clean))
    return plans


def _itunes_artist_variants(artist: str) -> list:
    """比較用のアーティスト表記（全体・feat.と共演者を分けた各組・先頭の The を除いた形）を返す。"""
    base = unicodedata.normalize("NFKC", artist or "").strip()
    if not base:
        return []
    raw = [base]
    pieces = [p.strip() for p in _ITUNES_ARTIST_SPLIT_RE.split(base) if p.strip()]
    if len(pieces) > 1:
        raw.extend(pieces)
    out = []
    for v in raw:
        n = _normalize_itunes_match_text(v)
        if not n:
            continue
        if n not in out:
            out.append(n)
        if n.startswith("the ") and len(n) > 4:
            trimmed = n[4:].strip()
            if trimmed and trimmed not in out:
                out.append(trimmed)
    return out


def _itunes_title_matches(input_norm: str, cand_norm: str) -> bool:
    if not input_norm or not cand_norm:
        return False
    if input_norm == cand_norm:
        return True
    ratio = difflib.SequenceMatcher(None, input_norm, cand_norm).ratio()
    if ratio >= 0.88:
        return True
    # 語単位で丸ごと含まれる場合だけ許す（"Song" が "Songbird" に当たらないように）
    shorter, longer = (input_norm, cand_norm) if len(input_norm) <= len(cand_norm) else (cand_norm, input_norm)
    if len(shorter) >= 6 and (" %s " % shorter) in (" %s " % longer):
        return True
    return False


def _itunes_artist_matches(input_variants: list, cand_artist: str) -> bool:
    cand_variants = _itunes_artist_variants(cand_artist)
    if not cand_variants:
        return False
    for iv in input_variants:
        iv_compact = iv.replace(" ", "")
        for cv in cand_variants:
            if iv == cv or iv_compact == cv.replace(" ", ""):
                return True
            if len(iv) >= 4 and len(cv) >= 4:
                if difflib.SequenceMatcher(None, iv, cv).ratio() >= 0.92:
                    return True
    return False


def _find_itunes_year_in_results(artist: str, title: str, results: list) -> str:
    """iTunes検索結果から、曲名・アーティスト名が一致する候補の一番古いリリース年を返す。

    - カラオケ・トリビュート等、アーティスト名が別物の候補は除外
    - 共演者が複数いる入力（例: "Lojay, Sarz & Chris Brown"）は、全員の名前が候補のアーティストに
      含まれる候補（"完全一致"）を優先し、そういう候補があるときはそちらだけを使う
      （例: "Monalisa Remix" → 2021年の Lojay & Sarz だけのオリジナルではなく、Chris Brown も入る 2022年のリミックス盤を採用）
    - 入力の一部の名前だけ一致する候補しかなければ、従来どおりそれも対象にする（例: "Kehlani ft. Missy Elliott" → Kehlani 名義の候補）
    - それでも複数あれば、ベスト盤・再発盤対策として一番古い年を採用
    """
    if not isinstance(results, list) or not results:
        return ""
    title_norm = _clean_title_for_itunes_match(title)
    artist_variants = _itunes_artist_variants(artist)
    artist_pieces = _itunes_input_artist_pieces(artist)
    if not title_norm or not artist_variants:
        return ""
    full_years = []
    partial_years = []
    for item in results:
        if not isinstance(item, dict):
            continue
        cand_artist = str(item.get("artistName") or "").strip()
        cand_track = str(item.get("trackName") or "").strip()
        if not cand_artist or not cand_track:
            continue
        if ITUNES_REJECT_ARTIST_RE.search(cand_artist) or ITUNES_REJECT_TITLE_RE.search(cand_track):
            continue
        if not _itunes_title_matches(title_norm, _clean_title_for_itunes_match(cand_track)):
            continue
        if not _itunes_artist_matches(artist_variants, cand_artist):
            continue
        year = normalize_valid_year(item.get("releaseDate") or "")
        if not year:
            continue
        covered = sum(
            1 for piece_variants in artist_pieces
            if _itunes_artist_matches(piece_variants, cand_artist)
        )
        if artist_pieces and covered >= len(artist_pieces):
            full_years.append(year)
        else:
            partial_years.append(year)
    years = full_years if full_years else partial_years
    return min(years) if years else ""


def _fetch_itunes_songs(artist: str, title: str, country: str, timeout: float):
    """iTunes Search API で曲を検索する。通信・解析エラー時は None、0件なら [] を返す。"""
    params = urllib.parse.urlencode({
        "term": ("%s %s" % (artist, title)).strip(),
        "entity": "song",
        "limit": "10",
        "country": country,
    })
    req = urllib.request.Request(
        ITUNES_SEARCH_URL + "?" + params,
        headers={"User-Agent": "dj-auto-tagger (year lookup)", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except (urllib.error.HTTPError, urllib.error.URLError, socket.timeout, TimeoutError, OSError, ValueError):
        return None
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    results = data.get("results")
    return results if isinstance(results, list) else []


def clear_itunes_year_cache():
    """同じ実行中に同じ曲を何度も検索しないためのメモを空にする（テスト用）。"""
    _ITUNES_YEAR_MEMO.clear()


def lookup_itunes_release_year(artist: str, title: str, timeout: float = ITUNES_TIMEOUT_SEC) -> str:
    """iTunes Search API で曲を検索し、一致した候補の一番古いリリース年（4桁）を返す。

    見つからない・通信エラー・タイムアウト等のときは "" を返す（例外は投げない）。
    同じ (artist, title) は実行中1回だけ検索する。
    検索語は、DJエディット表記を除いた素の曲名・主演アーティストに段階的に切り替えて試す。
    """
    artist = unicodedata.normalize("NFKC", artist or "").strip()
    title = unicodedata.normalize("NFKC", title or "").strip()
    if not artist or not title:
        return ""
    memo_key = (artist.casefold(), title.casefold())
    if memo_key in _ITUNES_YEAR_MEMO:
        return _ITUNES_YEAR_MEMO[memo_key]
    found = ""
    aborted = False
    try:
        for q_artist, q_title in _itunes_query_variants(artist, title):
            if aborted or found:
                break
            for country in ITUNES_COUNTRIES:
                results = _fetch_itunes_songs(q_artist, q_title, country, timeout)
                if results is None:
                    aborted = True
                    break
                found = _find_itunes_year_in_results(artist, title, results)
                if found:
                    break
    except Exception:
        found = ""
    _ITUNES_YEAR_MEMO[memo_key] = found
    return found


def _existing_id3_year(tags) -> str:
    """ID3（MP3 / AIFF）の TDRC / TYER から、妥当な4桁西暦だけを取り出す。"""
    if not tags:
        return ""
    for key in ("TDRC", "TYER"):
        try:
            if key not in tags:
                continue
            texts = getattr(tags[key], "text", None) or []
        except Exception:
            continue
        if texts:
            val = normalize_valid_year(texts[0])
            if val:
                return val
    return ""


def read_audio_meta(path: Path) -> dict:
    ext = path.suffix.lower()
    title = ""
    artist = ""
    album_artist = ""
    genre = ""
    year = ""
    grouping = ""
    comment = ""
    duration_sec = 0.0

    try:
        if ext == ".mp3":
            audio = MutagenFile(path, easy=False)
            if audio and getattr(audio, "info", None):
                duration_sec = float(getattr(audio.info, "length", 0.0) or 0.0)
            if audio and audio.tags:
                if "TIT2" in audio.tags:
                    title = str(audio.tags["TIT2"].text[0])
                if "TPE1" in audio.tags:
                    artist = str(audio.tags["TPE1"].text[0])
                if "TPE2" in audio.tags:
                    album_artist = str(audio.tags["TPE2"].text[0])
                if "TCON" in audio.tags:
                    genre = str(audio.tags["TCON"].text[0])
                year = _existing_id3_year(audio.tags)
                if "TIT1" in audio.tags:
                    grouping = str(audio.tags["TIT1"].text[0])
                for k, v in audio.tags.items():
                    if k.startswith("COMM"):
                        comment = str(v.text[0]) if v.text else ""
                        break
        elif ext in {".m4a", ".aac"}:
            audio = MP4(path)
            if getattr(audio, "info", None):
                duration_sec = float(getattr(audio.info, "length", 0.0) or 0.0)
            if audio.tags:
                title = (audio.tags.get("\xa9nam") or [""])[0]
                artist = (audio.tags.get("\xa9ART") or [""])[0]
                album_artist = (audio.tags.get("aART") or [""])[0]
                genre = (audio.tags.get("\xa9gen") or [""])[0]
                year = normalize_valid_year((audio.tags.get("\xa9day") or [""])[0])
                grouping = (audio.tags.get("\xa9grp") or [""])[0]
                comment = (audio.tags.get("\xa9cmt") or [""])[0]
        elif ext in {".aiff", ".aif"}:
            audio = AIFF(path)
            if getattr(audio, "info", None):
                duration_sec = float(getattr(audio.info, "length", 0.0) or 0.0)
            if audio.tags:
                if "TIT2" in audio.tags:
                    title = str(audio.tags["TIT2"].text[0])
                if "TPE1" in audio.tags:
                    artist = str(audio.tags["TPE1"].text[0])
                if "TPE2" in audio.tags:
                    album_artist = str(audio.tags["TPE2"].text[0])
                if "TCON" in audio.tags:
                    genre = str(audio.tags["TCON"].text[0])
                year = _existing_id3_year(audio.tags)
                if "TIT1" in audio.tags:
                    grouping = str(audio.tags["TIT1"].text[0])
                for k, v in audio.tags.items():
                    if k.startswith("COMM"):
                        comment = str(v.text[0]) if v.text else ""
                        break
    except Exception as e:
        print(f"  [読み込み警告] {path.name}: {e}")

    return {
        "filename": path.name,
        "title": title.strip(),
        "clean_title": clean_title_for_lookup(title.strip(), path.name),
        "artist": artist.strip(),
        "album_artist": album_artist.strip(),
        "genre": genre.strip(),
        "year": year.strip(),
        "grouping": grouping.strip(),
        "comment": comment.strip(),
        "duration_sec": duration_sec,
    }


def get_ffmpeg_exe():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def extract_audio_clip_b64(path: Path, ffmpeg_exe: str, duration_sec: float) -> str:
    if not ffmpeg_exe:
        return ""
    if duration_sec >= 90:
        start_sec = 45
    elif duration_sec >= 40:
        start_sec = int(duration_sec * 0.35)
    else:
        start_sec = 0
    cmd = [
        ffmpeg_exe,
        "-nostdin",
        "-hide_banner",
        "-loglevel", "error",
        "-ss", str(start_sec),
        "-t", "30",
        "-i", str(path),
        "-vn",
        "-ac", "1",
        "-ar", "22050",
        "-b:a", "64k",
        "-f", "mp3",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        if proc.returncode == 0 and proc.stdout:
            return base64.b64encode(proc.stdout).decode("ascii")
    except Exception:
        pass
    return ""


def normalize_latin_accents(text: str) -> str:
    if not text:
        return text
    text = unicodedata.normalize("NFC", text)
    out = []
    for ch in text:
        decomposed = unicodedata.normalize("NFD", ch)
        if (
            len(decomposed) > 1
            and decomposed[0].isascii()
            and decomposed[0].isalpha()
            and all(unicodedata.category(c) == "Mn" for c in decomposed[1:])
        ):
            out.append(decomposed[0])
        else:
            out.append(ch)
    res = "".join(out)
    for src, dst in (
        ("ø", "o"), ("Ø", "O"),
        ("ł", "l"), ("Ł", "L"),
        ("ß", "ss"),
        ("æ", "ae"), ("Æ", "AE"),
        ("œ", "oe"), ("Œ", "OE"),
    ):
        res = res.replace(src, dst)
    return unicodedata.normalize("NFC", res)


JAPANESE_ARTIST_GENRES = ("J-Pop", "J Rap")


def contains_japanese(text: str) -> bool:
    """ひらがな・カタカナ・漢字（半角カナ含む）が含まれるか。"""
    if not text:
        return False
    for ch in text:
        cp = ord(ch)
        if 0x3041 <= cp <= 0x3096 or 0x309D <= cp <= 0x309F:  # ひらがな
            return True
        if 0x30A1 <= cp <= 0x30FA or 0x30FD <= cp <= 0x30FF:  # カタカナ
            return True
        if 0x3400 <= cp <= 0x4DBF or 0x4E00 <= cp <= 0x9FFF:  # 漢字
            return True
        if 0xFF66 <= cp <= 0xFF9D:  # 半角カタカナ
            return True
    return False


def is_various_artists(name: str) -> bool:
    """Various Artists / V.A. / オムニバス など、コンピレーション表記か。"""
    compact = re.sub(r"[\s.・,]+", "", unicodedata.normalize("NFKC", name or "").strip().lower())
    return compact in {
        "va", "various", "variousartists", "variousartist",
        "オムニバス", "コンピレーション",
    }


def _artist_name_key(name: str) -> str:
    key = unicodedata.normalize("NFKC", name or "").strip().lower()
    return re.sub(r"[\s・･.,\-_/&'\"()（）\[\]!！?？]+", "", key)


def same_artist_name(album_artist: str, artist: str) -> bool:
    """表記ゆれ（中黒・スペース・feat. の有無など）を吸収して同じアーティスト名か。"""
    a = _artist_name_key(album_artist)
    b = _artist_name_key(artist)
    if not a or not b:
        return False
    if a == b:
        return True
    if min(len(a), len(b)) >= 3 and (a in b or b in a):
        return True
    return False


def resolve_album_artist_en(album_artist: str, old_artist: str, new_artist: str,
                            new_genre: str, ai_album_artist_en: str,
                            artist_exact_map: dict) -> str:
    """Album Artist（アルバムアーティスト）を英語化する値を返す。変更不要なら ""。

    - 空・すでに英語・Various Artists / V.A. → 変更しない（""）
    - 日本のアーティストの曲（J-Pop / J Rap、または英語化後もアーティスト名が日本語）→ 変更しない
    - 非日本語楽曲で Album Artist に日本語が残っている場合だけ英語化する:
      1. artist_dict.csv の完全一致
      2. 元の Artist と同じアーティスト表記 → 変換済みの new_artist
      3. Gemini が返した album_artist_en（別のカタカナアーティスト名など）
      それでも決まらなければ触らない（違うアーティスト名を誤って入れるより安全）
    """
    aa = (album_artist or "").strip()
    if not aa:
        return ""
    if is_various_artists(aa):
        return ""
    if not contains_japanese(aa):
        return ""
    if (new_genre or "").strip() in JAPANESE_ARTIST_GENRES:
        return ""
    new_artist = (new_artist or "").strip()
    if not new_artist or contains_japanese(new_artist):
        return ""

    candidate = ""
    key = aa.lower()
    if key in artist_exact_map:
        candidate = artist_exact_map[key]
    if not candidate and same_artist_name(aa, old_artist):
        candidate = new_artist
    if not candidate:
        ai = (ai_album_artist_en or "").strip()
        if ai and not contains_japanese(ai) and not is_various_artists(ai):
            candidate = ai
    if not candidate:
        return ""
    candidate = normalize_latin_accents(candidate).strip()
    if not candidate or contains_japanese(candidate) or candidate == aa:
        return ""
    return candidate


def merge_comma_tags(existing: str, incoming: str) -> str:
    parts = []
    seen = set()
    for raw in (existing, incoming):
        if not raw:
            continue
        for item in raw.split(","):
            s = item.strip()
            if s and s not in seen:
                seen.add(s)
                parts.append(s)
    return ", ".join(parts)


LATIN_POP_TAG = "#LatinPop"
# AIが誤って廃止ジャンル「Latin Pop」を返したときに振り替える許可ジャンル
# （ラテン・スペイン語の曲は World に入れない方針のため Main Stream に振り替える）
LATIN_POP_FALLBACK_GENRE = "Main Stream"
# 曲調が Salsa / Bachata / Merengue / Cumbia の曲には #LatinPop を付けない
LATIN_POP_EXCLUDED_GENRES = ("Salsa", "Bachata", "Merengue", "Cumbia")


def _compact_slug(text: str) -> str:
    return re.sub(r"[\s_\-]+", "", unicodedata.normalize("NFKC", text or "").strip().lower())


def is_latin_pop_genre(value: str) -> bool:
    """廃止した「Latin Pop」ジャンルか（大文字小文字・空白・記号の違いを吸収）。"""
    return _compact_slug(value) == "latinpop"


def is_latinpop_tag(tag: str) -> bool:
    """`#LatinPop` タグか（`#latinpop` などの表記ゆれも含む）。"""
    return _compact_slug((tag or "").strip().lstrip("#")) == "latinpop"


def has_latinpop_tag(grouping: str) -> bool:
    return any(is_latinpop_tag(p) for p in (grouping or "").split(","))


def ensure_latinpop_tag(grouping: str) -> str:
    """grouping に `#LatinPop` がなければ末尾に追記し、表記ゆれは `#LatinPop` に統一する。"""
    parts = []
    found = False
    for raw in (grouping or "").split(","):
        s = raw.strip()
        if not s:
            continue
        if is_latinpop_tag(s):
            if not found:
                parts.append(LATIN_POP_TAG)
                found = True
            continue
        if s not in parts:
            parts.append(s)
    if not found:
        parts.append(LATIN_POP_TAG)
    return ", ".join(parts)


def is_latin_pop_excluded_genre(genre: str) -> bool:
    """Salsa / Bachata / Merengue / Cumbia（#LatinPop を付けてはいけないジャンル）か。"""
    return (genre or "").strip() in LATIN_POP_EXCLUDED_GENRES


def strip_latinpop_tag(grouping: str) -> str:
    """grouping から `#LatinPop`（`#latinpop` などの表記ゆれも含む）を取り除く。

    重複タグは1つにまとめる。除去後にタグが無くなった場合は空文字を返す。
    """
    parts = []
    for raw in (grouping or "").split(","):
        s = raw.strip()
        if not s or is_latinpop_tag(s):
            continue
        if s not in parts:
            parts.append(s)
    return ", ".join(parts)


# --- Transition で元ジャンルがラテン6ジャンルの曲は #Latin を最初に入れる（2026-12-29 ユーザー指定・同日訂正） ---
# 最初の指定「Dembowは#Latin を最初に入れて」→「Reggaeton salsa bachata merengue cumbia も同じ仕様にしてね」に続き、
# ユーザー訂正「Transitionジャンルの曲限定で、原曲がこの６つのラテンジャンルに入るものは、#Latin をグループ欄に入れる、ということです」
# を受けたルール。対象は genre が Transition で、元ジャンル（trans_genre または grouping の #タグ）が
# 次の6ジャンルのいずれかの曲だけ。通常の Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia の曲には付けない。
# AI出力・既存 grouping・キャッシュ済み結果のどれでも、後処理で #Latin を先頭に揃える。
LATIN_TAG = "#Latin"
LATIN_FIRST_GENRES = ("Dembow", "Reggaeton", "Salsa", "Bachata", "Merengue", "Cumbia")
# 比較用キー（大文字小文字・空白・記号・アクセントの違いを吸収。例: "reggaeton" / "#Reggaeton" / "Reggaetón"）
LATIN_FIRST_GENRE_BY_KEY = {
    _transition_compact_genre(g): g for g in LATIN_FIRST_GENRES
}
LATIN_FIRST_GENRE_KEYS = frozenset(LATIN_FIRST_GENRE_BY_KEY)


def is_latin_tag(tag: str) -> bool:
    """`#Latin` タグか（`#latin` などの表記ゆれも含む。`#LatinPop` / `#LatinTrap` 等は別タグ）。"""
    return _transition_compact_genre(tag) == "latin"


def latin_first_genre_name(value: str) -> str:
    """#Latin を先頭に置く対象ジャンルなら正式名（Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia）を返す。"""
    return LATIN_FIRST_GENRE_BY_KEY.get(_transition_compact_genre(value), "")


def is_latin_first_genre(value: str) -> bool:
    """#Latin を先頭に置く対象ジャンル（6ジャンルのどれか。`#タグ` 表記・表記ゆれも含む）か。"""
    return bool(latin_first_genre_name(value))


def has_latin_first_genre_tag(grouping: str) -> bool:
    """grouping に上の6ジャンルの `#` タグ（`#Dembow` / `#Reggaeton` / `#Salsa` 等、表記ゆれ含む）があるか。"""
    return any(is_latin_first_genre(t) for t in (grouping or "").split(","))


def is_latin_first_track(genre: str, trans_genre: str = "", grouping: str = "") -> bool:
    """曲が #Latin 先頭ルールの対象か（Transition ジャンルの曲限定・2026-12-29 ユーザー訂正）。

    - `genre` が `Transition` で、元ジャンル（`trans_genre`）が6ジャンル
      （Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia）のいずれか、または
      grouping にそのいずれかの `#` タグ（`#Dembow` 等）が付いている場合だけ True
    - 通常曲（`genre` が Dembow / Reggaeton / Salsa 等そのもの）は対象外（False）
    """
    if not is_transition_name(genre):
        return False
    return is_latin_first_genre(trans_genre) or has_latin_first_genre_tag(grouping)


def ensure_latin_first(grouping: str, genre: str, trans_genre: str = "") -> str:
    """Transition で元ジャンルがラテン6ジャンルの曲は grouping の先頭に `#Latin` を必ず置く（Python 3.9 互換）。

    - `genre` が `Transition` で、元ジャンル（`trans_genre` または grouping の `#` タグ）が
      Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia のいずれかのときだけ動く
    - 通常の Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia の曲（Transition 以外）には触らない
    - `#Latin` が無ければ先頭に追加、すでにある（`#latin` 等の表記ゆれも含む）なら先頭へ移動して1つにまとめる
    - `#Latin` 以外のタグ（Salsa の国タグ `[COL🇨🇴]` 等）は順序を変えず `#Latin` の後ろに残し、重複は1つにまとめる
    - 対象外の曲には一切触らない（grouping をそのまま返す）
    """
    if not is_latin_first_track(genre, trans_genre, grouping):
        return grouping or ""
    parts = [LATIN_TAG]
    for raw in (grouping or "").split(","):
        s = raw.strip()
        if not s or is_latin_tag(s):
            continue
        if s not in parts:
            parts.append(s)
    return ", ".join(parts)


# --- 旧名（Dembow 専用だった頃のヘルパー）：互換用に残す ---
def is_dembow_genre(value: str) -> bool:
    """Dembow（大文字小文字・空白・`#` の違いを吸収）か。"""
    return _transition_compact_genre(value) == "dembow"


def has_dembow_tag(grouping: str) -> bool:
    """grouping に `#Dembow` タグ（表記ゆれ含む）があるか。"""
    return any(is_dembow_genre(t) for t in (grouping or "").split(","))


def is_dembow_track(genre: str, trans_genre: str = "", grouping: str = "") -> bool:
    """曲が Dembow か（`genre` が `Dembow`、または `Transition` の元ジャンルが `Dembow`）。"""
    if is_dembow_genre(genre):
        return True
    if is_transition_name(genre) and (is_dembow_genre(trans_genre) or has_dembow_tag(grouping)):
        return True
    return False


def ensure_latin_first_for_dembow(grouping: str, genre: str, trans_genre: str = "") -> str:
    """旧名の互換ラッパー。中身は6ジャンル共通の `ensure_latin_first()`（Python 3.9 互換）。"""
    return ensure_latin_first(grouping, genre, trans_genre)


# --- Salsa アーティストの国タグ補正（2026-12-22〜） ---
# AIが国タグを誤判定しても、ここに登録したアーティストは必ず正しい国タグに上書きする。
# キーは照合用に正規化して語単位で照合する（共演表記 "&" / "feat." などが付いても一致）。
SALSA_ARTIST_COUNTRY_OVERRIDES = {
    "orquesta salas": "[COL🇨🇴]",  # コロンビア・カルタヘナ出身（ペルー [PER🇵🇪] ではない）
}

# Salsaの国タグ（例: [PER🇵🇪], [COL🇨🇴], [PR🇵🇷NY🗽]）を判定する正規表現。
# 「[」＋英大文字2〜3字＋国旗絵文字（地域指示記号）で始まる角カッコ表記を国タグとみなす。
SALSA_COUNTRY_TAG_RE = re.compile(r"^\[[A-Z]{2,3}[\U0001F1E6-\U0001F1FF]")


def normalize_salsa_artist_key(artist: str) -> str:
    """アーティスト名を照合用に正規化（小文字・アクセント除去・記号を空白に）。"""
    text = unicodedata.normalize("NFKD", artist or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def find_salsa_country_override(artist: str) -> str:
    """アーティスト名に一致する国タグ補正を返す（登録外・空なら ""）。

    "Orquesta Salas & Super Dengue" や "Orquesta Salas feat. ..." のように
    共演・フィーチャリング表記が付いていても語の境界で一致する。
    """
    norm = normalize_salsa_artist_key(artist)
    if not norm:
        return ""
    padded = " " + norm + " "
    for key, tag in SALSA_ARTIST_COUNTRY_OVERRIDES.items():
        k = normalize_salsa_artist_key(key)
        if k and (" " + k + " ") in padded:
            return tag
    return ""


def apply_salsa_country_override(grouping: str, artist: str) -> str:
    """Salsaアーティストの国タグを SALSA_ARTIST_COUNTRY_OVERRIDES の内容に統一する。

    - アーティストが登録外なら grouping をそのまま返す（実際のペルー人Salsaアーティスト等には影響しない）
    - 既存の国タグ（[PER🇵🇪] など）はすべて取り除き、正しい国タグ1つに置き換える
    - 正しい国タグがすでにある場合も重複させない
    - サブジャンル（Dura, Romantica）や #タグ（#SNSTrend など）はそのまま残す
    """
    tag = find_salsa_country_override(artist)
    if not tag:
        return grouping or ""
    parts = []
    inserted = False
    seen = set()
    for raw in (grouping or "").split(","):
        s = raw.strip()
        if not s:
            continue
        if SALSA_COUNTRY_TAG_RE.match(s):
            if not inserted:
                parts.append(tag)
                inserted = True
            continue
        key = s.lower()
        if key in seen:
            continue
        seen.add(key)
        parts.append(s)
    if not inserted:
        parts.insert(0, tag)
    return ", ".join(parts)


# --- House 判定厳格化（2026-12-22〜） ---
# JYT「Which One」のような R&B グルーヴのポップス・ボーイバンド系ポップを
# AI が House と誤判定しても、明示的な House Remix / House Edit 等でない限り R & B に直す。
HOUSE_GENRES = ("House", "Latin House")
HOUSE_GUARD_ARTISTS = ("jyt",)  # JYT (Just Your Type)
JYT_NON_HOUSE_TITLE_RE = re.compile(r"which\s*one", re.IGNORECASE)
# 曲名・ファイル名に明示的なハウス系リミックス／エディット表記があるか
# （例: House Remix, House Edit, Club Mix, Tech House, Afro House）
HOUSE_REMIX_MARKER_RE = re.compile(r"(?:house|club\s*(?:mix|edit))", re.IGNORECASE)


def is_house_genre(value: str) -> bool:
    """House / Latin House（大文字小文字・空白の違いを吸収）か。"""
    return _compact_slug(value) in ("house", "latinhouse")


def normalize_house_artist_key(artist: str) -> str:
    """アーティスト名を照合用に正規化（小文字・アクセント除去・記号除去・feat.等は先頭のみ）。"""
    text = normalize_latin_accents(artist or "").lower()
    primary = re.split(r"\s*(?:feat\.?|ft\.?|with\b|&|\+|,|/)\s*", text)[0]
    return re.sub(r"[^a-z0-9]+", "", primary)


def is_jyt_which_one(artist: str, title: str, filename: str = "") -> bool:
    """アーティストが JYT（正規化一致）で、曲名またはファイル名に Which One を含むか。"""
    if normalize_house_artist_key(artist) not in HOUSE_GUARD_ARTISTS:
        return False
    combined = unicodedata.normalize("NFKC", f"{title or ''} {filename or ''}")
    return bool(JYT_NON_HOUSE_TITLE_RE.search(combined))


def has_house_remix_marker(title: str, filename: str = "") -> bool:
    """曲名・ファイル名に House Remix / House Edit / Club Mix / Tech House 等の表記があるか。"""
    combined = unicodedata.normalize("NFKC", f"{title or ''} {filename or ''}")
    return bool(HOUSE_REMIX_MARKER_RE.search(combined))


def apply_house_genre_guard(genre: str, artist: str, title: str, filename: str = "") -> str:
    """JYT「Which One」の原曲が House / Latin House と判定されたら R & B に上書きする。

    - 曲名・ファイル名に House Remix / House Edit / Club Mix / Tech House / Afro House などの
      明示的なハウス系表記がある場合は、実際のハウスリミックスとして House のまま残す。
    - それ以外のアーティスト・曲には一切影響しない。
    """
    if not is_house_genre(genre):
        return genre
    if not is_jyt_which_one(artist, title, filename):
        return genre
    if has_house_remix_marker(title, filename):
        return genre
    return "R & B"


# --- EDM 判定の厳格化（2026-12-22〜） ---
# Hip Hop / R&B 曲の DJ リミックス（例: Kanye West「Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix」）を
# EDM と誤判定しても、明示的な EDM Remix / Dubstep / Future Bass 表記がなければ Hip Hop に直す。
EDM_GUARD_ARTISTS = ("kanyewest", "ye")
FATHER_STRETCH_TITLE_RE = re.compile(r"father\s*stretch\s*my\s*hands", re.IGNORECASE)
EDM_REMIX_MARKER_RE = re.compile(r"(?:edm\s*(?:remix|edit|mix|bootleg)|dubstep|future\s*bass)", re.IGNORECASE)
HIPHOP_REGION_TAGS = ("#eastcoast", "#westcoast", "#south", "#midwest", "#canada", "#uk")
MIDWEST_TAG = "#Midwest"
# --- Hip Hop 地域タグの4大エリア化（2026-12-23〜） ---
# 米国の Hip Hop 地域タグは #EastCoast / #WestCoast / #South / #Midwest の4大エリアに統一する。
# 都市名・州名レベルのタグ（#Philadelphia, #Atlanta など）は4大エリアへ置き換え、
# 新規タグ（new_hashtags）にも追加させない。
HIPHOP_US_REGION_TAGS = ("#EastCoast", "#WestCoast", "#South", "#Midwest")
HIPHOP_US_REGION_TAG_MAP = {
    # 4大エリア本体
    "eastcoast": "#EastCoast",
    "westcoast": "#WestCoast",
    "south": "#South",
    "midwest": "#Midwest",
    # EastCoast（NY / NJ / Philadelphia / Boston / DC / Baltimore / DMV / Virginia / Pennsylvania 等）
    "newyork": "#EastCoast",
    "newyorkcity": "#EastCoast",
    "nyc": "#EastCoast",
    "ny": "#EastCoast",
    "brooklyn": "#EastCoast",
    "queens": "#EastCoast",
    "bronx": "#EastCoast",
    "harlem": "#EastCoast",
    "statenisland": "#EastCoast",
    "longisland": "#EastCoast",
    "newjersey": "#EastCoast",
    "nj": "#EastCoast",
    "philadelphia": "#EastCoast",
    "philly": "#EastCoast",
    "phila": "#EastCoast",
    "boston": "#EastCoast",
    "dc": "#EastCoast",
    "washingtondc": "#EastCoast",
    "dmv": "#EastCoast",
    "baltimore": "#EastCoast",
    "virginia": "#EastCoast",
    "va": "#EastCoast",
    "pennsylvania": "#EastCoast",
    "pa": "#EastCoast",
    "maryland": "#EastCoast",
    "md": "#EastCoast",
    "delaware": "#EastCoast",
    "newengland": "#EastCoast",
    "massachusetts": "#EastCoast",
    "connecticut": "#EastCoast",
    "rhodeisland": "#EastCoast",
    # South（Atlanta / Houston / Miami / Memphis / New Orleans / Texas / Florida / Georgia / Louisiana / North Carolina 等）
    "atlanta": "#South",
    "atl": "#South",
    "houston": "#South",
    "miami": "#South",
    "memphis": "#South",
    "neworleans": "#South",
    "texas": "#South",
    "tx": "#South",
    "florida": "#South",
    "fl": "#South",
    "georgia": "#South",
    "ga": "#South",
    "louisiana": "#South",
    "northcarolina": "#South",
    "nc": "#South",
    "southcarolina": "#South",
    "sc": "#South",
    "tennessee": "#South",
    "tn": "#South",
    "mississippi": "#South",
    "alabama": "#South",
    "arkansas": "#South",
    "kentucky": "#South",
    "oklahoma": "#South",
    "westvirginia": "#South",
    "dallas": "#South",
    "austin": "#South",
    "sanantonio": "#South",
    "nashville": "#South",
    "charlotte": "#South",
    "raleigh": "#South",
    "orlando": "#South",
    "tampa": "#South",
    "jacksonville": "#South",
    "birmingham": "#South",
    "batonrouge": "#South",
    "shreveport": "#South",
    "savannah": "#South",
    "charleston": "#South",
    # Midwest（Chicago / Detroit / St. Louis / Cleveland / Minneapolis / Ohio / Illinois / Michigan 等）
    "chicago": "#Midwest",
    "chitown": "#Midwest",
    "detroit": "#Midwest",
    "stlouis": "#Midwest",
    "saintlouis": "#Midwest",
    "cleveland": "#Midwest",
    "minneapolis": "#Midwest",
    "ohio": "#Midwest",
    "illinois": "#Midwest",
    "michigan": "#Midwest",
    "missouri": "#Midwest",
    "wisconsin": "#Midwest",
    "indiana": "#Midwest",
    "iowa": "#Midwest",
    "kansas": "#Midwest",
    "nebraska": "#Midwest",
    "northdakota": "#Midwest",
    "southdakota": "#Midwest",
    "minnesota": "#Midwest",
    "milwaukee": "#Midwest",
    "columbus": "#Midwest",
    "cincinnati": "#Midwest",
    "indianapolis": "#Midwest",
    "kansascity": "#Midwest",
    "omaha": "#Midwest",
    "desmoines": "#Midwest",
    # WestCoast（LA / Compton / Long Beach / Bay Area / Oakland / San Francisco / San Diego / Seattle / California 等）
    "la": "#WestCoast",
    "losangeles": "#WestCoast",
    "compton": "#WestCoast",
    "longbeach": "#WestCoast",
    "bayarea": "#WestCoast",
    "socal": "#WestCoast",
    "norcal": "#WestCoast",
    "oakland": "#WestCoast",
    "sanfrancisco": "#WestCoast",
    "sanfran": "#WestCoast",
    "sf": "#WestCoast",
    "sanjose": "#WestCoast",
    "sacramento": "#WestCoast",
    "sandiego": "#WestCoast",
    "seattle": "#WestCoast",
    "tacoma": "#WestCoast",
    "portland": "#WestCoast",
    "lasvegas": "#WestCoast",
    "nevada": "#WestCoast",
    "arizona": "#WestCoast",
    "phoenix": "#WestCoast",
    "california": "#WestCoast",
    "cali": "#WestCoast",
    "oregon": "#WestCoast",
    "hawaii": "#WestCoast",
    "alaska": "#WestCoast",
}
HIPHOP_BLOCKED_CITY_REGION_SLUGS = frozenset(
    slug for slug in HIPHOP_US_REGION_TAG_MAP
    if slug not in ("eastcoast", "westcoast", "south", "midwest")
)


def _hiphop_region_tag_slug(tag: str) -> str:
    """地域タグ比較用のスラッグ（#・空白・記号・大文字小文字の違いを吸収）。"""
    text = unicodedata.normalize("NFKC", (tag or "").strip().lstrip("#").strip())
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def is_blocked_city_region_hashtag(tag: str) -> bool:
    """米国の都市名・州名レベルの Hip Hop 地域タグ（#Philadelphia / #Atlanta 等）か。"""
    slug = _hiphop_region_tag_slug(tag)
    return bool(slug) and slug in HIPHOP_BLOCKED_CITY_REGION_SLUGS


def normalize_hiphop_region_tags(grouping: str) -> str:
    """grouping の米国都市・州レベルの地域タグを4大エリア（#EastCoast / #WestCoast / #South / #Midwest）へ統一する。

    - 都市・州タグは対応する4大エリアタグに置き換え、重複はまとめる
    - 4大エリア外のタグ（#Canada / #UK / #Pop / #Drill / #SNSTrend / #Christmas / #Navidad 等）はそのまま残す
    - タグの順序はおおむね元の順序を保つ（置き換えた位置に4大エリアタグが入る）
    """
    if not grouping:
        return ""
    parts = []
    seen_region_slugs = set()
    for raw in grouping.split(","):
        s = raw.strip()
        if not s:
            continue
        slug = _hiphop_region_tag_slug(s)
        canonical = HIPHOP_US_REGION_TAG_MAP.get(slug)
        if canonical:
            key = _hiphop_region_tag_slug(canonical)
            if key in seen_region_slugs:
                continue
            seen_region_slugs.add(key)
            parts.append(canonical)
            continue
        if s not in parts:
            parts.append(s)
    return ", ".join(parts)


# --- K-Pop の曲調（スタイル）タグ正規化（2026-12-31〜・Python 3.9 互換） ---
# genre が K-Pop の曲（および Transition で元ジャンルが K-Pop の曲）の grouping に
# 曲調タグ（#HipHop / #Pop / #R&B 等）を入れるルールの安全策。AI が返す表記ゆれ
# （#Hip-Hop / #Hip Hop / #MainStream / #Rnb 等）を統一し、重複をまとめる。
# genre が K-Pop の曲では冗長な #K-Pop / #KPop タグを外し、Transition で元ジャンルが
# K-Pop の曲では #K-Pop タグを1つ残す。Hip Hop の地域タグ（#EastCoast 等）は K-Pop 曲には付けない。
KPOP_TAG = "#K-Pop"
KPOP_GENRE_TAG_SLUGS = frozenset(("kpop", "koreanpop"))
HIPHOP_REGION_TAG_SLUGS = frozenset(t.lstrip("#") for t in HIPHOP_REGION_TAGS)
KPOP_STYLE_TAG_MAP = {
    "hiphop": "#HipHop",
    "hiphoprap": "#HipHop",
    "rap": "#HipHop",
    "pop": "#Pop",
    "mainstream": "#Pop",
    "dancepop": "#DancePop",
    "rnb": "#R&B",
    "r&b": "#R&B",
    "r&bsoul": "#R&B",
    "rnbsoul": "#R&B",
    "randb": "#R&B",
    "rhythmandblues": "#R&B",
    "edm": "#EDM",
    "house": "#House",
    "dance": "#Dance",
    "trap": "#Trap",
    "ballad": "#Ballad",
    "funk": "#Funk",
    "funky": "#Funk",
    "afrobeats": "#Afrobeats",
    "afrobeat": "#Afrobeats",
    "jerseyclub": "#JerseyClub",
    "ukgarage": "#UKGarage",
    "drill": "#Drill",
    "neosoul": "#NeoSoul",
    "soul": "#Soul",
    "nudisco": "#Nu-Disco",
    "nufunk": "#Nu-Funk",
    "indie": "#Indie",
    "reggaeton": "#Reggaeton",
    "dancehall": "#Dancehall",
    "rock": "#Rock",
    "jazz": "#Jazz",
}


def _kpop_tag_slug(tag: str) -> str:
    """タグ比較用のスラッグ（#・空白・ハイフン・スラッシュ・大文字小文字の違いを吸収）。"""
    text = unicodedata.normalize("NFKC", tag or "").strip().lstrip("#").strip().lower()
    return re.sub(r"[\s_\-/]+", "", text)


def has_kpop_tag(grouping: str) -> bool:
    """grouping に #K-Pop / #KPop タグがあるか。"""
    for raw in (grouping or "").split(","):
        if _kpop_tag_slug(raw) in KPOP_GENRE_TAG_SLUGS:
            return True
    return False


def is_kpop_track(genre: str, trans_genre: str = "", grouping: str = "") -> bool:
    """K-Pop の曲か（genre が K-Pop、または Transition で元ジャンルが K-Pop）。"""
    if is_kpop_genre(genre):
        return True
    if (genre or "").strip() == "Transition":
        trans = (trans_genre or "").strip()
        if trans:
            return is_kpop_genre(trans)
        return has_kpop_tag(grouping)
    return False


def normalize_kpop_style_tags(grouping: str, genre: str, trans_genre: str = "") -> str:
    """K-Pop 曲の grouping にある曲調タグを正規化する（Python 3.9 互換）。

    - 対象は genre が K-Pop の曲、および Transition で元ジャンルが K-Pop の曲のみ
    - #Hip-Hop / #Hip Hop -> #HipHop、#MainStream -> #Pop、#Rnb -> #R&B など表記ゆれを統一
    - genre が K-Pop のときは冗長な #K-Pop / #KPop タグを外す
    - Transition で元ジャンルが K-Pop のときは #K-Pop タグを1つ残す（無ければ末尾に補う）
    - Hip Hop の地域タグ（#EastCoast / #South 等）は K-Pop 曲には付けない（外す）
    - #SNSTrend / #Christmas など曲調タグ以外はそのまま保ち、重複は1つにまとめる
    """
    if not is_kpop_track(genre, trans_genre, grouping):
        return grouping or ""
    keep_kpop_tag = (genre or "").strip() == "Transition"
    parts = []
    seen = set()
    kpop_tag_found = False
    for raw in (grouping or "").split(","):
        s = raw.strip()
        if not s:
            continue
        slug = _kpop_tag_slug(s)
        if not slug:
            continue
        if slug in KPOP_GENRE_TAG_SLUGS:
            if keep_kpop_tag and not kpop_tag_found:
                kpop_tag_found = True
                seen.add("kpop")
                parts.append(KPOP_TAG)
            continue
        if slug in HIPHOP_REGION_TAG_SLUGS or slug in HIPHOP_BLOCKED_CITY_REGION_SLUGS:
            continue
        canonical = KPOP_STYLE_TAG_MAP.get(slug)
        if canonical:
            key = _kpop_tag_slug(canonical)
            if key not in seen:
                seen.add(key)
                parts.append(canonical)
            continue
        if slug not in seen:
            seen.add(slug)
            parts.append(s)
    if keep_kpop_tag and not kpop_tag_found and "kpop" not in seen:
        parts.append(KPOP_TAG)
    return ", ".join(parts)


def is_edm_genre(value: str) -> bool:
    """EDM（大文字小文字・空白の違いを吸収）か。"""
    return _compact_slug(value) == "edm"


def normalize_edm_artist_key(artist: str) -> str:
    """アーティスト名を照合用に正規化（小文字・アクセント除去・記号除去・共演表記は先頭のみ）。"""
    text = normalize_latin_accents(artist or "").lower()
    primary = re.split(r"\s*(?:feat\.?|ft\.?|with\b|and\b|&|\+|,|/)\s*", text)[0]
    return re.sub(r"[^a-z0-9]+", "", primary)


def is_kanye_father_stretch(artist: str, title: str, filename: str = "") -> bool:
    """アーティストが Kanye West / Ye で、曲名またはファイル名に Father Stretch My Hands を含むか。"""
    if normalize_edm_artist_key(artist) not in EDM_GUARD_ARTISTS:
        return False
    combined = unicodedata.normalize("NFKC", f"{title or ''} {filename or ''}")
    return bool(FATHER_STRETCH_TITLE_RE.search(combined))


def has_edm_remix_marker(title: str, filename: str = "") -> bool:
    """曲名・ファイル名に EDM Remix / Dubstep / Future Bass などの明示的な表記があるか。"""
    combined = unicodedata.normalize("NFKC", f"{title or ''} {filename or ''}")
    return bool(EDM_REMIX_MARKER_RE.search(combined))


def apply_edm_genre_guard(genre: str, artist: str, title: str, filename: str = "") -> str:
    """Kanye West「Father Stretch My Hands」の非EDMリミックスが EDM と判定されたら Hip Hop に上書きする。

    - 曲名・ファイル名に EDM Remix / Dubstep / Future Bass などの明示的な表記がある場合は EDM のまま残す。
    - それ以外のアーティスト・曲には一切影響しない。
    """
    if not is_edm_genre(genre):
        return genre
    if not is_kanye_father_stretch(artist, title, filename):
        return genre
    if has_edm_remix_marker(title, filename):
        return genre
    return "Hip Hop"


def has_hiphop_region_tag(grouping: str) -> bool:
    """grouping に Hip Hop の地域タグ（#EastCoast / #Midwest 等）があるか。"""
    for raw in (grouping or "").split(","):
        if raw.strip().lower() in HIPHOP_REGION_TAGS:
            return True
    return False


def ensure_kanye_midwest_tag(grouping: str, genre: str, artist: str, title: str, filename: str = "") -> str:
    """Kanye West「Father Stretch My Hands」が Hip Hop のとき、地域タグが無ければ #Midwest を足す。"""
    if (genre or "").strip() != "Hip Hop":
        return grouping or ""
    if not is_kanye_father_stretch(artist, title, filename):
        return grouping or ""
    if has_hiphop_region_tag(grouping):
        return grouping or ""
    return merge_comma_tags(grouping or "", MIDWEST_TAG)


def resolve_genre(ai_genre: str, meta_genre: str = "") -> tuple:
    """AIが返した genre を許可リストに収める（Latin Pop 廃止の振り替え付き）。

    戻り値: (採用するジャンル, Latin Pop として扱うか)
    - AIの genre が許可リストにあればそのまま採用
    - AIが廃止した「Latin Pop」を返したら LATIN_POP_FALLBACK_GENRE に振り替え、True を返す
    - 許可リストに無い値は、元ファイルの genre が許可リストにあればそれを使う
      （元ファイルの genre まで「Latin Pop」の場合は代替ジャンルに振り替え、True を返す）
    - どれも該当しなければ Main Stream
    """
    g = (ai_genre or "").strip()
    if g in ALLOWED_GENRES:
        return g, False
    # 大文字小文字・空白・ハイフン・全角の違い（"transition" / "hip hop" 等）でも許可ジャンルとして扱う
    canon = _canonical_allowed_genre(g)
    if canon:
        return canon, False
    if is_latin_pop_genre(g):
        return LATIN_POP_FALLBACK_GENRE, True
    old = (meta_genre or "").strip()
    if old in ALLOWED_GENRES:
        return old, False
    canon_old = _canonical_allowed_genre(old)
    if canon_old:
        return canon_old, False
    if is_latin_pop_genre(old):
        return LATIN_POP_FALLBACK_GENRE, True
    return "Main Stream", False


RIDDIM_RE = re.compile(r"\briddim\b", re.IGNORECASE)
RIDDIM_RUN_RE = re.compile(r"(?:\s*\briddim\b)+", re.IGNORECASE)
RIDDIM_ONLY_RE = re.compile(r"^\s*riddim\s*$", re.IGNORECASE)
RIDDIM_GENRES = ("Dancehall", "Reggae")


def _collapse_riddim_run(match) -> str:
    """連続した `Riddim` の繰り返しを1つにまとめる（最初の表記の大文字小文字を残す）。"""
    text = match.group(0)
    tokens = re.findall(r"\briddim\b", text, re.IGNORECASE)
    if len(tokens) <= 1:
        return text
    leading = text[:len(text) - len(text.lstrip())]
    return leading + tokens[0]


def normalize_riddim_comment(comment: str, genre: str) -> str:
    """Dancehall / Reggae の Riddim 名をコメント欄用に整形する。

    - `Diwali Riddim Riddim` のような二重表記を `Diwali Riddim` に直す
    - 同じ Riddim の重複記載を1つにまとめる（大文字小文字は区別しない）
    - Dancehall / Reggae 以外のジャンルに付いた Riddim は誤判定防止のため外す
    """
    if not comment or not RIDDIM_RE.search(comment):
        return comment
    is_riddim_genre = (genre or "").strip() in RIDDIM_GENRES
    parts = []
    seen = set()
    for raw in comment.split(","):
        item = raw.strip()
        if not item:
            continue
        if RIDDIM_RE.search(item):
            if not is_riddim_genre:
                continue
            item = RIDDIM_RUN_RE.sub(_collapse_riddim_run, item).strip()
            if RIDDIM_ONLY_RE.match(item):
                continue
            key = item.lower()
            if key in seen:
                continue
            seen.add(key)
            parts.append(item)
            continue
        if item not in seen:
            seen.add(item)
            parts.append(item)
    return ", ".join(parts)


def strip_riddim_from_comment(comment: str) -> str:
    """コメント欄から Riddim 表記だけを取り除く（検索で確定した Riddim に入れ替えるため）。"""
    if not comment or not RIDDIM_RE.search(comment):
        return comment
    parts = []
    for raw in comment.split(","):
        item = raw.strip()
        if not item or RIDDIM_RE.search(item):
            continue
        parts.append(item)
    return ", ".join(parts)


RIDDIM_SEARCH_PROMPT = (
    "あなたはレゲエ / ダンスホールのディスクガイド編集者です。"
    "与えられたアーティスト名と曲名から、Google 検索を使ってその曲が使っている Riddim（リディム）名を調べ、結果を1行だけで返してください。\n"
    "・検索結果に明確な記載がある場合のみ `RIDDIM: ○○ Riddim` の形式で答える\n"
    "・検索結果で確実に確認できない場合や、オリジナルの単発曲・リディム未使用曲の場合は必ず `RIDDIM: NONE` と答える\n"
    "・推測や記憶だけでの回答は禁止（根拠のない名前は書かない）\n"
    "・説明・前置き・箇条書きは書かず、`RIDDIM:` で始まる1行だけを返す"
)

RIDDIM_ANSWER_RE = re.compile(r"RIDDIM\s*[:：]\s*([^\n]+)", re.IGNORECASE)
RIDDIM_NONE_RE = re.compile(r"^(?:none|unknown|n/?a|不明|なし)(?:\b|$)", re.IGNORECASE)
RIDDIM_SEARCH_MODELS = ("gemini-3.8-flash", "gemini-3.5-flash")


def _clean_riddim_answer(text: str) -> str:
    """検索の応答テキストから `RIDDIM: ○○ Riddim` の名前部分を取り出す（NONE・未記載は ""）。"""
    m = RIDDIM_ANSWER_RE.search(text or "")
    if not m:
        return ""
    ans = m.group(1).strip().strip("*`\"'“”「」『』 ").strip("。.、 ")
    if not ans or RIDDIM_NONE_RE.match(ans):
        return ""
    ans = re.sub(r"\s+", " ", ans)
    ans = RIDDIM_RUN_RE.sub(_collapse_riddim_run, ans).strip()
    if not RIDDIM_RE.search(ans):
        ans = f"{ans} Riddim"
    return ans


def lookup_riddim_with_search(api_key: str, model: str, artist: str, title: str,
                              scheduler=None, timeout: float = 90) -> str:
    """Google 検索（Gemini の Google Search Grounding）で Riddim 名を裏取りする。

    - 検索結果に明確な記載があり、実際に検索が行われた（groundingMetadata がある）場合のみ
      `〇〇 Riddim` を返す。`NONE`・未記載・検索メタデータなしは "" を返す。
    - API が 400/403/404/429 等で失敗したときもバッチ全体を落とさず、警告のみで "" を返す
      （記憶任せにフォールバックしない）。
    - scheduler を渡すと、429を踏んだモデルを後回しにした順番で試す。
    """
    artist = (artist or "").strip()
    title = (title or "").strip()
    if not artist or not title:
        return ""

    body = {
        "system_instruction": {"parts": [{"text": RIDDIM_SEARCH_PROMPT}]},
        "contents": [{"parts": [{"text": f"アーティスト: {artist}\n曲名: {title}"}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.0},
        # ※ responseMimeType: "application/json" は google_search と併用すると 400 になるため設定しない
    }
    label = f"{artist} - {title}"
    base_candidates = [model] + [m for m in RIDDIM_SEARCH_MODELS if m != model]
    if scheduler is not None:
        rank = {m: i for i, m in enumerate(scheduler.ordered())}
        candidates = sorted(base_candidates, key=lambda m: rank.get(m, len(rank)))
    else:
        candidates = base_candidates
    last_err = ""

    for m in candidates:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}"
        for attempt in range(2):
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", errors="replace").strip()
                last_err = f"Gemini API HTTP {e.code} ({m}): {detail}"
                if e.code == 429:
                    if scheduler is not None:
                        scheduler.mark_rate_limited(m)
                    print(f"  [Riddim検索/モデル切替 HTTP 429] {m} はレート制限のため別モデルへ切り替えます...")
                    break
                if e.code in (500, 502, 503, 504):
                    if attempt == 0:
                        wait_s = 5
                        print(f"  [Riddim検索/待機 HTTP {e.code}] {m} が混み合っているため {wait_s}秒後に再試行します...")
                        time.sleep(wait_s)
                        continue
                    if scheduler is not None:
                        scheduler.mark_cooldown(m, MODEL_COOLDOWN_TRANSIENT_SEC)
                    print(f"  [Riddim検索/モデル切替 HTTP {e.code}] {m} が混み合っているため別モデルへ切り替えます...")
                    break
                print(f"  [Riddim検索スキップ] {label}: 検索APIが使えないため Riddim は記録しません（{last_err[:160]}）")
                return ""
            except (socket.timeout, TimeoutError, urllib.error.URLError) as e:
                last_err = f"通信タイムアウト/エラー ({m}): {e}"
                if attempt == 0:
                    wait_s = 3
                    print(f"  [Riddim検索/待機] {m} の応答が遅いため {wait_s}秒後に再試行します...")
                    time.sleep(wait_s)
                    continue
                if scheduler is not None:
                    scheduler.mark_cooldown(m, MODEL_COOLDOWN_TRANSIENT_SEC)
                print(f"  [Riddim検索/モデル切替] {m} の応答が遅いため別モデルへ切り替えます...")
                break

            cand = (data.get("candidates") or [{}])[0] or {}
            grounding = cand.get("groundingMetadata") or {}
            searched = bool(grounding.get("groundingChunks") or grounding.get("webSearchQueries"))
            parts = (cand.get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts)
            answer = _clean_riddim_answer(text)
            if not searched:
                # 検索が実際に行われていない＝記憶だけの回答なので採用しない
                if answer:
                    print(f"  [Riddim検索] {label}: 検索結果の裏付けがないため採用しません（{answer}）")
                return ""
            return answer

    if last_err:
        print(f"  [Riddim検索スキップ] {label}: 検索に失敗したため Riddim は記録しません（{last_err[:160]}）")
    return ""


def _normalize_id3_frames(tags):
    for key, frame in list(tags.items()):
        if hasattr(frame, "encoding") and hasattr(frame, "text") and isinstance(frame.text, list):
            frame.encoding = 1
            frame.text = [normalize_latin_accents(str(t)) if isinstance(t, str) else t for t in frame.text]


def write_audio_meta(path: Path, new_title: str, artist_en: str, genre: str, year: str, grouping: str, comment: str, album_artist_en: str = ""):
    ext = path.suffix.lower()
    if ext == ".mp3":
        try:
            tags = ID3(path)
        except Exception:
            tags = ID3()
        _normalize_id3_frames(tags)
        if new_title:
            tags["TIT2"] = TIT2(encoding=1, text=normalize_latin_accents(new_title))
        if artist_en:
            tags["TPE1"] = TPE1(encoding=1, text=normalize_latin_accents(artist_en))
        if album_artist_en:
            tags["TPE2"] = TPE2(encoding=1, text=normalize_latin_accents(album_artist_en))
        if genre:
            tags["TCON"] = TCON(encoding=1, text=genre)
        if year and not _existing_id3_year(tags):
            # 既存の年が "0" など無効な場合は、古い無効値を消してから正しい年で上書きする
            for k in ("TDRC", "TYER"):
                if k in tags:
                    del tags[k]
            tags["TDRC"] = TDRC(encoding=1, text=year)
        if grouping:
            tags["TIT1"] = TIT1(encoding=1, text=normalize_latin_accents(grouping))
        if comment:
            for k in list(tags.keys()):
                if k.startswith("COMM"):
                    del tags[k]
            tags["COMM::eng"] = COMM(encoding=1, lang="eng", desc="", text=normalize_latin_accents(comment))
        tags.save(path, v1=0, v2_version=3)

    elif ext in {".m4a", ".aac"}:
        audio = MP4(path)
        if audio.tags is None:
            audio.add_tags()
        for k in ("\xa9nam", "\xa9ART", "\xa9alb", "aART", "\xa9grp", "\xa9cmt"):
            if k in audio.tags and isinstance(audio.tags[k], list):
                audio.tags[k] = [normalize_latin_accents(str(v)) for v in audio.tags[k]]
        if new_title:
            audio.tags["\xa9nam"] = [normalize_latin_accents(new_title)]
        if artist_en:
            audio.tags["\xa9ART"] = [normalize_latin_accents(artist_en)]
        if album_artist_en:
            audio.tags["aART"] = [normalize_latin_accents(album_artist_en)]
        if genre:
            audio.tags["\xa9gen"] = [genre]
        if year:
            # 既存の年が "0" など無効な場合だけ上書き（有効な西暦は温存）
            existing_year = ""
            try:
                existing_year = normalize_valid_year((audio.tags.get("\xa9day") or [""])[0])
            except (IndexError, TypeError):
                existing_year = ""
            if not existing_year:
                audio.tags["\xa9day"] = [year]
        if grouping:
            audio.tags["\xa9grp"] = [normalize_latin_accents(grouping)]
        if comment:
            audio.tags["\xa9cmt"] = [normalize_latin_accents(comment)]
        audio.save()

    elif ext in {".aiff", ".aif"}:
        audio = AIFF(path)
        if audio.tags is None:
            audio.add_tags()
        _normalize_id3_frames(audio.tags)
        if new_title:
            audio.tags["TIT2"] = TIT2(encoding=1, text=normalize_latin_accents(new_title))
        if artist_en:
            audio.tags["TPE1"] = TPE1(encoding=1, text=normalize_latin_accents(artist_en))
        if album_artist_en:
            audio.tags["TPE2"] = TPE2(encoding=1, text=normalize_latin_accents(album_artist_en))
        if genre:
            audio.tags["TCON"] = TCON(encoding=1, text=genre)
        if year and not _existing_id3_year(audio.tags):
            # 既存の年が "0" など無効な場合は、古い無効値を消してから正しい年で上書きする
            for k in ("TDRC", "TYER"):
                if k in audio.tags:
                    del audio.tags[k]
            audio.tags["TDRC"] = TDRC(encoding=1, text=year)
        if grouping:
            audio.tags["TIT1"] = TIT1(encoding=1, text=normalize_latin_accents(grouping))
        if comment:
            for k in list(audio.tags.keys()):
                if k.startswith("COMM"):
                    del audio.tags[k]
            audio.tags["COMM::eng"] = COMM(encoding=1, lang="eng", desc="", text=normalize_latin_accents(comment))
        audio.save()


def extract_json_array(text: str) -> list[dict]:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.DOTALL).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r"\[.*\]", cleaned, flags=re.DOTALL)
        if m:
            return json.loads(m.group(0))
        raise


class FatalGeminiError(RuntimeError):
    """再試行しても直らないエラー（APIキー不正など）。バッチ分割もしない。"""


class ModelScheduler:
    """実行中だけのメモリ内モデル優先順位管理（2026-12-19〜）。

    - 429（レート制限・無料枠超過）を返したモデルは cooldown_429 秒間リストの後ろへ回す。
      こうすると次のバッチ以降は、最初から別のモデルを叩くようになり、
      毎バッチ「5秒+10秒+15秒 = 30秒」を無駄に待つのがなくなる。
    - 503/タイムアウトが続いたモデルも一時的に後ろへ回す。
    - 冷却が明けたモデルは元の優先順位（先頭のモデルから）に戻る。
    """

    def __init__(self, primary_model: str, fallback_models=None, cooldown_429: float = None):
        self.primary_model = primary_model
        order = [primary_model]
        for m in (fallback_models if fallback_models is not None else FALLBACK_MODELS):
            if m not in order:
                order.append(m)
        self.base_order = order
        self.cooldown_429 = MODEL_COOLDOWN_429_SEC if cooldown_429 is None else cooldown_429
        self._available_at = {}  # model -> epoch秒（これより前は「冷却中」）

    def ordered(self) -> list:
        """今試すべき順（冷却中でないモデルが先、冷却中は解除が早い順に後ろ）。"""
        now = time.time()
        ready = []
        cooling = []
        for i, m in enumerate(self.base_order):
            until = self._available_at.get(m, 0.0)
            if until > now:
                cooling.append((until, i, m))
            else:
                ready.append(m)
        cooling.sort()
        return ready + [m for _, _, m in cooling]

    def mark_cooldown(self, model: str, seconds: float):
        if seconds is None or seconds <= 0:
            return
        until = time.time() + float(seconds)
        if until > self._available_at.get(model, 0.0):
            self._available_at[model] = until

    def mark_rate_limited(self, model: str):
        self.mark_cooldown(model, self.cooldown_429)

    def cooldown_remaining(self, model: str) -> float:
        rem = self._available_at.get(model, 0.0) - time.time()
        return rem if rem > 0 else 0.0

    def clear_cooldown(self, model: str):
        self._available_at.pop(model, None)


def call_gemini(api_key: str, model: str, system_prompt: str, items: list[dict], audio_clips=None,
                scheduler: ModelScheduler = None, timeout: float = None, deadline: float = None) -> list[dict]:
    user_payload = json.dumps(items, ensure_ascii=False, indent=2)
    prompt_text = f"以下の楽曲リストを解析してJSON配列のみを返してください:\n{user_payload}"
    req_parts = [{"text": prompt_text}]
    if audio_clips:
        for idx, b64 in audio_clips:
            if b64:
                req_parts.append({"text": f"--- Track index {idx} 試聴音声 (30秒) ---"})
                req_parts.append({"inlineData": {"mimeType": "audio/mp3", "data": b64}})
    body = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"parts": req_parts}],
        "generationConfig": {
            "temperature": 0.15,
            "responseMimeType": "application/json"
        }
    }
    payload_bytes = json.dumps(body).encode("utf-8")
    sched = scheduler if scheduler is not None else ModelScheduler(model)
    timeout_sec = API_TIMEOUT_SEC if timeout is None else timeout

    call_started = time.time()
    hard_deadline = call_started + CALL_TOTAL_DEADLINE_SEC
    if deadline is not None:
        hard_deadline = min(hard_deadline, deadline)
    deadline_hit = False

    last_err = None
    any_transient = False

    # 1パス目: 各モデルを順に試す（429は即あきらめて冷却、503/タイムアウトは短い間隔で再試行）
    # 2パス目: 全モデルが混雑/タイムアウトでだめだったとき、長めに待ってもう一度だけ試す
    for pass_no in (0, 1):
        if pass_no == 1:
            if time.time() + SECOND_PASS_WAIT_SEC > hard_deadline:
                deadline_hit = True
                break
            print(f"  [再挑戦] 全モデルが混雑/タイムアウトのため {SECOND_PASS_WAIT_SEC}秒待ってから、もう一度試します...")
            time.sleep(SECOND_PASS_WAIT_SEC)
            any_transient = False

        candidates = sched.ordered()
        for m in candidates:
            if time.time() >= hard_deadline:
                deadline_hit = True
                break
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}"
            timeout_retries = 0
            attempt = 0
            model_gave_up = False
            while attempt < MAX_ATTEMPTS_PER_MODEL:
                if time.time() >= hard_deadline:
                    deadline_hit = True
                    break
                attempt += 1
                req = urllib.request.Request(
                    url,
                    data=payload_bytes,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                        data = json.loads(resp.read().decode("utf-8"))
                    try:
                        parts = data["candidates"][0]["content"]["parts"]
                        text = "".join(p.get("text", "") for p in parts).strip()
                        parsed = extract_json_array(text)
                        if not isinstance(parsed, list):
                            raise ValueError("JSON配列ではありませんでした")
                    except (KeyError, IndexError, TypeError, ValueError) as pe:
                        last_err = f"Gemini応答の解析に失敗 ({m}): {pe}"
                        any_transient = True
                        if attempt < MAX_ATTEMPTS_PER_MODEL:
                            wait_s = 5 * attempt
                            print(f"  [応答解析エラー] {m}: {pe} → {wait_s}秒後に再試行します...")
                            time.sleep(wait_s)
                            continue
                        sched.mark_cooldown(m, MODEL_COOLDOWN_TRANSIENT_SEC)
                        print(f"  [モデル切替] {m} の応答を解析できないため、別モデルへ切り替えます...")
                        model_gave_up = True
                        break
                    sched.clear_cooldown(m)
                    return parsed
                except urllib.error.HTTPError as e:
                    err_body = e.read().decode("utf-8", errors="replace")
                    last_err = f"Gemini API HTTP {e.code} ({m}): {err_body}"
                    if e.code == 429:
                        # レート制限はすぐ別モデルへ。同じバッチで待ち続けても直らないので冷却して後回しにする
                        any_transient = True
                        sched.mark_rate_limited(m)
                        print(f"  [混雑/レート制限 HTTP 429] {m} は {int(sched.cooldown_429)}秒間後回しにして、別モデルへ切り替えます...")
                        model_gave_up = True
                        break
                    if e.code in (500, 502, 503, 504):
                        any_transient = True
                        if attempt < MAX_ATTEMPTS_PER_MODEL:
                            wait_s = 5 * attempt
                            print(f"  [混雑/待機 HTTP {e.code}] {m} が混み合っているため {wait_s}秒後に再試行します...")
                            time.sleep(wait_s)
                            continue
                        sched.mark_cooldown(m, MODEL_COOLDOWN_TRANSIENT_SEC)
                        print(f"  [モデル切替] {m} は混み合い続けるため {MODEL_COOLDOWN_TRANSIENT_SEC}秒間後回しにして、別モデルへ切り替えます...")
                        model_gave_up = True
                        break
                    if e.code in (400, 404):
                        # このモデルは使えない（モデル名・権限など）→ 次のモデルへ
                        model_gave_up = True
                        break
                    raise FatalGeminiError(last_err)
                except (socket.timeout, TimeoutError, urllib.error.URLError, OSError) as e:
                    any_transient = True
                    last_err = f"通信タイムアウト/エラー ({m}): {e}"
                    if timeout_retries < MAX_TIMEOUT_RETRIES_PER_MODEL and attempt < MAX_ATTEMPTS_PER_MODEL:
                        timeout_retries += 1
                        wait_s = 5 * timeout_retries
                        print(f"  [タイムアウト/待機] {m} の応答が遅いため {wait_s}秒後に再試行します...")
                        time.sleep(wait_s)
                        continue
                    sched.mark_cooldown(m, MODEL_COOLDOWN_TRANSIENT_SEC)
                    print(f"  [モデル切替] {m} は応答が遅いため {MODEL_COOLDOWN_TRANSIENT_SEC}秒間後回しにして、別モデルへ切り替えます...")
                    model_gave_up = True
                    break
            if deadline_hit:
                break
            if model_gave_up:
                continue
        if deadline_hit or not any_transient:
            # 400/404 など一時的でない理由で全モデルだめ → 再挑戦しても無駄
            break

    if deadline_hit:
        print(f"  [時間切れ] 応答が返ってこないため、このバッチの試行を打ち切ります...")
        any_transient = True

    if any_transient or last_err is None:
        raise RuntimeError(last_err or "Gemini API の呼び出しに失敗しました")
    raise FatalGeminiError(last_err or "Gemini API の呼び出しに失敗しました")


def call_gemini_with_split(api_key: str, model: str, system_prompt: str, items: list[dict],
                           audio_clips=None, scheduler: ModelScheduler = None, timeout: float = None,
                           cooldown_429: float = None, min_split_size: int = MIN_SPLIT_BATCH_SIZE,
                           deadline: float = None):
    """バッチ送信に失敗したら半分に分けて再試行する（例: 8曲 → 4+4 → 2+2+2+2）。

    戻り値: (results, failed_indices)
      results       : 成功した曲の解析結果（index は呼び出し時の items の index に戻してある）
      failed_indices: 分割しても解析できなかった曲の index（少なければ次回の再実行で再挑戦される）
    分割再試行も含めた合計時間は BATCH_TOTAL_DEADLINE_SEC で打ち切る。
    """
    if scheduler is None:
        scheduler = ModelScheduler(model, cooldown_429=cooldown_429)
    if deadline is None:
        deadline = time.time() + BATCH_TOTAL_DEADLINE_SEC
    if time.time() >= deadline:
        return [], [it.get("index") for it in items]
    try:
        results = call_gemini(api_key, model, system_prompt, items, audio_clips=audio_clips,
                              scheduler=scheduler, timeout=timeout, deadline=deadline)
        return results, []
    except FatalGeminiError:
        raise
    except RuntimeError as e:
        if len(items) <= max(1, min_split_size):
            return [], [it.get("index") for it in items]
        if time.time() >= deadline:
            print(f"  [時間切れ] 分割再試行の時間上限に達したため、残りの {len(items)}曲は次回に回します...")
            return [], [it.get("index") for it in items]
        mid = len(items) // 2
        left = items[:mid]
        right = items[mid:]
        print(f"  [分割再試行] {len(items)}曲のバッチで失敗したため、{len(left)}曲 + {len(right)}曲 に分けて再試行します...（{e}）")
        clips = list(audio_clips or [])
        left_ids = {it.get("index") for it in left}
        left_clips = [(idx, b64) for idx, b64 in clips if idx in left_ids]
        right_clips = [(idx, b64) for idx, b64 in clips if idx not in left_ids]
        results_all = []
        failed_all = []
        for sub_items, sub_clips in ((left, left_clips), (right, right_clips)):
            orig_indices = [it.get("index") for it in sub_items]
            re_items = []
            for new_idx, it in enumerate(sub_items):
                ni = dict(it)
                ni["index"] = new_idx
                re_items.append(ni)
            orig_to_new = {}
            for new_idx, orig in enumerate(orig_indices):
                if orig is not None:
                    orig_to_new[orig] = new_idx
            re_clips = [(orig_to_new[idx], b64) for idx, b64 in sub_clips if idx in orig_to_new]
            sub_results, sub_failed = call_gemini_with_split(
                api_key, model, system_prompt, re_items, audio_clips=re_clips,
                scheduler=scheduler, timeout=timeout, cooldown_429=cooldown_429,
                min_split_size=min_split_size, deadline=deadline,
            )
            for r in sub_results:
                if isinstance(r, dict):
                    rr = dict(r)
                    nidx = rr.get("index")
                    if isinstance(nidx, int) and 0 <= nidx < len(orig_indices):
                        rr["index"] = orig_indices[nidx]
                    results_all.append(rr)
            for nf in sub_failed:
                if isinstance(nf, int) and 0 <= nf < len(orig_indices):
                    failed_all.append(orig_indices[nf])
                else:
                    failed_all.append(nf)
        return results_all, failed_all


# ====================================================================
# 途中再開用の解析キャッシュ（.dj_tagger_cache.json）
# ====================================================================
# - 1バッチごとに「曲ファイル名 + サイズ + mtime + Geminiの解析結果」を保存する。
# - 同じフォルダをもう一度実行したとき、曲ファイルが変わっていなければ
#   キャッシュから結果を読み込み、Gemini を呼ばずに続きから再開できる。
# - 曲ファイルが変わった / 解析ルール・ハッシュタグDB・アーティスト辞書・モデルが
#   変わった場合は、そのキャッシュを使わない（最初から解析し直す）。


def compute_prompt_rules_hash() -> str:
    """タグDB・アーティスト辞書の中身に依存しない「解析ルール本文」の指紋。"""
    return hashlib.sha1(build_system_prompt([], []).encode("utf-8")).hexdigest()


def compute_artist_dict_hash(artist_dict) -> str:
    return hashlib.sha1(json.dumps(artist_dict, ensure_ascii=False).encode("utf-8")).hexdigest()


def db_snapshot(db_rows: list[dict]) -> list[dict]:
    return [
        {
            "hashtag": (r.get("hashtag") or "").strip(),
            "description": (r.get("description") or "").strip(),
            "example_genres": (r.get("example_genres") or "").strip(),
        }
        for r in db_rows
    ]


def cache_rules_for_run(api_model: str, db_rows: list[dict], artist_dict) -> dict:
    return {
        "prompt_rules_hash": compute_prompt_rules_hash(),
        "artist_dict_hash": compute_artist_dict_hash(artist_dict),
        "model": api_model,
        "db_snapshot": db_snapshot(db_rows),
    }


def check_cache_rules(cached_rules, api_model: str, db_rows: list[dict], artist_dict) -> str:
    """キャッシュが今のルールでも使えるか判定する。使えるなら ""、ダメなら理由を返す。

    ハッシュタグDBは実行中に新しいタグが自動追加されることがあるため、
    「保存時点にあったタグの定義が今もそのまま残っていること（追加はOK）」を条件にする。
    """
    if not isinstance(cached_rules, dict):
        return "キャッシュ形式が古い"
    if cached_rules.get("prompt_rules_hash") != compute_prompt_rules_hash():
        return "解析ルール（プロンプト）が変わった"
    if cached_rules.get("artist_dict_hash") != compute_artist_dict_hash(artist_dict):
        return "アーティスト辞書が変わった"
    if cached_rules.get("model") != api_model:
        return f"使用モデルの設定が変わった（{cached_rules.get('model')} → {api_model}）"
    current = {}
    for r in db_rows:
        key = (r.get("hashtag") or "").strip().lower()
        current[key] = ((r.get("description") or "").strip(), (r.get("example_genres") or "").strip())
    for snap in cached_rules.get("db_snapshot") or []:
        if not isinstance(snap, dict):
            continue
        key = (snap.get("hashtag") or "").strip().lower()
        pair = ((snap.get("description") or "").strip(), (snap.get("example_genres") or "").strip())
        if key and current.get(key) != pair:
            return f"ハッシュタグDBの定義が変わった（{snap.get('hashtag')}）"
    return ""


def load_cache_file(path=None) -> dict:
    path = CACHE_PATH if path is None else path
    empty = {"version": CACHE_VERSION, "folders": {}}
    try:
        if not Path(path).exists():
            return empty
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:
        print(f"  [キャッシュ] 読み込みに失敗したため、キャッシュなしで続けます: {e}")
        return empty
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION or not isinstance(data.get("folders"), dict):
        return empty
    return data


def save_cache_file(cache: dict, path=None) -> bool:
    path = CACHE_PATH if path is None else path
    try:
        folders = cache.get("folders")
        if isinstance(folders, dict) and len(folders) > 10:
            # 直近使ったフォルダの分だけ残して、キャッシュファイルが太らないようにする
            ordered = sorted(folders.items(), key=lambda kv: str((kv[1] or {}).get("updated_at", "")), reverse=True)[:10]
            cache["folders"] = dict(ordered)
        tmp_path = Path(path).with_name(Path(path).name + ".tmp")
        tmp_path.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp_path), str(path))
        return True
    except Exception as e:
        print(f"  [キャッシュ] 保存に失敗しました（続行します）: {e}")
        return False


def cache_file_signature(path: Path):
    try:
        st = path.stat()
        return {"size": int(st.st_size), "mtime": round(float(st.st_mtime), 3)}
    except OSError:
        return None


def cache_lookup(tracks_cache: dict, path: Path):
    """曲ファイルの変更チェック（size + mtime）をして、一致するキャッシュ結果を返す。"""
    if not isinstance(tracks_cache, dict):
        return None
    rec = tracks_cache.get(path.name)
    if not isinstance(rec, dict):
        return None
    sig = cache_file_signature(path)
    if not sig:
        return None
    if rec.get("size") != sig["size"] or rec.get("mtime") != sig["mtime"]:
        return None
    res = rec.get("result")
    return res if isinstance(res, dict) else None


def cache_store(tracks_cache: dict, path: Path, result: dict):
    """1曲分の解析結果をキャッシュに書き込む（保存は save_cache_file で行う）。"""
    sig = cache_file_signature(path)
    if not sig or not isinstance(result, dict):
        return
    clean = dict(result)
    clean.pop("index", None)  # index はバッチ内の位置なので保存しない
    tracks_cache[path.name] = {
        "size": sig["size"],
        "mtime": sig["mtime"],
        "result": clean,
    }


def main():
    parser = argparse.ArgumentParser(description="DJ Tomomy Auto-Tagger")
    parser.add_argument("folder", help="曲が入っているフォルダのパス")
    parser.add_argument("--batch-size", type=int, default=8, help="1回のAPI送信曲数 (既定: 8)")
    parser.add_argument("--sleep", type=float, default=6.0, help="バッチ間の待機秒数 (既定: 6秒)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Geminiモデル名 (既定: {DEFAULT_MODEL})")
    parser.add_argument("--api-timeout", type=float, default=API_TIMEOUT_SEC, help=f"Gemini API 1回の読み取りタイムアウト秒数 (既定: {int(API_TIMEOUT_SEC)}秒)")
    parser.add_argument("--model-cooldown", type=float, default=MODEL_COOLDOWN_429_SEC, help=f"429(レート制限)を踏んだモデルを後回しにする秒数 (既定: {int(MODEL_COOLDOWN_429_SEC)}秒)")
    parser.add_argument("--no-cache", action="store_true", help="前回の解析キャッシュ(.dj_tagger_cache.json)を使わず、保存もしない")
    parser.add_argument("--no-audio", action="store_true", help="音声試聴によるLatin Trap再確認をスキップする")
    parser.add_argument("--no-riddim-search", action="store_true", help="Dancehall/ReggaeのRiddim名をGoogle検索で裏取りする処理をスキップする")
    parser.add_argument("--no-year-search", action="store_true", help="元ファイルにもAIにも年が無い曲のリリース年をiTunes Search APIで補完する処理をスキップする")
    parser.add_argument("--riddim-sleep", type=float, default=1.5, help="Riddim検索の曲間待機秒数 (既定: 1.5秒)")
    parser.add_argument("--dry-run", action="store_true", help="ファイルを書き換えずCSV出力のみ行う")
    parser.add_argument("--review", action="store_true", help="先にテスト解析とCSV出力を行い、確認後にyで本番反映する")
    parser.add_argument("--confirm-timeout", type=int, default=confirm_prompt.DEFAULT_TIMEOUT_MINUTES, metavar="MINUTES", help="確認画面で入力がないまま自動終了するまでの分数 (既定: 30 / 0 でタイムアウトなし)")
    args = parser.parse_args()

    if args.confirm_timeout < 0:
        parser.error("--confirm-timeout は 0 以上の整数（分）で指定してください")

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        key_file = Path(__file__).parent / "gemini_api_key.txt"
        if key_file.exists():
            api_key = key_file.read_text(encoding="utf-8").strip()

    if not api_key:
        print("エラー: GEMINI_API_KEY が設定されていません。")
        print("同じフォルダの gemini_api_key.txt にAPIキーを貼り付けて保存してください。")
        sys.exit(1)

    target_dir = Path(args.folder).expanduser().resolve()
    if not target_dir.is_dir():
        print(f"エラー: フォルダが見つかりません: {target_dir}")
        sys.exit(1)

    files = sorted([p for p in target_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS])
    if not files:
        print("対象の音声ファイル (MP3 / M4A / AIFF) が見つかりませんでした。")
        sys.exit(0)

    db_rows = load_hashtags_db()
    artist_dict = load_artist_dict()
    artist_exact_map = {src.lower(): dst for src, dst in artist_dict}
    trend_matcher = load_trend_matcher(TREND_TRACKS_PATH)
    trend_label = f"{len(trend_matcher)}曲" if len(trend_matcher) else "なし（pickle_trend_tracks.json未読込）"
    ffmpeg_exe = None if args.no_audio else get_ffmpeg_exe()
    audio_enabled = bool(ffmpeg_exe)
    batch_size = args.batch_size
    audio_label = "ON (Latin Trapのみ30秒試聴で再確認)" if audio_enabled else "OFF (テキスト情報のみ)"
    riddim_label = "OFF (--no-riddim-search)" if args.no_riddim_search else "ON (Google検索で裏取り)"
    year_label = "OFF (--no-year-search)" if args.no_year_search else "ON (iTunes Search API)"
    print(f"対象ファイル: {len(files)}曲 ({target_dir}) / 登録済みハッシュタグ: {len(db_rows)}個 / アーティスト辞書: {len(artist_dict)}件 / 実音判定: {audio_label} / Riddim検索: {riddim_label} / 年補完: {year_label} / SNSTrend照合: {trend_label}")
    if args.dry_run:
        print("※ DRY-RUNモード（ファイルは書き換えず、結果のみ表示・CSV保存します）")
    elif args.review:
        print("※ テスト解析 → 確認 → 本番反映モード（まずは書き換えなしで解析します）")

    entries = []
    failed_files = []
    consecutive_full_failures = 0

    scheduler = ModelScheduler(args.model, FALLBACK_MODELS, cooldown_429=args.model_cooldown)
    cache = None
    folder_cache = None
    tracks_cache = {}
    if not args.no_cache:
        cache = load_cache_file()
        folder_entry = cache["folders"].get(str(target_dir))
        if isinstance(folder_entry, dict):
            reason = check_cache_rules(folder_entry.get("rules"), args.model, db_rows, artist_dict)
            if reason:
                print(f"[キャッシュ] 前回のキャッシュは使えません（{reason}）。最初から解析し直します。")
                folder_entry = None
        if isinstance(folder_entry, dict) and isinstance(folder_entry.get("tracks"), dict):
            folder_cache = folder_entry
        else:
            folder_cache = {"rules": cache_rules_for_run(args.model, db_rows, artist_dict), "tracks": {}, "updated_at": ""}
            cache["folders"][str(target_dir)] = folder_cache
        tracks_cache = folder_cache["tracks"]
    else:
        print("[キャッシュ] --no-cache のため、キャッシュの読み込み・保存は行いません。")

    def _save_folder_cache():
        if cache is not None and folder_cache is not None:
            folder_cache["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            save_cache_file(cache)

    def _refresh_cache_signature(fpath: Path):
        """タグ書き換え直後のファイルサイズ・mtimeにキャッシュの照合情報を合わせる。"""
        if folder_cache is None:
            return
        rec = tracks_cache.get(fpath.name)
        sig = cache_file_signature(fpath)
        if isinstance(rec, dict) and sig:
            rec["size"] = sig["size"]
            rec["mtime"] = sig["mtime"]

    pre_cached = sum(1 for fp in files if cache_lookup(tracks_cache, fp) is not None)
    if pre_cached:
        print(f"[キャッシュから読込: {pre_cached}曲] 前回の解析結果を再利用します（Gemini呼び出しは残りの {len(files) - pre_cached}曲 のみ）")

    for start in range(0, len(files), batch_size):
        batch_files = files[start:start + batch_size]
        batch_input = []
        metas = []
        for idx, fpath in enumerate(batch_files):
            meta = read_audio_meta(fpath)
            metas.append(meta)
            batch_input.append({
                "index": idx,
                "filename": meta["filename"],
                "title": meta["title"],
                "clean_title": meta["clean_title"],
                "artist": meta["artist"],
                "album_artist": meta.get("album_artist", ""),
                "has_year": bool(meta["year"]),
            })

        # キャッシュ済みの曲は Gemini を呼ばずにそのまま使う（途中再開）
        batch_results = {}
        pending = []
        for idx, fpath in enumerate(batch_files):
            cached_res = cache_lookup(tracks_cache, fpath)
            if cached_res is not None:
                batch_results[idx] = cached_res
            else:
                pending.append((idx, batch_input[idx]))

        batch_range = f"[{start + 1}〜{start + len(batch_files)} / {len(files)}]"
        if not pending:
            print(f"\n{batch_range} キャッシュから読込（Gemini呼び出しなし）")
        else:
            cache_note = f" / キャッシュ {len(batch_results)}曲" if batch_results else ""
            print(f"\n{batch_range} Geminiでテキスト解析中...（新規 {len(pending)}曲{cache_note}）")
            system_prompt = build_system_prompt(db_rows, artist_dict)
            call_items = []
            call_to_batch = {}
            for new_idx, (batch_idx, item) in enumerate(pending):
                ci = dict(item)
                ci["index"] = new_idx
                call_items.append(ci)
                call_to_batch[new_idx] = batch_idx

            results, failed_call_indices = call_gemini_with_split(
                api_key, args.model, system_prompt, call_items,
                scheduler=scheduler, timeout=args.api_timeout,
                cooldown_429=args.model_cooldown, min_split_size=MIN_SPLIT_BATCH_SIZE,
            )
            for r in results:
                if isinstance(r, dict):
                    bidx = call_to_batch.get(r.get("index"))
                    if bidx is not None:
                        batch_results[bidx] = r
            failed_new = set(failed_call_indices)
            for new_idx in call_to_batch:
                if call_to_batch[new_idx] not in batch_results:
                    # 応答に含まれなかった曲も「解析できなかった曲」として次回に回す
                    failed_new.add(new_idx)
            for new_idx in sorted(failed_new):
                bidx = call_to_batch.get(new_idx)
                if bidx is not None and bidx not in batch_results:
                    failed_files.append(batch_files[bidx])

            got_new = sum(1 for n in call_to_batch if call_to_batch[n] in batch_results)
            if got_new == 0:
                consecutive_full_failures += 1
            else:
                consecutive_full_failures = 0
            if failed_new:
                print(f"  ⚠ このバッチで解析できなかった曲: {len(failed_new)}曲（次回の実行時にもう一度試します）")

        # 1バッチ丸ごと解析できなかった場合は、API全体が混雑している可能性が高いので続けるか判断する
        if pending and not batch_results:
            if consecutive_full_failures >= MAX_CONSECUTIVE_BATCH_FAILURES:
                print(f"  ⚠ 解析できないバッチが {consecutive_full_failures}回続いたため、残りは次回に回します。")
                print("  （ここまでの解析結果はキャッシュに保存済みです。時間をおいてもう一度実行すると、キャッシュ済みの曲はスキップして続きから再開します）")
                break
            continue

        res_by_idx = batch_results
        batch_new_tags = []
        for idx, fpath in enumerate(batch_files):
            meta = metas[idx]
            r = res_by_idx.get(idx)
            if r is None:
                # 解析できなかった曲は今回のテスト結果に含めない（次回の実行で再挑戦）
                continue
            new_artist = (r.get("artist_en") or meta["artist"]).strip()
            exact_key = meta["artist"].strip().lower()
            if exact_key in artist_exact_map:
                new_artist = artist_exact_map[exact_key]
            new_artist = normalize_latin_accents(new_artist)
            new_genre, ai_latin_pop = resolve_genre(r.get("genre"), meta["genre"])
            # JYT「Which One」の原曲を House / Latin House と判定した場合は R & B に直す
            # （AI出力・元ファイルの genre・キャッシュ済み結果のどれでもここで補正される）
            new_genre = apply_house_genre_guard(new_genre, meta["artist"], meta["title"], meta.get("filename", fpath.name))
            new_genre = apply_house_genre_guard(new_genre, new_artist, meta["title"], meta.get("filename", fpath.name))
            # Kanye West「Father Stretch My Hands」のDJリミックスを EDM と判定した場合は Hip Hop に直す
            new_genre = apply_edm_genre_guard(new_genre, meta["artist"], meta["title"], meta.get("filename", fpath.name))
            new_genre = apply_edm_genre_guard(new_genre, new_artist, meta["title"], meta.get("filename", fpath.name))
            new_album_artist = resolve_album_artist_en(
                meta.get("album_artist", ""),
                meta.get("artist", ""),
                new_artist,
                new_genre,
                r.get("album_artist_en") or "",
                artist_exact_map,
            )

            ai_year = normalize_valid_year(r.get("year"))
            meta_year = normalize_valid_year(meta["year"])
            final_year = meta_year or ai_year
            year_from_itunes = False
            if not final_year and not args.no_year_search:
                # 元ファイルにもAIにも年が無い曲だけ、iTunes Search API で補完する
                lookup_artist = new_artist or meta["artist"]
                lookup_title = meta.get("clean_title") or meta["title"]
                itunes_year = lookup_itunes_release_year(lookup_artist, lookup_title)
                if itunes_year:
                    final_year = itunes_year
                    year_from_itunes = True

            merged_group = normalize_latin_accents(merge_comma_tags(meta["grouping"], (r.get("grouping") or "").strip()))
            if is_latin_pop_excluded_genre(new_genre):
                # Salsa / Bachata / Merengue / Cumbia は #LatinPop を付けない（既存タグに残っていても除去）
                merged_group = strip_latinpop_tag(merged_group)
            elif ai_latin_pop or has_latinpop_tag(merged_group):
                # Latin Pop 廃止：genre は代替ジャンルへ振り替えたうえで、grouping に #LatinPop を必ず付ける
                merged_group = ensure_latinpop_tag(merged_group)
            # Salsa アーティストの国タグ補正（AIの誤判定・既存の誤タグ・キャッシュ済みの誤結果もここで直す）
            # ※プロンプトの注意書きも更新済みなので prompt_rules_hash が変わり、旧キャッシュも無効になる
            merged_group = apply_salsa_country_override(merged_group, meta["artist"])
            merged_group = apply_salsa_country_override(merged_group, new_artist)
            # Kanye West「Father Stretch My Hands」が Hip Hop になったとき、地域タグが無ければ #Midwest を足す
            merged_group = ensure_kanye_midwest_tag(merged_group, new_genre, meta["artist"], meta["title"], meta.get("filename", fpath.name))
            merged_group = ensure_kanye_midwest_tag(merged_group, new_genre, new_artist, meta["title"], meta.get("filename", fpath.name))
            ai_comment = (r.get("comment") or "").strip()
            transition_fill_tag = ""
            trans_genre = ""
            if new_genre == "Transition":
                # Transition の元ジャンルはコメントではなくグループ（Grouping）に #タグとして入れる（2026-12-22 仕様変更）
                # Gemini が transition_genre を返さない（空・"Transition" 等）ときは、元ファイルの genre・
                # 曲名/ファイル名のジャンル語・旧 comment・既存 grouping・アーティスト名のヒントから補う（2026-12-29〜）
                raw_trans_genre = (r.get("transition_genre") or "").strip()
                trans_genre = infer_transition_genre(
                    raw_trans_genre,
                    meta.get("genre", ""),
                    meta.get("title", ""),
                    meta.get("filename") or fpath.name,
                    [ai_comment, meta.get("comment", "")],
                    ALLOWED_GENRES,
                    artist=(new_artist or meta.get("artist", "")),
                    grouping=merged_group,
                )
                if trans_genre:
                    # 元ジャンルが Main Stream のときは #MainStream ではなく #Pop を付ける（2026-12-22 ユーザー指定）
                    if is_mainstream_name(trans_genre):
                        merged_group = strip_mainstream_tag(merged_group)
                    trans_tag = normalize_latin_accents(format_transition_genre_tag(trans_genre))
                    # #Transition はタグとして絶対に付けない
                    if trans_tag and not is_transition_name(trans_tag):
                        if not raw_trans_genre or is_transition_junk_genre(raw_trans_genre):
                            transition_fill_tag = trans_tag
                        merged_group = merge_comma_tags(merged_group, trans_tag)
            # Hip Hop 地域タグの4大エリア化：都市・州タグ（#Philadelphia / #Atlanta 等）を
            # #EastCoast / #WestCoast / #South / #Midwest に統一する
            merged_group = normalize_hiphop_region_tags(merged_group)
            # K-Pop 曲の曲調タグを正規化（#Hip-Hop -> #HipHop、冗長な #K-Pop の除去、Transition の #K-Pop 保持 等）
            merged_group = normalize_kpop_style_tags(merged_group, new_genre, trans_genre)
            # Transition で元ジャンルがラテン6ジャンル（Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia）の曲は
            # #Latin を先頭に付ける（2026-12-29 ユーザー指定・同日「Transition限定」に訂正）
            merged_group = ensure_latin_first(merged_group, new_genre, trans_genre)
            ai_comment = normalize_riddim_comment(ai_comment, new_genre)
            merged_comment = normalize_latin_accents(merge_comma_tags(meta["comment"], ai_comment))

            new_title = ""
            if new_genre == "Transition":
                formatted_title = normalize_latin_accents(format_transition_title(meta["title"], fpath.name))
                if formatted_title and formatted_title != meta["title"]:
                    new_title = formatted_title
            elif meta["title"]:
                norm_title = normalize_latin_accents(meta["title"])
                if norm_title != meta["title"]:
                    new_title = norm_title

            if isinstance(r.get("new_hashtags"), list):
                for new_tag in r["new_hashtags"]:
                    if not isinstance(new_tag, dict):
                        continue
                    # 米国の都市・州名レベルの地域タグは hashtags_db.csv に追加しない
                    if is_blocked_city_region_hashtag(new_tag.get("hashtag") or ""):
                        continue
                    batch_new_tags.append(new_tag)

            entry_num = len(entries) + 1
            print(f"  [{entry_num}] ✓ {fpath.name}")
            if new_title:
                print(f"    Title  : {meta['title']} -> {new_title}")
            print(f"    Artist : {meta['artist']} -> {new_artist}")
            if new_album_artist:
                print(f"    Album Artist : {meta.get('album_artist', '')} -> {new_album_artist}")
            print(f"    Genre  : {new_genre} / Year: {final_year or '-'}")
            if year_from_itunes:
                print(f"    Year補完(iTunes): {final_year}")
            if transition_fill_tag:
                print(f"    Transition補完: {transition_fill_tag}")
            print(f"    Group  : {merged_group}")
            print(f"    Comment: {merged_comment}")

            entries.append({
                "fpath": fpath,
                "meta": meta,
                "new_title": new_title,
                "new_artist": new_artist,
                "new_album_artist": new_album_artist,
                "new_genre": new_genre,
                "trans_genre": trans_genre,
                "final_year": final_year,
                "year_to_write": final_year if not meta_year else "",
                "merged_group": merged_group,
                "merged_comment": merged_comment,
            })

        added_count = append_new_hashtags(db_rows, batch_new_tags)
        if added_count:
            print(f"  [DB更新] 新しいハッシュタグ {added_count}個を hashtags_db.csv に自動追加しました！")
            if folder_cache is not None and isinstance(folder_cache.get("rules"), dict):
                folder_cache["rules"]["db_snapshot"] = db_snapshot(db_rows)

        # このバッチの解析結果をキャッシュに保存（1バッチずつこまめに保存 → 途中で止まっても続きから再開できる）
        if folder_cache is not None:
            for idx, fpath in enumerate(batch_files):
                r = batch_results.get(idx)
                if r is not None:
                    cache_store(tracks_cache, fpath, r)
            _save_folder_cache()

        if pending and start + batch_size < len(files):
            print(f"無料枠制限対策のため {args.sleep}秒 待機中...")
            time.sleep(args.sleep)

    if failed_files:
        print(f"\n⚠ 解析できなかった曲が {len(failed_files)}曲あります:")
        for fp in failed_files[:10]:
            print(f"   - {fp.name}")
        if len(failed_files) > 10:
            print(f"   ... 他 {len(failed_files) - 10}曲")
        print("   これらは今回のテスト結果に含まれていません。もう一度実行すると、解析できた曲はキャッシュから再利用して、残りの曲だけ解析します。")

    if not entries:
        print("\n解析できた曲がありませんでした。時間をおいてもう一度実行してください。")
        print("（ここまでの結果はキャッシュに保存済みです）")
        sys.exit(1)

    latin_trap_indices = [i for i, e in enumerate(entries) if e["new_genre"] == "Latin Trap"]
    if audio_enabled and latin_trap_indices:
        print(f"\n🎧 Latin Trap と判定された {len(latin_trap_indices)}曲 のみ、サビ付近30秒の実音で Reggaeton / Latin Trap を再確認します...")
        audio_batch_size = 4
        for a_start in range(0, len(latin_trap_indices), audio_batch_size):
            sub_indices = latin_trap_indices[a_start:a_start + audio_batch_size]
            sub_input = []
            audio_clips = []
            for sub_idx, entry_idx in enumerate(sub_indices):
                e = entries[entry_idx]
                meta = e["meta"]
                sub_input.append({
                    "index": sub_idx,
                    "filename": meta["filename"],
                    "title": meta["title"],
                    "clean_title": meta["clean_title"],
                    "artist": meta["artist"],
                    "album_artist": meta.get("album_artist", ""),
                    "has_year": bool(meta["year"]),
                })
                b64 = extract_audio_clip_b64(e["fpath"], ffmpeg_exe, meta.get("duration_sec", 0.0))
                if b64:
                    audio_clips.append((sub_idx, b64))

            if audio_clips:
                if a_start == 0:
                    time.sleep(min(args.sleep, 3.0))
                system_prompt = build_system_prompt(db_rows, artist_dict)
                re_results, re_failed = call_gemini_with_split(
                    api_key, args.model, system_prompt, sub_input, audio_clips=audio_clips,
                    scheduler=scheduler, timeout=args.api_timeout,
                    cooldown_429=args.model_cooldown, min_split_size=1,
                )
                if re_failed:
                    print(f"  ⚠ 実音再確認できなかった曲: {len(re_failed)}曲（Latin Trap の判定のままにします）")
                re_by_idx = {r.get("index"): r for r in re_results if isinstance(r, dict)}
                for sub_idx, entry_idx in enumerate(sub_indices):
                    e = entries[entry_idx]
                    r = re_by_idx.get(sub_idx, {})
                    re_genre = (r.get("genre") or "").strip()
                    if re_genre in ALLOWED_GENRES and re_genre != e["new_genre"]:
                        print(f"  [実音再判定] [{entry_idx + 1}] {e['fpath'].name}: {e['new_genre']} -> {re_genre}")
                        e["new_genre"] = re_genre
                    else:
                        print(f"  [実音確認OK] [{entry_idx + 1}] {e['fpath'].name}: {e['new_genre']} のまま")
                    re_comment = normalize_riddim_comment((r.get("comment") or "").strip(), e["new_genre"])
                    e["merged_group"] = merge_comma_tags(e["merged_group"], (r.get("grouping") or "").strip())
                    if is_latin_pop_excluded_genre(e["new_genre"]):
                        e["merged_group"] = strip_latinpop_tag(e["merged_group"])
                    elif has_latinpop_tag(e["merged_group"]):
                        e["merged_group"] = ensure_latinpop_tag(e["merged_group"])
                    e["merged_group"] = normalize_hiphop_region_tags(e["merged_group"])
                    e["merged_group"] = normalize_kpop_style_tags(
                        e["merged_group"], e["new_genre"], e.get("trans_genre", "")
                    )
                    e["merged_group"] = ensure_latin_first(
                        e["merged_group"], e["new_genre"], e.get("trans_genre", "")
                    )
                    e["merged_comment"] = merge_comma_tags(e["merged_comment"], re_comment)

            if a_start + audio_batch_size < len(latin_trap_indices):
                time.sleep(args.sleep)

    riddim_indices = [i for i, e in enumerate(entries) if e["new_genre"] in RIDDIM_GENRES]
    if args.no_riddim_search:
        if riddim_indices:
            print(f"\n🔎 --no-riddim-search のため、{len(riddim_indices)}曲の Riddim 検索はスキップします。")
    elif riddim_indices:
        print(f"\n🔎 Dancehall / Reggae と判定された {len(riddim_indices)}曲 の Riddim 名を Google 検索で裏取りします（記憶任せの判定は使わない）...")
        for pos, entry_idx in enumerate(riddim_indices):
            e = entries[entry_idx]
            meta = e["meta"]
            search_artist = e["new_artist"] or meta["artist"]
            search_title = meta["clean_title"] or meta["title"]
            found = lookup_riddim_with_search(api_key, args.model, search_artist, search_title, scheduler=scheduler, timeout=args.api_timeout)
            verified = normalize_riddim_comment(found, e["new_genre"]) if found else ""
            if verified:
                # 検索で確定した Riddim を採用し、既存コメント内の Riddim 表記はそれに入れ替える
                rest_comment = strip_riddim_from_comment(e["merged_comment"])
                e["merged_comment"] = normalize_latin_accents(merge_comma_tags(rest_comment, verified))
                print(f"  [Riddim検索] [{entry_idx + 1}] {meta['artist']} - {meta['title']}: {verified}（Comment: {e['merged_comment']}）")
            else:
                print(f"  [Riddim検索] [{entry_idx + 1}] {meta['artist']} - {meta['title']}: 検索で確認できず（Riddim は追記しません）")
            if pos + 1 < len(riddim_indices):
                time.sleep(max(0.5, args.riddim_sleep))

    # --- ピクル毎朝のDJトレンド配信で紹介された曲に #SNSTrend を自動付与 ---
    # 既存の Grouping（ファイル元のタグ・AIが付けたタグ）を消さず、重複もしない。
    snstrend_added = 0
    snstrend_already = 0
    if len(trend_matcher):
        for idx, e in enumerate(entries):
            meta = e["meta"]
            hit = trend_matcher.match(
                meta.get("title") or meta.get("clean_title") or "",
                meta.get("artist") or "",
                meta.get("filename") or e["fpath"].name,
            )
            if hit is None:
                continue
            already = has_snstrend_tag(e["merged_group"])
            e["merged_group"] = normalize_latin_accents(ensure_snstrend_tag(e["merged_group"]))
            if already:
                snstrend_already += 1
            else:
                snstrend_added += 1
                print(f"  [{SNSTREND_TAG}] [{idx + 1}] {meta['artist']} - {meta['title'] or meta['filename']}: ピクル配信曲（{hit.get('date', '-')}）と一致 → Group: {e['merged_group']}")
    if snstrend_added or snstrend_already:
        print(f"  → {SNSTREND_TAG}: 新たに追記 {snstrend_added}曲 / すでに付与済み {snstrend_already}曲")

    # 最終確認：Hip Hop 地域タグを4大エリアに統一（後段の自動追記後も念のため）
    # Transition で元ジャンルがラテン6ジャンルの曲は #Latin を先頭に置く（実音再確認・#SNSTrend 追記のあとも先頭を保つ）
    for e in entries:
        e["merged_group"] = normalize_hiphop_region_tags(e["merged_group"])
        e["merged_group"] = normalize_kpop_style_tags(
            e["merged_group"], e["new_genre"], e.get("trans_genre", "")
        )
        e["merged_group"] = ensure_latin_first(
            e["merged_group"], e["new_genre"], e.get("trans_genre", "")
        )

    log_rows = []
    planned_writes = []
    for e in entries:
        fpath = e["fpath"]
        meta = e["meta"]
        if args.review:
            planned_writes.append((fpath, e["new_title"], e["new_artist"], e["new_genre"], e["year_to_write"], e["merged_group"], e["merged_comment"], e["new_album_artist"]))
        elif not args.dry_run:
            write_audio_meta(fpath, e["new_title"], e["new_artist"], e["new_genre"], e["year_to_write"], e["merged_group"], e["merged_comment"], e["new_album_artist"])
            _refresh_cache_signature(fpath)
        log_rows.append([
            fpath.name, meta["title"], e["new_title"] or meta["title"], meta["artist"], e["new_artist"], e["new_genre"], e["final_year"], e["merged_group"], e["merged_comment"],
            meta.get("album_artist", ""), e["new_album_artist"] or meta.get("album_artist", ""),
        ])

    if not args.dry_run and not args.review:
        # タグ書き換え後のファイルサイズ・mtimeをキャッシュに反映して保存
        _save_folder_cache()

    log_path = target_dir / "tag_log.csv"
    with log_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Filename", "OldTitle", "NewTitle", "OldArtist", "NewArtist", "Genre", "Year", "Grouping", "Comment", "OldAlbumArtist", "NewAlbumArtist"])
        writer.writerows(log_rows)

    print(f"\nテスト解析完了！ログを保存しました: {log_path}")

    if args.review and planned_writes:
        timeout_note = confirm_prompt.timeout_note(args.confirm_timeout)
        print("\n=== テスト結果の確認 ===")
        print("・このまま全部反映する → y + Enter")
        print("・一部の曲をスキップして残りを反映する → スキップしたい番号を入力（例: 3 または 3, 7）")
        print(f"・今回は反映せず終了する → n + Enter{timeout_note}")
        ans = confirm_prompt.ask_confirmation("入力してください: ", timeout_minutes=args.confirm_timeout)

        if ans is confirm_prompt.TIMED_OUT:
            print(confirm_prompt.timeout_message(args.confirm_timeout))
            return
        if ans is confirm_prompt.END_OF_INPUT:
            print("\n今回はファイルを書き換えずに終了しました（tag_log.csv は残っています）。")
            return

        ans_lower = ans.lower()
        if ans_lower == "y":
            should_apply, skip_indices = True, set()
        elif ans_lower == "n":
            should_apply, skip_indices = False, set()
        else:
            should_apply, skip_indices = confirm_prompt.parse_confirmation(ans, len(planned_writes))

        if should_apply:
            applied_count = 0
            for idx, (fpath, new_title, new_artist, new_genre, year_to_write, merged_group, merged_comment, new_album_artist) in enumerate(planned_writes, start=1):
                if idx in skip_indices:
                    print(f"  [スキップ] [{idx}] {fpath.name}")
                    continue
                write_audio_meta(fpath, new_title, new_artist, new_genre, year_to_write, merged_group, merged_comment, new_album_artist)
                _refresh_cache_signature(fpath)
                applied_count += 1
            print(f"\n✅ {applied_count}曲の本番反映が完了しました！（スキップ: {len(skip_indices)}曲）そのまま iTunes に入れられます。")
            _save_folder_cache()
        else:
            print("\n今回はファイルを書き換えずに終了しました（tag_log.csv は残っています）。")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n中断しました。ここまでの解析結果はキャッシュに保存済みです。")
        print("もう一度実行すると、キャッシュ済みの曲はスキップして続きから再開します。")
        sys.exit(130)
    except FatalGeminiError as e:
        print(f"\nエラー: Gemini API を利用できません（APIキー・モデル設定を確認してください）: {e}")
        sys.exit(1)
