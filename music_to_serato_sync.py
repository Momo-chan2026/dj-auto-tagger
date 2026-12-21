#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DJ Tomomy - ミュージック(iTunes)のタグを Serato DJ Pro が読める形で音源ファイルへ同期するツール

- macOS の「ミュージック」で Grouping / Comment / Genre を変更すると、MP3 には
  GRP1（Grouping）・言語違いの COMM・ID3v2.4 などで書き込まれることがある。
- Serato DJ Pro は MP3 / AIFF の Grouping を TIT1、Comment を COMM(lang='eng', desc='')、
  Genre を TCON（ID3v2.3）から読むため、ミュージックでの変更が反映されないことがある。
- このツールは、ミュージックで選択中の曲（未選択なら直近 --hours 時間以内に更新された曲）の
  Grouping / Comment / Genre を読み出し、音源ファイルのタグを Serato が読める形に揃える。
  - MP3 / AIFF: TIT1 / GRP1 / COMM(lang='eng', desc='') / TCON を ID3v2.3 で書き込む
  - M4A / AAC: ©grp / ©cmt / ©gen を書き込む
  - Grouping / Comment / Genre が空の場合は、ファイル側の該当タグを削除する
  - すでに一致している曲は書き込みをスキップする
- 書き込む前に一覧を表示し、y + Enter で確認してから書き込む（confirm_prompt 共通）

