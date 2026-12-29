#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dj_tagger.py のリリース年 iTunes Search API 補完のユニットテスト（標準ライブラリのみ / unittest）。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - 一致した候補の中で一番古い年を採用（ベスト盤・再発盤対策）
  - 無関係な曲・カラオケ・トリビュート等のカバーを拒否（アーティスト名の誤一致も防ぐ）
  - 曲名の feat. / Radio Edit / Remaster 等のノイズ除去、アーティスト表記ゆれ（feat./&/アクセント/The）
  - 0件・通信エラー・タイムアウト・壊れたJSONでも落ちずに "" を返す
  - USストアで見つからなければJPストアも確認
  - 同じ (artist, title) は実行中1回だけ検索（メモ）
  - main(): 元ファイルの年・AIの年があれば上書きせず検索もしない／両方空のときだけ iTunes で補完
  - --no-year-search で検索を無効化できる
  - ユーザーのスクリーンショットにあった「年が空欄だった実曲11曲」の再現（2026-12-29 強化：DJcity Intro / Dirty /
    Acap Intro / Remix / Club Edit / Bootleg の除去、主演アーティストへのフォールバック、共演者全員一致の優先）
  - Python 3.9 の文法でパースできること
"""

import ast
import contextlib
import csv
import io
import json
import os
import socket
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dj_tagger as dj  # noqa: E402


class FakeItunesResponse:
    def __init__(self, payload):
        self._data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeItunes:
    """dj.urllib.request.urlopen の差し替え。

    responses: country ("US"/"JP") -> 応答。
        dict（そのままJSONとして返す）/ list（results として包む）/ Exception（そのまま投げる）
    """

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.calls.append({"url": url, "timeout": timeout})
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        country = (qs.get("country") or ["US"])[0]
        handler = self.responses.get(country, {"resultCount": 0, "results": []})
        if isinstance(handler, Exception):
            raise handler
        if isinstance(handler, dict):
            return FakeItunesResponse(handler)
        return FakeItunesResponse({"resultCount": len(handler), "results": handler})


def _item(track, artist, release):
    return {"trackName": track, "artistName": artist, "releaseDate": release}


def _term_of(call):
    return urllib.parse.parse_qs(urllib.parse.urlparse(call["url"]).query)["term"][0]


def _country_of(call):
    return urllib.parse.parse_qs(urllib.parse.urlparse(call["url"]).query)["country"][0]


class FakeItunesByTerm:
    """dj.urllib.request.urlopen の差し替え。検索語（term）ごとに応答を変えられる。

    responses: (country, term) または term -> dict / list / Exception。
    未指定の term は default（既定は 0 件）を返す。
    """

    def __init__(self, responses, default=None):
        self.responses = responses
        self.default = default if default is not None else {"resultCount": 0, "results": []}
        self.calls = []

    def __call__(self, req, timeout=None):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        self.calls.append({"url": url, "timeout": timeout})
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        term = (qs.get("term") or [""])[0]
        country = (qs.get("country") or ["US"])[0]
        handler = self.responses.get((country, term))
        if handler is None:
            handler = self.responses.get(term)
        if handler is None:
            handler = self.responses.get(country, self.default)
        if isinstance(handler, Exception):
            raise handler
        if isinstance(handler, dict):
            return FakeItunesResponse(handler)
        return FakeItunesResponse({"resultCount": len(handler), "results": handler})


class ItunesYearLookupTests(unittest.TestCase):
    def setUp(self):
        dj.clear_itunes_year_cache()

    def tearDown(self):
        dj.clear_itunes_year_cache()

    # --- 基本の一致・最古の年採用 ---

    def test_returns_earliest_valid_year_among_compilations(self):
        api = FakeItunes({
            "US": [
                _item("Song", "Artist", "2023-05-01T07:00:00Z"),   # ベスト盤
                _item("Song", "Artist", "2008-02-01T08:00:00Z"),   # オリジナル
                _item("Song", "Artist", "2015-09-01T07:00:00Z"),   # 再発盤
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("Artist", "Song", timeout=3)

        self.assertEqual(year, "2008")
        self.assertEqual(len(api.calls), 1)
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(api.calls[0]["url"]).query)
        self.assertEqual(qs["term"], ["Artist Song"])
        self.assertEqual(qs["entity"], ["song"])
        self.assertEqual(qs["limit"], ["10"])
        self.assertEqual(qs["country"], ["US"])
        self.assertEqual(api.calls[0]["timeout"], 3)
        self.assertTrue(api.calls[0]["url"].startswith("https://itunes.apple.com/search?"))

    def test_matches_when_original_is_found_in_jp_store(self):
        api = FakeItunes({
            "US": {"resultCount": 0, "results": []},
            "JP": [_item("アイドル", "YOASOBI", "2023-04-12T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("YOASOBI", "アイドル")

        self.assertEqual(year, "2023")
        self.assertEqual(len(api.calls), 2)
        countries = [
            urllib.parse.parse_qs(urllib.parse.urlparse(c["url"]).query)["country"][0]
            for c in api.calls
        ]
        self.assertEqual(countries, ["US", "JP"])

    # --- ノイズ・表記ゆれ ---

    def test_title_noise_feat_remaster_radio_edit_matches(self):
        api = FakeItunes({
            "US": [_item("Song (feat. Guest) [Remastered 2011]", "Artist", "2011-01-01T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song (Radio Edit)"), "2011")

        dj.clear_itunes_year_cache()
        api2 = FakeItunes({
            "US": [_item("Song - 2011 Remaster", "Artist", "2004-03-01T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api2):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song (feat. Guest)"), "2004")

    def test_artist_variants_feat_and_collaborators_and_accents(self):
        api = FakeItunes({
            "US": [_item("Take Care", "Drake", "2011-11-15T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Drake feat. Rihanna", "Take Care"), "2011")

        dj.clear_itunes_year_cache()
        api2 = FakeItunes({
            "US": [_item("Ayo", "Tyga", "2015-01-12T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api2):
            self.assertEqual(dj.lookup_itunes_release_year("Chris Brown & Tyga", "Ayo"), "2015")

        dj.clear_itunes_year_cache()
        api3 = FakeItunes({
            "US": [_item("DESPECHÁ", "Rosalia", "2022-07-28T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api3):
            self.assertEqual(dj.lookup_itunes_release_year("Rosalía", "Despechá"), "2022")

        dj.clear_itunes_year_cache()
        api4 = FakeItunes({
            "US": [_item("Blinding Lights", "Weeknd", "2019-11-29T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api4):
            self.assertEqual(dj.lookup_itunes_release_year("The Weeknd", "Blinding Lights"), "2019")

    def test_feat_part_is_removed_from_search_term(self):
        api = FakeItunes({"US": []})
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            dj.lookup_itunes_release_year("Drake feat. Rihanna", "What's My Name")
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(api.calls[0]["url"]).query)
        self.assertEqual(qs["term"], ["Drake What's My Name"])

    # --- 誤一致の拒否 ---

    def test_rejects_unrelated_title_and_different_artist(self):
        api = FakeItunes({
            "US": [
                _item("Completely Different Song", "Artist", "2001-01-01T12:00:00Z"),
                _item("Song", "Another Artist", "2002-02-02T12:00:00Z"),
                _item("Songbird", "Artist", "2003-03-03T12:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "")

    def test_rejects_similar_but_different_artist_name(self):
        # 「Adele」の検索で別アーティスト「Adele Taylor」のカバーが混ざっても採用しない
        api = FakeItunes({
            "US": [
                _item("Hello (Sammy Vale Radio Mix)", "Adele Taylor", "2012-01-03T12:00:00Z"),
                _item("Hello", "Adele", "2015-10-23T07:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Adele", "Hello (Radio Edit)"), "2015")

    def test_rejects_karaoke_tribute_lullaby_covers(self):
        api = FakeItunes({
            "US": [
                _item("Song", "The Karaoke Channel", "2001-01-01T12:00:00Z"),
                _item("Song (Tribute Version)", "Artist", "2002-01-01T12:00:00Z"),
                _item("Song (Originally Performed by Artist)", "Backing Business", "2003-01-01T12:00:00Z"),
                _item("Song", "Rockabye Baby! Lullaby Ensemble", "2004-01-01T12:00:00Z"),
                _item("Song (Made Famous by Artist)", "Some Cover Band", "2005-01-01T12:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "")

    def test_rejects_karaoke_cover_even_when_valid_match_exists(self):
        api = FakeItunes({
            "US": [
                _item("Song", "Karaoke Hits", "1999-01-01T12:00:00Z"),
                _item("Song", "Artist", "2012-06-06T12:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "2012")

    def test_song_named_tribute_is_not_rejected_by_title_word(self):
        # 曲名が「Tribute」でも、アーティストが本人なら普通に採用する
        api = FakeItunes({
            "US": [_item("Tribute", "Tenacious D", "2001-09-25T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Tenacious D", "Tribute"), "2001")

    # --- 0件・エラー時に落ちない ---

    def test_empty_results_returns_empty(self):
        api = FakeItunes({"US": {"resultCount": 0, "results": []}})
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "")
        # USで0件ならJPも確認する
        self.assertEqual(len(api.calls), 2)

    def test_network_error_returns_empty_without_crashing(self):
        for exc in (
            urllib.error.URLError("network down"),
            socket.timeout("timed out"),
            TimeoutError("timed out"),
            urllib.error.HTTPError("https://itunes.apple.com/search", 403, "forbidden", {}, io.BytesIO(b"")),
            OSError("connection reset"),
        ):
            dj.clear_itunes_year_cache()
            api = FakeItunes({"US": exc})
            with mock.patch.object(dj.urllib.request, "urlopen", api):
                self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "", repr(exc))
            # 通信エラーのときはJPストアへ無駄に再挑戦しない
            self.assertEqual(len(api.calls), 1)

    def test_broken_json_or_unexpected_payload_returns_empty(self):
        class BrokenResponse:
            def read(self):
                return b"not json"

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(dj.urllib.request, "urlopen", lambda req, timeout=None: BrokenResponse()):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "")

        dj.clear_itunes_year_cache()
        api = FakeItunes({"US": {"resultCount": 1, "results": "unexpected"}})
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "")

    def test_invalid_release_date_or_missing_fields_returns_empty(self):
        api = FakeItunes({
            "US": [
                {"trackName": "Song", "artistName": "Artist"},
                {"trackName": "Song", "artistName": "Artist", "releaseDate": "0000"},
                {"artistName": "Artist", "releaseDate": "2010-01-01T12:00:00Z"},
                {"trackName": "Song", "releaseDate": "2010-01-01T12:00:00Z"},
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "")

    def test_blank_inputs_make_no_request(self):
        api = FakeItunes({"US": [_item("Song", "Artist", "2010-01-01T12:00:00Z")]})
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("", "Song"), "")
            self.assertEqual(dj.lookup_itunes_release_year("Artist", ""), "")
        self.assertEqual(api.calls, [])

    # --- 実行中メモ ---

    def test_memo_avoids_duplicate_requests_in_a_run(self):
        api = FakeItunes({"US": [_item("Song", "Artist", "2010-01-01T12:00:00Z")]})
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "2010")
            self.assertEqual(dj.lookup_itunes_release_year("Artist", "Song"), "2010")
            self.assertEqual(dj.lookup_itunes_release_year("artist", "song"), "2010")
        self.assertEqual(len(api.calls), 1)

        # 0件だった結果もメモされ、同じ曲で何度も検索しない
        dj.clear_itunes_year_cache()
        api2 = FakeItunes({"US": []})
        with mock.patch.object(dj.urllib.request, "urlopen", api2):
            self.assertEqual(dj.lookup_itunes_release_year("Nobody", "Nothing"), "")
            self.assertEqual(dj.lookup_itunes_release_year("Nobody", "Nothing"), "")
        self.assertEqual(len(api2.calls), 2)  # US + JP の1回分だけ


# ---------------------------------------------------------------------------
# main() との統合（年が空のときだけ iTunes で補完し、既存・AIの年は上書きしない）
# ---------------------------------------------------------------------------

def _make_meta(path, year):
    return {
        "filename": path.name,
        "title": "Song",
        "clean_title": "Song",
        "artist": "Artist",
        "genre": "",
        "year": year,
        "grouping": "",
        "comment": "",
        "duration_sec": 200.0,
    }


class MainYearFallbackTests(unittest.TestCase):
    def setUp(self):
        dj.clear_itunes_year_cache()

    def tearDown(self):
        dj.clear_itunes_year_cache()

    def _run_main(self, meta_year, ai_year, extra_argv=(), urlopen_fake=None):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "tracks"
            folder.mkdir()
            (folder / "song1.mp3").write_bytes(b"fake audio")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            written = []

            def fake_call(api_key, model, system_prompt, items, audio_clips=None, scheduler=None,
                          timeout=None, deadline=None):
                return [{
                    "index": it["index"],
                    "title": it["title"],
                    "artist_en": "Artist",
                    "album_artist_en": "",
                    "genre": "House",
                    "transition_genre": "",
                    "year": ai_year,
                    "grouping": "",
                    "comment": "",
                    "new_hashtags": [],
                } for it in items]

            def fake_write(fpath, *args):
                written.append((fpath.name, args))

            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--review", "--no-audio", "--no-riddim-search",
                "--sleep", "0", "--no-cache",
            ] + list(extra_argv)
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}))
                stack.enter_context(mock.patch.object(dj, "CACHE_PATH", cache_path))
                stack.enter_context(mock.patch.object(dj, "read_audio_meta", side_effect=lambda p: _make_meta(p, meta_year)))
                stack.enter_context(mock.patch.object(dj, "call_gemini", side_effect=fake_call))
                stack.enter_context(mock.patch.object(dj, "write_audio_meta", side_effect=fake_write))
                stack.enter_context(mock.patch.object(sys, "argv", argv))
                stack.enter_context(mock.patch("builtins.input", return_value="y"))
                if urlopen_fake is not None:
                    stack.enter_context(mock.patch.object(dj.urllib.request, "urlopen", urlopen_fake))
                with contextlib.redirect_stdout(out):
                    dj.main()

            with (folder / "tag_log.csv").open("r", encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            return out.getvalue(), written, rows

    def test_meta_year_is_not_overwritten_and_skips_lookup(self):
        api = FakeItunes({"US": [_item("Song", "Artist", "1999-01-01T12:00:00Z")]})
        out, written, rows = self._run_main("2019", "2005", urlopen_fake=api)
        self.assertEqual(api.calls, [])
        self.assertEqual(written[0][1][3], "")  # 元ファイルに年がある曲は書き換えない
        self.assertEqual(rows[0]["Year"], "2019")
        self.assertNotIn("Year補完(iTunes)", out)

    def test_ai_year_is_not_overwritten_and_skips_lookup(self):
        api = FakeItunes({"US": [_item("Song", "Artist", "1999-01-01T12:00:00Z")]})
        out, written, rows = self._run_main("", "2021", urlopen_fake=api)
        self.assertEqual(api.calls, [])
        self.assertEqual(written[0][1][3], "2021")
        self.assertEqual(rows[0]["Year"], "2021")
        self.assertNotIn("Year補完(iTunes)", out)

    def test_fills_year_from_itunes_when_both_empty(self):
        api = FakeItunes({
            "US": [
                _item("Song", "Artist", "2016-04-01T12:00:00Z"),
                _item("Song", "Artist", "2022-08-01T12:00:00Z"),
            ],
        })
        out, written, rows = self._run_main("", "", urlopen_fake=api)
        self.assertEqual(len(api.calls), 1)
        self.assertEqual(written[0][1][3], "2016")
        self.assertEqual(rows[0]["Year"], "2016")
        self.assertIn("Year補完(iTunes): 2016", out)
        self.assertIn("Year: 2016", out)

    def test_no_year_search_flag_disables_lookup(self):
        api = FakeItunes({"US": [_item("Song", "Artist", "2016-04-01T12:00:00Z")]})
        out, written, rows = self._run_main("", "", extra_argv=["--no-year-search"], urlopen_fake=api)
        self.assertEqual(api.calls, [])
        self.assertEqual(written[0][1][3], "")
        self.assertEqual(rows[0]["Year"], "")
        self.assertIn("Year: -", out)
        self.assertIn("年補完: OFF (--no-year-search)", out)
        self.assertNotIn("Year補完(iTunes)", out)

    def test_no_match_keeps_year_empty_and_continues(self):
        api = FakeItunes({"US": [_item("Completely Different", "Someone Else", "2001-01-01T12:00:00Z")]})
        out, written, rows = self._run_main("", "", urlopen_fake=api)
        self.assertEqual(written[0][1][3], "")
        self.assertEqual(rows[0]["Year"], "")
        self.assertIn("Year: -", out)
        self.assertIn("年補完: ON (iTunes Search API)", out)
        self.assertNotIn("Year補完(iTunes):", out)

    def test_network_failure_keeps_year_empty_and_continues(self):
        api = FakeItunes({"US": urllib.error.URLError("network down")})
        out, written, rows = self._run_main("", "", urlopen_fake=api)
        self.assertEqual(written[0][1][3], "")
        self.assertEqual(rows[0]["Year"], "")
        self.assertIn("テスト解析完了", out)


class ItunesYearLookupScreenshotTests(unittest.TestCase):
    """ユーザーのスクリーンショットにあった「年が空欄だった実曲11曲」の再現テスト（2026-12-29 強化）。

    HTTP はモック（FakeItunesByTerm）。実際の iTunes の候補は 2026-12-29 時点の US ストアの応答をもとにしている。
    """

    def setUp(self):
        dj.clear_itunes_year_cache()

    def tearDown(self):
        dj.clear_itunes_year_cache()

    # --- 1. I Run (DJcity Intro) / HAVEN. & Kaitlin Aragon -> 2025 ---
    def test_track01_i_run_djcity_intro(self):
        api = FakeItunesByTerm({
            "US": [
                _item("I Run (Ely Oaks Remix)", "HAVEN. & Kaitlin Aragon", "2026-03-06T12:00:00Z"),
                _item("I Run", "HAVEN. & Kaitlin Aragon", "2025-10-29T12:00:00Z"),
                _item("I Run", "HAVEN", "2025-11-28T12:00:00Z"),
                _item("I RUN (feat. Kaitlin Aragon) [Mozey Remix]", "HAVEN.", "2026-02-20T12:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("HAVEN. & Kaitlin Aragon", "I Run (DJcity Intro)")
        self.assertEqual(year, "2025")
        self.assertEqual(_term_of(api.calls[0]), "HAVEN. & Kaitlin Aragon I Run")

    # --- 2. CHAMPION - DJ Bizzon Champion Acap Intro (Dirty) / Jumbee ft. Projexx & Jones The Ikomboy -> 2025 ---
    def test_track02_champion_dj_bizzon_acap_intro(self):
        api = FakeItunesByTerm({
            "US": [_item("CHAMPION (feat. Projexx & Jones The Ikomboy)", "Jumbee", "2025-02-21T08:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year(
                "Jumbee ft. Projexx & Jones The Ikomboy",
                "CHAMPION - DJ Bizzon Champion Acap Intro (Dirty)",
            )
        self.assertEqual(year, "2025")
        self.assertEqual(_term_of(api.calls[0]), "Jumbee CHAMPION")

    # --- 3. Back And Forth (Dirty) / Kehlani ft. Missy Elliott -> 2026 ---
    def test_track03_back_and_forth_dirty(self):
        api = FakeItunesByTerm({
            "US": [
                _item("Back and Forth", "Cameo", "1986-09-09T12:00:00Z"),
                _item("Back and Forth (feat. Missy Elliott)", "Kehlani", "2026-04-10T12:00:00Z"),
                _item("Back and Forth", "Halle", "2025-02-14T12:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("Kehlani ft. Missy Elliott", "Back And Forth (Dirty)")
        self.assertEqual(year, "2026")
        self.assertEqual(_term_of(api.calls[0]), "Kehlani Back And Forth")

    # --- 4. Vagabundo, Borracho y Loco / Kiko Rodriguez -> 1996 ---
    def test_track04_vagabundo_borracho_y_loco_plain_title(self):
        api = FakeItunesByTerm({
            "US": [_item("Vagabundo, Borracho y Loco", "Kiko Rodriguez", "1996-01-01T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("Kiko Rodriguez", "Vagabundo, Borracho y Loco")
        self.assertEqual(year, "1996")
        self.assertEqual(_term_of(api.calls[0]), "Kiko Rodriguez Vagabundo, Borracho y Loco")

    # --- 5. Las Solteras - DJ Tek One & DJ-X Remix / La Sonora Dinamita -> 2012 ---
    def test_track05_las_solteras_remix_dash_suffix_with_hyphenated_dj_name(self):
        api = FakeItunesByTerm({
            "US": [
                _item("Las Solteras", "La Sonora Dinamita", "2012-04-23T12:00:00Z"),
                _item("Las Solteras", "La Sonora Dinamita & Flor de Toloache", "2020-10-30T12:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year(
                "La Sonora Dinamita", "Las Solteras - DJ Tek One & DJ-X Remix"
            )
        self.assertEqual(year, "2012")
        self.assertEqual(_term_of(api.calls[0]), "La Sonora Dinamita Las Solteras")

    # --- 6. Monalisa Remix - GUALTIERO Remix / Lojay, Sarz & Chris Brown -> 2022 ---
    def test_track06_monalisa_remix_prefers_full_artist_credit(self):
        api = FakeItunesByTerm({
            "US": [
                _item("Monalisa", "Lojay, Sarz & Chris Brown", "2022-05-19T12:00:00Z"),
                _item("Monalisa", "Lojay & Sarz", "2021-06-04T12:00:00Z"),
                _item("Monalisa (feat. DJ Babs) [Franglish & DJ Babs Remix]", "Lojay, Sarz & Franglish", "2022-07-01T12:00:00Z"),
                _item("Monalisa 2.0 (Remix)", "Frozen Deep, Bongza Da Djy, Chris Brown, Lojay & Sarz", "2025-12-29T12:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year(
                "Lojay, Sarz & Chris Brown", "Monalisa Remix - GUALTIERO Remix"
            )
        # 2021 年の Lojay & Sarz だけのオリジナルではなく、共演者3人全員が入る 2022 年のリミックス盤を採用
        self.assertEqual(year, "2022")
        self.assertEqual(_term_of(api.calls[0]), "Lojay, Sarz & Chris Brown Monalisa")

    def test_track06_partial_credit_only_falls_back_to_earliest_year(self):
        api = FakeItunesByTerm({
            "US": [_item("Monalisa", "Lojay & Sarz", "2021-06-04T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year(
                "Lojay, Sarz & Chris Brown", "Monalisa Remix - GUALTIERO Remix"
            )
        self.assertEqual(year, "2021")

    # --- 7. Nobody Can Know Me Like You Do (DJcity Intro) / Mura Masa -> 2026 ---
    def test_track07_nobody_can_know_me_like_you_do_djcity_intro(self):
        api = FakeItunesByTerm({
            "US": [_item("Nobody Can Know Me Like You Do", "Mura Masa", "2026-11-13T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("Mura Masa", "Nobody Can Know Me Like You Do (DJcity Intro)")
        self.assertEqual(year, "2026")
        self.assertEqual(_term_of(api.calls[0]), "Mura Masa Nobody Can Know Me Like You Do")

    # --- 8. jaana (DJcity Intro - Dirty) / Naisha -> 2026 ---
    def test_track08_jaana_djcity_intro_dirty(self):
        api = FakeItunesByTerm({
            "US": [_item("jaana", "Naisha", "2026-08-07T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("Naisha", "jaana (DJcity Intro - Dirty)")
        self.assertEqual(year, "2026")
        self.assertEqual(_term_of(api.calls[0]), "Naisha jaana")

    # --- 9. DESATAAA (Dirty) / Ovy On The Drums, Myke Towers & Saiko -> 2024 ---
    def test_track09_desataaa_dirty_falls_back_to_primary_artist_query(self):
        api = FakeItunesByTerm({
            ("US", "Ovy On The Drums, Myke Towers & Saiko DESATAAA"): [],
            ("JP", "Ovy On The Drums, Myke Towers & Saiko DESATAAA"): [],
            ("US", "Ovy On The Drums DESATAAA"): [
                _item("DESATAAA", "Ovy On the Drums, Myke Towers & SAIKO", "2024-03-13T12:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year(
                "Ovy On The Drums, Myke Towers & Saiko", "DESATAAA (Dirty)"
            )
        self.assertEqual(year, "2024")
        self.assertEqual(
            [_term_of(c) + "/" + _country_of(c) for c in api.calls],
            [
                "Ovy On The Drums, Myke Towers & Saiko DESATAAA/US",
                "Ovy On The Drums, Myke Towers & Saiko DESATAAA/JP",
                "Ovy On The Drums DESATAAA/US",
            ],
        )

    # --- 10. Punto G - DJ Blayox Club Edit (Dirty) / Quevedo -> 2022 ---
    def test_track10_punto_g_club_edit_dirty(self):
        api = FakeItunesByTerm({
            "US": [_item("PUNTO G", "Quevedo", "2022-11-04T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("Quevedo", "Punto G - DJ Blayox Club Edit (Dirty)")
        self.assertEqual(year, "2022")
        self.assertEqual(_term_of(api.calls[0]), "Quevedo Punto G")

    # --- 11. La Colegiala - Lincoln Baio Estoy De Tu Parte Bootleg / Salsaloca De Cuba -> 2007 ---
    def test_track11_la_colegiala_bootleg_with_typo_artist(self):
        # 公式表記は Salsaloco de Cuba（入力は Salsaloca）。1文字違いの表記ゆれはアーティスト一致として許す
        api = FakeItunesByTerm({
            "US": [_item("La Colegiala", "Salsaloco de Cuba", "2007-01-01T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year(
                "Salsaloca De Cuba", "La Colegiala - Lincoln Baio Estoy De Tu Parte Bootleg"
            )
        self.assertEqual(year, "2007")
        self.assertEqual(_term_of(api.calls[0]), "Salsaloca De Cuba La Colegiala")

    def test_track11_returns_empty_without_extra_queries_when_nothing_found(self):
        api = FakeItunesByTerm({})
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year(
                "Salsaloca De Cuba", "La Colegiala - Lincoln Baio Estoy De Tu Parte Bootleg"
            )
        self.assertEqual(year, "")
        # 共演者・DJ表記なしの1プランだけ（US・JP の2回）。不要な追加検索をしない
        self.assertEqual(len(api.calls), 2)
        self.assertEqual([_country_of(c) for c in api.calls], ["US", "JP"])

    # --- ノイズ除去の追加ケース ---
    def test_title_noise_variants_dj_markers(self):
        cases = {
            "I Run (DJcity Intro)": "I Run",
            "jaana (DJcity Intro - Dirty)": "jaana",
            "Back And Forth (Dirty)": "Back And Forth",
            "Song (Clean)": "Song",
            "Song (Intro - Dirty)": "Song",
            "Song (Acap Intro)": "Song",
            "CHAMPION - DJ Bizzon Champion Acap Intro (Dirty)": "CHAMPION",
            "Las Solteras - DJ Tek One & DJ-X Remix": "Las Solteras",
            "Monalisa Remix - GUALTIERO Remix": "Monalisa",
            "Punto G - DJ Blayox Club Edit (Dirty)": "Punto G",
            "La Colegiala - Lincoln Baio Estoy De Tu Parte Bootleg": "La Colegiala",
            "Song - Tall Boys Transition": "Song",
            "Song - DJcity Mashup": "Song",
            "Song - Flip": "Song",
            "Song - Rework": "Song",
            "Song - Cut": "Song",
            "Song - VIP": "Song",
            "Song - Extended": "Song",
            "Song - Intro": "Song",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(dj._strip_itunes_title_noise(raw), expected)

    def test_trailing_remix_is_only_stripped_when_something_remains(self):
        self.assertEqual(dj._strip_itunes_title_noise("Remix"), "Remix")
        self.assertEqual(dj._strip_itunes_title_noise("Monalisa Remix"), "Monalisa")
        # 名前の途中にハイフンがあるだけのタイトルはダッシュで切らない
        self.assertEqual(dj._strip_itunes_title_noise("Las Solteras - DJ-X Remix"), "Las Solteras")

    def test_primary_artist_fallback_strips_trailing_dot(self):
        api = FakeItunesByTerm({
            ("US", "HAVEN. & Kaitlin Aragon I Run"): [],
            ("JP", "HAVEN. & Kaitlin Aragon I Run"): [],
            ("US", "HAVEN I Run"): [_item("I Run", "HAVEN. & Kaitlin Aragon", "2025-10-29T12:00:00Z")],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("HAVEN. & Kaitlin Aragon", "I Run (DJcity Intro)")
        self.assertEqual(year, "2025")
        self.assertEqual(
            [_term_of(c) + "/" + _country_of(c) for c in api.calls],
            [
                "HAVEN. & Kaitlin Aragon I Run/US",
                "HAVEN. & Kaitlin Aragon I Run/JP",
                "HAVEN I Run/US",
            ],
        )

    def test_karaoke_cover_and_unrelated_artists_still_rejected_with_dj_noise(self):
        api = FakeItunesByTerm({
            "US": [
                _item("Back and Forth (Dirty)", "The Karaoke Channel", "2001-01-01T12:00:00Z"),
                _item("Back And Forth (Dirty)", "Some Random Singer", "2002-01-01T12:00:00Z"),
                _item("Back and Forth", "Cameo", "1986-09-09T12:00:00Z"),
                _item("Back and Forth (Tribute Version)", "Kehlani", "2003-01-01T12:00:00Z"),
                _item("Back and Forth", "Rockabye Baby! Lullaby Ensemble", "2004-01-01T12:00:00Z"),
            ],
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year("Kehlani ft. Missy Elliott", "Back And Forth (Dirty)")
        self.assertEqual(year, "")

    def test_network_error_on_fallback_plan_stops_further_requests(self):
        api = FakeItunesByTerm({
            ("US", "Ovy On The Drums, Myke Towers & Saiko DESATAAA"): urllib.error.URLError("down"),
        })
        with mock.patch.object(dj.urllib.request, "urlopen", api):
            year = dj.lookup_itunes_release_year(
                "Ovy On The Drums, Myke Towers & Saiko", "DESATAAA (Dirty)"
            )
        self.assertEqual(year, "")
        self.assertEqual(len(api.calls), 1)


class YearLookupSyntaxTests(unittest.TestCase):
    def test_python39_syntax_and_no_union_annotations_in_new_helpers(self):
        path = ROOT / "dj_tagger.py"
        source = path.read_text(encoding="utf-8")
        ast.parse(source, filename=str(path), feature_version=(3, 9))
        tree = ast.parse(source, filename=str(path))
        new_funcs = {
            "_normalize_itunes_match_text", "_clean_title_for_itunes_match",
            "_strip_itunes_title_noise", "_strip_trailing_artist_punct",
            "_itunes_input_artist_pieces", "_itunes_query_variants",
            "_itunes_artist_variants", "_itunes_title_matches", "_itunes_artist_matches",
            "_find_itunes_year_in_results", "_fetch_itunes_songs", "lookup_itunes_release_year",
            "clear_itunes_year_cache",
        }
        self.assertTrue(new_funcs.issubset({n.name for n in tree.body if isinstance(n, ast.FunctionDef)}))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name in new_funcs:
                anns = [a.annotation for a in list(node.args.args) + list(node.args.kwonlyargs)
                        if a.annotation is not None]
                if node.returns is not None:
                    anns.append(node.returns)
                for ann in anns:
                    for sub in ast.walk(ann):
                        if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
                            self.fail("3.10以降の型注釈 `|` を %s で使用しています" % node.name)


if __name__ == "__main__":
    unittest.main()
