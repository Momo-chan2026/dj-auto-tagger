#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pickleの毎朝のDJトレンド配信で紹介された曲を判定する共通ヘルパー（Python 3.9対応）。

`pickle_trend_tracks.json`（title / artist / date / url の配列）と、曲のタイトル・アーティストを
表記ゆれを吸収して照合し、一致した曲の Grouping に `#SNSTrend` を付けるために使う。

- dj_tagger.py（新しくタグ付けする曲）と itunes_snstrend_tagger.py（ミュージック内の既存曲）の両方から使う
- 照合は「正規化した曲名 ＋ 正規化した主アーティスト」で行う
  - 小文字化・アクセント除去・記号除去・連続スペース除去
  - feat./ft.／Remix／Edit／Radio Edit／Intro／Dirty／Clean などの括弧書きや末尾表記を除去
    （例: "Flower In A Hurricane (feat. Tame Impala, SZA)" → "flower in a hurricane"）
  - 括弧書きをすべて外した「ゆるい曲名」でも照合する（例: "Suzuki (from GTAVI: The Album)" → "suzuki"）
"""

import json
import re
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SNSTREND_TAG = "#SNSTrend"
TREND_TRACKS_PATH = Path(__file__).parent / "pickle_trend_tracks.json"

# feat./ft.・Remix・Edit・Radio Edit・Intro・Dirty・Clean などを含む括弧書き（丸括弧・角括弧）
_NOISE_WORDS = (
    r"(?:feat\.?|ft\.?|featuring|remix|rmx|edit|intro|outro|dirty|clean|explicit|"
    r"version|remaster(?:ed)?|bootleg|redrum|transition|extended|acapella|instrumental|"
    r"short\s*edit|quick\s*hit|radio\s*edit|mix)"
)
NOISE_BRACKET_RE = re.compile(
    r"[\(\[]\s*[^()\[\]]*" + _NOISE_WORDS + r"[^()\[\]]*[\)\]]",
    re.IGNORECASE,
)
BRACKET_RE = re.compile(r"[\(\[]\s*[^()\[\]]*\s*[\)\]]")
FEAT_TAIL_RE = re.compile(r"\s+(?:feat\.?|ft\.?|featuring)\s+.*$", re.IGNORECASE)
SUFFIX_NOISE_RE = re.compile(
    r"\s*[-–—]\s*(?:remix|rmx|edit|radio\s*edit|intro|outro|dirty|clean|explicit|"
    r"version|remaster(?:ed)?|bootleg|extended|short\s*edit|quick\s*hit|mix)\s*$",
    re.IGNORECASE,
)
ARTIST_SPLIT_RE = re.compile(
    r"\s*(?:,|&|;|/|\s+x\s+|\bfeat\.?\s|\bft\.?\s|\bfeaturing\s)\s*",
    re.IGNORECASE,
)


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    out = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    for src, dst in (
        ("ø", "o"), ("Ø", "O"),
        ("ł", "l"), ("Ł", "L"),
        ("ß", "ss"),
        ("æ", "ae"), ("Æ", "AE"),
        ("œ", "oe"), ("Œ", "OE"),
    ):
        out = out.replace(src, dst)
    return out


def _to_alnum_words(text: str) -> str:
    """英数字以外（記号・句読点）をスペースにして、連続スペースを1つにまとめる。"""
    chars = []
    for ch in text:
        if ch.isalnum():
            chars.append(ch)
        else:
            chars.append(" ")
    return re.sub(r"\s+", " ", "".join(chars)).strip()


def _base_text(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "")
    s = _strip_accents(s).lower()
    s = s.replace("’", "'").replace("‘", "'").replace("`", "'")
    # アポストロフィは単語の一部として詰める（Shotta's → shottas）
    s = s.replace("'", "")
    return s


def _remove_noise_brackets(s: str) -> str:
    for _ in range(4):
        new_s = NOISE_BRACKET_RE.sub(" ", s)
        if new_s == s:
            break
        s = new_s
    return s


def _remove_suffix_noise(s: str) -> str:
    for _ in range(4):
        new_s = SUFFIX_NOISE_RE.sub("", s)
        if new_s == s:
            break
        s = new_s
    return s


def normalize_title(title: str) -> str:
    """曲名を照合用に正規化する（feat./Remix等のノイズ括弧だけを外す）。"""
    s = _base_text(title)
    s = _remove_noise_brackets(s)
    s = FEAT_TAIL_RE.sub("", s)
    s = _remove_suffix_noise(s)
    s = s.replace("&", " and ")
    return _to_alnum_words(s)


def normalize_title_loose(title: str) -> str:
    """括弧書きをすべて外した、ゆるい曲名（"Suzuki (from ...)" → "suzuki"）。"""
    s = _base_text(title)
    s = BRACKET_RE.sub(" ", s)
    s = FEAT_TAIL_RE.sub("", s)
    s = _remove_suffix_noise(s)
    s = s.replace("&", " and ")
    return _to_alnum_words(s)


def primary_artist(artist: str) -> str:
    """アーティスト表記から主アーティスト（先頭の1組）を取り出して正規化する。"""
    s = _base_text(artist)
    s = BRACKET_RE.sub(" ", s)  # "SOLTO (FR)" のような補足を外す
    parts = ARTIST_SPLIT_RE.split(s)
    for part in parts:
        norm = _to_alnum_words(part)
        if norm:
            return norm
    return ""


def _compact(text: str) -> str:
    """曲名のスペース表記ゆれ（Van Cleef / Vancleef、GTA VI / GTAVI 等）を吸収する。"""
    return text.replace(" ", "")


def title_artist_keys(title: str, artist: str) -> List[Tuple[str, str]]:
    """曲名・アーティストから照合キー（正規化曲名, 主アーティスト）の候補を作る。"""
    pa = primary_artist(artist)
    if not pa or not title:
        return []
    keys: List[Tuple[str, str]] = []
    nt = normalize_title(title)
    if nt:
        keys.append((_compact(nt), pa))
    lt = normalize_title_loose(title)
    if lt:
        lc = _compact(lt)
        if not keys or keys[0][0] != lc:
            keys.append((lc, pa))
    return keys


def has_snstrend_tag(grouping: str) -> bool:
    """Grouping にすでに #SNSTrend が入っているか（大文字小文字は区別しない）。"""
    for item in (grouping or "").split(","):
        if item.strip().lower() == SNSTREND_TAG.lower():
            return True
    return False


