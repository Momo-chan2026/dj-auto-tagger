#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DJ Tomomy - ミュージック(iTunes)内の既存曲に #SNSTrend を一括付与するツール

- Pickleの毎朝のDJトレンド配信で紹介された曲（pickle_trend_tracks.json）と、
  Macの「ミュージック」(または「iTunes」) のライブラリを AppleScript で照合する
  - 配信曲リストの曲名から検索キーワードを作り、ミュージック側で「曲名にキーワードを含む曲」だけを
    検索（whose name contains ...）するので、14,000曲を超えるライブラリでも数秒〜数十秒で終わる
  - （検索キーワードが作れない場合のみ、全曲を読み出す方式にフォールバックする）
- 一致した曲の Grouping（グループ欄）に #SNSTrend を追記する
  （既存のタグは消さない・#SNSTrend を重複させない）
- すでに #SNSTrend が付いている曲はスキップ
- 一致した候補をターミナルに表示し、y + Enter で確認してから書き込む

Python 3.9 互換。
"""

import argparse
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import confirm_prompt
from snstrend_match import (
    BRACKET_RE,
    FEAT_TAIL_RE,
    SNSTREND_TAG,
    SUFFIX_NOISE_RE,
    TREND_TRACKS_PATH,
    TrendMatcher,
    ensure_snstrend_tag,
    has_snstrend_tag,
    load_trend_matcher,
    normalize_title,
    normalize_title_loose,
)

FIELD_SEP = "\x1f"
ROW_SEP = "\x1e"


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


def build_fetch_script(app_name: str, mode: str = "bulk") -> str:
    """ライブラリ全曲の (persistent ID / 曲名 / アーティスト / Grouping) を読み出す AppleScript。"""
    if mode == "bulk":
        return '''with timeout of 600 seconds
    tell application "{app}"
        set pids to persistent ID of every track of library playlist 1
        set trackNames to name of every track of library playlist 1
        set artists to artist of every track of library playlist 1
        set groups to grouping of every track of library playlist 1
    end tell
end timeout
set outRows to {{}}
set n to count of pids
repeat with i from 1 to n
    set pid to item i of pids
    if pid is missing value then set pid to ""
    set tName to item i of trackNames
    if tName is missing value then set tName to ""
    set tArtist to item i of artists
    if tArtist is missing value then set tArtist to ""
    set tGroup to item i of groups
    if tGroup is missing value then set tGroup to ""
    set end of outRows to ((pid as string) & (character id 31) & (tName as string) & (character id 31) & (tArtist as string) & (character id 31) & (tGroup as string))
end repeat
set AppleScript's text item delimiters to (character id 30)
return outRows as text'''.format(app=app_name)

    # 1曲ずつ読む安全な方式（bulk が失敗したときのフォールバック）
    return '''with timeout of 600 seconds
    tell application "{app}"
        set outRows to {{}}
        repeat with t in (every track of library playlist 1)
            try
                set pid to ""
                set tName to ""
                set tArtist to ""
                set tGroup to ""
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
                    set v to grouping of t
                    if v is not missing value then set tGroup to v as string
                end try
                if pid is not "" then
                    set end of outRows to (pid & (character id 31) & tName & (character id 31) & tArtist & (character id 31) & tGroup)
                end if
            end try
        end repeat
    end tell
end timeout
set AppleScript's text item delimiters to (character id 30)
return outRows as text'''.format(app=app_name)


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
    """AppleScript の出力（FIELD_SEP区切り・ROW_SEP区切り）を曲リストに変換する。"""
    tracks: List[Dict[str, str]] = []
    for row in (text or "").split(ROW_SEP):
        if not row:
            continue
        parts = row.split(FIELD_SEP)
        if len(parts) < 4:
            continue
        pid = parts[0].strip()
        if not pid:
            continue
        grouping = FIELD_SEP.join(parts[3:]).strip()
        tracks.append({
            "pid": pid,
            "name": parts[1].strip(),
            "artist": parts[2].strip(),
            "grouping": grouping,
        })
    return tracks


def fetch_music_tracks(
    app_name: str,
    runner: Callable[..., str] = run_osascript,
) -> List[Dict[str, str]]:
    """ライブラリ全曲を読み込む。まず高速な一括読み込み、だめなら1曲ずつ読む方式に切り替える。"""
    try:
        out = runner(build_fetch_script(app_name, "bulk"), timeout=630)
    except subprocess.TimeoutExpired:
        print("  （一括読み込みがタイムアウトしました。時間はかかりますが1曲ずつ読み込みます...）")
        out = None
    except RuntimeError as e:
        err = str(e)
        if _is_permission_error(err):
            raise RuntimeError(_friendly_music_error(err, app_name))
        print("  （一括読み込みができませんでした。1曲ずつ読み込む方式に切り替えます...）")
        out = None

    if out is not None:
        tracks = parse_tracks_output(out)
        if tracks:
            return tracks
        # 0曲だった場合も、フォールバックで取り直す（空のライブラリならそのまま空で返す）
        print("  （一括読み込みで曲を取得できませんでした。1曲ずつ読み込む方式に切り替えます...）")

    try:
        out = runner(build_fetch_script(app_name, "loop"), timeout=630)
    except subprocess.TimeoutExpired:
        raise RuntimeError("ミュージックのライブラリ読み込みがタイムアウトしました（時間をおいて再実行してください）。")
    except RuntimeError as e:
        raise RuntimeError(_friendly_music_error(str(e), app_name))
    return parse_tracks_output(out)


# ---------------------------------------------------------------------------
# 検索キーワード（whose name contains）で絞り込む方式
# ---------------------------------------------------------------------------

def _raw_clean_title(title: str) -> str:
    """括弧書き・feat.・Remix等の末尾を外した、元の表記（大文字小文字・アクセント・アポストロフィを保つ）の曲名。"""
    s = unicodedata.normalize("NFKC", title or "").strip()
    s = BRACKET_RE.sub(" ", s)
    s = FEAT_TAIL_RE.sub("", s)
    s = SUFFIX_NOISE_RE.sub("", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s.strip(" .!?,;:-–—")


def keywords_for_title(title: str) -> List[str]:
    """1曲のタイトルから、ミュージックの「曲名にキーワードを含む曲」検索用のキーワードを作る。

    - 括弧書き（feat./Remix/from ... など）を外した正規化タイトルから、3文字以上の最も長い単語を選ぶ
      （例: "Flower In A Hurricane (feat. ...)" → "hurricane"、"SUZUKI (from GTAVI: The Album)" → "suzuki"）
    - 3文字以上の単語が無い短いタイトル（"DOD" なども3文字なので対象、"Up" などは全体）は、正規化タイトル全体を使う
    - アクセントやアポストロフィで正規化すると別の文字列になる場合は、元の表記（raw）も併用する
      （例: "Recházame" → "rechazame" と "Recházame"、"Shotta's." → "shottas" と "Shotta's"）
    """
    keywords: List[str] = []
    norm = normalize_title_loose(title) or normalize_title(title)
    words = [w for w in norm.split() if len(w) >= 3]
    if words:
        primary = max(words, key=len)
    elif norm:
        primary = norm.replace(" ", "")
    else:
        primary = ""
    if len(primary) >= 2:
        keywords.append(primary)

    raw = _raw_clean_title(title)
    if len(raw) >= 2:
        lowered = [k.lower() for k in keywords]
        if raw.lower() not in lowered and not any(k in raw.lower() for k in lowered):
            keywords.append(raw)
    return keywords


def extract_search_keywords(tracks: Sequence[Dict[str, Any]]) -> List[str]:
    """配信曲リスト（matcher.tracks）の全タイトルから検索キーワードを集める（大文字小文字は区別せず重複除去）。"""
    keywords: List[str] = []
    seen: Set[str] = set()
    for track in tracks:
        if not isinstance(track, dict):
            continue
        title = str(track.get("title") or "")
        for kw in keywords_for_title(title):
            low = kw.lower()
            if low in seen:
                continue
            seen.add(low)
            keywords.append(kw)
    return keywords


def build_keyword_search_script(app_name: str, keywords: List[str], timeout_seconds: int = 300) -> str:
    """曲名にキーワードのどれかを含む曲だけをミュージック側で検索し、情報を読み出す AppleScript。"""
    conditions = " or ".join('name contains "%s"' % _as_escape(kw) for kw in keywords)
    return '''with timeout of {timeout} seconds
    ignoring case, diacriticals, hyphens, punctuation and white space
        tell application "{app}"
            set matchedTracks to (every track of library playlist 1 whose {conds})
            set outRows to {{}}
            repeat with t in matchedTracks
                try
                    set pid to ""
                    set tName to ""
                    set tArtist to ""
                    set tGroup to ""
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
                        set v to grouping of t
                        if v is not missing value then set tGroup to v as string
                    end try
                    if pid is not "" then
                        set end of outRows to (pid & (character id 31) & tName & (character id 31) & tArtist & (character id 31) & tGroup)
                    end if
                end try
            end repeat
        end tell
    end ignoring
end timeout
set AppleScript's text item delimiters to (character id 30)
set outText to outRows as text
set AppleScript's text item delimiters to ""
return outText'''.format(app=app_name, conds=conditions, timeout=int(timeout_seconds))


def fetch_tracks_by_keywords(
    app_name: str,
    keywords: List[str],
    runner: Callable[..., str] = run_osascript,
    batch_size: int = 10,
    apple_timeout: int = 300,
) -> List[Dict[str, str]]:
    """検索キーワードを少ない呼び出し回数（バッチ）にまとめて、一致する曲だけを読み出す。

    whose はミュージック側で評価されるので、14,000曲を超えるライブラリでも数秒〜数十秒で終わる。
    - 曲は pid で重複除去する
    - バッチが失敗・タイムアウトしたら、1キーワードずつ検索し直す（1つの変なキーワードで全体が止まらない）
    - オートメーション許可エラー（-1743）はすぐにはっきりしたエラーを出す
    """
    if batch_size < 1:
        batch_size = 1
    unique_keywords: List[str] = []
    seen_keywords: Set[str] = set()
    for kw in keywords:
        if not kw:
            continue
        low = kw.lower()
        if low in seen_keywords:
            continue
        seen_keywords.add(low)
        unique_keywords.append(kw)

    batches = [unique_keywords[i:i + batch_size] for i in range(0, len(unique_keywords), batch_size)]
    tracks: List[Dict[str, str]] = []
    seen_pids: Set[str] = set()
    total = len(batches)
    subprocess_timeout = apple_timeout + 30

    def _run(keywords_in_call: List[str]) -> List[Dict[str, str]]:
        script = build_keyword_search_script(app_name, keywords_in_call, apple_timeout)
        return parse_tracks_output(runner(script, timeout=subprocess_timeout))

    for idx, batch in enumerate(batches, start=1):
        batch_tracks: List[Dict[str, str]] = []
        failed = False
        try:
            batch_tracks = _run(batch)
        except subprocess.TimeoutExpired:
            failed = True
            if len(batch) > 1:
                print("  （検索 [%d/%d] がタイムアウトしたため、1キーワードずつ検索し直します...）" % (idx, total))
        except RuntimeError as e:
            err = str(e)
            if _is_permission_error(err):
                raise RuntimeError(_friendly_music_error(err, app_name))
            failed = True
            if len(batch) > 1:
                print("  （検索 [%d/%d] ができなかったため、1キーワードずつ検索し直します...）" % (idx, total))

        if failed:
            for kw in batch:
                try:
                    batch_tracks.extend(_run([kw]))
                except subprocess.TimeoutExpired:
                    print("    ⚠ 「%s」の検索がタイムアウトしたためスキップしました" % kw)
                except RuntimeError as e:
                    err = str(e)
                    if _is_permission_error(err):
                        raise RuntimeError(_friendly_music_error(err, app_name))
                    print("    ⚠ 「%s」の検索に失敗したためスキップしました（%s）" % (kw, err))

        for t in batch_tracks:
            pid = t.get("pid") or ""
            if not pid or pid in seen_pids:
                continue
            seen_pids.add(pid)
            tracks.append(t)
        print("  照合中... [%d/%d] (%d曲確認)" % (idx, total, len(tracks)))

    return tracks


def _as_escape(val: str) -> str:
    return (
        val.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
    )


def build_read_grouping_script(app_name: str, pid: str) -> str:
    return '''with timeout of 600 seconds
    tell application "{app}"
        set t to (first track of library playlist 1 whose persistent ID is "{pid}")
        set g to grouping of t
        if g is missing value then return ""
        return g as string
    end tell
end timeout'''.format(app=app_name, pid=_as_escape(pid))


def build_write_grouping_script(app_name: str, pid: str, new_group: str) -> str:
    return '''with timeout of 600 seconds
    tell application "{app}"
        set t to (first track of library playlist 1 whose persistent ID is "{pid}")
        set grouping of t to "{group}"
        return grouping of t
    end tell
end timeout'''.format(app=app_name, pid=_as_escape(pid), group=_as_escape(new_group))


# ---------------------------------------------------------------------------
# 照合・反映
# ---------------------------------------------------------------------------

def find_candidates(
    tracks: List[Dict[str, str]],
    matcher: TrendMatcher,
) -> Tuple[List[Tuple[Dict[str, str], Dict[str, Any]]], int]:
    """ライブラリの曲から、配信リストに一致して #SNSTrend を付ける候補を返す。"""
    candidates: List[Tuple[Dict[str, str], Dict[str, Any]]] = []
    skipped_with_tag = 0
    for t in tracks:
        name = t.get("name") or ""
        if not name:
            continue
        hit = matcher.match(name, t.get("artist") or "")
        if hit is None:
            continue
        if has_snstrend_tag(t.get("grouping") or ""):
            skipped_with_tag += 1
            continue
        candidates.append((t, hit))
    return candidates, skipped_with_tag


