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
import urllib.request
from pathlib import Path

try:
    from mutagen import File as MutagenFile
    from mutagen.id3 import ID3, TIT2, TPE1, TCON, TIT1, COMM, TDRC
    from mutagen.mp4 import MP4
    from mutagen.aiff import AIFF
except ImportError:
    print("エラー: mutagen がインストールされていません。先に install_tools.command を実行してください。")
    sys.exit(1)

ALLOWED_GENRES = [
    "Main Stream", "Cumbia", "Reggaeton", "Hip Hop", "R & B", "Merengue",
    "Dance", "House", "Transition", "Bachata", "Salsa", "Reggae", "Afrobeats",
    "K-Pop", "EDM", "Guaracha", "J Rap", "Dancehall", "J-Pop",
    "Latin Pop", "Latin House", "Rock", "Moombahton", "Sound Effect", "Chacha",
    "Funki", "Latin Afro", "French", "Spanish Reggae", "Disco",
    "Dembow", "Latin Trap", "Soca", "World", "Spanish Rap", "Soundtrack",
    "Kids", "Instrumental", "Jazz"
]

SUPPORTED_EXTS = {".mp3", ".m4a", ".aac", ".aiff", ".aif"}
HASHTAGS_DB_PATH = Path(__file__).parent / "hashtags_db.csv"
ARTIST_DICT_PATH = Path(__file__).parent / "artist_dict.csv"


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
2. genre:
   - 必ず以下の許可リストの中から最も適切な1つを完全一致で選んでください:
     {", ".join(ALLOWED_GENRES)}
   - 洋楽ポップス・Top40系の純粋なポップ楽曲は「Pop」ではなく「Main Stream」にしてください。ただし、Hip Hop や R & B ベースのクロスオーバー曲（例: Arizona Zervas「ROXANNE」など）は無理に「Main Stream」にせず、土台のジャンル（「Hip Hop」や「R & B」）を選び、ポップ要素があれば grouping に `#Pop` を付けてください。
   - **Transition ジャンルの特別ルール**:
     - `genre` が `Transition` の場合は、その曲自体の元ジャンル（例: `Latin`, `Reggaeton`, `Hip Hop`, `Main Stream`, `House`, `Dancehall` など）を `transition_genre` に必ず出力してください（`Transition` 以外の曲は空文字 `""`）。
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
   - **Hip Hop ジャンルの必須ルール**:
     - `genre` が `Hip Hop` の場合は、アーティストの出身・拠点に基づいて **必ず地域タグを1つ**（`#EastCoast`, `#WestCoast`, `#South`, `#Atlanta`, `#Midwest`, `#Canada`, `#UK` のいずれか。これらに当てはまらない明確な地域がある場合のみ新タグ）を `grouping` に含めてください。
   - **クリスマスソングの必須ルール**:
     - 英語のクリスマスソング（英語で歌われるクリスマス・ホリデー曲）の場合は、**必ず** `#Christmas` を `grouping` に含めてください。
     - スペイン語のクリスマスソング（`Navidad` / `Villancico` など、ラテン・スペイン語圏のクリスマス曲）の場合は、**必ず** `#Navidad` を `grouping` に含めてください。
     - クリスマス曲でも `genre` は曲調に合わせて通常の許可ジャンルから選んでください（`Holiday` は廃止なので絶対に使わない。例: 洋楽ポップス -> `Main Stream`、R&B系 -> `R & B`、サルサ -> `Salsa`、バチャータ -> `Bachata`、レゲエトン／デンボウ -> `Reggaeton`、ラテンポップス -> `Latin Pop`、その他ラテン系 -> `World` など）。
     - `#Christmas` / `#Navidad` は上の1〜3個の枠の中で、他のサブジャンルタグ（Hip Hopの地域タグや `#Pop` など）と併用して構いません（例: `#Christmas, #Pop`）。
     - 英語・スペイン語以外（日本語など）のクリスマス曲は、今までどおり通常のジャンル・グループルール（`J-Pop` / `J Rap` など）に従ってください。
   - Salsaの場合は国タグとサブジャンルを入れてください:
     国タグ例: [CUB🇨🇺], [VEZ🇻🇪], [PER🇵🇪], [COL🇨🇴], [PR🇵🇷], [MEX🇲🇽], [BRZ🇧🇷], [PAN🇵🇦], [PR🇵🇷NY🗽], [DOM🇩🇴]
     サブジャンル例: Dura, Romantica
   - 分からなければ空文字 "" にしてください。