def ensure_grouping_tag(grouping: str, tag: str = SNSTREND_TAG) -> str:
    """既存の Grouping を消さず・重複させずに tag を末尾へ追記する。"""
    parts: List[str] = []
    seen = set()
    for raw in (grouping or "").split(","):
        item = raw.strip()
        if not item:
            continue
        low = item.lower()
        if low in seen:
            continue
        seen.add(low)
        parts.append(item)
    if tag.lower() not in seen:
        parts.append(tag)
    return ", ".join(parts)


def ensure_snstrend_tag(grouping: str) -> str:
    return ensure_grouping_tag(grouping, SNSTREND_TAG)


def load_trend_tracks(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    p = Path(path) if path is not None else TREND_TRACKS_PATH
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return []
    if not isinstance(data, list):
        return []
    return [t for t in data if isinstance(t, dict)]


class TrendMatcher:
    """pickle_trend_tracks.json の曲と照合するためのクラス。"""

    def __init__(self, tracks: Sequence[Dict[str, Any]]):
        self.tracks: List[Dict[str, Any]] = [t for t in tracks if isinstance(t, dict)]
        self._index: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for track in self.tracks:
            title = str(track.get("title") or "")
            artist = str(track.get("artist") or "")
            for key in title_artist_keys(title, artist):
                # 先に登録された曲（古い配信）を優先する
                self._index.setdefault(key, track)

    def __len__(self) -> int:
        return len(self.tracks)

    def match(self, title: str, artist: str, filename: str = "") -> Optional[Dict[str, Any]]:
        """曲のタイトル・アーティスト（必要ならファイル名）に一致する配信曲を返す。"""
        pa = primary_artist(artist or "")
        if not pa:
            return None
        candidates = []
        if title:
            candidates.append(title)
        if filename:
            stem = Path(filename).stem
            if stem:
                candidates.append(stem)
        for cand in candidates:
            for key in title_artist_keys(cand, artist or ""):
                hit = self._index.get(key)
                if hit is not None:
                    return hit
        return None


def load_trend_matcher(path: Optional[Path] = None) -> TrendMatcher:
    return TrendMatcher(load_trend_tracks(path))
