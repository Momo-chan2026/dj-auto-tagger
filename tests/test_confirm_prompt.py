#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""確認画面（空Enterの誤終了防止・30分タイムアウト）のユニットテスト（標準ライブラリのみ / unittest）。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - 空Enterでは終了せず、メッセージを出して再入力になる（空Enter→y / 空Enter→n）
  - 一定時間（既定30分・1800秒）入力がないと TIMED_OUT になり、ファイルを書き換えずに終了する
  - --confirm-timeout 0 でタイムアウトなし、負の値はエラー
  - 標準入力の残りバッファを isatty のときだけ flush する（失敗しても止まらない）
  - dj_tagger.py / itunes_snstrend_tagger.py の確認画面が同じヘルパーを使う
  - 不正な入力・範囲外の番号入力の扱い
"""

import ast
import contextlib
import csv
import io
import os
import sys
import tempfile
import termios
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import confirm_prompt as cp  # noqa: E402
import dj_tagger as dj  # noqa: E402
import itunes_snstrend_tagger as it  # noqa: E402
import snstrend_match as sns  # noqa: E402


class FakeTtyStdin:
    """isatty() が True を返す偽の標準入力（selectの代わりに select_fn を渡して使う）。"""

    def __init__(self, lines=None):
        self.lines = list(lines or [])
        self.readline_calls = 0

    def isatty(self):
        return True

    def fileno(self):
        return 0

    def readline(self):
        self.readline_calls += 1
        if not self.lines:
            return ""
        return self.lines.pop(0)


def _ready_select(captured=None):
    def _select(rlist, wlist, xlist, timeout=None):
        if captured is not None:
            captured.append(timeout)
        return (list(rlist), [], [])
    return _select


def _not_ready_select(captured=None):
    def _select(rlist, wlist, xlist, timeout=None):
        if captured is not None:
            captured.append(timeout)
        return ([], [], [])
    return _select


class AskConfirmationTests(unittest.TestCase):
    def test_empty_enter_reprompts_then_y(self):
        stream = FakeTtyStdin(["\n", "   \n", "y\n"])
        out = io.StringIO()
        with mock.patch("termios.tcflush") as tcflush:
            ans = cp.ask_confirmation(
                timeout_minutes=30, stream=stream, out=out, select_fn=_ready_select()
            )
        self.assertEqual(ans, "y")
        self.assertEqual(out.getvalue().count("空Enterでは終了しません"), 2)
        self.assertIn("反映する場合は y、終了する場合は n を入力してください", out.getvalue())
        self.assertEqual(stream.readline_calls, 3)
        tcflush.assert_called_once_with(stream, termios.TCIFLUSH)

    def test_empty_enter_reprompts_then_n(self):
        stream = FakeTtyStdin(["\n", "N\n"])
        out = io.StringIO()
        with mock.patch("termios.tcflush"):
            ans = cp.ask_confirmation(
                timeout_minutes=30, stream=stream, out=out, select_fn=_ready_select()
            )
        self.assertEqual(ans, "N")
        self.assertEqual(out.getvalue().count("空Enterでは終了しません"), 1)

    def test_empty_enter_with_mocked_input(self):
        # テストで builtins.input を差し替えた場合も同じく空Enterで再入力になる
        out = io.StringIO()
        with mock.patch("termios.tcflush"), \
                mock.patch("builtins.input", side_effect=["", "y"]) as m_input:
            ans = cp.ask_confirmation(
                timeout_minutes=30, stream=FakeTtyStdin(), out=out
            )
        self.assertEqual(ans, "y")
        self.assertEqual(m_input.call_count, 2)
        self.assertIn("空Enterでは終了しません", out.getvalue())

    def test_timeout_returns_timed_out(self):
        stream = FakeTtyStdin([])
        out = io.StringIO()
        captured = []
        with mock.patch("termios.tcflush"):
            res = cp.ask_confirmation(
                timeout_minutes=30, stream=stream, out=out,
                select_fn=_not_ready_select(captured),
            )
        self.assertIs(res, cp.TIMED_OUT)
        self.assertEqual(captured, [1800.0])
        self.assertIn("入力してください", out.getvalue())
        self.assertEqual(stream.readline_calls, 0)

    def test_default_timeout_is_30_minutes(self):
        stream = FakeTtyStdin(["y\n"])
        captured = []
        with mock.patch("termios.tcflush"):
            res = cp.ask_confirmation(stream=stream, out=io.StringIO(),
                                      select_fn=_ready_select(captured))
        self.assertEqual(res, "y")
        self.assertEqual(captured, [1800.0])

    def test_custom_timeout_minutes(self):
        stream = FakeTtyStdin([])
        captured = []
        with mock.patch("termios.tcflush"):
            res = cp.ask_confirmation(timeout_minutes=5, stream=stream, out=io.StringIO(),
                                      select_fn=_not_ready_select(captured))
        self.assertIs(res, cp.TIMED_OUT)
        self.assertEqual(captured, [300.0])

    def test_zero_timeout_disables_timeout(self):
        out = io.StringIO()
        with mock.patch("termios.tcflush"), \
                mock.patch("builtins.input", return_value="y") as m_input:
            res = cp.ask_confirmation(timeout_minutes=0, stream=FakeTtyStdin([]), out=out)
        self.assertEqual(res, "y")
        m_input.assert_called_once_with("入力してください: ")

    def test_eof_returns_end_of_input(self):
        stream = FakeTtyStdin([])  # readline がすぐ "" を返す = EOF
        with mock.patch("termios.tcflush"):
            res = cp.ask_confirmation(timeout_minutes=30, stream=stream, out=io.StringIO(),
                                      select_fn=_ready_select())
        self.assertIs(res, cp.END_OF_INPUT)

        with mock.patch("builtins.input", side_effect=EOFError):
            res2 = cp.ask_confirmation(timeout_minutes=30, stream=io.StringIO(), out=io.StringIO())
        self.assertIs(res2, cp.END_OF_INPUT)

    def test_non_tty_falls_back_to_plain_input(self):
        out = io.StringIO()
        with mock.patch("builtins.input", return_value="3, 7") as m_input:
            res = cp.ask_confirmation(timeout_minutes=30, stream=io.StringIO(), out=out)
        self.assertEqual(res, "3, 7")
        m_input.assert_called_once_with("入力してください: ")

    def test_input_fn_is_used(self):
        out = io.StringIO()
        res = cp.ask_confirmation(timeout_minutes=30, stream=FakeTtyStdin(), out=out,
                                  input_fn=lambda _prompt="": "n")
        self.assertEqual(res, "n")

    def test_select_failure_falls_back_to_plain_input(self):
        stream = FakeTtyStdin([])
        out = io.StringIO()

        def broken_select(rlist, wlist, xlist, timeout=None):
            raise OSError("not selectable")

        with mock.patch("termios.tcflush"), \
                mock.patch("builtins.input", return_value="y"):
            res = cp.ask_confirmation(timeout_minutes=30, stream=stream, out=out,
                                      select_fn=broken_select)
        self.assertEqual(res, "y")

    def test_invalid_or_out_of_range_answers_are_returned_as_is(self):
        # 解釈（反映しない扱い）は各ツール側の parse。ここでは入力をそのまま返すことだけ確認
        for raw in ("abc", "99", "0"):
            stream = FakeTtyStdin([raw + "\n"])
            with mock.patch("termios.tcflush"):
                res = cp.ask_confirmation(timeout_minutes=30, stream=stream, out=io.StringIO(),
                                          select_fn=_ready_select())
            self.assertEqual(res, raw)


class FlushAndFormatTests(unittest.TestCase):
    def test_flush_only_for_tty(self):
        with mock.patch("termios.tcflush") as tcflush:
            self.assertFalse(cp.flush_pending_stdin(io.StringIO()))
            tcflush.assert_not_called()
            stream = FakeTtyStdin()
            self.assertTrue(cp.flush_pending_stdin(stream))
            tcflush.assert_called_once_with(stream, termios.TCIFLUSH)

    def test_flush_errors_are_swallowed(self):
        with mock.patch("termios.tcflush", side_effect=OSError("bad fd")):
            self.assertFalse(cp.flush_pending_stdin(FakeTtyStdin()))

    def test_timeout_note(self):
        self.assertEqual(cp.timeout_note(30), "（※30分間入力がない場合は自動で終了します）")
        self.assertEqual(cp.timeout_note(15), "（※15分間入力がない場合は自動で終了します）")
        self.assertEqual(cp.timeout_note(0), "")
        self.assertEqual(cp.timeout_note(-5), "")
        self.assertIn("30分間入力がない場合は自動で終了します", cp.timeout_note(cp.DEFAULT_TIMEOUT_MINUTES))

    def test_timeout_message(self):
        self.assertEqual(
            cp.timeout_message(30),
            "⏱️ 30分間入力がなかったため、今回はファイルを書き換えずに終了しました（tag_log.csv は残っています）。",
        )
        self.assertEqual(
            cp.timeout_message(10, "⏱️ {minutes}分間入力がなかったため、今回は Music を更新せずに終了しました。"),
            "⏱️ 10分間入力がなかったため、今回は Music を更新せずに終了しました。",
        )

    def test_timeout_seconds(self):
        self.assertEqual(cp.timeout_seconds(30), 1800.0)
        self.assertEqual(cp.timeout_seconds(1), 60.0)
        self.assertIsNone(cp.timeout_seconds(0))
        self.assertIsNone(cp.timeout_seconds(-1))
        self.assertIsNone(cp.timeout_seconds(None))

    def test_python39_syntax_confirm_prompt(self):
        path = ROOT / "confirm_prompt.py"
        source = path.read_text(encoding="utf-8")
        ast.parse(source, filename=str(path), feature_version=(3, 9))


# ---------------------------------------------------------------------------
# dj_tagger.py の確認画面（--review）
# ---------------------------------------------------------------------------

def _fake_read_audio_meta(path):
    return {
        "filename": path.name,
        "title": path.stem,
        "clean_title": path.stem,
        "artist": "OldArtist",
        "genre": "",
        "year": "",
        "grouping": "",
        "comment": "",
        "duration_sec": 200.0,
    }


def _fake_gemini_result(items):
    return [
        {
            "index": item["index"],
            "title": item["title"],
            "artist_en": "New Artist",
            "genre": "House",
            "transition_genre": "",
            "year": "2020",
            "grouping": "#DancePop",
            "comment": "",
            "new_hashtags": [],
        }
        for item in items
    ]


class DjTaggerReviewPromptTests(unittest.TestCase):
    def _run(self, inputs=None, extra_argv=(), wait_line_result=None, wait_line_exc=None):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "tracks"
            folder.mkdir()
            (folder / "song1.mp3").write_bytes(b"audio 1")
            (folder / "song2.mp3").write_bytes(b"audio 2")

            def fake_call_gemini(api_key, model, system_prompt, items, *a, **k):
                return _fake_gemini_result(items)

            written = []
            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--review", "--no-audio", "--no-riddim-search",
                "--no-cache", "--sleep", "0",
            ] + list(extra_argv)

            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}))
                stack.enter_context(mock.patch.object(dj, "CACHE_PATH", Path(td) / ".dj_tagger_cache.json"))
                stack.enter_context(mock.patch.object(dj, "read_audio_meta", side_effect=_fake_read_audio_meta))
                stack.enter_context(mock.patch.object(dj, "call_gemini", side_effect=fake_call_gemini))
                stack.enter_context(mock.patch.object(dj, "write_audio_meta", side_effect=lambda fpath, *a: written.append(fpath.name)))
                stack.enter_context(mock.patch.object(sys, "argv", argv))
                stack.enter_context(contextlib.redirect_stdout(out))
                if wait_line_exc is not None:
                    stack.enter_context(mock.patch.object(cp, "wait_for_input_line", side_effect=wait_line_exc))
                elif wait_line_result is not None:
                    stack.enter_context(mock.patch.object(cp, "wait_for_input_line", return_value=wait_line_result))
                if inputs is not None:
                    stack.enter_context(mock.patch("builtins.input", side_effect=list(inputs)))
                dj.main()

            tag_log_exists = (folder / "tag_log.csv").exists()
            return out.getvalue(), written, tag_log_exists

    def test_prompt_shows_30_minute_timeout_note(self):
        out, written, _ = self._run(inputs=["n"])
        self.assertIn("・今回は反映せず終了する → n + Enter（※30分間入力がない場合は自動で終了します）", out)
        self.assertEqual(written, [])

    def test_confirm_timeout_zero_hides_note(self):
        out, written, _ = self._run(inputs=["n"], extra_argv=["--confirm-timeout", "0"])
        self.assertIn("・今回は反映せず終了する → n + Enter\n", out)
        self.assertNotIn("分間入力がない場合は自動で終了します", out)
        self.assertEqual(written, [])

    def test_empty_enter_then_y_applies(self):
        out, written, _ = self._run(inputs=["", "y"])
        self.assertIn("空Enterでは終了しません", out)
        self.assertEqual(sorted(written), ["song1.mp3", "song2.mp3"])
        self.assertIn("2曲の本番反映が完了しました", out)

    def test_empty_enter_then_n_does_not_write(self):
        out, written, _ = self._run(inputs=["\n", "n"])
        self.assertIn("空Enterでは終了しません", out)
        self.assertEqual(written, [])
        self.assertIn("今回はファイルを書き換えずに終了しました", out)

    def test_timeout_exits_cleanly_without_writing(self):
        out, written, tag_log_exists = self._run(wait_line_result=cp.TIMED_OUT)
        self.assertIn(
            "⏱️ 30分間入力がなかったため、今回はファイルを書き換えずに終了しました（tag_log.csv は残っています）。",
            out,
        )
        self.assertEqual(written, [])
        self.assertTrue(tag_log_exists)

    def test_timeout_message_uses_configured_minutes(self):
        out, written, _ = self._run(extra_argv=["--confirm-timeout", "15"], wait_line_result=cp.TIMED_OUT)
        self.assertIn("⏱️ 15分間入力がなかったため", out)
        self.assertEqual(written, [])

    def test_eof_exits_cleanly_without_writing(self):
        out, written, _ = self._run(wait_line_result=cp.END_OF_INPUT)
        self.assertEqual(written, [])
        self.assertIn("今回はファイルを書き換えずに終了しました（tag_log.csv は残っています）。", out)

    def test_skip_number_and_out_of_range_and_invalid(self):
        # 番号指定スキップ
        out, written, _ = self._run(inputs=["1"])
        self.assertEqual(written, ["song2.mp3"])
        self.assertIn("[スキップ] [1] song1.mp3", out)

        # 範囲外の番号 → 反映しない（これまでどおり）
        out, written, _ = self._run(inputs=["99"])
        self.assertEqual(written, [])
        self.assertIn("今回はファイルを書き換えずに終了しました", out)

        # 数値でない入力 → 反映しない（これまでどおり）
        out, written, _ = self._run(inputs=["abc"])
        self.assertEqual(written, [])
        self.assertIn("今回はファイルを書き換えずに終了しました", out)

        # 混在（範囲内の番号＋範囲外）は範囲内だけスキップ
        out, written, _ = self._run(inputs=["1, 99"])
        self.assertEqual(written, ["song2.mp3"])

    def test_negative_confirm_timeout_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "tracks"
            folder.mkdir()
            (folder / "a.mp3").write_bytes(b"audio")
            argv = ["dj_tagger.py", str(folder), "--review", "--confirm-timeout", "-1"]
            err = io.StringIO()
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(sys, "argv", argv), \
                    contextlib.redirect_stderr(err):
                with self.assertRaises(SystemExit) as cm:
                    dj.main()
            self.assertEqual(cm.exception.code, 2)
            self.assertIn("--confirm-timeout", err.getvalue())


# ---------------------------------------------------------------------------
# itunes_snstrend_tagger.py の確認画面
# ---------------------------------------------------------------------------

class ItunesTaggerReviewPromptTests(unittest.TestCase):
    def _run(self, inputs=None, extra_argv=(), wait_line_result=None):
        matcher = sns.TrendMatcher([
            {"title": "Housewife", "artist": "Tate McRae", "date": "2026-12-05", "url": "https://example.invalid/h"},
        ])
        tracks = [
            {"pid": "P1", "name": "Housewife", "artist": "Tate McRae", "grouping": "#Pop"},
        ]
        out = io.StringIO()
        argv = ["itunes_snstrend_tagger.py"] + list(extra_argv)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(sys, "argv", argv))
            stack.enter_context(mock.patch.object(it, "load_trend_matcher", return_value=matcher))
            stack.enter_context(mock.patch.object(it, "detect_music_app", return_value="Music"))
            stack.enter_context(mock.patch.object(it, "fetch_tracks_by_keywords", return_value=tracks))
            stack.enter_context(mock.patch.object(it, "fetch_music_tracks", return_value=tracks))
            apply_mock = stack.enter_context(mock.patch.object(it, "apply_candidates", return_value=(1, 0, 0)))
            stack.enter_context(contextlib.redirect_stdout(out))
            if wait_line_result is not None:
                stack.enter_context(mock.patch.object(cp, "wait_for_input_line", return_value=wait_line_result))
            if inputs is not None:
                stack.enter_context(mock.patch("builtins.input", side_effect=list(inputs)))
            rc = it.main()
        return rc, out.getvalue(), apply_mock

    def test_prompt_shows_30_minute_timeout_note(self):
        rc, out, apply_mock = self._run(inputs=["n"])
        self.assertEqual(rc, 0)
        self.assertIn("・今回は反映せず終了する → n + Enter（※30分間入力がない場合は自動で終了します）", out)
        apply_mock.assert_not_called()
        self.assertIn("今回は Music を更新せずに終了しました。", out)

    def test_empty_enter_then_y_applies(self):
        rc, out, apply_mock = self._run(inputs=["", "y"])
        self.assertEqual(rc, 0)
        self.assertIn("空Enterでは終了しません", out)
        apply_mock.assert_called_once()
        args, _kwargs = apply_mock.call_args
        self.assertEqual(args[0], "Music")
        self.assertEqual([c[0]["pid"] for c in args[1]], ["P1"])
        self.assertEqual(args[2], set())

    def test_empty_enter_then_n_does_not_apply(self):
        rc, out, apply_mock = self._run(inputs=["", "n"])
        self.assertEqual(rc, 0)
        apply_mock.assert_not_called()

    def test_timeout_exits_cleanly_without_applying(self):
        rc, out, apply_mock = self._run(wait_line_result=cp.TIMED_OUT)
        self.assertEqual(rc, 0)
        apply_mock.assert_not_called()
        self.assertIn("⏱️ 30分間入力がなかったため、今回は Music を更新せずに終了しました。", out)

    def test_eof_exits_cleanly_without_applying(self):
        rc, out, apply_mock = self._run(wait_line_result=cp.END_OF_INPUT)
        self.assertEqual(rc, 0)
        apply_mock.assert_not_called()
        self.assertIn("今回は Music を更新せずに終了しました。", out)

    def test_skip_number_out_of_range_and_invalid(self):
        rc, out, apply_mock = self._run(inputs=["1"])
        self.assertEqual(rc, 0)
        apply_mock.assert_called_once()
        self.assertEqual(apply_mock.call_args[0][2], {1})

        rc, out, apply_mock = self._run(inputs=["99"])
        self.assertEqual(rc, 0)
        apply_mock.assert_not_called()

        rc, out, apply_mock = self._run(inputs=["abc"])
        self.assertEqual(rc, 0)
        apply_mock.assert_not_called()

        rc, out, apply_mock = self._run(inputs=["3, 7"], extra_argv=["--confirm-timeout", "10"])
        # 候補1曲なので範囲外 → 反映しない
        self.assertEqual(rc, 0)
        apply_mock.assert_not_called()
        self.assertIn("（※10分間入力がない場合は自動で終了します）", out)

    def test_negative_confirm_timeout_is_rejected(self):
        err = io.StringIO()
        with mock.patch.object(sys, "argv", ["itunes_snstrend_tagger.py", "--confirm-timeout", "-1"]), \
                contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as cm:
                it.main()
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("--confirm-timeout", err.getvalue())


if __name__ == "__main__":
    unittest.main()