Python 3.9 互換。
"""

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import confirm_prompt

try:
    from mutagen.id3 import ID3, TIT1, TCON, COMM, GRP1, ID3NoHeaderError
    from mutagen.mp4 import MP4
    from mutagen.aiff import AIFF
except ImportError:
    print("エラー: mutagen がインストールされていません。先に 1_install_tools.command を実行してください。")
    sys.exit(1)

FIELD_SEP = "\x1f"
ROW_SEP = "\x1e"

DEFAULT_HOURS = 24

# 対応する音声形式
ID3_EXTS = {".mp3", ".aiff", ".aif"}
MP4_EXTS = {".m4a", ".aac"}
SUPPORTED_EXTS = ID3_EXTS | MP4_EXTS

# M4A / AAC のタグキー
MP4_GROUPING_KEY = "\xa9grp"
MP4_COMMENT_KEY = "\xa9cmt"
MP4_GENRE_KEY = "\xa9gen"


# ---------------------------------------------------------------------------
# AppleScript（osascript）まわり
# ---------------------------------------------------------------------------

def detect_music_app() -> Optional[str]:
    """「ミュージック」(Music) か、古い環境の「iTunes」アプリ名を返す。"""
    try:
        for app_name in ("Music", "iTunes"):
            res = subprocess.run(
                ["osascript", "-e", 'id of application "%s"' % app_name],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            if res.returncode == 0 and res.stdout.strip():
                return app_name
    except FileNotFoundError:
        raise RuntimeError("osascript が見つかりません。macOS のターミナルで実行してください。")
    except subprocess.TimeoutExpired:
        pass
    return None


def _number_label(value: float) -> str:
    """24.0 → '24'、1.5 → '1.5' のように AppleScript・表示用の数値文字列を作る。"""
    f = float(value)
    if f == int(f):
        return str(int(f))
    return ("%f" % f).rstrip("0").rstrip(".")


def _build_track_rows_script(app_name: str) -> str:
    """選択中の曲・更新された曲それぞれの読み出しに使う、1曲ずつ安全に読む繰り返し部分。"""
    return '''        set outRows to {}
        if (count of targetTracks) > 0 then
            repeat with t in targetTracks
                try
                    set pid to ""
                    set tName to ""
                    set tArtist to ""
                    set tGenre to ""
                    set tGroup to ""
                    set tComment to ""
                    set tPath to ""
                    try
                        set pid to (persistent ID of t) as string
                    end try
                    try
                        set v to name of t
                        if v is not missing value then set tName to v as string
                    end try
                    try
                        set v to artist of t
                        if v is not missing value then set tArtist to v as string
                    end try
                    try
                        set v to genre of t
                        if v is not missing value then set tGenre to v as string
                    end try
                    try
                        set v to grouping of t
                        if v is not missing value then set tGroup to v as string
                    end try
                    try
                        set v to comment of t
                        if v is not missing value then set tComment to v as string
                    end try
                    try
                        set loc to location of t
                        if loc is not missing value then set tPath to POSIX path of loc
                    end try
                    if pid is not "" then
                        set end of outRows to (pid & (character id 31) & tName & (character id 31) & tArtist & (character id 31) & tGenre & (character id 31) & tGroup & (character id 31) & tComment & (character id 31) & tPath)
                    end if
                end try
            end repeat
        end if'''


def _build_output_tail() -> str:
    return '''set AppleScript's text item delimiters to (character id 30)
set outText to outRows as text
set AppleScript's text item delimiters to ""
return outText'''


def build_selection_fetch_script(app_name: str) -> str:
    """ミュージックで選択中の曲の情報（persistent ID / 曲名 / アーティスト / Genre / Grouping / Comment / パス）を読み出す AppleScript。"""
    return '''with timeout of 300 seconds
    tell application "%(app)s"
        set targetTracks to {}
        try
            set targetTracks to selection
        end try
%(rows)s
    end tell
end timeout
%(tail)s''' % {
        "app": app_name,
        "rows": _build_track_rows_script(app_name),
        "tail": _build_output_tail(),
    }


def build_recent_fetch_script(app_name: str, hours: float = DEFAULT_HOURS) -> str:
    """直近 hours 時間以内に更新された（modification date が新しい）曲を読み出す AppleScript。"""
    return '''with timeout of 300 seconds
    tell application "%(app)s"
        set cutoff to (current date) - (%(hours)s * 3600)
        set targetTracks to (every track of library playlist 1 whose modification date is greater than cutoff)
%(rows)s
    end tell
end timeout
%(tail)s''' % {
        "app": app_name,
        "hours": _number_label(hours),
        "rows": _build_track_rows_script(app_name),
        "tail": _build_output_tail(),
    }


def run_osascript(script: str, timeout: int = 120) -> str:
    proc = subprocess.run(
        ["osascript", "-e", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "osascript がエラーで終了しました")
    return proc.stdout


def _is_permission_error(err: str) -> bool:
    return (
        "-1743" in err
        or "Not authorized" in err
        or "許可されていない" in err
        or "not allowed" in err.lower()
    )


def _friendly_music_error(err: str, app_name: str) -> str:
    if _is_permission_error(err):
        return (
            "「%s」を操作する許可がありません。\n"
            "システム設定 → プライバシーとセキュリティ → オートメーション を開き、"
            "「ターミナル」に「%s」の許可を与えてから、もう一度実行してください。\n（詳細: %s）"
            % (app_name, app_name, err)
        )
    return err


def parse_tracks_output(text: str) -> List[Dict[str, str]]:
    """AppleScript の出力（FIELD_SEP区切り・ROW_SEP区切り）を曲リストに変換する。

    各要素: pid / name / artist / genre / grouping / comment / path
    （path が空の曲はクラウドのみ等でローカルファイルがない曲）
    """
    tracks: List[Dict[str, str]] = []
    for row in (text or "").split(ROW_SEP):
        if not row:
            continue
        parts = row.split(FIELD_SEP)
        if len(parts) < 7:
            continue
        pid = parts[0].strip()
        if not pid:
            continue
        # コメントに区切り文字が混ざっていても落ちないよう、末尾はパスとして扱う
        comment = FIELD_SEP.join(parts[5:-1]).strip()
        path = parts[-1].strip()
        tracks.append({
            "pid": pid,
            "name": parts[1].strip(),
            "artist": parts[2].strip(),
            "genre": parts[3].strip(),
            "grouping": parts[4].strip(),
            "comment": comment,
            "path": path,
        })
    return tracks


def fetch_target_tracks(
    app_name: str,
    hours: float,
    runner: Callable[..., str] = run_osascript,
) -> Tuple[List[Dict[str, str]], str]:
    """対象曲を読み出す。まずミュージックで選択中の曲、空なら直近 hours 時間に更新された曲。

    戻り値: (曲リスト, "selection" または "recent")
    """
    try:
        out = runner(build_selection_fetch_script(app_name), timeout=330)
    except subprocess.TimeoutExpired:
        raise RuntimeError("ミュージックの選択中の曲の読み込みがタイムアウトしました（時間をおいて再実行してください）。")
    except RuntimeError as e:
        err = str(e)
        if _is_permission_error(err):
            raise RuntimeError(_friendly_music_error(err, app_name))
        # ウィンドウが開いていない等で選択を取れないときは、直近の更新曲へフォールバックする
        out = ""

    tracks = parse_tracks_output(out)
    if tracks:
        return tracks, "selection"

    try:
        out = runner(build_recent_fetch_script(app_name, hours), timeout=330)
    except subprocess.TimeoutExpired:
        raise RuntimeError("ミュージックのライブラリの読み込みがタイムアウトしました（時間をおいて再実行してください）。")
    except RuntimeError as e:
        raise RuntimeError(_friendly_music_error(str(e), app_name))
    return parse_tracks_output(out), "recent"


# ---------------------------------------------------------------------------
# ファイルのタグ読み出し・書き込み（mutagen）
# ---------------------------------------------------------------------------

def _frame_text(frame: Any) -> str:
    text = getattr(frame, "text", None) or []
    if not text:
        return ""
    return str(text[0])


def _id3_current(tags: Any) -> Dict[str, str]:
    """ID3 タグの現在値（Grouping=TIT1 / Comment=COMM(lang='eng', desc='') / Genre=TCON）を返す。"""
    if tags is None:
        return {"grouping": "", "comment": "", "genre": ""}
    tit1 = tags.getall("TIT1")
    tcon = tags.getall("TCON")
    comment = ""
    for frame in tags.getall("COMM"):
        if getattr(frame, "lang", "") == "eng" and getattr(frame, "desc", "") == "":
            comment = _frame_text(frame)
            break
    return {
        "grouping": _frame_text(tit1[0]) if tit1 else "",
        "comment": comment,
        "genre": _frame_text(tcon[0]) if tcon else "",
    }


def _id3_needs_write(tags: Any, new_vals: Dict[str, str]) -> bool:
    """ファイルを Serato が読める状態に揃えるために書き込みが必要かを判定する。"""
    grouping = new_vals.get("grouping") or ""
    comment = new_vals.get("comment") or ""
    genre = new_vals.get("genre") or ""
    if tags is None:
        return bool(grouping or comment or genre)
    if tuple(getattr(tags, "version", (2, 3, 0))) != (2, 3, 0):
        return True
    for key, val in (("TIT1", grouping), ("GRP1", grouping), ("TCON", genre)):
        frames = tags.getall(key)
        if val:
            if len(frames) != 1 or _frame_text(frames[0]) != val:
                return True
        elif frames:
            return True
    comms = tags.getall("COMM")
    if comment:
        if len(comms) != 1:
            return True
        frame = comms[0]
        if (
            getattr(frame, "lang", "") != "eng"
            or getattr(frame, "desc", "") != ""
            or _frame_text(frame) != comment
        ):
            return True
    elif comms:
        return True
    return False


def _mp4_text(tags: Any, key: str) -> str:
    if tags is None:
        return ""
    vals = tags.get(key) or []
    if not vals:
        return ""
    return str(vals[0])


def _mp4_current(tags: Any) -> Dict[str, str]:
    return {
        "grouping": _mp4_text(tags, MP4_GROUPING_KEY),
        "comment": _mp4_text(tags, MP4_COMMENT_KEY),
        "genre": _mp4_text(tags, MP4_GENRE_KEY),
    }


def _mp4_needs_write(tags: Any, new_vals: Dict[str, str]) -> bool:
    for field, key in (
        ("grouping", MP4_GROUPING_KEY),
        ("comment", MP4_COMMENT_KEY),
        ("genre", MP4_GENRE_KEY),
    ):
        val = new_vals.get(field) or ""
        existing = tags.get(key) if tags is not None else None
        existing = [str(v) for v in (existing or [])]
        expected = [val] if val else []
        if existing != expected:
            return True
    return False


def _write_id3_tags(tags: Any, grouping: str, comment: str, genre: str) -> None:
    """ID3 タグを Serato が読む形式（ID3v2.3・UTF-16）に揃える。"""
    # Grouping: Serato が読む TIT1 と、ミュージックが書き込む GRP1 の両方を揃える
    tags.delall("TIT1")
    tags.delall("GRP1")
    if grouping:
        tags.add(TIT1(encoding=1, text=[grouping]))
        tags.add(GRP1(encoding=1, text=[grouping]))

    # Comment: 言語違い・説明違いの COMM を整理し、Serato が読む eng / desc="" だけにする
    tags.delall("COMM")
    if comment:
        tags.add(COMM(encoding=1, lang="eng", desc="", text=[comment]))

    # Genre: クリアして TCON を1つだけ書く
    tags.delall("TCON")
    if genre:
        tags.add(TCON(encoding=1, text=[genre]))


def _write_mp4_tags(tags: Any, grouping: str, comment: str, genre: str) -> None:
    for key, val in (
        (MP4_GROUPING_KEY, grouping),
        (MP4_COMMENT_KEY, comment),
        (MP4_GENRE_KEY, genre),
    ):
        if val:
            tags[key] = [val]
        elif key in tags:
            del tags[key]


def read_file_tags(path: Path) -> Dict[str, str]:
    """ファイルに現在入っている Grouping / Comment / Genre の値を返す。"""
    path = Path(path)
    ext = path.suffix.lower()
    if ext not in SUPPORTED_EXTS:
        raise ValueError("対応していない音声形式です: %s" % (ext or "(拡張子なし)"))
    if ext == ".mp3":
        try:
            tags = ID3(str(path))
        except ID3NoHeaderError:
            tags = None
        return _id3_current(tags)
    if ext in (".aiff", ".aif"):
        audio = AIFF(str(path))
        return _id3_current(audio.tags)
    audio = MP4(str(path))
    return _mp4_current(audio.tags)


def write_file_tags(path: Path, grouping: str, comment: str, genre: str) -> None:
    """ミュージックの Grouping / Comment / Genre を、Serato が読める形でファイルへ書き込む。"""
    path = Path(path)
    ext = path.suffix.lower()
    grouping = grouping or ""
    comment = comment or ""
    genre = genre or ""

    if ext == ".mp3":
        try:
            tags = ID3(str(path))
        except ID3NoHeaderError:
            tags = ID3()
        _write_id3_tags(tags, grouping, comment, genre)
        # ID3v2.3 で保存（Serato が安定して読む形式）。古い ID3v1 は削除
        tags.save(str(path), v1=0, v2_version=3)
    elif ext in (".aiff", ".aif"):
        audio = AIFF(str(path))
        if audio.tags is None:
            audio.add_tags()
        _write_id3_tags(audio.tags, grouping, comment, genre)
        # AIFF の ID3 チャンクも ID3v2.3 で保存
        audio.save(v2_version=3)
    elif ext in (".m4a", ".aac"):
        audio = MP4(str(path))
        if audio.tags is None:
            audio.add_tags()
        _write_mp4_tags(audio.tags, grouping, comment, genre)
        audio.save()
    else:
        raise ValueError("対応していない音声形式です: %s" % (ext or "(拡張子なし)"))


def _inspect_audio_file(path: Path, new_vals: Dict[str, str]) -> Tuple[str, Dict[str, str], bool]:
    """(形式種別, 現在の値, 書き込みが必要か) を返す。"""
    ext = path.suffix.lower()
    if ext == ".mp3":
        try:
            tags = ID3(str(path))
        except ID3NoHeaderError:
            tags = None
        return "mp3", _id3_current(tags), _id3_needs_write(tags, new_vals)
    if ext in (".aiff", ".aif"):
        audio = AIFF(str(path))
        tags = audio.tags
        return "aiff", _id3_current(tags), _id3_needs_write(tags, new_vals)
    if ext in (".m4a", ".aac"):
        audio = MP4(str(path))
        tags = audio.tags
        return "mp4", _mp4_current(tags), _mp4_needs_write(tags, new_vals)
    raise ValueError("対応していない音声形式です: %s" % (ext or "(拡張子なし)"))


# ---------------------------------------------------------------------------
# 対象曲の判定（書き込みが必要か・スキップ理由）
# ---------------------------------------------------------------------------

def _track_label(track: Dict[str, Any]) -> str:
    artist = track.get("artist") or "?"
    name = track.get("name") or "?"
    return "%s - %s" % (artist, name)


def build_sync_plan(tracks: Sequence[Dict[str, str]]) -> Dict[str, Any]:
    """読み出した曲を調べ、書き込み対象・同期済み・スキップ（理由別）に分類する。"""
    candidates: List[Dict[str, Any]] = []
    in_sync: List[Dict[str, Any]] = []
    skipped: Dict[str, List[Dict[str, Any]]] = {
        "no_path": [],
        "missing": [],
        "unsupported": [],
        "unreadable": [],
    }

    for track in tracks:
        path_str = (track.get("path") or "").strip()
        if not path_str:
            # クラウドのみ等でローカルファイルがない曲
            skipped["no_path"].append(dict(track))
            continue

        path = Path(path_str)
        ext = path.suffix.lower()
        new_vals = {
            "grouping": track.get("grouping") or "",
            "comment": track.get("comment") or "",
            "genre": track.get("genre") or "",
        }

        if ext not in SUPPORTED_EXTS:
            item = dict(track)
            item["reason"] = ext or "(拡張子なし)"
            skipped["unsupported"].append(item)
            continue

        if not path.is_file():
            skipped["missing"].append(dict(track))
            continue

        try:
            kind, current, needs_write = _inspect_audio_file(path, new_vals)
        except Exception as e:  # 壊れたファイル・MP4でないAACなど
            item = dict(track)
            item["reason"] = str(e)
            skipped["unreadable"].append(item)
            continue

        entry = dict(track)
        entry["path"] = str(path)
        entry["kind"] = kind
        entry["current"] = current
        entry["new"] = new_vals
        entry["needs_write"] = needs_write
        if needs_write:
            candidates.append(entry)
        else:
            in_sync.append(entry)

    return {
        "candidates": candidates,
        "in_sync": in_sync,
        "skipped": skipped,
    }


def _display_value(val: str) -> str:
    return val if val else "(空)"


def format_preview_line(label: str, new_val: str, old_val: str) -> str:
    """書き込む値の表示（変更があれば現在の値も添える）。"""
    if new_val == old_val:
        return "      %s: %s（変更なし）" % (label, _display_value(new_val))
    return "      %s: %s（現在: %s）" % (label, _display_value(new_val), _display_value(old_val))


def print_skipped_notices(skipped: Dict[str, List[Dict[str, Any]]]) -> None:
    for item in skipped.get("unsupported", []):
        ext = str(item.get("reason") or "")
        path = item.get("path") or ""
        if ext.lower() == ".wav":
            print("  ⚠ [スキップ] %s: WAVファイルにはタグを書き込めないため対象外です（%s）" % (_track_label(item), path))
        else:
            print("  ⚠ [スキップ] %s: 対応していない形式（%s）のため対象外です（%s）" % (_track_label(item), ext, path))
    for item in skipped.get("missing", []):
        print("  ⚠ [スキップ] %s: ファイルが見つかりません（%s）" % (_track_label(item), item.get("path") or ""))
    for item in skipped.get("unreadable", []):
        print("  ⚠ [スキップ] %s: ファイルを読み込めませんでした（%s）（%s）" % (
            _track_label(item), item.get("reason") or "", item.get("path") or ""))
    no_path = skipped.get("no_path", [])
    if no_path:
        print("  （ローカルファイルがないためスキップ: %d曲）" % len(no_path))


def apply_candidates(
    candidates: Sequence[Dict[str, Any]],
    skip_indices: Set[int],
) -> Tuple[int, int, int]:
    """候補の曲をファイルへ書き込む。戻り値は (書き込んだ曲数, 番号指定でスキップした曲数, 失敗した曲数)。"""
    applied = 0
    skipped = 0
    failed = 0
    for num, entry in enumerate(candidates, start=1):
        label = _track_label(entry)
        path = Path(entry["path"])
        if num in skip_indices:
            print("  [スキップ] [%d] %s" % (num, label))
            skipped += 1
            continue
        try:
            new_vals = entry["new"]
            write_file_tags(
                path,
                new_vals.get("grouping") or "",
                new_vals.get("comment") or "",
                new_vals.get("genre") or "",
            )
            applied += 1
            print("  ✓ [%d] %s（%s）" % (num, label, path.name))
        except Exception as e:
            failed += 1
            print("  ⚠ [%d] %s: 書き込みに失敗しました（%s）" % (num, label, e))
    return applied, skipped, failed


# ---------------------------------------------------------------------------
# メイン
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="ミュージック(iTunes)の Grouping / Comment / Genre を、Serato DJ Pro が読める形で音源ファイルへ同期する"
    )
    parser.add_argument(
        "--hours",
        type=float,
        default=DEFAULT_HOURS,
        metavar="HOURS",
        help="ミュージックで曲を選択していないとき、直近この時間以内に更新された曲を対象にする（既定: 24）",
    )
    parser.add_argument("--dry-run", action="store_true", help="対象の表示だけをして、ファイルへの書き込みは行わない")
    parser.add_argument(
        "--confirm-timeout",
        type=int,
        default=confirm_prompt.DEFAULT_TIMEOUT_MINUTES,
        metavar="MINUTES",
        help="確認画面で入力がないまま自動終了するまでの分数 (既定: 30 / 0 でタイムアウトなし)",
    )
    args = parser.parse_args()

    if args.hours <= 0:
        parser.error("--hours は 0 より大きい数値（時間）で指定してください")
    if args.confirm_timeout < 0:
        parser.error("--confirm-timeout は 0 以上の整数（分）で指定してください")

    try:
        app_name = detect_music_app()
    except RuntimeError as e:
        print("エラー: %s" % e)
        return 1
    if not app_name:
        print("エラー: 「ミュージック」または「iTunes」アプリが見つかりませんでした。")
        return 1

    print("🎵 ミュージックのタグ（Grouping / Comment / Genre）を、Serato DJ Pro が読める形で音源ファイルに同期します。")
    try:
        tracks, source = fetch_target_tracks(app_name, args.hours)
    except RuntimeError as e:
        print("エラー: %s" % e)
        return 1

    if source == "selection":
        print("🎯 %s で選択中の曲: %d曲" % (app_name, len(tracks)))
    else:
        print("🎯 %s で選択中の曲がなかったため、直近 %s 時間以内に更新された曲を対象にします: %d曲"
              % (app_name, _number_label(args.hours), len(tracks)))

    if not tracks:
        print("\n対象の曲が見つかりませんでした。")
        print("ミュージックで反映したい曲を選択するか、`--hours 48` のように期間を広げて再実行してください。")
        return 0

    plan = build_sync_plan(tracks)
    candidates = plan["candidates"]
    in_sync = plan["in_sync"]
    skipped = plan["skipped"]

    print("\n=== 確認結果 ===")
    print("  🎯 書き込みが必要: %d曲" % len(candidates))
    print("  ✔ すでにSerato向けタグと一致: %d曲" % len(in_sync))
    if skipped.get("unsupported"):
        print("  ・対応していない形式: %d曲" % len(skipped["unsupported"]))
    if skipped.get("missing"):
        print("  ・ファイルが見つからない: %d曲" % len(skipped["missing"]))
    if skipped.get("unreadable"):
        print("  ・読み込めないファイル: %d曲" % len(skipped["unreadable"]))
    if skipped.get("no_path"):
        print("  ・ローカルファイルなし: %d曲" % len(skipped["no_path"]))
    if any(skipped.values()):
        print("")
        print_skipped_notices(skipped)

    if not candidates:
        print("\n書き込みが必要な曲はありませんでした。ファイルのタグはすでに最新の状態です。")
        return 0

    print("\n=== ファイルに書き込むタグ ===")
    for num, entry in enumerate(candidates, start=1):
        new_vals = entry["new"]
        current = entry["current"]
        print("  [%d] %s" % (num, _track_label(entry)))
        print("      ファイル: %s" % entry["path"])
        print(format_preview_line("Genre  ", new_vals.get("genre") or "", current.get("genre") or ""))
        print(format_preview_line("Group  ", new_vals.get("grouping") or "", current.get("grouping") or ""))
        print(format_preview_line("Comment", new_vals.get("comment") or "", current.get("comment") or ""))

    if args.dry_run:
        print("\nDRY-RUN のため、ファイルへの書き込みは行わずに終了します。")
        return 0

    timeout_note = confirm_prompt.timeout_note(args.confirm_timeout)
    print("\n=== ファイルへの反映確認 ===")
    print("・このまま全部反映する → y + Enter")
    print("・一部の曲をスキップして残りを反映する → スキップしたい番号を入力（例: 3 または 3, 7）")
    print("・今回は反映せず終了する → n + Enter%s" % timeout_note)
    ans = confirm_prompt.ask_confirmation("入力してください: ", timeout_minutes=args.confirm_timeout)

    if ans is confirm_prompt.TIMED_OUT:
        print(confirm_prompt.timeout_message(
            args.confirm_timeout,
            "⏱️ {minutes}分間入力がなかったため、今回はファイルを書き換えずに終了しました。",
        ))
        return 0
    if ans is confirm_prompt.END_OF_INPUT:
        print("今回はファイルを書き換えずに終了しました。")
        return 0

    should_apply, skip_indices = confirm_prompt.parse_confirmation(ans, len(candidates))
    if not should_apply:
        print("今回はファイルを書き換えずに終了しました。")
        return 0

    print("\nファイルへ書き込んでいます...")
    applied, skipped_count, failed = apply_candidates(candidates, skip_indices)
    print("\n✅ 完了！ %d曲 のタグを Serato 向けに書き込みました（スキップ: %d曲 / 失敗: %d曲）"
          % (applied, skipped_count, failed))
    if applied > 0:
        print("完了後、Seratoで対象の曲を選んで 右クリック → `Re-scan File Information`（またはSeratoを再起動）を押すと反映されます！")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\n中断しました。")
        sys.exit(130)
