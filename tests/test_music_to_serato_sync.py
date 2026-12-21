#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ミュージック→Serato タグ同期（music_to_serato_sync.py / 4_sync_music_to_serato.command）のユニットテスト。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - MP3 のタグ書き込み（GRP1 のみ・COMM(lang='jpn')・ID3v2.4 → ID3v2.3 の TIT1 / COMM(lang='eng', desc='') / TCON）
  - 空フィールドのクリア（Grouping / Comment / Genre を空にするとファイル側のタグを削除）
  - AIFF / M4A の書き込みとクリア
  - build_sync_plan の分類（書き込み対象・同期済み・.wav・ファイルなし・ローカルパスなし・読み込み不可）
  - AppleScript の生成（選択中 / 直近 hours 時間）・出力パース・selection→recent のフォールバック（runner モック）
  - -1743 オートメーション許可エラーの案内
  - main() の dry-run / y / スキップ番号 / n / タイムアウト
  - 4_sync_music_to_serato.command の bash -n 構文チェック・実行ビット・終了コード表示
  - music_to_serato_sync.py の Python 3.9 構文チェック
"""

import ast
import contextlib
import io
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mutagen.id3 import ID3, TIT1, TCON, COMM, GRP1  # noqa: E402
from mutagen.mp4 import MP4  # noqa: E402
from mutagen.aiff import AIFF  # noqa: E402

import music_to_serato_sync as mt  # noqa: E402


# ---------------------------------------------------------------------------
# テスト用の最小音声ファイル
# ---------------------------------------------------------------------------

def make_minimal_mp3(path: Path) -> None:
    """MPEG1 Layer3 128kbps 44.1kHz の1フレーム（417バイト）×2 の最小 MP3。"""
    frame = b"\xff\xfb\x90\x00" + b"\x00" * (417 - 4)
    path.write_bytes(frame * 2)


def make_minimal_aiff(path: Path) -> None:
    """COMM と SSND だけを持つ最小 AIFF。"""
    # 44100Hz の 80-bit 拡張浮動小数点
    sr = struct.pack(">HQ", 0x400E, 0xAC44000000000000)
    comm_payload = struct.pack(">hIh", 2, 0, 16) + sr
    comm = b"COMM" + struct.pack(">I", len(comm_payload)) + comm_payload
    ssnd_payload = struct.pack(">II", 0, 0)
    ssnd = b"SSND" + struct.pack(">I", len(ssnd_payload)) + ssnd_payload
    body = b"AIFF" + comm + ssnd
    path.write_bytes(b"FORM" + struct.pack(">I", len(body)) + body)


def make_minimal_m4a(path: Path) -> None:
    """ftyp + moov(mvhd) + mdat だけを持つ最小 M4A。"""
    def atom(kind: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", 8 + len(payload)) + kind + payload

    ftyp = atom(b"ftyp", b"M4A " + struct.pack(">I", 0) + b"M4A mp42isom")
    mvhd_payload = struct.pack(">B3xIIII", 0, 0, 0, 1000, 0) + b"\x00" * 80
    moov = atom(b"moov", atom(b"mvhd", mvhd_payload))
    mdat = atom(b"mdat", b"\x00" * 16)
    path.write_bytes(ftyp + moov + mdat)


def make_track(pid: str, name: str, artist: str, genre: str = "", grouping: str = "",
               comment: str = "", path: str = "") -> dict:
    return {
        "pid": pid,
        "name": name,
        "artist": artist,
        "genre": genre,
        "grouping": grouping,
        "comment": comment,
        "path": path,
    }


# ---------------------------------------------------------------------------
# MP3
# ---------------------------------------------------------------------------

class Mp3SyncTests(unittest.TestCase):
    def test_writes_serato_compatible_id3v23_tags_from_grp1_jpn_and_v24(self):
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "song.mp3"
            make_minimal_mp3(mp3)

            # ミュージックが書きがちな状態: GRP1 のみ（TIT1 なし）・COMM は lang='jpn'・ID3v2.4
            tags = ID3()
            tags.add(GRP1(encoding=1, text=["#Pop, #SNSTrend"]))
            tags.add(COMM(encoding=1, lang="jpn", desc="", text=["古いコメント"]))
            tags.save(str(mp3), v1=0, v2_version=4)

            self.assertEqual(mp3.read_bytes()[3], 4)  # ID3v2.4

            # 書き込み前は Serato が読む TIT1 / eng COMM がない → 値が空として見える
            self.assertEqual(mt.read_file_tags(mp3), {"grouping": "", "comment": "", "genre": ""})

            plan = mt.build_sync_plan([make_track(
                "P1", "Song", "Artist", genre="Main Stream",
                grouping="#Pop, #SNSTrend", comment="🌱 テストメモ", path=str(mp3),
            )])
            self.assertEqual(len(plan["candidates"]), 1)
            self.assertTrue(plan["candidates"][0]["needs_write"])

            mt.write_file_tags(mp3, grouping="#Pop, #SNSTrend", comment="🌱 テストメモ", genre="Main Stream")

            raw = mp3.read_bytes()
            self.assertEqual(raw[:3], b"ID3")
            self.assertEqual(raw[3], 3)  # ID3v2.3 で保存されている

            reloaded = ID3(str(mp3))
            self.assertEqual(reloaded.version, (2, 3, 0))

            tit1 = reloaded.getall("TIT1")
            self.assertEqual(len(tit1), 1)
            self.assertEqual(tit1[0].text, ["#Pop, #SNSTrend"])
            self.assertEqual(tit1[0].encoding, 1)

            grp1 = reloaded.getall("GRP1")
            self.assertEqual(len(grp1), 1)
            self.assertEqual(grp1[0].text, ["#Pop, #SNSTrend"])

            comms = reloaded.getall("COMM")
            self.assertEqual(len(comms), 1)  # jpn の COMM は消えている
            self.assertEqual(comms[0].lang, "eng")
            self.assertEqual(comms[0].desc, "")
            self.assertEqual(comms[0].text, ["🌱 テストメモ"])
            self.assertEqual(comms[0].encoding, 1)

            tcon = reloaded.getall("TCON")
            self.assertEqual(len(tcon), 1)
            self.assertEqual(tcon[0].text, ["Main Stream"])

            self.assertEqual(
                mt.read_file_tags(mp3),
                {"grouping": "#Pop, #SNSTrend", "comment": "🌱 テストメモ", "genre": "Main Stream"},
            )

            # 書き込み後は同期済みとして扱われ、2回目の実行では書き込み不要
            plan2 = mt.build_sync_plan([make_track(
                "P1", "Song", "Artist", genre="Main Stream",
                grouping="#Pop, #SNSTrend", comment="🌱 テストメモ", path=str(mp3),
            )])
            self.assertEqual(plan2["candidates"], [])
            self.assertEqual(len(plan2["in_sync"]), 1)

    def test_grp1_only_and_jpn_comment_needs_write_even_on_id3v23(self):
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "song.mp3"
            make_minimal_mp3(mp3)
            tags = ID3()
            tags.add(GRP1(encoding=1, text=["#Pop"]))
            tags.add(COMM(encoding=1, lang="jpn", desc="", text=["memo"]))
            tags.save(str(mp3), v1=0, v2_version=3)
            self.assertEqual(mp3.read_bytes()[3], 3)

            plan = mt.build_sync_plan([make_track(
                "P1", "Song", "Artist", grouping="#Pop", comment="memo", path=str(mp3),
            )])
            self.assertEqual(len(plan["candidates"]), 1)

    def test_clear_empty_fields_removes_tit1_grp1_comm_tcon(self):
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "song.mp3"
            make_minimal_mp3(mp3)
            mt.write_file_tags(mp3, grouping="#Pop", comment="memo", genre="Main Stream")
            self.assertEqual(len(ID3(str(mp3)).getall("COMM")), 1)

            mt.write_file_tags(mp3, grouping="", comment="", genre="")

            reloaded = ID3(str(mp3))
            self.assertEqual(reloaded.version, (2, 3, 0))
            self.assertEqual(reloaded.getall("TIT1"), [])
            self.assertEqual(reloaded.getall("GRP1"), [])
            self.assertEqual(reloaded.getall("COMM"), [])
            self.assertEqual(reloaded.getall("TCON"), [])
            self.assertEqual(mt.read_file_tags(mp3), {"grouping": "", "comment": "", "genre": ""})

            # 空のままで同期済みになる
            plan = mt.build_sync_plan([make_track("P1", "Song", "Artist", path=str(mp3))])
            self.assertEqual(plan["candidates"], [])
            self.assertEqual(len(plan["in_sync"]), 1)

    def test_clear_only_grouping_and_comment_keeps_genre(self):
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "song.mp3"
            make_minimal_mp3(mp3)
            mt.write_file_tags(mp3, grouping="#Pop", comment="memo", genre="Main Stream")

            mt.write_file_tags(mp3, grouping="", comment="", genre="Main Stream")

            reloaded = ID3(str(mp3))
            self.assertEqual(reloaded.getall("TIT1"), [])
            self.assertEqual(reloaded.getall("GRP1"), [])
            self.assertEqual(reloaded.getall("COMM"), [])
            self.assertEqual(reloaded.getall("TCON")[0].text, ["Main Stream"])

    def test_extra_comm_frames_trigger_rewrite_and_get_cleaned(self):
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "song.mp3"
            make_minimal_mp3(mp3)
            tags = ID3()
            tags.add(TIT1(encoding=1, text=["#Pop"]))
            tags.add(GRP1(encoding=1, text=["#Pop"]))
            tags.add(TCON(encoding=1, text=["Main Stream"]))
            tags.add(COMM(encoding=1, lang="eng", desc="", text=["memo"]))
            tags.add(COMM(encoding=1, lang="eng", desc="iTunNORM", text=["0000 0000"]))
            tags.save(str(mp3), v1=0, v2_version=3)

            plan = mt.build_sync_plan([make_track(
                "P1", "Song", "Artist", genre="Main Stream", grouping="#Pop", comment="memo", path=str(mp3),
            )])
            self.assertEqual(len(plan["candidates"]), 1)

            mt.write_file_tags(mp3, grouping="#Pop", comment="memo", genre="Main Stream")
            comms = ID3(str(mp3)).getall("COMM")
            self.assertEqual(len(comms), 1)
            self.assertEqual(comms[0].lang, "eng")
            self.assertEqual(comms[0].desc, "")


# ---------------------------------------------------------------------------
# AIFF / M4A
# ---------------------------------------------------------------------------

class AiffSyncTests(unittest.TestCase):
    def test_aiff_writes_id3v23_tags_and_clears(self):
        with tempfile.TemporaryDirectory() as td:
            aiff = Path(td) / "song.aiff"
            make_minimal_aiff(aiff)

            mt.write_file_tags(aiff, grouping="#Pop", comment="memo", genre="Main Stream")

            audio = AIFF(str(aiff))
            self.assertIsNotNone(audio.tags)
            self.assertEqual(audio.tags.version, (2, 3, 0))
            self.assertEqual(audio.tags.getall("TIT1")[0].text, ["#Pop"])
            self.assertEqual(audio.tags.getall("GRP1")[0].text, ["#Pop"])
            comms = audio.tags.getall("COMM")
            self.assertEqual(len(comms), 1)
            self.assertEqual(comms[0].lang, "eng")
            self.assertEqual(comms[0].desc, "")
            self.assertEqual(comms[0].text, ["memo"])
            self.assertEqual(audio.tags.getall("TCON")[0].text, ["Main Stream"])
            self.assertEqual(
                mt.read_file_tags(aiff),
                {"grouping": "#Pop", "comment": "memo", "genre": "Main Stream"},
            )

            mt.write_file_tags(aiff, grouping="", comment="", genre="")
            audio2 = AIFF(str(aiff))
            self.assertEqual(audio2.tags.getall("TIT1"), [])
            self.assertEqual(audio2.tags.getall("GRP1"), [])
            self.assertEqual(audio2.tags.getall("COMM"), [])
            self.assertEqual(audio2.tags.getall("TCON"), [])

    def test_aiff_plan_detects_changes(self):
        with tempfile.TemporaryDirectory() as td:
            aiff = Path(td) / "song.aif"
            make_minimal_aiff(aiff)
            track = make_track("P1", "Song", "Artist", genre="Main Stream",
                               grouping="#Pop", comment="memo", path=str(aiff))
            plan = mt.build_sync_plan([track])
            self.assertEqual(len(plan["candidates"]), 1)
            mt.write_file_tags(aiff, grouping="#Pop", comment="memo", genre="Main Stream")
            plan2 = mt.build_sync_plan([track])
            self.assertEqual(plan2["candidates"], [])
            self.assertEqual(len(plan2["in_sync"]), 1)


class Mp4SyncTests(unittest.TestCase):
    def test_m4a_updates_atoms_and_clears_empty(self):
        with tempfile.TemporaryDirectory() as td:
            m4a = Path(td) / "song.m4a"
            make_minimal_m4a(m4a)

            self.assertEqual(mt.read_file_tags(m4a), {"grouping": "", "comment": "", "genre": ""})
            track = make_track("P1", "Song", "Artist", genre="Main Stream",
                               grouping="#Pop", comment="memo", path=str(m4a))
            self.assertEqual(len(mt.build_sync_plan([track])["candidates"]), 1)

            mt.write_file_tags(m4a, grouping="#Pop", comment="memo", genre="Main Stream")
            tags = MP4(str(m4a)).tags
            self.assertEqual(tags["\xa9grp"], ["#Pop"])
            self.assertEqual(tags["\xa9cmt"], ["memo"])
            self.assertEqual(tags["\xa9gen"], ["Main Stream"])
            self.assertEqual(mt.read_file_tags(m4a), {"grouping": "#Pop", "comment": "memo", "genre": "Main Stream"})
            self.assertEqual(len(mt.build_sync_plan([track])["in_sync"]), 1)

            # Grouping / Comment を空に、Genre は残す
            mt.write_file_tags(m4a, grouping="", comment="", genre="Dance")
            tags2 = MP4(str(m4a)).tags
            self.assertNotIn("\xa9grp", tags2)
            self.assertNotIn("\xa9cmt", tags2)
            self.assertEqual(tags2["\xa9gen"], ["Dance"])

            # すべて空に
            mt.write_file_tags(m4a, grouping="", comment="", genre="")
            tags3 = MP4(str(m4a)).tags
            self.assertNotIn("\xa9grp", tags3)
            self.assertNotIn("\xa9cmt", tags3)
            self.assertNotIn("\xa9gen", tags3)


# ---------------------------------------------------------------------------
# build_sync_plan の分類
# ---------------------------------------------------------------------------

class BuildPlanTests(unittest.TestCase):
    def test_wav_missing_nopath_and_unreadable_are_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            mp3 = d / "ok.mp3"
            make_minimal_mp3(mp3)
            wav = d / "track.wav"
            wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
            txt = d / "note.txt"
            txt.write_text("not audio", encoding="utf-8")
            bad_aac = d / "broken.aac"
            bad_aac.write_bytes(b"not an mp4 file")

            tracks = [
                make_track("1", "OK Song", "OK Artist", "Main Stream", "#Pop", "memo", str(mp3)),
                make_track("2", "Wave Song", "Wave Artist", "", "", "", str(wav)),
                make_track("3", "Text Song", "Text Artist", "", "", "", str(txt)),
                make_track("4", "Missing Song", "Missing Artist", "", "", "", str(d / "missing.mp3")),
                make_track("5", "Cloud Song", "Cloud Artist", "", "", "", ""),
                make_track("6", "Broken Song", "Broken Artist", "", "", "", str(bad_aac)),
            ]
            plan = mt.build_sync_plan(tracks)

            self.assertEqual([c["pid"] for c in plan["candidates"]], ["1"])
            self.assertEqual([c["pid"] for c in plan["in_sync"]], [])
            self.assertEqual([c["pid"] for c in plan["skipped"]["unsupported"]], ["2", "3"])
            self.assertEqual([c["pid"] for c in plan["skipped"]["missing"]], ["4"])
            self.assertEqual([c["pid"] for c in plan["skipped"]["no_path"]], ["5"])
            self.assertEqual([c["pid"] for c in plan["skipped"]["unreadable"]], ["6"])
            # スキップしたファイルは変更されない
            self.assertEqual(wav.read_bytes(), b"RIFF\x00\x00\x00\x00WAVE")

    def test_print_skipped_notices_mentions_wav(self):
        skipped = {
            "unsupported": [dict(make_track("2", "Wave Song", "Wave Artist", path="/tmp/track.wav"), reason=".wav")],
            "missing": [make_track("4", "Missing Song", "Missing Artist", path="/tmp/missing.mp3")],
            "unreadable": [dict(make_track("6", "Broken Song", "Broken Artist", path="/tmp/broken.aac"), reason="bad")],
            "no_path": [make_track("5", "Cloud Song", "Cloud Artist")],
        }
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mt.print_skipped_notices(skipped)
        printed = out.getvalue()
        self.assertIn("WAV", printed)
        self.assertIn("Wave Artist - Wave Song", printed)
        self.assertIn("ファイルが見つかりません", printed)
        self.assertIn("読み込めませんでした", printed)
        self.assertIn("ローカルファイルがないためスキップ: 1曲", printed)


# ---------------------------------------------------------------------------
# AppleScript（osascript）まわり
# ---------------------------------------------------------------------------

class AppleScriptTests(unittest.TestCase):
    def _row(self, pid, name, artist, genre="", grouping="", comment="", path=""):
        return mt.FIELD_SEP.join([pid, name, artist, genre, grouping, comment, path])

    def test_selection_script_contents(self):
        script = mt.build_selection_fetch_script("Music")
        self.assertIn("with timeout of 300 seconds", script)
        self.assertIn('tell application "Music"', script)
        self.assertIn("set targetTracks to selection", script)
        self.assertIn("persistent ID of t", script)
        self.assertIn("name of t", script)
        self.assertIn("artist of t", script)
        self.assertIn("genre of t", script)
        self.assertIn("grouping of t", script)
        self.assertIn("comment of t", script)
        self.assertIn("location of t", script)
        self.assertIn("POSIX path of", script)
        self.assertIn("character id 31", script)
        self.assertIn("character id 30", script)

    def test_recent_script_uses_hours(self):
        script = mt.build_recent_fetch_script("Music", 24)
        self.assertIn("with timeout of 300 seconds", script)
        self.assertIn("modification date is greater than cutoff", script)
        self.assertIn("(current date) - (24 * 3600)", script)
        self.assertIn("every track of library playlist 1", script)

        script2 = mt.build_recent_fetch_script("iTunes", 1.5)
        self.assertIn("(1.5 * 3600)", script2)
        self.assertIn('tell application "iTunes"', script2)

    def test_parse_tracks_output(self):
        row1 = self._row("P1", "Song A", "Artist A", "Main Stream", "#Pop", "🌱 memo, nice", "/music/a.mp3")
        row2 = self._row("P2", "Song B", "Artist B", "", "", "", "")
        out = row1 + mt.ROW_SEP + row2 + "\n"
        tracks = mt.parse_tracks_output(out)
        self.assertEqual(len(tracks), 2)
        self.assertEqual(tracks[0], {
            "pid": "P1",
            "name": "Song A",
            "artist": "Artist A",
            "genre": "Main Stream",
            "grouping": "#Pop",
            "comment": "🌱 memo, nice",
            "path": "/music/a.mp3",
        })
        self.assertEqual(tracks[1]["path"], "")
        self.assertEqual(tracks[1]["comment"], "")

    def test_parse_tracks_output_skips_malformed_rows(self):
        good = self._row("P1", "Song A", "Artist A", "Main Stream", "#Pop", "memo", "/music/a.mp3")
        self.assertEqual(mt.parse_tracks_output("bad row" + mt.ROW_SEP + good), [
            {
                "pid": "P1",
                "name": "Song A",
                "artist": "Artist A",
                "genre": "Main Stream",
                "grouping": "#Pop",
                "comment": "memo",
                "path": "/music/a.mp3",
            }
        ])
        self.assertEqual(mt.parse_tracks_output(""), [])

    def test_fetch_uses_selection_when_present(self):
        calls = []

        def runner(script, timeout=0):
            calls.append(script)
            return self._row("P1", "Song A", "Artist A", "Main Stream", "#Pop", "memo", "/music/a.mp3") + mt.ROW_SEP

        tracks, source = mt.fetch_target_tracks("Music", 24, runner=runner)
        self.assertEqual(source, "selection")
        self.assertEqual(len(calls), 1)
        self.assertIn("selection", calls[0])
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["path"], "/music/a.mp3")

    def test_fetch_falls_back_to_recent_when_selection_empty(self):
        calls = []

        def runner(script, timeout=0):
            calls.append(script)
            if "selection" in script:
                return ""
            return self._row("P2", "Song B", "Artist B", "Dance", "#Soul", "note", "/music/b.mp3") + mt.ROW_SEP

        tracks, source = mt.fetch_target_tracks("Music", 48, runner=runner)
        self.assertEqual(source, "recent")
        self.assertEqual(len(calls), 2)
        self.assertIn("selection", calls[0])
        self.assertNotIn("selection", calls[1])
        self.assertIn("modification date", calls[1])
        self.assertIn("(48 * 3600)", calls[1])
        self.assertEqual([t["pid"] for t in tracks], ["P2"])

    def test_fetch_selection_error_falls_back_to_recent(self):
        calls = []

        def runner(script, timeout=0):
            calls.append(script)
            if "selection" in script:
                raise RuntimeError("execution error: Music got an error (-1728)")
            return self._row("P3", "Song C", "Artist C", "", "", "", "/music/c.mp3")

        tracks, source = mt.fetch_target_tracks("Music", 24, runner=runner)
        self.assertEqual(source, "recent")
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(tracks), 1)

    def test_fetch_permission_error_raises_friendly_message(self):
        calls = []

        def runner(script, timeout=0):
            calls.append(script)
            raise RuntimeError("execution error: Not authorized to send Apple events to Music. (-1743)")

        with self.assertRaises(RuntimeError) as ctx:
            mt.fetch_target_tracks("Music", 24, runner=runner)
        self.assertEqual(len(calls), 1)  # 許可エラーはフォールバックせず、すぐ案内
        self.assertIn("許可がありません", str(ctx.exception))
        self.assertIn("オートメーション", str(ctx.exception))
        self.assertIn("ターミナル", str(ctx.exception))

    def test_fetch_timeout_is_reported(self):
        def runner(script, timeout=0):
            raise subprocess.TimeoutExpired("osascript", timeout)

        with self.assertRaises(RuntimeError) as ctx:
            mt.fetch_target_tracks("Music", 24, runner=runner)
        self.assertIn("タイムアウト", str(ctx.exception))

    def test_detect_music_app(self):
        ok = mock.Mock(returncode=0, stdout="com.apple.Music\n", stderr="")
        ng = mock.Mock(returncode=1, stdout="", stderr="err")
        with mock.patch.object(mt.subprocess, "run", return_value=ok) as m:
            self.assertEqual(mt.detect_music_app(), "Music")
            self.assertEqual(m.call_count, 1)
        with mock.patch.object(mt.subprocess, "run", side_effect=[ng, ok]) as m:
            self.assertEqual(mt.detect_music_app(), "iTunes")
            self.assertEqual(m.call_count, 2)
        with mock.patch.object(mt.subprocess, "run", return_value=ng):
            self.assertIsNone(mt.detect_music_app())


# ---------------------------------------------------------------------------
# main() の流れ
# ---------------------------------------------------------------------------

class MainFlowTests(unittest.TestCase):
    def _run_main(self, tracks, source, argv, ask_result=None):
        out = io.StringIO()
        patches = [
            mock.patch.object(mt, "detect_music_app", return_value="Music"),
            mock.patch.object(mt, "fetch_target_tracks", return_value=(tracks, source)),
            mock.patch.object(sys, "argv", argv),
            contextlib.redirect_stdout(out),
        ]
        if ask_result is not None:
            patches.append(mock.patch.object(mt.confirm_prompt, "ask_confirmation", return_value=ask_result))
        else:
            patches.append(mock.patch.object(mt.confirm_prompt, "ask_confirmation",
                                              side_effect=AssertionError("確認画面は出さないはず")))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            code = mt.main()
        return code, out.getvalue()

    def test_dry_run_shows_notices_and_does_not_write(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            mp3 = d / "a.mp3"
            make_minimal_mp3(mp3)
            before = mp3.read_bytes()
            wav = d / "b.wav"
            wav.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
            missing = d / "c.mp3"

            tracks = [
                make_track("1", "Song A", "Artist A", "Main Stream", "#Pop", "memo", str(mp3)),
                make_track("2", "Song W", "Artist W", "", "", "", str(wav)),
                make_track("3", "Song M", "Artist M", "", "", "", str(missing)),
                make_track("4", "Cloud", "Cloud Artist", "", "", "", ""),
            ]
            code, printed = self._run_main(
                tracks, "selection", ["music_to_serato_sync.py", "--dry-run"]
            )
            self.assertEqual(code, 0)
            self.assertIn("Artist A - Song A", printed)
            self.assertIn("Genre  : Main Stream（現在: (空)）", printed)
            self.assertIn("Group  : #Pop（現在: (空)）", printed)
            self.assertIn("Comment: memo（現在: (空)）", printed)
            self.assertIn("WAV", printed)
            self.assertIn("ファイルが見つかりません", printed)
            self.assertIn("ローカルファイルがないためスキップ: 1曲", printed)
            self.assertIn("DRY-RUN", printed)
            self.assertEqual(mp3.read_bytes(), before)  # 書き換えられていない

    def test_confirm_yes_writes_and_prints_rescan_instruction(self):
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "a.mp3"
            make_minimal_mp3(mp3)
            tracks = [make_track("1", "Song A", "Artist A", "Main Stream", "#Pop", "memo", str(mp3))]
            code, printed = self._run_main(tracks, "selection", ["music_to_serato_sync.py"], ask_result="y")
            self.assertEqual(code, 0)
            self.assertIn("✅ 完了！ 1曲", printed)
            self.assertIn("完了後、Seratoで対象の曲を選んで 右クリック → `Re-scan File Information`（またはSeratoを再起動）を押すと反映されます！", printed)
            self.assertEqual(
                mt.read_file_tags(mp3),
                {"grouping": "#Pop", "comment": "memo", "genre": "Main Stream"},
            )

    def test_skip_numbers_and_skip_rest_flow(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            mp3_1 = d / "a.mp3"
            mp3_2 = d / "b.mp3"
            make_minimal_mp3(mp3_1)
            make_minimal_mp3(mp3_2)
            before_1 = mp3_1.read_bytes()
            before_2 = mp3_2.read_bytes()
            tracks = [
                make_track("1", "Song A", "Artist A", "Main Stream", "#Pop", "memo", str(mp3_1)),
                make_track("2", "Song B", "Artist B", "Dance", "#Soul", "note", str(mp3_2)),
            ]
            code, printed = self._run_main(tracks, "selection", ["music_to_serato_sync.py"], ask_result="1")
            self.assertEqual(code, 0)
            self.assertIn("[スキップ] [1] Artist A - Song A", printed)
            self.assertIn("✅ 完了！ 1曲", printed)
            self.assertEqual(mp3_1.read_bytes(), before_1)  # 1曲目は書き換えられていない
            self.assertNotEqual(mp3_2.read_bytes(), before_2)
            self.assertEqual(
                mt.read_file_tags(mp3_2),
                {"grouping": "#Soul", "comment": "note", "genre": "Dance"},
            )

    def test_confirm_no_does_not_write(self):
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "a.mp3"
            make_minimal_mp3(mp3)
            before = mp3.read_bytes()
            tracks = [make_track("1", "Song A", "Artist A", "Main Stream", "#Pop", "memo", str(mp3))]
            code, printed = self._run_main(tracks, "selection", ["music_to_serato_sync.py"], ask_result="n")
            self.assertEqual(code, 0)
            self.assertIn("書き換えずに終了しました", printed)
            self.assertEqual(mp3.read_bytes(), before)

    def test_confirm_timeout_does_not_write(self):
        with tempfile.TemporaryDirectory() as td:
            mp3 = Path(td) / "a.mp3"
            make_minimal_mp3(mp3)
            before = mp3.read_bytes()
            tracks = [make_track("1", "Song A", "Artist A", "Main Stream", "#Pop", "memo", str(mp3))]
            code, printed = self._run_main(
                tracks, "selection", ["music_to_serato_sync.py"], ask_result=mt.confirm_prompt.TIMED_OUT
            )
            self.assertEqual(code, 0)
            self.assertIn("分間入力がなかったため、今回はファイルを書き換えずに終了しました", printed)
            self.assertEqual(mp3.read_bytes(), before)

    def test_recent_hours_passed_to_fetch(self):
        captured = {}

        def fake_fetch(app_name, hours, **kwargs):
            captured["app"] = app_name
            captured["hours"] = hours
            return [], "recent"

        out = io.StringIO()
        with mock.patch.object(mt, "detect_music_app", return_value="Music"), \
                mock.patch.object(mt, "fetch_target_tracks", side_effect=fake_fetch), \
                mock.patch.object(sys, "argv", ["music_to_serato_sync.py", "--hours", "48"]), \
                contextlib.redirect_stdout(out):
            code = mt.main()
        self.assertEqual(code, 0)
        self.assertEqual(captured, {"app": "Music", "hours": 48.0})
        self.assertIn("直近 48 時間以内に更新された曲", out.getvalue())
        self.assertIn("対象の曲が見つかりませんでした", out.getvalue())

    def test_permission_error_from_fetch_exits_with_error(self):
        out = io.StringIO()
        with mock.patch.object(mt, "detect_music_app", return_value="Music"), \
                mock.patch.object(mt, "fetch_target_tracks",
                                  side_effect=RuntimeError("「Music」を操作する許可がありません。")), \
                mock.patch.object(sys, "argv", ["music_to_serato_sync.py"]), \
                contextlib.redirect_stdout(out):
            code = mt.main()
        self.assertEqual(code, 1)
        self.assertIn("エラー: 「Music」を操作する許可がありません。", out.getvalue())


# ---------------------------------------------------------------------------
# 構文チェック・.command
# ---------------------------------------------------------------------------

class CommandScriptTests(unittest.TestCase):
    def test_python39_syntax(self):
        path = ROOT / "music_to_serato_sync.py"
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
        cmd_path = ROOT / "4_sync_music_to_serato.command"
        res = subprocess.run(["bash", "-n", str(cmd_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue(os.access(cmd_path, os.X_OK), "実行ビットが付いていません")
        script = cmd_path.read_text(encoding="utf-8")
        for needle in (
            "git pull --rebase --autostash",
            "merge_hashtags_db.py",
            "hashtags_db.csv",
            "command -v python3",
            "music_to_serato_sync.py",
            "Enterキーで閉じます",
        ):
            self.assertIn(needle, script)

    def test_command_script_runs_python_and_reports_exit_code(self):
        cmd_path = ROOT / "4_sync_music_to_serato.command"
        script = cmd_path.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cmd = d / "4_sync_music_to_serato.command"
            cmd.write_text(script, encoding="utf-8")
            (d / "music_to_serato_sync.py").write_text(
                "import sys\nprint('エラー: テスト用')\nsys.exit(4)\n", encoding="utf-8"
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
        self.assertEqual(res.returncode, 4)
        self.assertIn("終了コード: 4）", res.stdout)
        self.assertIn("Enterキーで閉じます", res.stdout)
        self.assertIn("エラー: テスト用", res.stdout)


if __name__ == "__main__":
    unittest.main()
