#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DJ Tomomy - ミュージック(iTunes)のリンク切れ曲（!マークの曲・ファイルが見つからない曲）を自動でピックアップするツール

- macOS の「ミュージック」(または「iTunes」) のライブラリ全曲を、500曲ずつのチャンクに分けて
  AppleScript で読み出す（1曲ずつ全曲を繰り返すとタイムアウトするため、一括取得＋小分けフォールバック）
- 次の2種類を「リンク切れ」として検出する:
  - 場所なし/クラウド: location が missing value（Music に保存先の情報がない曲。
    Apple Music のストリーミング曲など、もともとファイルを持たない曲も含まれる）
  - ファイル実体なし: location はあるが、その場所にファイルが存在しない曲
    （Music で「!」が付く前の隠れリンク切れも含む）
- 検出した曲を確認画面（y / n・confirm_prompt 共通・30分タイムアウト）のあとで、
  ミュージックの専用プレイリスト「⚠️ リンク切れチェック」にまとめる
  （プレイリストの中身は毎回作り直す。曲のファイルやライブラリからの削除は行わない）
- 削除してよいかどうかは、ユーザーがプレイリストの中身を確認して判断する

Python 3.9 互換。
"""

import argparse
import os
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import confirm_prompt

DEFAULT_PLAYLIST_NAME = "⚠️ リンク切れチェック"

# 1回のAppleScriptで読み出す曲数（大きすぎるとタイムアウトするため500曲ずつ）
CHUNK_SIZE = 500
# チャンクが失敗したときに小分けで読み直す単位（だめならさらに1曲ずつ）
FALLBACK_SPLIT_SIZE = 50

# AppleScript内のタイムアウト（秒）
COUNT_APPLE_TIMEOUT = 120
CHUNK_APPLE_TIMEOUT = 300
SINGLE_APPLE_TIMEOUT = 60
PLAYLIST_APPLE_TIMEOUT = 120
PLAYLIST_ADD_APPLE_TIMEOUT = 300

# プレイリストへ曲を追加するときの1回あたりの曲数
PLAYLIST_BATCH_SIZE = 50

# 画面に並べるプレビュー行の上限
PREVIEW_LIMIT = 30

FIELD_SEP = "\x1f"
ROW_SEP = "\x1e"

STATUS_MISSING_LOCATION = "missing_location"
STATUS_FILE_NOT_FOUND = "file_not_found"
STATUS_LABELS = {
    STATUS_MISSING_LOCATION: "場所なし/クラウド",
    STATUS_FILE_NOT_FOUND: "ファイル実体なし",
}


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


def _escape_applescript_string(val: str) -> str:
    """AppleScript の文字列リテラル（"..."）の中に安全に入れられる形にする。"""
    return (
        str(val)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
    )


def build_count_script(app_name: str, timeout_seconds: int = COUNT_APPLE_TIMEOUT) -> str:
    """ライブラリの総曲数を取得する AppleScript。"""
    return '''with timeout of {timeout} seconds
    tell application "{app}"
        return (count of tracks of library playlist 1)
    end tell
end timeout'''.format(app=app_name, timeout=int(timeout_seconds))


def build_chunk_script(
    app_name: str,
    start: int,
    end: int,
    timeout_seconds: int = CHUNK_APPLE_TIMEOUT,
) -> str:
    """start〜end 曲目（1始まり・両端含む）の情報をまとめて読み出す AppleScript。

    1曲ずつ繰り返さず、persistent ID / 曲名 / アーティスト / location を
    それぞれ一括（リスト）で取得する。location が missing value の曲は空文字にする。
    """
    return '''with timeout of {timeout} seconds
    tell application "{app}"
        set pids to persistent ID of (tracks {start} thru {end} of library playlist 1)
        set tNames to name of (tracks {start} thru {end} of library playlist 1)
        set tArtists to artist of (tracks {start} thru {end} of library playlist 1)
        set tLocs to location of (tracks {start} thru {end} of library playlist 1)
    end tell
end timeout
set outRows to {{}}
set n to count of pids
repeat with k from 1 to n
    set pid to item k of pids
    if pid is missing value then set pid to ""
    set tName to item k of tNames
    if tName is missing value then set tName to ""
    set tArtist to item k of tArtists
    if tArtist is missing value then set tArtist to ""
    set tPath to ""
    try
        set tLoc to item k of tLocs
        if tLoc is not missing value then set tPath to POSIX path of tLoc
    end try
    set end of outRows to ((pid as string) & (character id 31) & (tName as string) & (character id 31) & (tArtist as string) & (character id 31) & tPath)
end repeat
set AppleScript's text item delimiters to (character id 30)
set outText to outRows as text
set AppleScript's text item delimiters to ""
return outText'''.format(app=app_name, start=int(start), end=int(end), timeout=int(timeout_seconds))


def build_single_track_script(
    app_name: str,
    index: int,
    timeout_seconds: int = SINGLE_APPLE_TIMEOUT,
) -> str:
    """1曲だけを try ... end try で安全に読み出す AppleScript（チャンク失敗時の最終フォールバック）。"""
    return '''with timeout of {timeout} seconds
    tell application "{app}"
        set t to track {index} of library playlist 1
        set pid to ""
        set tName to ""
        set tArtist to ""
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
            set loc to location of t
            if loc is not missing value then set tPath to POSIX path of loc
        end try
    end tell
end timeout
return (pid & (character id 31) & tName & (character id 31) & tArtist & (character id 31) & tPath)'''.format(
        app=app_name, index=int(index), timeout=int(timeout_seconds)
    )


def build_prepare_playlist_script(
    app_name: str,
    playlist_name: str,
    timeout_seconds: int = PLAYLIST_APPLE_TIMEOUT,
) -> str:
    """プレイリストを毎回作り直す AppleScript（同じ名前のプレイリストを削除して新しく作る）。

    プレイリストを削除するだけで、曲のファイルやライブラリの曲は削除しない。
    """
    return '''with timeout of {timeout} seconds
    tell application "{app}"
        set targetName to "{name}"
        try
            delete (every user playlist whose name is targetName)
        end try
        make new user playlist with properties {{name:targetName}}
    end tell
end timeout
return "ok"'''.format(
        app=app_name, name=_escape_applescript_string(playlist_name), timeout=int(timeout_seconds)
    )


def build_add_to_playlist_script(
    app_name: str,
    playlist_name: str,
    pids: Sequence[str],
    timeout_seconds: int = PLAYLIST_ADD_APPLE_TIMEOUT,
) -> str:
    """persistent ID のリストの曲を、指定したプレイリストへまとめて追加する AppleScript。

    戻り値: "追加できた曲数<FIELD_SEP>追加できなかった曲数"
    """
    pid_items = ", ".join('"%s"' % _escape_applescript_string(pid) for pid in pids)
    return '''with timeout of {timeout} seconds
    tell application "{app}"
        set targetPlaylist to user playlist "{name}"
        set pidList to {{{pids}}}
        set okCount to 0
        set failedList to {{}}
        repeat with p in pidList
            set pidStr to contents of p
            try
                set t to (first track of library playlist 1 whose persistent ID is pidStr)
                duplicate t to targetPlaylist
                set okCount to okCount + 1
            on error
                set end of failedList to pidStr
            end try
        end repeat
        set failCount to count of failedList
    end tell
end timeout
return ((okCount as string) & (character id 31) & (failCount as string))'''.format(
        app=app_name,
        name=_escape_applescript_string(playlist_name),
        pids=pid_items,
        timeout=int(timeout_seconds),
    )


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


# ---------------------------------------------------------------------------
# 出力のパース
# ---------------------------------------------------------------------------

def parse_count_output(text: str) -> int:
    """`count of tracks of library playlist 1` の出力を整数にする。"""
    body = (text or "").strip()
    if not body:
        raise ValueError("曲数の出力が空でした")
    first = body.splitlines()[0].strip()
    try:
        return int(first)
    except ValueError:
        raise ValueError("曲数を読み取れませんでした: %r" % first[:100])


def parse_chunk_output(text: str) -> List[Dict[str, str]]:
    """AppleScript の出力（FIELD_SEP区切り・ROW_SEP区切り）を曲リストに変換する。

    各要素: pid / name / artist / location
    （location が空の曲は、Music に保存先の場所情報がない曲）
    """
    tracks: List[Dict[str, str]] = []
    body = (text or "").replace("\r\n", "\n").rstrip("\r\n")
    if not body:
        return tracks
    for row in body.split(ROW_SEP):
        if row == "":
            continue
        parts = row.split(FIELD_SEP)
        if len(parts) < 4:
            continue
        pid = parts[0].strip()
        name = parts[1].strip()
        artist = parts[2].strip()
        location = FIELD_SEP.join(parts[3:])
        if not (pid or name or artist or location):
            continue
        tracks.append({
            "pid": pid,
            "name": name,
            "artist": artist,
            "location": location,
        })
    return tracks


def parse_add_playlist_output(text: str) -> Tuple[int, int]:
    """プレイリスト追加の AppleScript の出力（追加できた曲数<FIELD_SEP>失敗した曲数）を読む。"""
    body = (text or "").strip()
    parts = body.split(FIELD_SEP)
    if len(parts) < 2:
        raise ValueError("プレイリスト追加の結果を読み取れませんでした: %r" % body[:100])
    try:
        ok = int(parts[0].strip())
        failed = int(parts[1].strip())
    except ValueError:
        raise ValueError("プレイリスト追加の結果を読み取れませんでした: %r" % body[:100])
    return ok, failed


# ---------------------------------------------------------------------------
# ライブラリの読み出し（チャンク＋フォールバック）
# ---------------------------------------------------------------------------

def fetch_total_tracks(app_name: str, runner: Callable[..., str] = run_osascript) -> int:
    """ミュージックのライブラリの総曲数を取得する。"""
    try:
        out = runner(build_count_script(app_name), timeout=COUNT_APPLE_TIMEOUT + 30)
    except subprocess.TimeoutExpired:
        raise RuntimeError("ミュージックの曲数の取得がタイムアウトしました（時間をおいて再実行してください）。")
    except RuntimeError as e:
        raise RuntimeError(_friendly_music_error(str(e), app_name))
    try:
        return parse_count_output(out)
    except ValueError as e:
        raise RuntimeError(str(e))


def _fetch_chunk(
    app_name: str,
    start: int,
    end: int,
    runner: Callable[..., str],
) -> List[Dict[str, str]]:
    """1つのチャンク（start〜end 曲目）を一括で読み出す。"""
    out = runner(build_chunk_script(app_name, start, end), timeout=CHUNK_APPLE_TIMEOUT + 30)
    rows = parse_chunk_output(out)
    if not rows and end >= start:
        raise RuntimeError("ミュージックから曲を読み出せませんでした（%d〜%d）" % (start, end))
    return rows


def _fetch_single_safe(
    app_name: str,
    index: int,
    runner: Callable[..., str],
) -> Tuple[List[Dict[str, str]], List[Tuple[int, int]]]:
    """1曲だけを try 付きの AppleScript で読み出す。だめなら失敗範囲として記録する。"""
    try:
        out = runner(build_single_track_script(app_name, index), timeout=SINGLE_APPLE_TIMEOUT + 30)
        rows = parse_chunk_output(out)
    except subprocess.TimeoutExpired:
        return [], [(index, index)]
    except RuntimeError as e:
        err = str(e)
        if _is_permission_error(err):
            raise RuntimeError(_friendly_music_error(err, app_name))
        return [], [(index, index)]
    if not rows:
        return [], [(index, index)]
    return rows, []


def _fetch_single_each(
    app_name: str,
    start: int,
    end: int,
    runner: Callable[..., str],
) -> Tuple[List[Dict[str, str]], List[Tuple[int, int]]]:
    """start〜end を1曲ずつ順番に読み出す。"""
    tracks: List[Dict[str, str]] = []
    failed: List[Tuple[int, int]] = []
    for index in range(start, end + 1):
        rows, bad = _fetch_single_safe(app_name, index, runner)
        tracks.extend(rows)
        failed.extend(bad)
    return tracks, failed


def _fetch_range_fallback(
    app_name: str,
    start: int,
    end: int,
    runner: Callable[..., str],
) -> Tuple[List[Dict[str, str]], List[Tuple[int, int]]]:
    """大きい範囲が読めなかったとき、50曲ずつ → だめなら1曲ずつ（try付き）へフォールバックする。"""
    tracks: List[Dict[str, str]] = []
    failed: List[Tuple[int, int]] = []
    pos = start
    while pos <= end:
        sub_end = min(pos + FALLBACK_SPLIT_SIZE - 1, end)
        if pos == sub_end:
            rows, bad = _fetch_single_safe(app_name, pos, runner)
            tracks.extend(rows)
            failed.extend(bad)
        else:
            try:
                tracks.extend(_fetch_chunk(app_name, pos, sub_end, runner))
            except subprocess.TimeoutExpired:
                rows, bad = _fetch_single_each(app_name, pos, sub_end, runner)
                tracks.extend(rows)
                failed.extend(bad)
            except RuntimeError as e:
                err = str(e)
                if _is_permission_error(err):
                    raise RuntimeError(_friendly_music_error(err, app_name))
                rows, bad = _fetch_single_each(app_name, pos, sub_end, runner)
                tracks.extend(rows)
                failed.extend(bad)
        pos = sub_end + 1
    return tracks, failed


def _merge_ranges(ranges: Sequence[Tuple[int, int]]) -> List[Tuple[int, int]]:
    """連続・重複する失敗範囲をまとめる。"""
    if not ranges:
        return []
    ordered = sorted(ranges)
    merged = [[ordered[0][0], ordered[0][1]]]
    for start, end in ordered[1:]:
        if start <= merged[-1][1] + 1:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged]


def fetch_all_tracks(
    app_name: str,
    total: int,
    runner: Callable[..., str] = run_osascript,
    chunk_size: int = CHUNK_SIZE,
    progress: bool = True,
) -> Tuple[List[Dict[str, str]], List[Tuple[int, int]]]:
    """ライブラリ全曲を chunk_size 曲ずつ読み出す。

    チャンクがタイムアウト・失敗したときは小分け（50曲ずつ→1曲ずつ）にフォールバックし、
    1曲の変な曲で全体が止まらないようにする。
    戻り値: (読み出せた曲リスト, 読み取れなかった範囲（まとめたもの）)
    """
    if chunk_size < 1:
        chunk_size = CHUNK_SIZE
    tracks: List[Dict[str, str]] = []
    failed: List[Tuple[int, int]] = []
    start = 1
    while start <= total:
        end = min(start + chunk_size - 1, total)
        try:
            rows = _fetch_chunk(app_name, start, end, runner)
        except subprocess.TimeoutExpired:
            if progress:
                print("  （曲 %d〜%d の読み込みがタイムアウトしたため、小分けにして読み直します...）" % (start, end))
            rows, bad = _fetch_range_fallback(app_name, start, end, runner)
            tracks.extend(rows)
            failed.extend(bad)
        except RuntimeError as e:
            err = str(e)
            if _is_permission_error(err):
                raise RuntimeError(_friendly_music_error(err, app_name))
            if progress:
                print("  （曲 %d〜%d をまとめて読み込めなかったため、小分けにして読み直します...）" % (start, end))
            rows, bad = _fetch_range_fallback(app_name, start, end, runner)
            tracks.extend(rows)
            failed.extend(bad)
        else:
            tracks.extend(rows)
        if progress:
            print("  スキャン中... [%d/%d]" % (end, total))
        start = end + 1
    return tracks, _merge_ranges(failed)


# ---------------------------------------------------------------------------
# リンク切れ判定
# ---------------------------------------------------------------------------

def detect_missing_tracks(
    tracks: Sequence[Dict[str, Any]],
    path_exists: Optional[Callable[[str], bool]] = None,
) -> List[Dict[str, Any]]:
    """曲リストからリンク切れの曲を抽出する。

    - location が空: 場所なし/クラウド（STATUS_MISSING_LOCATION）
    - location はあるが、その場所にファイルがない: ファイル実体なし（STATUS_FILE_NOT_FOUND）
    戻り値の各要素は元の dict のコピーに status / status_label を加えたもの。
    """
    if path_exists is None:
        path_exists = os.path.exists
    missing: List[Dict[str, Any]] = []
    for track in tracks:
        location = (track.get("location") or "").strip("\r\n")
        status = None
        if not location.strip():
            status = STATUS_MISSING_LOCATION
        else:
            try:
                found = bool(path_exists(location))
            except OSError:
                found = False
            if not found:
                status = STATUS_FILE_NOT_FOUND
        if status is None:
            continue
        item = dict(track)
        item["status"] = status
        item["status_label"] = STATUS_LABELS[status]
        missing.append(item)
    return missing


def count_missing_by_status(missing: Sequence[Dict[str, Any]]) -> Dict[str, int]:
    """リンク切れの状態ごとの曲数を返す。"""
    counts = {
        STATUS_MISSING_LOCATION: 0,
        STATUS_FILE_NOT_FOUND: 0,
    }
    for item in missing:
        status = item.get("status")
        if status in counts:
            counts[status] += 1
    return counts


def track_label(track: Dict[str, Any]) -> str:
    artist = track.get("artist") or "?"
    name = track.get("name") or "?"
    return "%s - %s" % (artist, name)


# ---------------------------------------------------------------------------
# プレイリストの作成・曲の追加
# ---------------------------------------------------------------------------

def prepare_playlist(
    app_name: str,
    playlist_name: str,
    runner: Callable[..., str] = run_osascript,
) -> None:
    """プレイリストを用意する（同じ名前のプレイリストを削除して、空のプレイリストを新しく作る）。"""
    try:
        runner(
            build_prepare_playlist_script(app_name, playlist_name),
            timeout=PLAYLIST_APPLE_TIMEOUT + 30,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("プレイリスト「%s」の準備がタイムアウトしました。" % playlist_name)
    except RuntimeError as e:
        raise RuntimeError(_friendly_music_error(str(e), app_name))


def add_tracks_to_playlist(
    app_name: str,
    playlist_name: str,
    pids: Sequence[str],
    runner: Callable[..., str] = run_osascript,
    batch_size: int = PLAYLIST_BATCH_SIZE,
    progress: bool = True,
) -> Tuple[int, int]:
    """persistent ID で指定した曲を、プレイリストへバッチに分けて追加する。

    戻り値: (追加できた曲数, 追加できなかった曲数)
    """
    if batch_size < 1:
        batch_size = PLAYLIST_BATCH_SIZE
    unique_pids: List[str] = []
    seen = set()
    for pid in pids:
        pid = (pid or "").strip()
        if not pid or pid in seen:
            continue
        seen.add(pid)
        unique_pids.append(pid)

    added = 0
    failed = 0
    total = len(unique_pids)
    for offset in range(0, total, batch_size):
        batch = unique_pids[offset:offset + batch_size]
        done = min(offset + len(batch), total)
        try:
            out = runner(
                build_add_to_playlist_script(app_name, playlist_name, batch),
                timeout=PLAYLIST_ADD_APPLE_TIMEOUT + 30,
            )
            ok, ng = parse_add_playlist_output(out)
            if ok + ng < len(batch):
                ng += len(batch) - (ok + ng)
            added += ok
            failed += ng
            if progress:
                print("  プレイリストに追加中... [%d/%d]" % (done, total))
        except subprocess.TimeoutExpired:
            failed += len(batch)
            if progress:
                print("  ⚠ プレイリストへの追加がタイムアウトしました [%d/%d]" % (done, total))
        except ValueError as e:
            failed += len(batch)
            if progress:
                print("  ⚠ プレイリストへの追加結果を読み取れませんでした [%d/%d]（%s）" % (done, total, e))
        except RuntimeError as e:
            err = str(e)
            if _is_permission_error(err):
                raise RuntimeError(_friendly_music_error(err, app_name))
            failed += len(batch)
            if progress:
                print("  ⚠ プレイリストへの追加に失敗しました [%d/%d]（%s）" % (done, total, err))
    return added, failed


# ---------------------------------------------------------------------------
# メイン
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="ミュージック(iTunes)のリンク切れ曲（!マークの曲・ファイルが見つからない曲）を探して、専用プレイリストにまとめる"
    )
    parser.add_argument(
        "--playlist",
        default=DEFAULT_PLAYLIST_NAME,
        metavar="NAME",
        help="リンク切れ曲をまとめるミュージックのプレイリスト名（既定: %s）" % DEFAULT_PLAYLIST_NAME,
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="探した結果の表示だけをして、プレイリストは作成・変更しない",
    )
    parser.add_argument(
        "--confirm-timeout",
        type=int,
        default=confirm_prompt.DEFAULT_TIMEOUT_MINUTES,
        metavar="MINUTES",
        help="確認画面で入力がないまま自動終了するまでの分数 (既定: 30 / 0 でタイムアウトなし)",
    )
    args = parser.parse_args()

    if args.confirm_timeout < 0:
        parser.error("--confirm-timeout は 0 以上の整数（分）で指定してください")
    playlist_name = (args.playlist or "").strip()
    if not playlist_name:
        parser.error("--playlist には空でないプレイリスト名を指定してください")

    try:
        app_name = detect_music_app()
    except RuntimeError as e:
        print("エラー: %s" % e)
        return 1
    if not app_name:
        print("エラー: 「ミュージック」または「iTunes」アプリが見つかりませんでした。")
        return 1

    print("🔍 %s のライブラリからリンク切れの曲（!マークの曲・ファイルが見つからない曲）を探します。" % app_name)
    print("   （外付けドライブに入っている曲は、ドライブを接続した状態で実行してください）")

    try:
        total = fetch_total_tracks(app_name)
    except RuntimeError as e:
        print("エラー: %s" % e)
        return 1
    print("📚 ライブラリの曲数: %d曲" % total)
    if total <= 0:
        print("ミュージックのライブラリに曲が見つかりませんでした。")
        return 0

    try:
        tracks, failed_ranges = fetch_all_tracks(app_name, total)
    except RuntimeError as e:
        print("エラー: %s" % e)
        return 1

    if failed_ranges:
        examples = "、".join(
            "%d〜%d" % (s, e) if s != e else "%d" % s for s, e in failed_ranges[:5]
        )
        print("  ⚠ 読み取れなかった曲の範囲: %d件（%s%s）" % (
            len(failed_ranges),
            examples,
            " ほか" if len(failed_ranges) > 5 else "",
        ))

    missing = detect_missing_tracks(tracks)
    counts = count_missing_by_status(missing)

    print("\n=== スキャン結果 ===")
    print("  確認した曲: %d曲" % len(tracks))
    print("  🔍 リンク切れの曲: %d曲" % len(missing))
    print("     ・[%s]: %d曲（Musicに保存先の場所情報がない曲。Apple Musicのストリーミング曲など、もともとファイルがない曲も含まれます）"
          % (STATUS_LABELS[STATUS_MISSING_LOCATION], counts[STATUS_MISSING_LOCATION]))
    print("     ・[%s]: %d曲（保存先に指定されたファイルが見つからない曲。Musicで「!」が付く前の隠れリンク切れも含みます）"
          % (STATUS_LABELS[STATUS_FILE_NOT_FOUND], counts[STATUS_FILE_NOT_FOUND]))

    if not missing:
        print("\n🎉 リンク切れの曲は見つかりませんでした。")
        if not args.dry_run:
            print("プレイリスト「%s」は変更していません。" % playlist_name)
        return 0

    preview = missing[:PREVIEW_LIMIT]
    print("\n=== リンク切れ曲リスト（%s） ===" % (
        "先頭%d曲" % len(preview) if len(missing) > len(preview) else "%d曲" % len(missing)
    ))
    for num, item in enumerate(preview, start=1):
        print("  [%d] %s [%s]" % (num, track_label(item), item["status_label"]))
        if item["status"] == STATUS_FILE_NOT_FOUND:
            print("      ファイル: %s" % item.get("location", ""))
    if len(missing) > len(preview):
        print("  ... ほか %d曲" % (len(missing) - len(preview)))

    if args.dry_run:
        print("\nDRY-RUN のため、プレイリスト「%s」は作成・変更せずに終了します。" % playlist_name)
        return 0

    timeout_note = confirm_prompt.timeout_note(args.confirm_timeout)
    print("\n=== プレイリスト作成の確認 ===")
    print("・ミュージックのプレイリスト「%s」にリンク切れの %d曲 をまとめる → y + Enter" % (playlist_name, len(missing)))
    print("   （プレイリストは毎回作り直します。曲のファイルやライブラリからは削除しません）")
    print("・何もせず終了する → n + Enter%s" % timeout_note)
    ans = confirm_prompt.ask_confirmation("入力してください: ", timeout_minutes=args.confirm_timeout)

    if ans is confirm_prompt.TIMED_OUT:
        print(confirm_prompt.timeout_message(
            args.confirm_timeout,
            "⏱️ {minutes}分間入力がなかったため、プレイリストは変更せずに終了しました。",
        ))
        return 0
    if ans is confirm_prompt.END_OF_INPUT:
        print("プレイリストは変更せずに終了しました。")
        return 0
    if (ans or "").strip().lower() != "y":
        print("プレイリストは変更せずに終了しました。")
        return 0

    pids = [str(item.get("pid") or "").strip() for item in missing]
    pids = [p for p in pids if p]
    skipped_no_pid = len(missing) - len(pids)

    print("\nプレイリスト「%s」を準備しています..." % playlist_name)
    try:
        prepare_playlist(app_name, playlist_name)
    except RuntimeError as e:
        print("エラー: %s" % e)
        return 1

    print("リンク切れの曲を追加しています...")
    try:
        added, failed = add_tracks_to_playlist(app_name, playlist_name, pids)
    except RuntimeError as e:
        print("エラー: %s" % e)
        return 1

    failed_total = failed + skipped_no_pid
    print("\n✅ ミュージックアプリのプレイリスト「%s」にまとめました！中身を確認して、消してよい曲は全選択（Command + A）→ Option + Delete で削除できます。"
          % playlist_name)
    print("   （追加: %d曲 / 追加できなかった曲: %d曲）" % (added, failed_total))
    return 0 if failed_total == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\n中断しました。")
        sys.exit(130)