5. comment:
   - iTunesの「コメント」欄用。複数ある場合は ", "（カンマ＋半角スペース）で繋いでください。
   - ※サンプリング元ネタの自動記載は誤判定防止のため行いません（元ネタは書かないでください）。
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


def lookup_riddim_with_search(api_key: str, model: str, artist: str, title: str) -> str:
    """Google 検索（Gemini の Google Search Grounding）で Riddim 名を裏取りする。

    - 検索結果に明確な記載があり、実際に検索が行われた（groundingMetadata がある）場合のみ
      `〇〇 Riddim` を返す。`NONE`・未記載・検索メタデータなしは "" を返す。
    - API が 400/403/404/429 等で失敗したときもバッチ全体を落とさず、警告のみで "" を返す
      （記憶任せにフォールバックしない）。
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
    candidates = [model] + [m for m in RIDDIM_SEARCH_MODELS if m != model]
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
                with urllib.request.urlopen(req, timeout=90) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", errors="replace").strip()
                last_err = f"Gemini API HTTP {e.code} ({m}): {detail}"
                if e.code in (429, 500, 503):
                    wait_s = 5 * (attempt + 1)
                    print(f"  [Riddim検索/待機 HTTP {e.code}] {m} が混み合っているため {wait_s}秒後に再試行します...")
                    time.sleep(wait_s)
                    continue
                print(f"  [Riddim検索スキップ] {label}: 検索APIが使えないため Riddim は記録しません（{last_err[:160]}）")
                return ""
            except (socket.timeout, TimeoutError, urllib.error.URLError) as e:
                last_err = f"通信タイムアウト/エラー ({m}): {e}"
                wait_s = 3 * (attempt + 1)
                print(f"  [Riddim検索/待機] {m} の応答が遅いため {wait_s}秒後に再試行します...")
                time.sleep(wait_s)
                continue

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
        print(f"  [Riddim検索/モデル切替] {m} から別モデルへ切り替えます...")

    if last_err:
        print(f"  [Riddim検索スキップ] {label}: 検索に失敗したため Riddim は記録しません（{last_err[:160]}）")
    return ""


def _normalize_id3_frames(tags):
    for key, frame in list(tags.items()):
        if hasattr(frame, "encoding") and hasattr(frame, "text") and isinstance(frame.text, list):
            frame.encoding = 1
            frame.text = [normalize_latin_accents(str(t)) if isinstance(t, str) else t for t in frame.text]


def write_audio_meta(path: Path, new_title: str, artist_en: str, genre: str, year: str, grouping: str, comment: str):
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


def call_gemini(api_key: str, model: str, system_prompt: str, items: list[dict], audio_clips=None) -> list[dict]:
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
    candidates = [model] + [
        m for m in ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash"]
        if m != model
    ]

    last_err = None
    for m in candidates:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}"
        for attempt in range(3):
            req = urllib.request.Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                parts = data["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts).strip()
                return extract_json_array(text)
            except urllib.error.HTTPError as e:
                err_body = e.read().decode("utf-8", errors="replace")
                last_err = f"Gemini API HTTP {e.code} ({m}): {err_body}"
                if e.code in (429, 500, 503):
                    wait_s = 5 * (attempt + 1)
                    print(f"  [混雑/待機 HTTP {e.code}] {m} が混み合っているため {wait_s}秒後に再試行します...")
                    time.sleep(wait_s)
                    continue
                if e.code in (400, 404):
                    break
                raise RuntimeError(last_err)
            except (socket.timeout, TimeoutError, urllib.error.URLError) as e:
                last_err = f"通信タイムアウト/エラー ({m}): {e}"
                wait_s = 3 * (attempt + 1)
                print(f"  [タイムアウト/待機] {m} の応答が遅いため {wait_s}秒後に再試行します...")
                time.sleep(wait_s)
                continue
        print(f"  [モデル切替] {m} から別モデルへ切り替えます...")

    raise RuntimeError(last_err or "Gemini API の呼び出しに失敗しました")


def main():
    parser = argparse.ArgumentParser(description="DJ Tomomy Auto-Tagger")
    parser.add_argument("folder", help="曲が入っているフォルダのパス")
    parser.add_argument("--batch-size", type=int, default=8, help="1回のAPI送信曲数 (既定: 8)")
    parser.add_argument("--sleep", type=float, default=6.0, help="バッチ間の待機秒数 (既定: 6秒)")
    parser.add_argument("--model", default="gemini-3.8-flash", help="Geminiモデル名")
    parser.add_argument("--no-audio", action="store_true", help="音声試聴によるLatin Trap再確認をスキップする")
    parser.add_argument("--no-riddim-search", action="store_true", help="Dancehall/ReggaeのRiddim名をGoogle検索で裏取りする処理をスキップする")
    parser.add_argument("--riddim-sleep", type=float, default=1.5, help="Riddim検索の曲間待機秒数 (既定: 1.5秒)")
    parser.add_argument("--dry-run", action="store_true", help="ファイルを書き換えずCSV出力のみ行う")
    parser.add_argument("--review", action="store_true", help="先にテスト解析とCSV出力を行い、確認後にyで本番反映する")
    args = parser.parse_args()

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
    ffmpeg_exe = None if args.no_audio else get_ffmpeg_exe()
    audio_enabled = bool(ffmpeg_exe)
    batch_size = args.batch_size
    audio_label = "ON (Latin Trapのみ30秒試聴で再確認)" if audio_enabled else "OFF (テキスト情報のみ)"
    riddim_label = "OFF (--no-riddim-search)" if args.no_riddim_search else "ON (Google検索で裏取り)"
    print(f"対象ファイル: {len(files)}曲 ({target_dir}) / 登録済みハッシュタグ: {len(db_rows)}個 / アーティスト辞書: {len(artist_dict)}件 / 実音判定: {audio_label} / Riddim検索: {riddim_label}")
    if args.dry_run:
        print("※ DRY-RUNモード（ファイルは書き換えず、結果のみ表示・CSV保存します）")
    elif args.review:
        print("※ テスト解析 → 確認 → 本番反映モード（まずは書き換えなしで解析します）")

    entries = []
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
                "has_year": bool(meta["year"]),
            })

        print(f"\n[{start + 1}〜{start + len(batch_files)} / {len(files)}] Geminiでテキスト解析中...")
        system_prompt = build_system_prompt(db_rows, artist_dict)
        results = call_gemini(api_key, args.model, system_prompt, batch_input)
        res_by_idx = {r.get("index"): r for r in results if isinstance(r, dict)}

        batch_new_tags = []
        for idx, fpath in enumerate(batch_files):
            meta = metas[idx]
            r = res_by_idx.get(idx, {})
            new_artist = (r.get("artist_en") or meta["artist"]).strip()
            exact_key = meta["artist"].strip().lower()
            if exact_key in artist_exact_map:
                new_artist = artist_exact_map[exact_key]
            new_artist = normalize_latin_accents(new_artist)
            new_genre = (r.get("genre") or "").strip()
            if new_genre not in ALLOWED_GENRES:
                new_genre = meta["genre"] or "Main Stream"

            ai_year = normalize_valid_year(r.get("year"))
            meta_year = normalize_valid_year(meta["year"])
            final_year = meta_year or ai_year

            merged_group = normalize_latin_accents(merge_comma_tags(meta["grouping"], (r.get("grouping") or "").strip()))
            ai_comment = (r.get("comment") or "").strip()
            trans_genre = (r.get("transition_genre") or "").strip() if new_genre == "Transition" else ""
            if trans_genre:
                ai_comment = merge_comma_tags(trans_genre, ai_comment)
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
                batch_new_tags.extend(r["new_hashtags"])

            entry_num = len(entries) + 1
            print(f"  [{entry_num}] ✓ {fpath.name}")
            if new_title:
                print(f"    Title  : {meta['title']} -> {new_title}")
            print(f"    Artist : {meta['artist']} -> {new_artist}")
            print(f"    Genre  : {new_genre} / Year: {final_year or '-'}")
            print(f"    Group  : {merged_group}")
            print(f"    Comment: {merged_comment}")

            entries.append({
                "fpath": fpath,
                "meta": meta,
                "new_title": new_title,
                "new_artist": new_artist,
                "new_genre": new_genre,
                "final_year": final_year,
                "year_to_write": final_year if not meta_year else "",
                "merged_group": merged_group,
                "merged_comment": merged_comment,
            })

        added_count = append_new_hashtags(db_rows, batch_new_tags)
        if added_count:
            print(f"  [DB更新] 新しいハッシュタグ {added_count}個を hashtags_db.csv に自動追加しました！")

        if start + batch_size < len(files):
            print(f"無料枠制限対策のため {args.sleep}秒 待機中...")
            time.sleep(args.sleep)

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
                    "has_year": bool(meta["year"]),
                })
                b64 = extract_audio_clip_b64(e["fpath"], ffmpeg_exe, meta.get("duration_sec", 0.0))
                if b64:
                    audio_clips.append((sub_idx, b64))

            if audio_clips:
                if a_start == 0:
                    time.sleep(min(args.sleep, 3.0))
                system_prompt = build_system_prompt(db_rows, artist_dict)
                re_results = call_gemini(api_key, args.model, system_prompt, sub_input, audio_clips=audio_clips)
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
            found = lookup_riddim_with_search(api_key, args.model, search_artist, search_title)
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

    log_rows = []
    planned_writes = []
    for e in entries:
        fpath = e["fpath"]
        meta = e["meta"]
        if args.review:
            planned_writes.append((fpath, e["new_title"], e["new_artist"], e["new_genre"], e["year_to_write"], e["merged_group"], e["merged_comment"]))
        elif not args.dry_run:
            write_audio_meta(fpath, e["new_title"], e["new_artist"], e["new_genre"], e["year_to_write"], e["merged_group"], e["merged_comment"])
        log_rows.append([
            fpath.name, meta["title"], e["new_title"] or meta["title"], meta["artist"], e["new_artist"], e["new_genre"], e["final_year"], e["merged_group"], e["merged_comment"]
        ])

    log_path = target_dir / "tag_log.csv"
    with log_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["Filename", "OldTitle", "NewTitle", "OldArtist", "NewArtist", "Genre", "Year", "Grouping", "Comment"])
        writer.writerows(log_rows)

    print(f"\nテスト解析完了！ログを保存しました: {log_path}")

    if args.review and planned_writes:
        print("\n=== テスト結果の確認 ===")
        print("・このまま全部反映する → y + Enter")
        print("・一部の曲をスキップして残りを反映する → スキップしたい番号を入力（例: 3 または 3, 7）")
        print("・今回は反映せず終了する → n または Enter のみ")
        try:
            ans = input("入力してください: ").strip()
        except EOFError:
            ans = ""

        ans_lower = ans.lower()
        skip_indices = set()
        should_apply = False
        if ans_lower == "y":
            should_apply = True
        elif ans_lower in ("", "n"):
            should_apply = False
        else:
            nums = re.findall(r"\d+", ans)
            if nums:
                skip_indices = {int(n) for n in nums if 1 <= int(n) <= len(planned_writes)}
                should_apply = True

        if should_apply:
            applied_count = 0
            for idx, (fpath, new_title, new_artist, new_genre, year_to_write, merged_group, merged_comment) in enumerate(planned_writes, start=1):
                if idx in skip_indices:
                    print(f"  [スキップ] [{idx}] {fpath.name}")
                    continue
                write_audio_meta(fpath, new_title, new_artist, new_genre, year_to_write, merged_group, merged_comment)
                applied_count += 1
            print(f"\n✅ {applied_count}曲の本番反映が完了しました！（スキップ: {len(skip_indices)}曲）そのまま iTunes に入れられます。")
        else:
            print("\n今回はファイルを書き換えずに終了しました（tag_log.csv は残っています）。")


if __name__ == "__main__":
    main()
