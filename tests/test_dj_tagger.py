#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dj_tagger.py のユニットテスト（標準ライブラリのみ / unittest）。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - 429(レート制限)を踏んだモデルを覚えて後回しにする（毎バッチ30秒無駄に待たない）
  - 503 / タイムアウト時の再試行とモデル切替
  - 全モデル失敗時の長めの待機後の再挑戦（2パス目）
  - バッチ分割再試行（8曲 → 4+4 → 2+2、音声クリップのindex付け替え）
  - 解析キャッシュ（保存・途中再開・ファイル変更やルール変更での無効化）
  - main() の途中再開（一部失敗 → 再実行でキャッシュから読込 → 残りだけ解析）
"""

import contextlib
import hashlib
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dj_tagger as dj  # noqa: E402


# ---------------------------------------------------------------------------
# テスト用の偽 Gemini API
# ---------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, payload):
        self._data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def ok_body(results):
    return {
        "candidates": [
            {"content": {"parts": [{"text": json.dumps(results, ensure_ascii=False)}]}}
        ]
    }


def make_http_error(code, body="error"):
    fp = io.BytesIO(body.encode("utf-8"))
    return urllib.error.HTTPError("https://example.invalid", code, "err", {}, fp)


def model_from_url(url):
    # .../models/gemini-3.8-flash:generateContent?key=...
    return url.split("/models/")[1].split(":")[0]


class FakeApi:
    """urllib.request.urlopen の差し替え。

    handlers: model名 -> 応答のリスト（末尾は繰り返し使う）
              応答が Exception ならその例外を投げる / リストなら成功レスポンス /
              callable なら req を受け取って応答を返す
    """

    def __init__(self, handlers):
        self.handlers = handlers
        self.calls = []  # 呼ばれたモデル名の順番

    def __call__(self, req, timeout=None):
        model = model_from_url(req.full_url)
        self.calls.append(model)
        if model not in self.handlers:
            raise AssertionError("テストにないモデルが呼ばれた: " + model)
        handler = self.handlers[model]
        if callable(handler):
            res = handler(req)
        elif len(handler) > 1:
            res = handler.pop(0)
        else:
            res = handler[0]
        if isinstance(res, Exception):
            raise res
        if isinstance(res, dict) and "candidates" in res:
            return FakeResponse(res)
        return FakeResponse(ok_body(res))


def sample_items(n=1):
    return [
        {
            "index": i,
            "filename": "song%d.mp3" % i,
            "title": "Song %d" % i,
            "clean_title": "Song %d" % i,
            "artist": "Artist",
            "has_year": False,
        }
        for i in range(n)
    ]


def sample_result(i):
    return {
        "index": i,
        "title": "Song %d" % i,
        "artist_en": "Artist EN",
        "genre": "House",
        "transition_genre": "",
        "year": "2020",
        "grouping": "#DancePop",
        "comment": "",
        "new_hashtags": [],
    }


# ---------------------------------------------------------------------------
# 1. モデルの優先順位・429/503/タイムアウト対策
# ---------------------------------------------------------------------------

class ModelSchedulerTests(unittest.TestCase):
    def test_ordered_puts_rate_limited_model_last(self):
        sched = dj.ModelScheduler("gemini-3.8-flash")
        self.assertEqual(
            sched.ordered(),
            ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.5-flash"],
        )
        sched.mark_rate_limited("gemini-3.8-flash")
        self.assertEqual(
            sched.ordered(),
            ["gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-3.8-flash"],
        )
        self.assertGreater(sched.cooldown_remaining("gemini-3.8-flash"), 0)
        sched.clear_cooldown("gemini-3.8-flash")
        self.assertEqual(sched.ordered()[0], "gemini-3.8-flash")

    def test_cooldown_expires(self):
        sched = dj.ModelScheduler("gemini-3.8-flash", cooldown_429=0.02)
        sched.mark_rate_limited("gemini-3.8-flash")
        self.assertEqual(sched.ordered()[0], "gemini-3.5-flash-lite")
        import time as _time
        _time.sleep(0.05)
        self.assertEqual(sched.ordered()[0], "gemini-3.8-flash")


class CallGeminiTests(unittest.TestCase):
    def _run(self, api, items=None, scheduler=None, model="gemini-3.8-flash"):
        sleeps = []

        def fake_sleep(sec):
            sleeps.append(sec)

        with mock.patch.object(dj.urllib.request, "urlopen", api), \
                mock.patch.object(dj.time, "sleep", side_effect=fake_sleep):
            result = dj.call_gemini(
                "KEY", model, "sys", items if items is not None else sample_items(1),
                scheduler=scheduler,
            )
        return result, sleeps

    def test_429_immediately_falls_back_without_30s_wait_and_is_sticky(self):
        api = FakeApi({
            "gemini-3.8-flash": [make_http_error(429)],
            "gemini-3.5-flash-lite": [[sample_result(0)]],
        })
        sched = dj.ModelScheduler("gemini-3.8-flash")

        res1, sleeps1 = self._run(api, scheduler=sched)
        self.assertEqual(res1, [sample_result(0)])
        # 429 は待たずに即切替（以前は 5+10+15=30秒 待っていた）
        self.assertEqual(sleeps1, [])
        self.assertEqual(api.calls, ["gemini-3.8-flash", "gemini-3.5-flash-lite"])

        # 2バッチ目以降は、最初から学習済みのモデル(lite)を叩く
        api.calls.clear()
        res2, sleeps2 = self._run(api, scheduler=sched)
        self.assertEqual(res2, [sample_result(0)])
        self.assertEqual(sleeps2, [])
        self.assertEqual(api.calls, ["gemini-3.5-flash-lite"])

    def test_503_retries_same_model_with_backoff_then_succeeds(self):
        api = FakeApi({
            "gemini-3.8-flash": [make_http_error(503), make_http_error(503), [sample_result(0)]],
        })
        res, sleeps = self._run(api)
        self.assertEqual(res, [sample_result(0)])
        self.assertEqual(api.calls, ["gemini-3.8-flash"] * 3)
        self.assertEqual(sleeps, [5, 10])

    def test_503_exhausted_switches_model(self):
        api = FakeApi({
            "gemini-3.8-flash": [make_http_error(503)],
            "gemini-3.5-flash-lite": [[sample_result(0)]],
        })
        res, sleeps = self._run(api)
        self.assertEqual(res, [sample_result(0)])
        self.assertEqual(
            api.calls,
            ["gemini-3.8-flash", "gemini-3.8-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite"],
        )
        self.assertEqual(sleeps, [5, 10])

    def test_timeout_retries_once_then_switches_model(self):
        timeout_err = socket.timeout("The read operation timed out")
        api = FakeApi({
            "gemini-3.8-flash": [timeout_err],
            "gemini-3.5-flash-lite": [[sample_result(0)]],
        })
        res, sleeps = self._run(api)
        self.assertEqual(res, [sample_result(0)])
        self.assertEqual(
            api.calls,
            ["gemini-3.8-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite"],
        )
        self.assertEqual(sleeps, [5])

    def test_all_models_fail_then_second_pass_succeeds(self):
        # 1パス目: 3.8=429, lite=503x3, flash=503x3 → 2パス目(25秒待機後)に flash が成功
        api = FakeApi({
            "gemini-3.8-flash": [make_http_error(429)],
            "gemini-3.5-flash-lite": [make_http_error(503)],
            "gemini-3.5-flash": [make_http_error(503)] * 3 + [[sample_result(0)]],
        })
        res, sleeps = self._run(api)
        self.assertEqual(res, [sample_result(0)])
        # 2パス目の前に 25秒 の長めの待機が入る
        self.assertIn(dj.SECOND_PASS_WAIT_SEC, sleeps)
        self.assertEqual(sleeps.count(dj.SECOND_PASS_WAIT_SEC), 1)
        # 3.8-flash は 429 のあと冷却される（lite/flash より解除が遅い）ので、2パス目でも最初には呼ばれない
        self.assertEqual(api.calls.count("gemini-3.8-flash"), 1)
        self.assertEqual(api.calls[-1], "gemini-3.5-flash")

    def test_all_models_fail_both_passes_raises_runtime_error(self):
        api = FakeApi({
            "gemini-3.8-flash": [make_http_error(503)],
            "gemini-3.5-flash-lite": [make_http_error(503)],
            "gemini-3.5-flash": [make_http_error(503)],
        })
        with self.assertRaises(RuntimeError):
            self._run(api)

    def test_fatal_http_error_is_not_retried(self):
        api = FakeApi({
            "gemini-3.8-flash": [make_http_error(403)],
        })
        with self.assertRaises(dj.FatalGeminiError):
            self._run(api)
        self.assertEqual(api.calls, ["gemini-3.8-flash"])

    def test_bad_json_response_is_retried(self):
        bad = {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}
        api = FakeApi({
            "gemini-3.8-flash": [bad, [sample_result(0)]],
        })
        res, sleeps = self._run(api)
        self.assertEqual(res, [sample_result(0)])
        self.assertEqual(api.calls, ["gemini-3.8-flash", "gemini-3.8-flash"])

    def test_expired_deadline_stops_immediately(self):
        api = FakeApi({"gemini-3.8-flash": [[sample_result(0)]]})
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            with self.assertRaises(RuntimeError):
                dj.call_gemini("KEY", "gemini-3.8-flash", "sys", sample_items(1),
                               deadline=time.time() - 1)
        self.assertEqual(api.calls, [])


# ---------------------------------------------------------------------------
# 2. バッチ分割再試行
# ---------------------------------------------------------------------------

class SplitBatchTests(unittest.TestCase):
    def test_split_on_failure_and_partial_failure(self):
        calls = []

        def fake_call(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
            calls.append([it["index"] for it in items])
            titles = [it["title"] for it in items]
            if "bad" in titles or len(items) > 4:
                raise RuntimeError("Gemini API HTTP 503")
            return [{"index": it["index"], "artist_en": "A", "genre": "House"} for it in items]

        items = [
            {"index": i, "title": ("bad" if i == 5 else "song%d" % i), "artist": "a%d" % i}
            for i in range(8)
        ]
        with mock.patch.object(dj, "call_gemini", side_effect=fake_call):
            results, failed = dj.call_gemini_with_split("KEY", "m", "sys", items, min_split_size=2)

        self.assertEqual(sorted(r["index"] for r in results), [0, 1, 2, 3, 6, 7])
        self.assertEqual(sorted(failed), [4, 5])
        # 8(失敗) → 4+4 → 右4(失敗) → 2+2（各サブバッチ内では index が 0,1 に振り直される）
        self.assertEqual(calls[0], [0, 1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(calls[1], [0, 1, 2, 3])
        self.assertEqual(calls[2], [0, 1, 2, 3])
        self.assertEqual(calls[3], [0, 1])
        self.assertEqual(calls[4], [0, 1])
        self.assertEqual(len(calls), 5)

    def test_split_remaps_audio_clips(self):
        seen = []

        def fake_call(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
            seen.append(([it["index"] for it in items], [idx for idx, _ in (audio_clips or [])]))
            if len(items) > 2:
                raise RuntimeError("timeout")
            return [{"index": it["index"], "genre": "Latin Trap"} for it in items]

        items = [{"index": i, "title": "t%d" % i} for i in range(4)]
        clips = [(0, "AAA"), (1, "BBB"), (2, "CCC"), (3, "DDD")]
        with mock.patch.object(dj, "call_gemini", side_effect=fake_call):
            results, failed = dj.call_gemini_with_split(
                "KEY", "m", "sys", items, audio_clips=clips, min_split_size=2
            )
        self.assertEqual(failed, [])
        self.assertEqual(sorted(r["index"] for r in results), [0, 1, 2, 3])
        self.assertEqual(results[2]["index"], 2)
        # 4曲(失敗) → 2+2。それぞれのサブバッチ内で index と音声クリップが 0,1 に振り直される
        self.assertEqual(seen[0], ([0, 1, 2, 3], [0, 1, 2, 3]))
        self.assertEqual(seen[1], ([0, 1], [0, 1]))
        self.assertEqual(seen[2], ([0, 1], [0, 1]))

    def test_fatal_error_is_not_split(self):
        calls = []

        def fake_call(*args, **kwargs):
            calls.append(1)
            raise dj.FatalGeminiError("HTTP 403")

        with mock.patch.object(dj, "call_gemini", side_effect=fake_call):
            with self.assertRaises(dj.FatalGeminiError):
                dj.call_gemini_with_split("KEY", "m", "sys", sample_items(8))
        self.assertEqual(len(calls), 1)

    def test_batch_deadline_limits_total_split_time(self):
        import time as _time
        calls = []

        def slow_fail(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
            calls.append(len(items))
            _time.sleep(0.05)
            raise RuntimeError("timeout")

        items = sample_items(8)
        with mock.patch.object(dj, "call_gemini", side_effect=slow_fail):
            results, failed = dj.call_gemini_with_split(
                "KEY", "m", "sys", items, deadline=_time.time() + 0.02
            )
        # 時間切れなので最初の1回だけで打ち切り、分割再試行はしない
        self.assertEqual(results, [])
        self.assertEqual(sorted(failed), list(range(8)))
        self.assertEqual(calls, [8])

    def test_expired_deadline_returns_all_failed_without_calls(self):
        import time as _time
        calls = []

        def fake_call(*args, **kwargs):
            calls.append(1)
            return []

        with mock.patch.object(dj, "call_gemini", side_effect=fake_call):
            results, failed = dj.call_gemini_with_split(
                "KEY", "m", "sys", sample_items(4), deadline=_time.time() - 1
            )
        self.assertEqual(results, [])
        self.assertEqual(sorted(failed), [0, 1, 2, 3])
        self.assertEqual(calls, [])


# ---------------------------------------------------------------------------
# 3. キャッシュ（途中再開）
# ---------------------------------------------------------------------------

class CacheTests(unittest.TestCase):
    def test_cache_store_lookup_and_file_change_invalidation(self):
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "song.mp3"
            f.write_bytes(b"abc")
            tracks = {}
            dj.cache_store(tracks, f, {"index": 3, "genre": "House", "new_hashtags": []})
            # index はバッチ内位置なので保存しない
            self.assertNotIn("index", tracks["song.mp3"]["result"])
            got = dj.cache_lookup(tracks, f)
            self.assertEqual(got["genre"], "House")
            # ファイルが変わった（サイズ・mtime 変化）らキャッシュは無効
            f.write_bytes(b"abcdefgh")
            self.assertIsNone(dj.cache_lookup(tracks, f))

    def test_cache_file_roundtrip_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as td:
            cp = Path(td) / ".dj_tagger_cache.json"
            cache = {"version": dj.CACHE_VERSION, "folders": {"/music/a": {"rules": {}, "tracks": {}, "updated_at": ""}}}
            self.assertTrue(dj.save_cache_file(cache, cp))
            loaded = dj.load_cache_file(cp)
            self.assertIn("/music/a", loaded["folders"])
            # 壊れたファイルでも落ちずに空キャッシュ扱い
            cp.write_text("{broken", encoding="utf-8")
            loaded = dj.load_cache_file(cp)
            self.assertEqual(loaded["folders"], {})

    def test_cache_rules_allow_added_tags_but_invalidate_changed_rules(self):
        db = [{"hashtag": "#Pop", "description": "pop", "example_genres": "Main Stream"}]
        artist = [("ファルッコ", "Farruko")]
        rules = dj.cache_rules_for_run("gemini-3.8-flash", db, artist)

        self.assertEqual(dj.check_cache_rules(rules, "gemini-3.8-flash", db, artist), "")

        # 実行中に新しいタグが自動追加された（追加だけ）→ キャッシュは使える
        db_added = db + [{"hashtag": "#NewTag", "description": "new", "example_genres": "X"}]
        self.assertEqual(dj.check_cache_rules(rules, "gemini-3.8-flash", db_added, artist), "")

        # 既存タグの定義が変わった → 使わない
        db_changed = [{"hashtag": "#Pop", "description": "changed", "example_genres": "Main Stream"}]
        self.assertTrue(dj.check_cache_rules(rules, "gemini-3.8-flash", db_changed, artist))
        # タグが消えた → 使わない
        self.assertTrue(dj.check_cache_rules(rules, "gemini-3.8-flash", [], artist))
        # アーティスト辞書が変わった → 使わない
        self.assertTrue(dj.check_cache_rules(rules, "gemini-3.8-flash", db, [("ファルッコ", "Farruko2")]))
        # モデル設定が変わった → 使わない
        self.assertTrue(dj.check_cache_rules(rules, "gemini-3.5-flash", db, artist))


# ---------------------------------------------------------------------------
# 4. main() の途中再開（一部失敗 → 再実行でキャッシュから読込）
# ---------------------------------------------------------------------------

def fake_read_audio_meta(path):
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


def main_fake_result(items):
    return [
        {
            "index": it["index"],
            "title": it["title"],
            "artist_en": "New Artist",
            "genre": "House",
            "transition_genre": "",
            "year": "2020",
            "grouping": "#DancePop",
            "comment": "",
            "new_hashtags": [],
        }
        for it in items
    ]


class MainResumeTests(unittest.TestCase):
    def test_partial_failure_then_resume_from_cache(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "Rebuld 2"
            folder.mkdir()
            for i in range(1, 6):
                (folder / ("song%d.mp3" % i)).write_bytes(b"fake audio %d" % i)

            cache_path = Path(td) / ".dj_tagger_cache.json"
            fail_names = {"song3.mp3"}
            call_log = []
            written = []

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
                call_log.append([it["filename"] for it in items])
                if any(it["filename"] in fail_names for it in items):
                    raise RuntimeError("Gemini API HTTP 503: 混雑")
                return main_fake_result(items)

            def fake_write(fpath, *args):
                written.append(fpath.name)

            def run_main(answer):
                out = io.StringIO()
                argv = [
                    "dj_tagger.py", str(folder), "--review", "--no-audio", "--no-riddim-search",
                    "--sleep", "0", "--batch-size", "2",
                ]
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                        mock.patch.object(dj, "CACHE_PATH", cache_path), \
                        mock.patch.object(dj, "read_audio_meta", side_effect=fake_read_audio_meta), \
                        mock.patch.object(dj, "call_gemini", side_effect=fake_call_gemini), \
                        mock.patch.object(dj, "write_audio_meta", side_effect=fake_write), \
                        mock.patch.object(sys, "argv", argv), \
                        mock.patch("builtins.input", return_value=answer), \
                        contextlib.redirect_stdout(out):
                    dj.main()
                return out.getvalue()

            # --- 1回目: song3 を含むバッチだけ失敗（song3, song4 は解析できず） ---
            out1 = run_main("n")
            self.assertIn("テスト解析完了", out1)
            self.assertIn("解析できなかった曲が 2曲あります", out1)
            # 失敗した2曲はテスト結果に含まれない（song1, song2, song5 の3曲）
            self.assertEqual(call_log, [
                ["song1.mp3", "song2.mp3"],
                ["song3.mp3", "song4.mp3"],
                ["song5.mp3"],
            ])
            self.assertEqual(written, [])  # "n" なので書き換えなし

            cache = dj.load_cache_file(cache_path)
            folder_cache = cache["folders"][str(folder.resolve())]
            self.assertEqual(sorted(folder_cache["tracks"].keys()), ["song1.mp3", "song2.mp3", "song5.mp3"])

            tag_log = (folder / "tag_log.csv").read_text(encoding="utf-8-sig").splitlines()
            self.assertEqual(len(tag_log), 1 + 3)  # ヘッダー + 3曲

            # --- 2回目: 今度は全曲成功する。キャッシュ済み3曲は Gemini を呼ばない ---
            fail_names.clear()
            call_log.clear()
            out2 = run_main("y")
            self.assertIn("[キャッシュから読込: 3曲]", out2)
            # 新規解析は残り2曲のバッチだけ
            self.assertEqual(call_log, [["song3.mp3", "song4.mp3"]])
            self.assertIn("テスト解析完了", out2)
            self.assertEqual(sorted(written), ["song1.mp3", "song2.mp3", "song3.mp3", "song4.mp3", "song5.mp3"])

            tag_log = (folder / "tag_log.csv").read_text(encoding="utf-8-sig").splitlines()
            self.assertEqual(len(tag_log), 1 + 5)

            # 3回目は全曲キャッシュから（Gemini呼び出しゼロ）
            call_log.clear()
            out3 = run_main("n")
            self.assertIn("[キャッシュから読込: 5曲]", out3)
            self.assertEqual(call_log, [])

    def test_cache_is_ignored_when_artist_dict_or_rules_change(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "tracks"
            folder.mkdir()
            (folder / "a.mp3").write_bytes(b"audio")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            calls = []

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
                calls.append([it["filename"] for it in items])
                return main_fake_result(items)

            def run_main(artist_path):
                out = io.StringIO()
                argv = ["dj_tagger.py", str(folder), "--review", "--no-audio", "--no-riddim-search", "--sleep", "0"]
                with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                        mock.patch.object(dj, "CACHE_PATH", cache_path), \
                        mock.patch.object(dj, "ARTIST_DICT_PATH", artist_path), \
                        mock.patch.object(dj, "read_audio_meta", side_effect=fake_read_audio_meta), \
                        mock.patch.object(dj, "call_gemini", side_effect=fake_call_gemini), \
                        mock.patch.object(dj, "write_audio_meta", side_effect=lambda *a: None), \
                        mock.patch.object(sys, "argv", argv), \
                        mock.patch("builtins.input", return_value="n"), \
                        contextlib.redirect_stdout(out):
                    dj.main()
                return out.getvalue()

            artist_path = Path(td) / "artist_dict.csv"
            artist_path.write_text("表記ゆれ・カタカナ,正しい英語表記\nファルッコ,Farruko\n", encoding="utf-8-sig")
            out1 = run_main(artist_path)
            self.assertNotIn("キャッシュから読込", out1)
            self.assertEqual(len(calls), 1)

            # 同じ条件ならキャッシュから
            out2 = run_main(artist_path)
            self.assertIn("[キャッシュから読込: 1曲]", out2)
            self.assertEqual(len(calls), 1)

            # アーティスト辞書が変わったらキャッシュを使わない
            artist_path.write_text("表記ゆれ・カタカナ,正しい英語表記\nファルッコ,FarrukoX\n", encoding="utf-8-sig")
            out3 = run_main(artist_path)
            self.assertIn("前回のキャッシュは使えません", out3)
            self.assertEqual(len(calls), 2)

    def test_no_cache_flag_disables_cache(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "tracks"
            folder.mkdir()
            (folder / "a.mp3").write_bytes(b"audio")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            calls = []

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
                calls.append(1)
                return main_fake_result(items)

            out = io.StringIO()
            argv = ["dj_tagger.py", str(folder), "--dry-run", "--no-audio", "--no-riddim-search", "--sleep", "0", "--no-cache"]
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(dj, "CACHE_PATH", cache_path), \
                    mock.patch.object(dj, "read_audio_meta", side_effect=fake_read_audio_meta), \
                    mock.patch.object(dj, "call_gemini", side_effect=fake_call_gemini), \
                    mock.patch.object(sys, "argv", argv), \
                    contextlib.redirect_stdout(out):
                dj.main()
            self.assertFalse(cache_path.exists())
            self.assertEqual(len(calls), 1)


# ---------------------------------------------------------------------------
# 5. Latin Pop 廃止 → #LatinPop タグ化
# ---------------------------------------------------------------------------

class LatinPopAbolitionTests(unittest.TestCase):
    def test_latin_pop_not_in_allowed_genres(self):
        self.assertNotIn("Latin Pop", dj.ALLOWED_GENRES)
        # 代替の振り分け先が許可リストに残っていること
        for g in ("Main Stream", "Dance", "R & B", "Reggaeton", "Latin Afro", "Latin House", "Bachata", "Salsa", "World"):
            self.assertIn(g, dj.ALLOWED_GENRES)

    def test_hashtags_db_has_latinpop_and_examples_have_no_latin_pop(self):
        rows = dj.load_hashtags_db()
        by_tag = {r["hashtag"]: r for r in rows}
        self.assertIn("#LatinPop", by_tag)
        self.assertIn("Main Stream", by_tag["#LatinPop"]["example_genres"])
        # World はラテン曲の例ジャンルから外れている（2026-12-21 厳格化）
        self.assertNotIn("World", by_tag["#LatinPop"]["example_genres"])
        self.assertNotIn("World", by_tag["#Navidad"]["example_genres"])
        # 廃止したジャンル名が example_genres に残っていないこと
        for r in rows:
            self.assertNotIn("Latin Pop", r["example_genres"], r["hashtag"])
        # A〜Z 順（#を除いた小文字名）で並んでいること
        keys = [r["hashtag"].lstrip("#").lower() for r in rows]
        self.assertEqual(keys, sorted(keys))

    def test_system_prompt_forbids_latin_pop_and_requires_latinpop_tag(self):
        db_rows = dj.load_hashtags_db()
        prompt = dj.build_system_prompt(db_rows, [])
        self.assertIn("`Latin Pop` は廃止", prompt)
        self.assertIn("絶対に使わない", prompt)
        self.assertIn("`#LatinPop`", prompt)
        self.assertIn("#LatinPop:", prompt)  # DBの説明もプロンプトに入る
        self.assertIn("ラテンポップス -> `Main Stream` または `Dance`", prompt)
        self.assertNotIn("ラテンポップス -> `Main Stream` や `World`", prompt)
        self.assertNotIn("その他ラテン系 -> `World`", prompt)
        # 許可ジャンル一覧に Latin Pop が入らない
        genre_line = [ln for ln in prompt.splitlines() if ln.strip().startswith("Main Stream, Cumbia")][0]
        self.assertNotIn("Latin Pop", genre_line)

    def test_resolve_genre_maps_latin_pop_to_allowed_genre(self):
        genre, is_latin_pop = dj.resolve_genre("Latin Pop", "")
        self.assertTrue(is_latin_pop)
        self.assertEqual(genre, dj.LATIN_POP_FALLBACK_GENRE)
        self.assertEqual(genre, "Main Stream")
        self.assertIn(genre, dj.ALLOWED_GENRES)
        # 大文字小文字・空白・記号のゆれ
        for variant in ("latin pop", "LatinPop", "LATIN POP", " Latin  Pop "):
            g, lp = dj.resolve_genre(variant, "")
            self.assertTrue(lp, variant)
            self.assertEqual(g, "Main Stream")
        # 許可ジャンルはそのまま
        self.assertEqual(dj.resolve_genre("Reggaeton", ""), ("Reggaeton", False))
        self.assertEqual(dj.resolve_genre("Main Stream", ""), ("Main Stream", False))
        # 許可リストにないAI値は、元ファイルの許可ジャンルにフォールバック（従来どおり）
        self.assertEqual(dj.resolve_genre("Pop", "House"), ("House", False))
        # 元ファイルの genre が Latin Pop だった場合も振り替える
        self.assertEqual(dj.resolve_genre("", "Latin Pop"), ("Main Stream", True))
        # どれも該当なしは Main Stream
        self.assertEqual(dj.resolve_genre("Holiday", "Holiday"), ("Main Stream", False))

    def test_ensure_latinpop_tag(self):
        self.assertEqual(dj.ensure_latinpop_tag(""), "#LatinPop")
        self.assertEqual(dj.ensure_latinpop_tag("#Pop"), "#Pop, #LatinPop")
        # すでにあるなら重複させない・表記ゆれを統一
        self.assertEqual(dj.ensure_latinpop_tag("#LatinPop, #Pop"), "#LatinPop, #Pop")
        self.assertEqual(dj.ensure_latinpop_tag("#Pop, #latinpop"), "#Pop, #LatinPop")
        self.assertEqual(dj.ensure_latinpop_tag("#Pop, #LatinPop, #LatinPop"), "#Pop, #LatinPop")
        self.assertTrue(dj.has_latinpop_tag("#Navidad, #LatinPop"))
        self.assertFalse(dj.has_latinpop_tag("#Navidad, #Pop"))

    def test_main_replaces_latin_pop_genre_and_adds_grouping_tag(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "latin"
            folder.mkdir()
            (folder / "track1.mp3").write_bytes(b"audio1")
            (folder / "track2.mp3").write_bytes(b"audio2")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            written = []

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                # 2曲目は元ファイルの genre が Latin Pop のまま残っているケース
                meta["genre"] = "Latin Pop" if path.name == "track2.mp3" else ""
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
                res = []
                for it in items:
                    r = main_fake_result([it])[0]
                    if it["filename"] == "track1.mp3":
                        # AIが誤って廃止ジャンルを返したケース（タグは付け忘れ）
                        r["genre"] = "Latin Pop"
                        r["grouping"] = "#Pop"
                    else:
                        # AIの genre は許可リスト外、元ファイルが Latin Pop だったケース
                        r["genre"] = ""
                        r["grouping"] = "#Navidad"
                    res.append(r)
                return res

            def fake_write(fpath, new_title, new_artist, new_genre, year, grouping, comment, album_artist=""):
                written.append((fpath.name, new_genre, grouping))

            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--review", "--no-audio", "--no-riddim-search",
                "--sleep", "0", "--no-cache",
            ]
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(dj, "CACHE_PATH", cache_path), \
                    mock.patch.object(dj, "read_audio_meta", side_effect=fake_meta), \
                    mock.patch.object(dj, "call_gemini", side_effect=fake_call_gemini), \
                    mock.patch.object(dj, "write_audio_meta", side_effect=fake_write), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch("builtins.input", return_value="y"), \
                    contextlib.redirect_stdout(out):
                dj.main()

            by_name = {name: (genre, group) for name, genre, group in written}
            self.assertEqual(by_name["track1.mp3"][0], "Main Stream")
            self.assertEqual(by_name["track1.mp3"][1], "#Pop, #LatinPop")
            self.assertEqual(by_name["track2.mp3"][0], "Main Stream")
            self.assertEqual(by_name["track2.mp3"][1], "#Navidad, #LatinPop")
            for _, genre, _ in written:
                self.assertIn(genre, dj.ALLOWED_GENRES)
                self.assertNotEqual(genre, "Latin Pop")

# ---------------------------------------------------------------------------
# 6. World ジャンル条件の厳格化（ラテン・スペイン語の曲は World に入れない）
# ---------------------------------------------------------------------------

class WorldGenreStrictnessTests(unittest.TestCase):
    def test_prompt_forbids_world_for_latin_and_limits_world_usage(self):
        db_rows = dj.load_hashtags_db()
        prompt = dj.build_system_prompt(db_rows, [])
        self.assertIn("World ジャンルのルール", prompt)
        self.assertIn("ラテン・スペイン語の曲は、基本的に **`World` には絶対に入れないでください**", prompt)
        self.assertIn("必ず上記の既存ラテンジャンル（またはポップ／ダンス調なら `Main Stream` / `Dance` / `R & B`）のいずれかに分類してください", prompt)
        self.assertIn("スペイン語・英語・日本語以外の言語・地域の楽曲で、かつ他の許可ジャンル（`K-Pop`, `French`, `Afrobeats`, `Funki`, `Reggae`, `Dancehall`, `Soca` 等）に明確な受け皿がない場合のみ", prompt)
        # Latin Pop 廃止ルール・#LatinPop 必須ルール・クリスマス例から World が振り分け先として消えていること
        self.assertIn("**ラテン・スペイン語の曲は絶対に `World` に入れないでください**", prompt)
        self.assertIn("**`World` は不可**", prompt)
        self.assertIn("**スペイン語のクリスマス曲も `World` には入れないでください**", prompt)
        self.assertNotIn("その他のラテン歌モノ・伝統系 -> `World`", prompt)
        self.assertNotIn("ラテンポップス -> `Main Stream` や `World`", prompt)
        self.assertNotIn("その他ラテン系 -> `World`", prompt)
        # 既存のラテンジャンルが振り分け先として挙がっていること
        for g in ("Reggaeton", "Dembow", "Salsa", "Bachata", "Merengue", "Cumbia", "Chacha",
                  "Latin Trap", "Spanish Rap", "Spanish Reggae", "Latin House", "Latin Afro",
                  "Guaracha", "Moombahton"):
            self.assertIn(g, prompt)

    def test_hashtags_db_latinpop_and_navidad_examples_exclude_world(self):
        rows = dj.load_hashtags_db()
        by_tag = {r["hashtag"]: r for r in rows}
        for tag in ("#LatinPop", "#Navidad"):
            examples = by_tag[tag]["example_genres"]
            self.assertNotIn("World", examples, tag)
            self.assertIn("Main Stream", examples, tag)
        # 説明文にも World を使わない方針が織り込まれている
        self.assertIn("World には入れず", by_tag["#LatinPop"]["description"])
        self.assertIn("World には入れない", by_tag["#Navidad"]["description"])

    def test_latin_pop_fallback_is_main_stream_not_world(self):
        self.assertEqual(dj.LATIN_POP_FALLBACK_GENRE, "Main Stream")
        self.assertIn(dj.LATIN_POP_FALLBACK_GENRE, dj.ALLOWED_GENRES)
        genre, is_latin_pop = dj.resolve_genre("Latin Pop", "")
        self.assertTrue(is_latin_pop)
        self.assertEqual(genre, "Main Stream")
        self.assertNotEqual(genre, "World")
        # 表記ゆれもすべて Main Stream
        for variant in ("latin pop", "LatinPop", "LATIN POP", " Latin  Pop "):
            g, lp = dj.resolve_genre(variant, "")
            self.assertTrue(lp, variant)
            self.assertEqual(g, "Main Stream", variant)
        # 元ファイルの genre が Latin Pop だった場合も Main Stream
        self.assertEqual(dj.resolve_genre("", "Latin Pop"), ("Main Stream", True))
        # World は許可リストには残っている（スペイン語・英語・日本語以外の受け皿）
        self.assertIn("World", dj.ALLOWED_GENRES)
        self.assertEqual(dj.resolve_genre("World", ""), ("World", False))

    def test_main_latin_pop_fallback_produces_main_stream(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "latin"
            folder.mkdir()
            (folder / "latinpop_ai.mp3").write_bytes(b"audio1")
            (folder / "latinpop_meta.mp3").write_bytes(b"audio2")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            written = []

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                if path.name == "latinpop_meta.mp3":
                    meta["genre"] = "Latin Pop"
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
                res = []
                for it in items:
                    r = main_fake_result([it])[0]
                    if it["filename"] == "latinpop_ai.mp3":
                        r["genre"] = "Latin Pop"
                        r["grouping"] = "#Pop"
                    else:
                        r["genre"] = ""
                        r["grouping"] = "#DancePop"
                    res.append(r)
                return res

            def fake_write(fpath, new_title, new_artist, new_genre, year, grouping, comment, album_artist=""):
                written.append((fpath.name, new_genre, grouping))

            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--review", "--no-audio", "--no-riddim-search",
                "--sleep", "0", "--no-cache",
            ]
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(dj, "CACHE_PATH", cache_path), \
                    mock.patch.object(dj, "read_audio_meta", side_effect=fake_meta), \
                    mock.patch.object(dj, "call_gemini", side_effect=fake_call_gemini), \
                    mock.patch.object(dj, "write_audio_meta", side_effect=fake_write), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch("builtins.input", return_value="y"), \
                    contextlib.redirect_stdout(out):
                dj.main()

            by_name = {name: (genre, group) for name, genre, group in written}
            self.assertEqual(by_name["latinpop_ai.mp3"][0], "Main Stream")
            self.assertEqual(by_name["latinpop_ai.mp3"][1], "#Pop, #LatinPop")
            self.assertEqual(by_name["latinpop_meta.mp3"][0], "Main Stream")
            self.assertEqual(by_name["latinpop_meta.mp3"][1], "#DancePop, #LatinPop")
            for _, genre, _ in written:
                self.assertNotEqual(genre, "World")
                self.assertNotEqual(genre, "Latin Pop")
                self.assertIn(genre, dj.ALLOWED_GENRES)


# ---------------------------------------------------------------------------
# 7. Salsa / Bachata / Merengue / Cumbia 優先ルール（#LatinPop 誤判定対策）
# ---------------------------------------------------------------------------

class SalsaPriorityTests(unittest.TestCase):
    def test_prompt_has_salsa_bachata_priority_rule(self):
        db_rows = dj.load_hashtags_db()
        prompt = dj.build_system_prompt(db_rows, [])
        # genre ルールの優先ルール見出し
        self.assertIn("Salsa / Bachata / Merengue / Cumbia 優先ルール（絶対）", prompt)
        # ラテン系の有名アーティストでも曲調を優先すること
        for artist in ("Marc Anthony", "Gilberto Santa Rosa", "Victor Manuelle",
                       "Romeo Santos", "Aventura", "Juan Luis Guerra", "Elvis Crespo"):
            self.assertIn(artist, prompt)
        self.assertIn("Palabras Del Alma", prompt)
        # サルサのリズム特徴
        self.assertIn("クラベ", prompt)
        self.assertIn("モントゥーノ", prompt)
        self.assertIn("コンガ", prompt)
        self.assertIn("ティンバレス", prompt)
        # Bachata のリズム特徴
        self.assertIn("レキントギター", prompt)
        self.assertIn("ボンゴ", prompt)
        self.assertIn("グイラ", prompt)
        # #LatinPop や World / Main Stream に逃がさない
        self.assertIn("`#LatinPop` や `World` / `Main Stream` に逃げず", prompt)
        self.assertIn("必ず `genre` に **`Salsa` / `Bachata` / `Merengue` / `Cumbia`** を選んでください", prompt)
        # Salsa / Bachata / Merengue / Cumbia には #LatinPop を付けない
        self.assertIn("Salsa や Bachata（Merengue / Cumbia も）の楽曲には `#LatinPop` を付けないでください", prompt)
        self.assertIn("Salsa / Bachata / Merengue / Cumbia の楽曲には `#LatinPop` を絶対に付けないでください", prompt)
        # 既存の Salsa グルーピングルール（国タグ＋サブジャンル）は残っている
        self.assertIn("Salsaの場合は国タグとサブジャンルを入れてください", prompt)
        self.assertIn("[PR🇵🇷]", prompt)
        self.assertIn("Dura, Romantica", prompt)

    def test_hashtags_db_latinpop_description_excludes_salsa_family(self):
        rows = dj.load_hashtags_db()
        by_tag = {r["hashtag"]: r for r in rows}
        desc = by_tag["#LatinPop"]["description"]
        self.assertIn("Salsa", desc)
        self.assertIn("Bachata", desc)
        self.assertIn("Merengue", desc)
        self.assertIn("Cumbia", desc)

    def test_strip_latinpop_tag_and_excluded_genre(self):
        for g in ("Salsa", "Bachata", "Merengue", "Cumbia"):
            self.assertTrue(dj.is_latin_pop_excluded_genre(g), g)
        for g in ("Main Stream", "World", "Reggaeton", "Dance", "", "Latin Pop"):
            self.assertFalse(dj.is_latin_pop_excluded_genre(g), g)
        self.assertEqual(dj.strip_latinpop_tag("#LatinPop"), "")
        self.assertEqual(dj.strip_latinpop_tag("#LatinPop, #Sensual"), "#Sensual")
        self.assertEqual(dj.strip_latinpop_tag("#Sensual, #LatinPop"), "#Sensual")
        self.assertEqual(dj.strip_latinpop_tag("#Sensual, #latinpop"), "#Sensual")
        self.assertEqual(dj.strip_latinpop_tag("[PR🇵🇷], #LatinPop, Dura"), "[PR🇵🇷], Dura")
        self.assertEqual(dj.strip_latinpop_tag("[PR🇵🇷], Romantica"), "[PR🇵🇷], Romantica")
        self.assertEqual(dj.strip_latinpop_tag(""), "")

    def test_resolve_genre_keeps_salsa_bachata_merengue_cumbia(self):
        for g in ("Salsa", "Bachata", "Merengue", "Cumbia"):
            self.assertEqual(dj.resolve_genre(g, ""), (g, False))
        # 元ファイルが Latin Pop でも、AIが Salsa と返したら Salsa を採用する
        self.assertEqual(dj.resolve_genre("Salsa", "Latin Pop"), ("Salsa", False))

    def test_main_salsa_tracks_never_get_latinpop(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "latin"
            folder.mkdir()
            names = [
                "palabras_del_alma.mp3",   # 元 genre が Latin Pop、AIが Salsa
                "salsa_existing_latinpop.mp3",  # 既存グループ欄に #LatinPop が残っている
                "bachata_latinpop.mp3",    # AIが Bachata なのに #LatinPop を付けた
                "merengue_latinpop.mp3",   # Merengue＋#LatinPop のみ
                "cumbia_latinpop.mp3",     # Cumbia＋#LatinPop
                "pure_latin_pop.mp3",      # 純粋なラテンポップ（対照：#LatinPop を残す）
            ]
            for n in names:
                (folder / n).write_bytes(b"audio")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            written = []

            ai_map = {
                "palabras_del_alma.mp3": ("Salsa", "[PR🇵🇷], Romantica"),
                "salsa_existing_latinpop.mp3": ("Salsa", "[PR🇵🇷], Dura"),
                "bachata_latinpop.mp3": ("Bachata", "#Sensual, #LatinPop"),
                "merengue_latinpop.mp3": ("Merengue", "#LatinPop"),
                "cumbia_latinpop.mp3": ("Cumbia", "#LatinPop, #DancePop"),
                "pure_latin_pop.mp3": ("Main Stream", "#LatinPop, #Pop"),
            }

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                meta["artist"] = "Marc Anthony"
                if path.name == "palabras_del_alma.mp3":
                    meta["genre"] = "Latin Pop"
                elif path.name == "salsa_existing_latinpop.mp3":
                    # 以前の誤分類でグループ欄に #LatinPop が残っているファイル
                    meta["genre"] = "World"
                    meta["grouping"] = "#LatinPop, [PR🇵🇷]"
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
                res = []
                for it in items:
                    r = main_fake_result([it])[0]
                    genre, grouping = ai_map[it["filename"]]
                    r["genre"] = genre
                    r["grouping"] = grouping
                    res.append(r)
                return res

            def fake_write(fpath, new_title, new_artist, new_genre, year, grouping, comment, album_artist=""):
                written.append((fpath.name, new_genre, grouping))

            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--review", "--no-audio", "--no-riddim-search",
                "--sleep", "0", "--no-cache",
            ]
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(dj, "CACHE_PATH", cache_path), \
                    mock.patch.object(dj, "read_audio_meta", side_effect=fake_meta), \
                    mock.patch.object(dj, "call_gemini", side_effect=fake_call_gemini), \
                    mock.patch.object(dj, "write_audio_meta", side_effect=fake_write), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch("builtins.input", return_value="y"), \
                    contextlib.redirect_stdout(out):
                dj.main()

            by_name = {name: (genre, group) for name, genre, group in written}
            # Salsa は Salsa になり、#LatinPop は付かない
            # （2026-12-29 ユーザー訂正：#Latin 先頭は Transition で元ジャンルが6ジャンルの曲限定。通常の Salsa 等には付けない）
            self.assertEqual(by_name["palabras_del_alma.mp3"][0], "Salsa")
            self.assertEqual(by_name["palabras_del_alma.mp3"][1], "[PR🇵🇷], Romantica")
            # 既存グループ欄に残っていた #LatinPop も除去される
            self.assertEqual(by_name["salsa_existing_latinpop.mp3"][0], "Salsa")
            self.assertEqual(by_name["salsa_existing_latinpop.mp3"][1], "[PR🇵🇷], Dura")
            # AIが付けた #LatinPop は除去され、他のタグは残る
            self.assertEqual(by_name["bachata_latinpop.mp3"][0], "Bachata")
            self.assertEqual(by_name["bachata_latinpop.mp3"][1], "#Sensual")
            self.assertEqual(by_name["merengue_latinpop.mp3"][0], "Merengue")
            self.assertEqual(by_name["merengue_latinpop.mp3"][1], "")
            self.assertEqual(by_name["cumbia_latinpop.mp3"][0], "Cumbia")
            self.assertEqual(by_name["cumbia_latinpop.mp3"][1], "#DancePop")
            # 6ジャンル以外（純粋なラテンポップ）は #Latin を先頭に入れない
            self.assertEqual(by_name["pure_latin_pop.mp3"][0], "Main Stream")
            self.assertEqual(by_name["pure_latin_pop.mp3"][1], "#LatinPop, #Pop")
            # どれも #LatinPop が付かない
            for n in ("palabras_del_alma.mp3", "salsa_existing_latinpop.mp3", "bachata_latinpop.mp3",
                      "merengue_latinpop.mp3", "cumbia_latinpop.mp3"):
                self.assertFalse(dj.has_latinpop_tag(by_name[n][1]), n)
                self.assertNotIn(by_name[n][0], ("Latin Pop", "World", "Main Stream"), n)
            # 対照：純粋なラテンポップには従来どおり #LatinPop を付ける
            self.assertEqual(by_name["pure_latin_pop.mp3"][0], "Main Stream")
            self.assertEqual(by_name["pure_latin_pop.mp3"][1], "#LatinPop, #Pop")


if __name__ == "__main__":
    unittest.main()