def apply_candidates(
    app_name: str,
    candidates: List[Tuple[Dict[str, str], Dict[str, Any]]],
    skip_indices: Set[int],
    runner: Callable[..., str] = run_osascript,
) -> Tuple[int, int, int]:
    """候補の曲に #SNSTrend を追記する。戻り値は (更新した曲数, すでに付いていた曲数, 失敗した曲数)。"""
    applied = 0
    already = 0
    failed = 0
    for num, (t, _hit) in enumerate(candidates, start=1):
        if num in skip_indices:
            print("  [スキップ] [%d] %s - %s" % (num, t.get("artist", ""), t.get("name", "")))
            continue
        pid = t.get("pid") or ""
        label = "%s - %s" % (t.get("artist", ""), t.get("name", ""))
        try:
            # 確認を待つ間に手で編集されていても上書きしないよう、書き込む直前に現在の Grouping を読み直す
            current = runner(build_read_grouping_script(app_name, pid), timeout=60).rstrip("\r\n")
            if has_snstrend_tag(current):
                print("  [スキップ] [%d] %s: すでに %s が付いています" % (num, label, SNSTREND_TAG))
                already += 1
                continue
            new_group = ensure_snstrend_tag(current)
            runner(build_write_grouping_script(app_name, pid, new_group), timeout=60)
            applied += 1
            print("  ✓ [%d] %s\n       Group: %s" % (num, label, new_group))
        except subprocess.TimeoutExpired:
            failed += 1
            print("  ⚠ [%d] %s: 書き込みがタイムアウトしました" % (num, label))
        except RuntimeError as e:
            failed += 1
            print("  ⚠ [%d] %s: 書き込みに失敗しました（%s）" % (num, label, e))
    return applied, already, failed


