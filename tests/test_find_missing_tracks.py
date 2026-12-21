#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""リンク切れ曲自動ピックアップ（find_missing_tracks.py / 5_find_missing_tracks.command）のユニットテスト。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - チャンク読み出しの AppleScript 生成・parse・進捗表示（スキャン中... [500/14326]）
  - チャンク失敗・タイムアウト時の小分け（50曲ずつ→1曲ずつ）フォールバック
  - -1743 オートメーション許可エラーの案内
  - リンク切れの判定（location が空 / 存在しないファイル / tempfile の実在ファイル）
  - プレイリスト作成・片付け・persistent ID での曲追加の AppleScript とバッチ処理
  - main() の --dry-run / y / n / タイムアウト / 0件 / プレビュー上限
  - 5_find_missing_tracks.command の bash -n 構文チェック・実行ビット・終了コード表示
  - find_missing_tracks.py の Python 3.9 構文チェック
"""

import ast
import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import find_missing_tracks as fm  # noqa: E402


# ---------------------------------------------------------------------------
# テスト用のヘルパー
# ---------------------------------------------------------------------------

def make_tracks(count, start=1):
    """1始まりの通し番号で count 曲分のテスト用トラックを作る。"""
    tracks = []
    for i in range(start, start + count):
        tracks.append({
            "pid": "PID%06d" % i,
            "name": "Song %d" % i,
            "artist": "Artist %d" % i,
            "location": "/music/song_%d.mp3" % i,
        })
    return tracks


def make_row(track):
    return fm.FIELD_SEP.join([
        track.get("pid", ""),
        track.get("name", ""),
        track.get("artist", ""),
        track.get("location", ""),
    ])


def tracks_output(tracks):
    return fm.ROW_SEP.join(make_row(t) for t in tracks) + "\n"


class LibraryRunner:
    """チャンク／1曲読み出しの AppleScript から範囲を読み取って曲を返す偽 runner。"""

    CHUNK_RE = re.compile(r"tracks (\d+) thru (\d+) of library playlist 1")
    SINGLE_RE = re.compile(r"track (\d+) of library playlist 1")

    def __init__(
        self,
        tracks,
        timeout_ranges=(),
        error_ranges=(),
        error_message_ranges=(),
        bad_output_ranges=(),
        timeout_indices=(),
        error_indices=(),
    ):
        self.tracks = tracks
        self.timeout_ranges = set(timeout_ranges)
        self.error_ranges = set(error_ranges)
        self.error_message_ranges = dict(error_message_ranges)
        self.bad_output_ranges = set(bad_output_ranges)
        self.timeout_indices = set(timeout_indices)
        self.error_indices = set(error_indices)
        self.calls = []
        self.timeouts = []
        self.chunk_calls = []   # (start, end)
        self.single_calls = []  # index

    def _rows(self, start, end):
        return tracks_output(self.tracks[start - 1:end])

    def __call__(self, script, timeout=120):
        self.calls.append(script)
        self.timeouts.append(timeout)
        m = self.CHUNK_RE.search(script)
        if m:
            start, end = int(m.group(1)), int(m.group(2))
            self.chunk_calls.append((start, end))
            if (start, end) in self.timeout_ranges:
                raise subprocess.TimeoutExpired(cmd="osascript", timeout=timeout)
            if (start, end) in self.error_message_ranges:
                raise RuntimeError(self.error_message_ranges[(start, end)])
            if (start, end) in self.error_ranges:
                raise RuntimeError("execution error: 読み出しに失敗しました (-1728)")
            if (start, end) in self.bad_output_ranges:
                return "\n"
            return self._rows(start, end)
        m = self.SINGLE_RE.search(script)
        if m:
            index = int(m.group(1))
            self.single_calls.append(index)
            if index in self.timeout_indices:
                raise subprocess.TimeoutExpired(cmd="osascript", timeout=timeout)
            if index in self.error_indices:
                raise RuntimeError("execution error: 1曲読み出し失敗 (-1728)")
            return self._rows(index, index)
        raise AssertionError("想定外の AppleScript が呼ばれました: %r" % script[:100])


# ---------------------------------------------------------------------------
# AppleScript の生成
# ---------------------------------------------------------------------------

class AppleScriptGenerationTests(unittest.TestCase):
    def test_count_script(self):
        script = fm.build_count_script("Music")
        self.assertIn('tell application "Music"', script)
        self.assertIn("with timeout of 120 seconds", script)
        self.assertIn("count of tracks of library playlist 1", script)

    def test_chunk_script_bulk_list_access(self):
        script = fm.build_chunk_script("Music", 1, 500)
        self.assertIn("with timeout of 300 seconds", script)
        self.assertIn("persistent ID of (tracks 1 thru 500 of library playlist 1)", script)
        self.assertIn("name of (tracks 1 thru 500 of library playlist 1)", script)
        self.assertIn("artist of (tracks 1 thru 500 of library playlist 1)", script)
        self.assertIn("location of (tracks 1 thru 500 of library playlist 1)", script)
        self.assertIn("if tLoc is not missing value then set tPath to POSIX path of tLoc", script)
        self.assertIn("try", script)
        self.assertIn("character id 31", script)
        self.assertIn("character id 30", script)

    def test_chunk_script_custom_range_and_app(self):
        script = fm.build_chunk_script("iTunes", 501, 1000)
        self.assertIn('tell application "iTunes"', script)
        self.assertIn("tracks 501 thru 1000 of library playlist 1", script)

    def test_single_track_script_has_try_guard(self):
        script = fm.build_single_track_script("Music", 7)
        self.assertIn("with timeout of 60 seconds", script)
        self.assertIn("set t to track 7 of library playlist 1", script)
        self.assertIn("try", script)
        self.assertIn("end try", script)
        self.assertIn("if loc is not missing value then set tPath to POSIX path of loc", script)

    def test_prepare_playlist_script_creates_or_clears(self):
        script = fm.build_prepare_playlist_script("Music", fm.DEFAULT_PLAYLIST_NAME)
        self.assertIn('tell application "Music"', script)
        self.assertIn("with timeout of 120 seconds", script)
        self.assertIn('set targetName to "%s"' % fm.DEFAULT_PLAYLIST_NAME, script)
        self.assertIn("delete (every user playlist whose name is targetName)", script)
        self.assertIn("make new user playlist with properties {name:targetName}", script)

    def test_prepare_playlist_script_escapes_name(self):
        script = fm.build_prepare_playlist_script("Music", 'My "Mix" \\ 1')
        self.assertIn('set targetName to "My \\"Mix\\" \\\\ 1"', script)

    def test_add_to_playlist_script(self):
        script = fm.build_add_to_playlist_script("Music", fm.DEFAULT_PLAYLIST_NAME, ["AAA", "BBB"])
        self.assertIn("with timeout of 300 seconds", script)
        self.assertIn('set targetPlaylist to user playlist "%s"' % fm.DEFAULT_PLAYLIST_NAME, script)
        self.assertIn('set pidList to {"AAA", "BBB"}', script)
        self.assertIn("first track of library playlist 1 whose persistent ID is pidStr", script)
        self.assertIn("duplicate t to targetPlaylist", script)
        self.assertIn("on error", script)

    def test_add_to_playlist_script_escapes_playlist_and_pid(self):
        script = fm.build_add_to_playlist_script("Music", 'A "B"', ['P"1'])
        self.assertIn('user playlist "A \\"B\\""', script)
        self.assertIn('set pidList to {"P\\"1"}', script)


# ---------------------------------------------------------------------------
# 出力のパース
# ---------------------------------------------------------------------------

class ParseTests(unittest.TestCase):
    def test_parse_count_output(self):
        self.assertEqual(fm.parse_count_output("14326\n"), 14326)
        self.assertEqual(fm.parse_count_output("  0 \n"), 0)

    def test_parse_count_output_invalid(self):
        with self.assertRaises(ValueError):
            fm.parse_count_output("")
        with self.assertRaises(ValueError):
            fm.parse_count_output("abc\n")

    def test_parse_chunk_output_rows(self):
        text = fm.ROW_SEP.join([
            fm.FIELD_SEP.join(["PID1", "Song A", "Artist A", "/music/a.mp3"]),
            fm.FIELD_SEP.join(["PID2", "Song B", "", ""]),
            fm.FIELD_SEP.join(["PID3", "", "", "/music/c.mp3"]),
        ]) + "\n"
        tracks = fm.parse_chunk_output(text)
        self.assertEqual(len(tracks), 3)
        self.assertEqual(tracks[0], {
            "pid": "PID1", "name": "Song A", "artist": "Artist A", "location": "/music/a.mp3",
        })
        self.assertEqual(tracks[1]["location"], "")
        self.assertEqual(tracks[1]["artist"], "")
        self.assertEqual(tracks[2]["name"], "")

    def test_parse_chunk_output_skips_empty_rows_and_short_rows(self):
        text = "\n" + fm.ROW_SEP + fm.ROW_SEP.join([
            fm.FIELD_SEP.join(["", "", "", ""]),
            "短い行",
            fm.FIELD_SEP.join(["PID1", "Song A", "Artist A", "/music/a.mp3"]),
        ]) + "\n"
        tracks = fm.parse_chunk_output(text)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["pid"], "PID1")

    def test_parse_chunk_output_empty(self):
        self.assertEqual(fm.parse_chunk_output(""), [])
        self.assertEqual(fm.parse_chunk_output("\n"), [])

    def test_parse_add_playlist_output(self):
        self.assertEqual(fm.parse_add_playlist_output("3%s1\n" % fm.FIELD_SEP), (3, 1))
        self.assertEqual(fm.parse_add_playlist_output("50%s0" % fm.FIELD_SEP), (50, 0))

    def test_parse_add_playlist_output_invalid(self):
        with self.assertRaises(ValueError):
            fm.parse_add_playlist_output("")
        with self.assertRaises(ValueError):
            fm.parse_add_playlist_output("ok")
        with self.assertRaises(ValueError):
            fm.parse_add_playlist_output("x%sy" % fm.FIELD_SEP)


# ---------------------------------------------------------------------------
# ライブラリの読み出し（チャンク・フォールバック・許可エラー）
# ---------------------------------------------------------------------------

class FetchTests(unittest.TestCase):
    def test_fetch_total_tracks(self):
        calls = []

        def runner(script, timeout=120):
            calls.append((script, timeout))
            return "14326\n"

        self.assertEqual(fm.fetch_total_tracks("Music", runner=runner), 14326)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], fm.COUNT_APPLE_TIMEOUT + 30)
        self.assertIn("count of tracks of library playlist 1", calls[0][0])

    def test_fetch_total_tracks_permission_error(self):
        def runner(script, timeout=120):
            raise RuntimeError("execution error: Not authorized to send Apple events to Music. (-1743)")

        with self.assertRaises(RuntimeError) as cm:
            fm.fetch_total_tracks("Music", runner=runner)
        msg = str(cm.exception)
        self.assertIn("「Music」を操作する許可がありません", msg)
        self.assertIn("システム設定 → プライバシーとセキュリティ → オートメーション", msg)
        self.assertIn("-1743", msg)

    def test_fetch_total_tracks_timeout(self):
        def runner(script, timeout=120):
            raise subprocess.TimeoutExpired(cmd="osascript", timeout=timeout)

        with self.assertRaises(RuntimeError) as cm:
            fm.fetch_total_tracks("Music", runner=runner)
        self.assertIn("タイムアウト", str(cm.exception))

    def test_fetch_all_tracks_chunked_with_progress(self):
        tracks = make_tracks(1200)
        runner = LibraryRunner(tracks)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got, failed = fm.fetch_all_tracks("Music", 1200, runner=runner)

        self.assertEqual(len(got), 1200)
        self.assertEqual(failed, [])
        self.assertEqual(runner.chunk_calls, [(1, 500), (501, 1000), (1001, 1200)])
        self.assertEqual(runner.single_calls, [])
        self.assertTrue(all(t == fm.CHUNK_APPLE_TIMEOUT + 30 for t in runner.timeouts))
        printed = out.getvalue()
        self.assertIn("スキャン中... [500/1200]", printed)
        self.assertIn("スキャン中... [1000/1200]", printed)
        self.assertIn("スキャン中... [1200/1200]", printed)
        self.assertEqual(got[0]["pid"], "PID000001")
        self.assertEqual(got[-1]["pid"], "PID001200")

    def test_fetch_all_tracks_small_library_single_chunk(self):
        tracks = make_tracks(12)
        runner = LibraryRunner(tracks)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got, failed = fm.fetch_all_tracks("Music", 12, runner=runner)
        self.assertEqual(len(got), 12)
        self.assertEqual(runner.chunk_calls, [(1, 12)])
        self.assertIn("スキャン中... [12/12]", out.getvalue())

    def test_chunk_timeout_falls_back_to_50_track_chunks(self):
        tracks = make_tracks(1200)
        runner = LibraryRunner(tracks, timeout_ranges=[(1, 500)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got, failed = fm.fetch_all_tracks("Music", 1200, runner=runner)

        self.assertEqual(len(got), 1200)
        self.assertEqual(failed, [])
        printed = out.getvalue()
        self.assertIn("小分けにして読み直します", printed)
        self.assertIn("スキャン中... [500/1200]", printed)
        sub_calls = [c for c in runner.chunk_calls if c[0] <= 500]
        self.assertEqual(
            sub_calls,
            [(1, 500)] + [(s, min(s + 49, 500)) for s in range(1, 501, 50)],
        )
        self.assertEqual(runner.single_calls, [])
        self.assertEqual([t["pid"] for t in got], [t["pid"] for t in tracks])

    def test_chunk_error_falls_back_to_50_track_chunks(self):
        tracks = make_tracks(300)
        runner = LibraryRunner(tracks, error_ranges=[(1, 300)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got, failed = fm.fetch_all_tracks("Music", 300, runner=runner)

        self.assertEqual(len(got), 300)
        self.assertEqual(failed, [])
        self.assertIn("小分けにして読み直します", out.getvalue())
        self.assertIn((1, 50), runner.chunk_calls)
        self.assertIn((251, 300), runner.chunk_calls)

    def test_50_chunk_failure_falls_back_to_single_tracks_with_try(self):
        tracks = make_tracks(600)
        runner = LibraryRunner(
            tracks,
            timeout_ranges=[(1, 500), (1, 50)],
            timeout_indices=[3],
        )
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got, failed = fm.fetch_all_tracks("Music", 600, runner=runner)

        # 1〜50 は1曲ずつ読み直し、3曲目だけ失敗 → 599曲取得・失敗範囲 [3〜3]
        self.assertEqual(len(got), 599)
        self.assertEqual(failed, [(3, 3)])
        self.assertEqual(runner.single_calls, list(range(1, 51)))
        self.assertIn("track 3 of library playlist 1", "\n".join(runner.calls))
        self.assertIn("スキャン中... [600/600]", out.getvalue())
        self.assertNotIn("PID000003", [t["pid"] for t in got])

    def test_empty_chunk_output_triggers_fallback(self):
        tracks = make_tracks(120)
        runner = LibraryRunner(tracks, bad_output_ranges=[(1, 120)])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got, failed = fm.fetch_all_tracks("Music", 120, runner=runner)
        self.assertEqual(len(got), 120)
        self.assertEqual(failed, [])
        self.assertEqual(runner.chunk_calls, [(1, 120), (1, 50), (51, 100), (101, 120)])

    def test_permission_error_in_chunk_is_friendly_and_not_retried(self):
        tracks = make_tracks(600)
        runner = LibraryRunner(
            tracks,
            error_message_ranges={(1, 500): "execution error: Not authorized (-1743)"},
        )
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError) as cm:
                fm.fetch_all_tracks("Music", 600, runner=runner)
        self.assertIn("「Music」を操作する許可がありません", str(cm.exception))
        self.assertEqual(len(runner.calls), 1)  # フォールバックせず即エラー
        self.assertEqual(runner.single_calls, [])

    def test_permission_error_in_fallback_is_friendly(self):
        tracks = make_tracks(300)
        runner = LibraryRunner(
            tracks,
            timeout_ranges=[(1, 300)],
            error_message_ranges={(1, 50): "execution error: Not authorized (-1743)"},
        )
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError) as cm:
                fm.fetch_all_tracks("Music", 300, runner=runner)
        self.assertIn("「Music」を操作する許可がありません", str(cm.exception))

    def test_merge_ranges(self):
        self.assertEqual(fm._merge_ranges([]), [])
        self.assertEqual(
            fm._merge_ranges([(5, 5), (1, 3), (4, 4), (10, 12)]),
            [(1, 5), (10, 12)],
        )
        self.assertEqual(fm._merge_ranges([(2, 4), (2, 3)]), [(2, 4)])


# ---------------------------------------------------------------------------
# リンク切れの判定
# ---------------------------------------------------------------------------

class MissingDetectionTests(unittest.TestCase):
    def test_detects_missing_location_and_absent_file(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            existing = d / "exists.mp3"
            existing.write_bytes(b"\x00")
            absent = d / "gone.mp3"

            tracks = [
                {"pid": "1", "name": "OK", "artist": "A", "location": str(existing)},
                {"pid": "2", "name": "Gone", "artist": "B", "location": str(absent)},
                {"pid": "3", "name": "Cloud", "artist": "C", "location": ""},
                {"pid": "4", "name": "Blank", "artist": "D", "location": "   "},
            ]
            missing = fm.detect_missing_tracks(tracks)

            self.assertEqual([m["pid"] for m in missing], ["2", "3", "4"])
            self.assertEqual(missing[0]["status"], fm.STATUS_FILE_NOT_FOUND)
            self.assertEqual(missing[0]["status_label"], "ファイル実体なし")
            self.assertEqual(missing[0]["location"], str(absent))
            self.assertEqual(missing[1]["status"], fm.STATUS_MISSING_LOCATION)
            self.assertEqual(missing[1]["status_label"], "場所なし/クラウド")
            self.assertEqual(missing[2]["status"], fm.STATUS_MISSING_LOCATION)
            # 元の dict は変更しない
            self.assertNotIn("status", tracks[1])
            self.assertEqual(fm.count_missing_by_status(missing), {
                fm.STATUS_MISSING_LOCATION: 2,
                fm.STATUS_FILE_NOT_FOUND: 1,
            })

    def test_detects_with_injected_path_exists(self):
        tracks = [
            {"pid": "1", "name": "A", "artist": "X", "location": "/fake/a.mp3"},
            {"pid": "2", "name": "B", "artist": "Y", "location": "/fake/b.mp3"},
        ]
        missing = fm.detect_missing_tracks(tracks, path_exists=lambda p: p.endswith("a.mp3"))
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["pid"], "2")

    def test_path_exists_oserror_is_treated_as_missing(self):
        def boom(path):
            raise OSError("permission denied")

        tracks = [{"pid": "1", "name": "A", "artist": "X", "location": "/fake/a.mp3"}]
        missing = fm.detect_missing_tracks(tracks, path_exists=boom)
        self.assertEqual(len(missing), 1)
        self.assertEqual(missing[0]["status"], fm.STATUS_FILE_NOT_FOUND)

    def test_no_missing_tracks(self):
        with tempfile.TemporaryDirectory() as td:
            existing = Path(td) / "ok.mp3"
            existing.write_bytes(b"\x00")
            tracks = [{"pid": "1", "name": "OK", "artist": "A", "location": str(existing)}]
            self.assertEqual(fm.detect_missing_tracks(tracks), [])

    def test_track_label_fallbacks(self):
        self.assertEqual(fm.track_label({"artist": "A", "name": "B"}), "A - B")
        self.assertEqual(fm.track_label({"artist": "", "name": ""}), "? - ?")


# ---------------------------------------------------------------------------
# プレイリストの作成・曲の追加
# ---------------------------------------------------------------------------

class PlaylistTests(unittest.TestCase):
    def test_prepare_playlist_calls_runner(self):
        calls = []

        def runner(script, timeout=120):
            calls.append((script, timeout))
            return "ok\n"

        fm.prepare_playlist("Music", fm.DEFAULT_PLAYLIST_NAME, runner=runner)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1], fm.PLAYLIST_APPLE_TIMEOUT + 30)
        self.assertIn("make new user playlist", calls[0][0])
        self.assertIn(fm.DEFAULT_PLAYLIST_NAME, calls[0][0])

    def test_prepare_playlist_timeout(self):
        def runner(script, timeout=120):
            raise subprocess.TimeoutExpired(cmd="osascript", timeout=timeout)

        with self.assertRaises(RuntimeError) as cm:
            fm.prepare_playlist("Music", "P", runner=runner)
        self.assertIn("タイムアウト", str(cm.exception))

    def test_prepare_playlist_permission_error(self):
        def runner(script, timeout=120):
            raise RuntimeError("execution error: Not authorized (-1743)")

        with self.assertRaises(RuntimeError) as cm:
            fm.prepare_playlist("Music", "P", runner=runner)
        self.assertIn("「Music」を操作する許可がありません", str(cm.exception))

    def _fake_add_runner(self, calls, results=None):
        """results は呼び出し回数（1始まり）→ 戻り値または例外。"""
        results = results if results is not None else {}

        def runner(script, timeout=120):
            calls.append(script)
            call_no = len(calls)
            m = re.search(r"set pidList to \{(.*?)\}\n", script)
            items = re.findall(r'"((?:[^"\\]|\\.)*)"', m.group(1))
            if call_no in results:
                value = results[call_no]
                if isinstance(value, Exception):
                    raise value
                return value
            return "%d%s0\n" % (len(items), fm.FIELD_SEP)

        return runner

    def test_add_tracks_batches_with_progress(self):
        calls = []
        pids = ["P%03d" % i for i in range(120)]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            added, failed = fm.add_tracks_to_playlist(
                "Music", fm.DEFAULT_PLAYLIST_NAME, pids,
                runner=self._fake_add_runner(calls), batch_size=50,
            )
        self.assertEqual((added, failed), (120, 0))
        self.assertEqual(len(calls), 3)
        printed = out.getvalue()
        self.assertIn("プレイリストに追加中... [50/120]", printed)
        self.assertIn("プレイリストに追加中... [100/120]", printed)
        self.assertIn("プレイリストに追加中... [120/120]", printed)
        # 1バッチ目のpidListにP000〜P049が入り、P050は2バッチ目
        self.assertIn('"P000"', calls[0])
        self.assertIn('"P049"', calls[0])
        self.assertNotIn('"P050"', calls[0])
        self.assertIn('"P119"', calls[2])

    def test_add_tracks_dedupes_and_skips_empty_pids(self):
        calls = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            added, failed = fm.add_tracks_to_playlist(
                "Music", "P", ["A", "", "A", "B", "   "],
                runner=self._fake_add_runner(calls),
            )
        self.assertEqual((added, failed), (2, 0))
        self.assertEqual(len(calls), 1)
        self.assertIn('set pidList to {"A", "B"}', calls[0])

    def test_add_tracks_empty_pids_does_not_call_runner(self):
        calls = []

        def runner(script, timeout=120):
            calls.append(script)
            return "0%s0\n" % fm.FIELD_SEP

        added, failed = fm.add_tracks_to_playlist("Music", "P", [], runner=runner)
        self.assertEqual((added, failed), (0, 0))
        self.assertEqual(calls, [])

    def test_add_tracks_counts_failures_and_mismatch(self):
        calls = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            added, failed = fm.add_tracks_to_playlist(
                "Music", "P", ["A", "B", "C", "D", "E"],
                runner=self._fake_add_runner(calls, results={1: "3%s1\n" % fm.FIELD_SEP}),
            )
        # 3成功・1失敗の報告だが、5曲中1曲分の報告が足りない → 失敗として数える
        self.assertEqual((added, failed), (3, 2))

    def test_add_tracks_timeout_continues_next_batch(self):
        calls = []
        results = {1: subprocess.TimeoutExpired(cmd="osascript", timeout=1)}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            added, failed = fm.add_tracks_to_playlist(
                "Music", "P", ["A", "B", "C", "D"],
                runner=self._fake_add_runner(calls, results=results), batch_size=2,
            )
        self.assertEqual((added, failed), (2, 2))
        self.assertEqual(len(calls), 2)
        self.assertIn("タイムアウトしました", out.getvalue())
        self.assertIn("プレイリストに追加中... [4/4]", out.getvalue())

    def test_add_tracks_bad_output_counts_as_failed(self):
        calls = []
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            added, failed = fm.add_tracks_to_playlist(
                "Music", "P", ["A", "B"],
                runner=self._fake_add_runner(calls, results={1: "こわれた出力\n"}),
            )
        self.assertEqual((added, failed), (0, 2))
        self.assertIn("読み取れませんでした", out.getvalue())

    def test_add_tracks_permission_error_raises_friendly(self):
        calls = []
        err = RuntimeError("execution error: Not authorized (-1743)")
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(RuntimeError) as cm:
                fm.add_tracks_to_playlist(
                    "Music", "P", ["A", "B"],
                    runner=self._fake_add_runner(calls, results={1: err}),
                )
        self.assertIn("「Music」を操作する許可がありません", str(cm.exception))


# ---------------------------------------------------------------------------
# main() の流れ
# ---------------------------------------------------------------------------

class MainFlowTests(unittest.TestCase):
    def _run_main(
        self,
        tracks,
        argv=None,
        *,
        ask_result=None,
        ask_raises=False,
        total=None,
        add_result=(0, 0),
        failed_ranges=None,
    ):
        argv = argv or ["find_missing_tracks.py"]
        out = io.StringIO()
        total_val = len(tracks) if total is None else total
        prep = mock.MagicMock()
        add = mock.MagicMock(return_value=add_result)
        ask = mock.MagicMock(return_value=ask_result)
        if ask_raises:
            ask.side_effect = AssertionError("確認画面は出さないはず")
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(fm, "detect_music_app", return_value="Music"))
            stack.enter_context(mock.patch.object(fm, "fetch_total_tracks", return_value=total_val))
            stack.enter_context(mock.patch.object(
                fm, "fetch_all_tracks", return_value=(tracks, failed_ranges or [])))
            stack.enter_context(mock.patch.object(fm, "prepare_playlist", prep))
            stack.enter_context(mock.patch.object(fm, "add_tracks_to_playlist", add))
            stack.enter_context(mock.patch.object(fm.confirm_prompt, "ask_confirmation", ask))
            stack.enter_context(mock.patch.object(sys, "argv", argv))
            stack.enter_context(contextlib.redirect_stdout(out))
            code = fm.main()
        return code, out.getvalue(), prep, add, ask

    def _sample_tracks(self, d: Path):
        existing = d / "ok.mp3"
        existing.write_bytes(b"\x00")
        absent = d / "gone.mp3"
        tracks = [
            {"pid": "PID_OK", "name": "OK Song", "artist": "Artist OK", "location": str(existing)},
            {"pid": "PID_GONE", "name": "Gone Song", "artist": "Artist Gone", "location": str(absent)},
            {"pid": "PID_CLOUD", "name": "Cloud Song", "artist": "Artist Cloud", "location": ""},
        ]
        return tracks, absent

    def test_dry_run_shows_summary_and_does_not_touch_playlist(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, absent = self._sample_tracks(Path(td))
            code, printed, prep, add, _ask = self._run_main(
                tracks, ["find_missing_tracks.py", "--dry-run"], ask_raises=True,
            )
            self.assertEqual(code, 0)
            self.assertIn("📚 ライブラリの曲数: 3曲", printed)
            self.assertIn("確認した曲: 3曲", printed)
            self.assertIn("🔍 リンク切れの曲: 2曲", printed)
            self.assertIn("[場所なし/クラウド]: 1曲", printed)
            self.assertIn("[ファイル実体なし]: 1曲", printed)
            self.assertIn("Artist Gone - Gone Song [ファイル実体なし]", printed)
            self.assertIn("ファイル: %s" % absent, printed)
            self.assertIn("Artist Cloud - Cloud Song [場所なし/クラウド]", printed)
            self.assertIn("DRY-RUN", printed)
            prep.assert_not_called()
            add.assert_not_called()

    def test_confirm_yes_prepares_playlist_and_adds_tracks(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, _absent = self._sample_tracks(Path(td))
            code, printed, prep, add, ask = self._run_main(
                tracks, ["find_missing_tracks.py"], ask_result="y", add_result=(2, 0),
            )
            self.assertEqual(code, 0)
            self.assertEqual(ask.call_args.kwargs.get("timeout_minutes"), 30)
            prep.assert_called_once_with("Music", fm.DEFAULT_PLAYLIST_NAME)
            add.assert_called_once_with("Music", fm.DEFAULT_PLAYLIST_NAME, ["PID_GONE", "PID_CLOUD"])
            self.assertIn(
                "✅ ミュージックアプリのプレイリスト「⚠️ リンク切れチェック」にまとめました！"
                "中身を確認して、消してよい曲は全選択（Command + A）→ Option + Delete で削除できます。",
                printed,
            )
            self.assertIn("（追加: 2曲 / 追加できなかった曲: 0曲）", printed)

    def test_confirm_yes_uppercase_and_custom_playlist(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, _absent = self._sample_tracks(Path(td))
            code, printed, prep, add, _ask = self._run_main(
                tracks,
                ["find_missing_tracks.py", "--playlist", "テスト用プレイリスト", "--confirm-timeout", "5"],
                ask_result="Y",
                add_result=(2, 0),
            )
            self.assertEqual(code, 0)
            prep.assert_called_once_with("Music", "テスト用プレイリスト")
            add.assert_called_once_with("Music", "テスト用プレイリスト", ["PID_GONE", "PID_CLOUD"])
            self.assertIn("テスト用プレイリスト", printed)
            self.assertIn("（※5分間入力がない場合は自動で終了します）", printed)

    def test_confirm_no_does_not_prepare_playlist(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, _absent = self._sample_tracks(Path(td))
            code, printed, prep, add, _ask = self._run_main(
                tracks, ["find_missing_tracks.py"], ask_result="n",
            )
            self.assertEqual(code, 0)
            self.assertIn("プレイリストは変更せずに終了しました", printed)
            prep.assert_not_called()
            add.assert_not_called()

    def test_confirm_other_input_does_not_prepare_playlist(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, _absent = self._sample_tracks(Path(td))
            code, printed, prep, add, _ask = self._run_main(
                tracks, ["find_missing_tracks.py"], ask_result="maybe",
            )
            self.assertEqual(code, 0)
            self.assertIn("プレイリストは変更せずに終了しました", printed)
            prep.assert_not_called()
            add.assert_not_called()

    def test_confirm_timeout_does_not_prepare_playlist(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, _absent = self._sample_tracks(Path(td))
            code, printed, prep, add, _ask = self._run_main(
                tracks, ["find_missing_tracks.py"], ask_result=fm.confirm_prompt.TIMED_OUT,
            )
            self.assertEqual(code, 0)
            self.assertIn("分間入力がなかったため、プレイリストは変更せずに終了しました", printed)
            prep.assert_not_called()
            add.assert_not_called()

    def test_confirm_end_of_input_does_not_prepare_playlist(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, _absent = self._sample_tracks(Path(td))
            code, printed, prep, add, _ask = self._run_main(
                tracks, ["find_missing_tracks.py"], ask_result=fm.confirm_prompt.END_OF_INPUT,
            )
            self.assertEqual(code, 0)
            self.assertIn("プレイリストは変更せずに終了しました", printed)
            prep.assert_not_called()
            add.assert_not_called()

    def test_no_missing_tracks_exits_without_confirm(self):
        with tempfile.TemporaryDirectory() as td:
            existing = Path(td) / "ok.mp3"
            existing.write_bytes(b"\x00")
            tracks = [{"pid": "1", "name": "OK", "artist": "A", "location": str(existing)}]
            code, printed, prep, add, ask = self._run_main(tracks, ask_raises=True)
            self.assertEqual(code, 0)
            self.assertIn("リンク切れの曲は見つかりませんでした", printed)
            self.assertIn("プレイリスト「⚠️ リンク切れチェック」は変更していません。", printed)
            ask.assert_not_called()
            prep.assert_not_called()
            add.assert_not_called()

    def test_preview_limits_to_30_and_shows_remainder(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            tracks = []
            for i in range(1, 36):
                tracks.append({
                    "pid": "PID%02d" % i,
                    "name": "Song %d" % i,
                    "artist": "Artist %d" % i,
                    "location": str(d / ("missing_%d.mp3" % i)),
                })
            code, printed, prep, _add, _ask = self._run_main(
                tracks, ["find_missing_tracks.py", "--dry-run"], ask_raises=True,
            )
            self.assertEqual(code, 0)
            self.assertIn("=== リンク切れ曲リスト（先頭30曲） ===", printed)
            self.assertIn("[1] Artist 1 - Song 1 [ファイル実体なし]", printed)
            self.assertIn("[30] Artist 30 - Song 30 [ファイル実体なし]", printed)
            self.assertNotIn("[31] Artist 31 - Song 31", printed)
            self.assertIn("... ほか 5曲", printed)
            self.assertIn("🔍 リンク切れの曲: 35曲", printed)
            prep.assert_not_called()

    def test_failed_add_returns_error_code(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, _absent = self._sample_tracks(Path(td))
            code, printed, _prep, _add, _ask = self._run_main(
                tracks, ["find_missing_tracks.py"], ask_result="y", add_result=(1, 1),
            )
            self.assertEqual(code, 1)
            self.assertIn("（追加: 1曲 / 追加できなかった曲: 1曲）", printed)

    def test_missing_pid_is_counted_as_failed(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            tracks = [
                {"pid": "", "name": "NoPid", "artist": "A", "location": str(d / "gone.mp3")},
                {"pid": "PID1", "name": "Song", "artist": "B", "location": str(d / "gone2.mp3")},
            ]
            code, printed, _prep, add, _ask = self._run_main(
                tracks, ["find_missing_tracks.py"], ask_result="y", add_result=(1, 0),
            )
            self.assertEqual(code, 1)
            add.assert_called_once_with("Music", fm.DEFAULT_PLAYLIST_NAME, ["PID1"])
            self.assertIn("（追加: 1曲 / 追加できなかった曲: 1曲）", printed)

    def test_failed_ranges_are_reported(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, _absent = self._sample_tracks(Path(td))
            code, printed, _prep, _add, _ask = self._run_main(
                tracks, ["find_missing_tracks.py", "--dry-run"],
                ask_raises=True, failed_ranges=[(5, 7), (20, 20)],
            )
            self.assertEqual(code, 0)
            self.assertIn("読み取れなかった曲の範囲: 2件（5〜7、20）", printed)

    def test_zero_tracks_exits_cleanly(self):
        code, printed, prep, _add, ask = self._run_main([], total=0, ask_raises=True)
        self.assertEqual(code, 0)
        self.assertIn("ミュージックのライブラリに曲が見つかりませんでした。", printed)
        prep.assert_not_called()
        ask.assert_not_called()

    def test_fetch_total_error_exits_with_error(self):
        out = io.StringIO()
        with mock.patch.object(fm, "detect_music_app", return_value="Music"), \
                mock.patch.object(fm, "fetch_total_tracks", side_effect=RuntimeError("タイムアウトしました")), \
                mock.patch.object(sys, "argv", ["find_missing_tracks.py"]), \
                contextlib.redirect_stdout(out):
            code = fm.main()
        self.assertEqual(code, 1)
        self.assertIn("エラー: タイムアウトしました", out.getvalue())

    def test_fetch_all_error_exits_with_error(self):
        out = io.StringIO()
        with mock.patch.object(fm, "detect_music_app", return_value="Music"), \
                mock.patch.object(fm, "fetch_total_tracks", return_value=10), \
                mock.patch.object(fm, "fetch_all_tracks", side_effect=RuntimeError("「Music」を操作する許可がありません。")), \
                mock.patch.object(sys, "argv", ["find_missing_tracks.py"]), \
                contextlib.redirect_stdout(out):
            code = fm.main()
        self.assertEqual(code, 1)
        self.assertIn("エラー: 「Music」を操作する許可がありません。", out.getvalue())

    def test_no_music_app_found(self):
        out = io.StringIO()
        with mock.patch.object(fm, "detect_music_app", return_value=None), \
                mock.patch.object(sys, "argv", ["find_missing_tracks.py"]), \
                contextlib.redirect_stdout(out):
            code = fm.main()
        self.assertEqual(code, 1)
        self.assertIn("「ミュージック」または「iTunes」アプリが見つかりませんでした", out.getvalue())

    def test_prepare_playlist_error_returns_error_code(self):
        with tempfile.TemporaryDirectory() as td:
            tracks, _absent = self._sample_tracks(Path(td))
            out = io.StringIO()
            with mock.patch.object(fm, "detect_music_app", return_value="Music"), \
                    mock.patch.object(fm, "fetch_total_tracks", return_value=len(tracks)), \
                    mock.patch.object(fm, "fetch_all_tracks", return_value=(tracks, [])), \
                    mock.patch.object(fm, "prepare_playlist", side_effect=RuntimeError("タイムアウトしました")), \
                    mock.patch.object(fm.confirm_prompt, "ask_confirmation", return_value="y"), \
                    mock.patch.object(sys, "argv", ["find_missing_tracks.py"]), \
                    contextlib.redirect_stdout(out):
                code = fm.main()
        self.assertEqual(code, 1)
        self.assertIn("エラー: タイムアウトしました", out.getvalue())


# ---------------------------------------------------------------------------
# 構文チェック・.command
# ---------------------------------------------------------------------------

class CommandScriptTests(unittest.TestCase):
    def test_python39_syntax(self):
        path = ROOT / "find_missing_tracks.py"
        source = path.read_text(encoding="utf-8")
        ast.parse(source, filename=str(path), feature_version=(3, 9))
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                anns = [a.annotation for a in list(node.args.args) + list(node.args.kwonlyargs)
                        if a.annotation is not None]
                if node.returns is not None:
                    anns.append(node.returns)
                for ann in anns:
                    for sub in ast.walk(ann):
                        if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
                            self.fail("3.10以降の型注釈 `|` を %s の %s で使用しています" % (path.name, node.name))

    def test_command_script_syntax_and_setup(self):
        cmd_path = ROOT / "5_find_missing_tracks.command"
        res = subprocess.run(["bash", "-n", str(cmd_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(os.access(cmd_path, os.X_OK), "実行ビットが付いていません")
        script = cmd_path.read_text(encoding="utf-8")
        for needle in (
            "git pull --rebase --autostash",
            "merge_hashtags_db.py",
            "hashtags_db.csv",
            "command -v python3",
            "find_missing_tracks.py",
            "EXIT_CODE",
            "終了コード",
            "Enterキーで閉じます",
        ):
            self.assertIn(needle, script)

    def test_command_script_runs_python_and_reports_exit_code(self):
        cmd_path = ROOT / "5_find_missing_tracks.command"
        script = cmd_path.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cmd = d / "5_find_missing_tracks.command"
            cmd.write_text(script, encoding="utf-8")
            (d / "find_missing_tracks.py").write_text(
                "import sys\nprint('エラー: テスト用')\nsys.exit(3)\n", encoding="utf-8"
            )
            res = subprocess.run(
                ["bash", str(cmd)],
                cwd=str(d),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
        self.assertEqual(res.returncode, 3)
        self.assertIn("終了コード: 3）", res.stdout)
        self.assertIn("Enterキーで閉じます", res.stdout)
        self.assertIn("エラー: テスト用", res.stdout)


if __name__ == "__main__":
    unittest.main()