def parse_confirmation(ans: str, count: int) -> Tuple[bool, Set[int]]:
    """確認入力（y / スキップ番号 / n・空）を解釈する（共通ヘルパーに委っ取る）。"""
    return confirm_prompt.parse_confirmation(ans, count)


def main() -> int:
    parser = argparse.ArgumentParser(description="ミュージック(iTunes)内の既存曲に #SNSTrend を一括付与する")
    parser.add_argument("--tracks", default=str(TREND_TRACKS_PATH), help="ピクル配信曲リストのJSON（既定: pickle_trend_tracks.json）")
    parser.add_argument("--dry-run", action="store_true", help="候補の表示だけをして、ミュージックへの書き込みは行わない")
    parser.add_argument("--confirm-timeout", type=int, default=confirm_prompt.DEFAULT_TIMEOUT_MINUTES, metavar="MINUTES", help="確認画面で入力がないまま自動終了するまでの分数 (既定: 30 / 0 でタイムアウトなし)")
    args = parser.parse_args()

    if args.confirm_timeout < 0:
        parser.error("--confirm-timeout は 0 以上の整数（分）で指定してください")

    matcher = load_trend_matcher(Path(args.tracks))
    if len(matcher) == 0:
        print("エラー: ピクル配信曲リスト（%s）を読み込めませんでした。" % args.tracks)
        print("同じフォルダに pickle_trend_tracks.json があるか確認してください。")
        return 1
    print("ピクル配信曲リスト: %d曲" % len(matcher))

    app_name = detect_music_app()
    if not app_name:
        print("エラー: 「ミュージック」または「iTunes」アプリが見つかりませんでした。")
        return 1

    print("🎵 %s のライブラリでピクル配信曲を検索しています...（曲名キーワードで絞り込むので、曲数が多くても数十秒で終わります）" % app_name)
    try:
        keywords = extract_search_keywords(matcher.tracks)
        if keywords:
            tracks = fetch_tracks_by_keywords(app_name, keywords)
        else:
            tracks = fetch_music_tracks(app_name)
    except RuntimeError as e:
        print("エラー: %s" % e)
        return 1

    if not tracks:
        print("%s のライブラリに、ピクル配信曲と一致しそうな曲は見つかりませんでした。" % app_name)
        return 0

    candidates, skipped_tag = find_candidates(tracks, matcher)
    print("🔎 検索で確認した曲: %d曲" % len(tracks))
    print("🎯 ピクル配信曲と一致: %d曲（すでに %s が付いている曲: %d曲）" % (len(candidates) + skipped_tag, SNSTREND_TAG, skipped_tag))

    if not candidates:
        print("\n新しく %s を付ける曲はありませんでした。" % SNSTREND_TAG)
        return 0

    print("\n=== %s を Grouping に追記する候補 ===" % SNSTREND_TAG)
    for num, (t, hit) in enumerate(candidates, start=1):
        print("  [%d] %s - %s" % (num, t.get("artist", ""), t.get("name", "")))
        print("      現在の Group: %s" % (t.get("grouping") or "(空)"))
        print("      一致した配信: %s / %s" % (hit.get("date", "-"), hit.get("url", "")))

    if args.dry_run:
        print("\nDRY-RUN のため、%s への書き込みは行わずに終了します。" % app_name)
        return 0

    timeout_note = confirm_prompt.timeout_note(args.confirm_timeout)
    print("\n=== %s への反映確認 ===" % app_name)
    print("・このまま全部反映する → y + Enter")
    print("・一部の曲をスキップして残りを反映する → スキップしたい番号を入力（例: 3 または 3, 7）")
    print("・今回は反映せず終了する → n + Enter%s" % timeout_note)
    ans = confirm_prompt.ask_confirmation("入力してください: ", timeout_minutes=args.confirm_timeout)

    if ans is confirm_prompt.TIMED_OUT:
        print(confirm_prompt.timeout_message(
            args.confirm_timeout,
            "⏱️ {minutes}分間入力がなかったため、今回は %s を更新せずに終了しました。" % app_name,
        ))
        return 0
    if ans is confirm_prompt.END_OF_INPUT:
        print("今回は %s を更新せずに終了しました。" % app_name)
        return 0

    should_apply, skip_indices = parse_confirmation(ans, len(candidates))
    if not should_apply:
        print("今回は %s を更新せずに終了しました。" % app_name)
        return 0

    print("\n%s に %s を書き込んでいます..." % (app_name, SNSTREND_TAG))
    applied, already, failed = apply_candidates(app_name, candidates, skip_indices)
    print("\n✅ 完了！ %d曲 の Grouping に %s を追記しました（スキップ: %d曲 / すでに付与済み: %d曲 / 失敗: %d曲）"
          % (applied, SNSTREND_TAG, len(skip_indices), already, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n\n中断しました。")
        sys.exit(130)
