#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""#SNSTrend 自動付与まわりのユニットテスト（標準ライブラリのみ / unittest）。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - 曲名・アーティストの正規化（小文字・アクセント・feat./Remix/Edit/Intro/Dirty/Clean 括弧・記号・スペース）
  - pickle_trend_tracks.json（実データ）との照合（表記ゆれ一致・別人は不一致）
  - Grouping への #SNSTrend 追記（既存タグを消さない・重複させない）
  - dj_tagger.py のタグ付け結果への自動マージ（main() をモックで実行）
  - itunes_snstrend_tagger.py の AppleScript 出力パース・候補抽出・確認入力・書き込み（osascriptはモック）
  - 配信曲タイトルからの検索キーワード抽出（括弧・アクセント・アポストロフィ・短いタイトル）
  - whose name contains のバッチ検索（重複除去・バッチ失敗時の1件ずつ再試行・-1743は即エラー・タイムアウト）
  - 3_tag_itunes_snstrend.command の構文チェックと終了コード表示
"""

import ast
import contextlib
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dj_tagger as dj  # noqa: E402
import itunes_snstrend_tagger as it  # noqa: E402
import snstrend_match as sns  # noqa: E402


class NormalizationTests(unittest.TestCase):
    def test_lowercase_and_punctuation_and_spaces(self):
        self.assertEqual(sns.normalize_title("Stop The Wedding!"), "stop the wedding")
        self.assertEqual(sns.normalize_title("  BbY   WOW  "), "bby wow")
        self.assertEqual(sns.normalize_title("Shotta's."), "shottas")
        self.assertEqual(sns.primary_artist("KAROL G, Judeline & rusowsky"), "karol g")
        self.assertEqual(sns.primary_artist("Dave & Tems"), "dave")
        self.assertEqual(sns.primary_artist("HUGEL, SOLTO (FR)"), "hugel")
        self.assertEqual(sns.primary_artist("Charli xcx"), "charli xcx")

    def test_feat_and_version_parentheses_removed(self):
        cases = [
            ("Flower In A Hurricane (feat. Tame Impala, SZA, King Gizzard & the Lizard Wizard)", "flower in a hurricane"),
            ("Raindance (feat. Tems)", "raindance"),
            ("Dior (feat. Chrystal) (Clean)", "dior"),
            ("Dior (Radio Edit)", "dior"),
            ("Raindance (Intro)", "raindance"),
            ("LP (Dirty)", "lp"),
            ("Song (Remix)", "song"),
            ("Song [Extended Edit]", "song"),
            ("SLICK - Remix", "slick"),
            ("Song feat. Someone", "song"),
            ("Song (Clean Version)", "song"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(sns.normalize_title(raw), expected)

    def test_accents_removed(self):
        self.assertEqual(sns.normalize_title("Recházame"), sns.normalize_title("Rechazame"))

    def test_loose_title_strips_parentheses(self):
        self.assertEqual(sns.normalize_title_loose("Suzuki (from GTAVI: The Album)"), "suzuki")
        self.assertEqual(sns.normalize_title_loose("Jamaican (Bam Bam)"), "jamaican")
        self.assertEqual(sns.normalize_title_loose("Mi Chico (Official - Jason Derulo x Melody)"), "mi chico")

    def test_compact_handles_spacing_variants(self):
        m = sns.TrendMatcher([
            {"title": "Vancleef Pt 2", "artist": "Malie Donn, Dan Sky", "date": "2026-12-15", "url": ""},
            {"title": "Van Cleef Pt 3", "artist": "Malie Donn, Attomatic", "date": "2026-12-07", "url": ""},
        ])
        self.assertIsNotNone(m.match("Van Cleef Pt 2", "Malie Donn"))
        self.assertIsNotNone(m.match("Vancleef Pt 3 (Intro)", "Malie Donn"))
        self.assertIsNone(m.match("Van Cleef Pt 2", "Dan Sky"))


class GroupingTagTests(unittest.TestCase):
    def test_ensure_keeps_existing_tags_and_appends(self):
        self.assertEqual(sns.ensure_snstrend_tag(""), "#SNSTrend")
        self.assertEqual(sns.ensure_snstrend_tag("#Pop, #EastCoast"), "#Pop, #EastCoast, #SNSTrend")
        self.assertEqual(sns.ensure_snstrend_tag(" #Pop ,  #Soul , "), "#Pop, #Soul, #SNSTrend")

    def test_ensure_does_not_duplicate(self):
        self.assertEqual(sns.ensure_snstrend_tag("#SNSTrend"), "#SNSTrend")
        self.assertEqual(sns.ensure_snstrend_tag("#Pop, #SNSTrend"), "#Pop, #SNSTrend")
        self.assertEqual(sns.ensure_snstrend_tag("#Pop, #snstrend"), "#Pop, #snstrend")
        self.assertEqual(sns.ensure_snstrend_tag("#Pop, #SNSTrend, #DancePop"), "#Pop, #SNSTrend, #DancePop")

    def test_has_tag_case_insensitive(self):
        self.assertTrue(sns.has_snstrend_tag("#Pop, #snstrend"))
        self.assertTrue(sns.has_snstrend_tag("#SNSTrend"))
        self.assertFalse(sns.has_snstrend_tag("#Pop, #SNSTrends"))
        self.assertFalse(sns.has_snstrend_tag(""))


class TrendMatcherDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tracks = sns.load_trend_tracks(ROOT / "pickle_trend_tracks.json")
        cls.matcher = sns.load_trend_matcher(ROOT / "pickle_trend_tracks.json")

    def test_data_file_loaded(self):
        self.assertGreaterEqual(len(self.tracks), 1)
        for t in self.tracks:
            self.assertIn("title", t)
            self.assertIn("artist", t)
            self.assertIn("date", t)
            self.assertIn("url", t)

    def test_all_tracks_match_themselves(self):
        for t in self.tracks:
            with self.subTest(title=t["title"]):
                hit = self.matcher.match(t["title"], t["artist"])
                self.assertIsNotNone(hit)
                self.assertEqual(hit["title"], t["title"])

    def test_variants_match(self):
        variants = [
            ("Flower In A Hurricane", "Justice"),
            ("Raindance (Intro)", "Dave & Tems"),
            ("Dior (Radio Edit)", "MK, Chrystal"),
            ("Jamaican", "HUGEL"),
            ("Suzuki", "Fuerza Regida"),
            ("BODY", "CKay"),
            ("SLICK - Remix", "Victony, Summer Walker"),
            ("Shottas", "Season 25"),
            ("Mi Chico", "DJ Goja"),
            ("Stop The Wedding (Dirty)", "Ashe"),
            ("Recházame", "Prince Royce"),
            ("DTMF (Clean)", "Bad Bunny"),
        ]
        for title, artist in variants:
            with self.subTest(title=title, artist=artist):
                self.assertIsNotNone(self.matcher.match(title, artist))

    def test_wrong_artist_does_not_match(self):
        self.assertIsNone(self.matcher.match("Crush", "Someone Else"))
        self.assertIsNone(self.matcher.match("Housewife", "Tate McRae2"))
        self.assertIsNone(self.matcher.match("Random Song", "Tate McRae"))
        self.assertIsNone(self.matcher.match("Crush", ""))

    def test_hashtags_db_contains_snstrend_sorted(self):
        rows = dj.load_hashtags_db()
        tags = [r["hashtag"] for r in rows]
        self.assertIn("#SNSTrend", tags)
        self.assertEqual(tags, sorted(tags, key=lambda x: x.lstrip("#").lower()))

    def test_system_prompt_mentions_snstrend_auto_rule(self):
        prompt = dj.build_system_prompt(dj.load_hashtags_db())
        self.assertIn("#SNSTrend", prompt)
        self.assertIn("pickle_trend_tracks.json", prompt)


def _fake_meta_for(title, artist, grouping=""):
    def _fake(path):
        return {
            "filename": path.name,
            "title": title,
            "clean_title": title,
            "artist": artist,
            "genre": "",
            "year": "",
            "grouping": grouping,
            "comment": "",
            "duration_sec": 200.0,
        }
    return _fake


class DjTaggerSnstrendIntegrationTests(unittest.TestCase):
    def _run(self, title, artist, existing_group, ai_group, trend_tracks, answer="n"):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "tracks"
            folder.mkdir()
            (folder / "song.mp3").write_bytes(b"audio")

            trend_path = Path(td) / "pickle_trend_tracks.json"
            trend_path.write_text(json.dumps(trend_tracks, ensure_ascii=False), encoding="utf-8")

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
                return [
                    {
                        "index": item["index"],
                        "title": item["title"],
                        "artist_en": item["artist"],
                        "genre": "Main Stream",
                        "transition_genre": "",
                        "year": "2026",
                        "grouping": ai_group,
                        "comment": "",
                        "new_hashtags": [],
                    }
                    for item in items
                ]

            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--review", "--no-audio", "--no-riddim-search",
                "--no-cache", "--sleep", "0",
            ]
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(dj, "TREND_TRACKS_PATH", trend_path), \
                    mock.patch.object(dj, "read_audio_meta", side_effect=_fake_meta_for(title, artist, existing_group)), \
                    mock.patch.object(dj, "call_gemini", side_effect=fake_call_gemini), \
                    mock.patch.object(dj, "write_audio_meta", side_effect=lambda *a: None), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch("builtins.input", return_value=answer), \
                    contextlib.redirect_stdout(out):
                dj.main()

            rows = list(csv.DictReader((folder / "tag_log.csv").open(encoding="utf-8-sig", newline="")))
            return out.getvalue(), rows[0]["Grouping"]

    def test_matching_track_gets_snstrend_merged(self):
        out, grouping = self._run(
            "Housewife", "Tate McRae", "#Pop", "#DancePop",
            [{"title": "Housewife", "artist": "Tate McRae", "date": "2026-12-05", "url": "https://example.invalid/1"}],
        )
        self.assertIn("[#SNSTrend]", out)
        self.assertEqual(grouping, "#Pop, #DancePop, #SNSTrend")

    def test_existing_snstrend_is_not_duplicated(self):
        out, grouping = self._run(
            "Raindance (feat. Tems)", "Dave & Tems", "#Pop, #SNSTrend", "#DancePop",
            [{"title": "Raindance (feat. Tems)", "artist": "Dave & Tems", "date": "2026-12-04", "url": ""}],
        )
        self.assertIn("すでに付与済み 1曲", out)
        self.assertEqual(grouping.count("#SNSTrend"), 1)
        self.assertIn("#Pop", grouping)
        self.assertIn("#DancePop", grouping)

    def test_non_matching_track_is_untouched(self):
        out, grouping = self._run(
            "Random Song", "Random Artist", "#Pop", "#DancePop",
            [{"title": "Housewife", "artist": "Tate McRae", "date": "2026-12-05", "url": ""}],
        )
        self.assertNotIn("[#SNSTrend]", out)
        self.assertEqual(grouping, "#Pop, #DancePop")


class ItunesTaggerTests(unittest.TestCase):
    def setUp(self):
        self.matcher = sns.TrendMatcher([
            {"title": "Housewife", "artist": "Tate McRae", "date": "2026-12-05", "url": "https://example.invalid/h"},
            {"title": "Raindance (feat. Tems)", "artist": "Dave & Tems", "date": "2026-12-04", "url": "https://example.invalid/r"},
            {"title": "SUZUKI (from GTAVI: The Album)", "artist": "Fuerza Regida, Grand Theft Auto VI", "date": "2026-12-15", "url": ""},
        ])

    def test_parse_tracks_output(self):
        text = it.FIELD_SEP.join(["PID1", "Housewife", "Tate McRae", "#Pop"]) + it.ROW_SEP + \
               it.FIELD_SEP.join(["PID2", "Other", "Someone", ""]) + it.ROW_SEP + \
               it.FIELD_SEP.join(["", "NoPid", "X", ""])
        tracks = it.parse_tracks_output(text)
        self.assertEqual(len(tracks), 2)
        self.assertEqual(tracks[0], {"pid": "PID1", "name": "Housewife", "artist": "Tate McRae", "grouping": "#Pop"})
        self.assertEqual(tracks[1]["grouping"], "")

    def test_find_candidates_skips_already_tagged_and_non_matches(self):
        tracks = [
            {"pid": "1", "name": "Housewife", "artist": "Tate McRae", "grouping": "#Pop"},
            {"pid": "2", "name": "Housewife", "artist": "Tate McRae", "grouping": "#Pop, #SNSTrend"},
            {"pid": "3", "name": "Raindance (Intro)", "artist": "Dave", "grouping": ""},
            {"pid": "4", "name": "Suzuki", "artist": "Fuerza Regida", "grouping": "#Latin"},
            {"pid": "5", "name": "Unrelated", "artist": "Nobody", "grouping": ""},
        ]
        candidates, skipped = it.find_candidates(tracks, self.matcher)
        self.assertEqual([c[0]["pid"] for c in candidates], ["1", "3", "4"])
        self.assertEqual(skipped, 1)

    def test_apply_candidates_appends_without_erasing(self):
        candidates = [
            ({"pid": "PID1", "name": "Housewife", "artist": "Tate McRae", "grouping": "#Pop"}, {"date": "2026-12-05"}),
            ({"pid": "PID4", "name": "Suzuki", "artist": "Fuerza Regida", "grouping": ""}, {"date": "2026-12-15"}),
        ]
        calls = []

        def fake_runner(script, timeout=60):
            calls.append(script)
            if "set grouping of t to" in script:
                return "#SNSTrend\n"
            if "PID1" in script:
                return "#Pop, #EastCoast\n"
            return "\n"

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            applied, already, failed = it.apply_candidates("Music", candidates, set(), runner=fake_runner)

        self.assertEqual((applied, already, failed), (2, 0, 0))
        writes = [c for c in calls if "set grouping of t to" in c]
        self.assertEqual(len(writes), 2)
        self.assertTrue(any('set grouping of t to "#Pop, #EastCoast, #SNSTrend"' in w for w in writes))
        self.assertTrue(any('set grouping of t to "#SNSTrend"' in w for w in writes))

    def test_apply_candidates_skips_if_tagged_meanwhile(self):
        candidates = [({"pid": "PID1", "name": "Housewife", "artist": "Tate McRae", "grouping": "#Pop"}, {})]
        writes = []

        def fake_runner(script, timeout=60):
            if "set grouping of t to" in script:
                writes.append(script)
                return ""
            return "#Pop, #SNSTrend\n"

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            applied, already, failed = it.apply_candidates("Music", candidates, set(), runner=fake_runner)
        self.assertEqual((applied, already, failed), (0, 1, 0))
        self.assertEqual(writes, [])

    def test_apply_candidates_honors_skip_indices(self):
        candidates = [
            ({"pid": "PID1", "name": "A", "artist": "X", "grouping": ""}, {}),
            ({"pid": "PID2", "name": "B", "artist": "Y", "grouping": ""}, {}),
        ]
        writes = []

        def fake_runner(script, timeout=60):
            if "set grouping of t to" in script:
                writes.append(script)
                return "#SNSTrend\n"
            return "\n"

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            applied, already, failed = it.apply_candidates("Music", candidates, {1}, runner=fake_runner)
        self.assertEqual((applied, already, failed), (1, 0, 0))
        self.assertEqual(len(writes), 1)
        self.assertIn("PID2", writes[0])

    def test_apply_candidates_handles_write_error_and_continues(self):
        candidates = [
            ({"pid": "BAD", "name": "A", "artist": "X", "grouping": ""}, {}),
            ({"pid": "GOOD", "name": "B", "artist": "Y", "grouping": ""}, {}),
        ]

        def fake_runner(script, timeout=60):
            if "set grouping of t to" in script:
                if "BAD" in script:
                    raise RuntimeError("not found")
                return "#SNSTrend\n"
            return "\n"

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            applied, already, failed = it.apply_candidates("Music", candidates, set(), runner=fake_runner)
        self.assertEqual((applied, already, failed), (1, 0, 1))

    def test_parse_confirmation(self):
        self.assertEqual(it.parse_confirmation("y", 5), (True, set()))
        self.assertEqual(it.parse_confirmation("Y", 5), (True, set()))
        self.assertEqual(it.parse_confirmation("n", 5), (False, set()))
        self.assertEqual(it.parse_confirmation("", 5), (False, set()))
        self.assertEqual(it.parse_confirmation("3", 5), (True, {3}))
        self.assertEqual(it.parse_confirmation("3, 7", 5), (True, {3}))
        self.assertEqual(it.parse_confirmation("99", 5), (False, set()))
        self.assertEqual(it.parse_confirmation("abc", 5), (False, set()))

    def test_script_builders_and_escaping(self):
        bulk = it.build_fetch_script("Music", "bulk")
        loop = it.build_fetch_script("Music", "loop")
        self.assertIn("library playlist 1", bulk)
        self.assertIn("character id 31", bulk)
        self.assertIn("library playlist 1", loop)
        self.assertIn("persistent ID", loop)

        w = it.build_write_grouping_script("Music", "PID1", '#Pop "X" \\ y')
        self.assertIn('whose persistent ID is "PID1"', w)
        self.assertIn('set grouping of t to "#Pop \\"X\\" \\\\ y"', w)
        self.assertNotIn('\n"#Pop', w)

        self.assertIn('grouping of t', it.build_read_grouping_script("Music", "PID1"))

    def test_fetch_music_tracks_bulk_and_fallback(self):
        bulk_out = it.FIELD_SEP.join(["P1", "Housewife", "Tate McRae", "#Pop"])
        self.assertEqual(len(it.fetch_music_tracks("Music", runner=lambda script, timeout=0: bulk_out)), 1)

        def runner(script, timeout=0):
            if "persistent ID of every track" in script:
                raise RuntimeError("bulk failed")
            return bulk_out

        self.assertEqual(len(it.fetch_music_tracks("Music", runner=runner)), 1)

    def test_python39_syntax(self):
        # Python 3.9 の文法でパースできること（match文など3.10以降の構文が無いこと）
        for path in [ROOT / "dj_tagger.py", ROOT / "snstrend_match.py", ROOT / "itunes_snstrend_tagger.py", ROOT / "confirm_prompt.py"]:
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=str(path), feature_version=(3, 9))
            tree = ast.parse(source, filename=str(path))
            # 注釈内の `X | None`（3.10以降でないと実行時に TypeError）が無いこと
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    anns = [a.annotation for a in list(node.args.args) + list(node.args.kwonlyargs) if a.annotation is not None]
                    if node.returns is not None:
                        anns.append(node.returns)
                    for ann in anns:
                        for sub in ast.walk(ann):
                            if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
                                self.fail("3.10以降の型注釈 `|` を %s の %s で使用しています" % (path.name, node.name))


class KeywordSearchTests(unittest.TestCase):
    def _row(self, pid, name, artist, grouping=""):
        return it.FIELD_SEP.join([pid, name, artist, grouping]) + it.ROW_SEP

    def test_keywords_for_title(self):
        cases = [
            ("Flower In A Hurricane (feat. Tame Impala, SZA, King Gizzard & the Lizard Wizard)", "hurricane"),
            ("SUZUKI (from GTAVI: The Album)", "suzuki"),
            ("Jamaican (Bam Bam)", "jamaican"),
            ("Mi Chico (Official - Jason Derulo x Melody)", "chico"),
            ("Dior (feat. Chrystal)", "dior"),
            ("Dior (Radio Edit)", "dior"),
            ("Raindance (Intro)", "raindance"),
            ("SLICK - Remix", "slick"),
            ("DOD", "dod"),
            ("DtMF", "dtmf"),
            ("BODY (danz)", "body"),
            ("Up", "up"),
        ]
        for title, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(it.keywords_for_title(title)[0], expected)

    def test_keywords_keep_apostrophe_and_accent_variants(self):
        self.assertEqual(it.keywords_for_title("Shotta's."), ["shottas", "Shotta's"])
        accented = it.keywords_for_title("Recházame")
        self.assertIn("rechazame", accented)
        self.assertIn("Recházame", accented)
        # アクセント付きの元表記は、正規化キーワードではヒットしない場合があるので併用する
        self.assertEqual(it.keywords_for_title("Café"), ["cafe", "Café"])

    def test_keywords_empty_title(self):
        self.assertEqual(it.keywords_for_title(""), [])
        self.assertEqual(it.keywords_for_title("   "), [])
        self.assertEqual(it.keywords_for_title("!!!"), [])

    def test_extract_search_keywords_dedupes_case_insensitively(self):
        tracks = [
            {"title": "Housewife"},
            {"title": "HOUSEWIFE"},
            {"title": "Raindance (feat. Tems)"},
            {"title": "DOD"},
            "not-a-dict",
            {"artist": "no title"},
        ]
        self.assertEqual(it.extract_search_keywords(tracks), ["housewife", "raindance", "dod"])

    def test_real_trend_tracks_all_have_keywords(self):
        matcher = sns.load_trend_matcher(ROOT / "pickle_trend_tracks.json")
        keywords = it.extract_search_keywords(matcher.tracks)
        self.assertGreaterEqual(len(keywords), len(matcher.tracks))
        for t in matcher.tracks:
            with self.subTest(title=t["title"]):
                title_keywords = it.keywords_for_title(t["title"])
                self.assertTrue(title_keywords)
                # キーワードのどれかは必ず元のタイトル文字列（大文字小文字無視）に含まれる
                self.assertTrue(any(k.lower() in t["title"].lower() for k in title_keywords), title_keywords)

    def test_build_keyword_search_script(self):
        script = it.build_keyword_search_script("Music", ["hurricane", 'Shotta"s', "Recházame"], 300)
        self.assertIn("with timeout of 300 seconds", script)
        self.assertIn(
            'every track of library playlist 1 whose name contains "hurricane" '
            'or name contains "Shotta\\"s" or name contains "Recházame"',
            script,
        )
        self.assertIn("set outRows to {}", script)
        self.assertIn("character id 31", script)
        self.assertIn("persistent ID of t", script)
        self.assertIn("end timeout", script)

        for mode in ("bulk", "loop"):
            self.assertIn("with timeout of 600 seconds", it.build_fetch_script("Music", mode))
        self.assertIn("with timeout of 600 seconds", it.build_read_grouping_script("Music", "PID1"))
        self.assertIn("with timeout of 600 seconds", it.build_write_grouping_script("Music", "PID1", "#X"))

    def test_fetch_tracks_by_keywords_batches_and_dedupes(self):
        scripts = []

        def runner(script, timeout=0):
            scripts.append((script, timeout))
            if 'contains "housewife"' in script:
                return self._row("P1", "Housewife", "Tate McRae") + self._row("P2", "Raindance (Intro)", "Dave")
            if 'contains "suzuki"' in script:
                return self._row("P2", "Raindance (Intro)", "Dave") + self._row("P3", "Suzuki", "Fuerza Regida", "#Pop")
            return ""

        keywords = ["housewife", "raindance", "extra0", "extra1", "suzuki", "extra2"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tracks = it.fetch_tracks_by_keywords("Music", keywords, runner=runner, batch_size=2)

        self.assertEqual(len(scripts), 3)  # 6 keywords / batch_size 2
        self.assertEqual([t["pid"] for t in tracks], ["P1", "P2", "P3"])
        self.assertEqual(tracks[2]["grouping"], "#Pop")
        self.assertEqual(scripts[0][1], 330)  # apple_timeout 300 + 30
        printed = out.getvalue()
        self.assertIn("照合中... [1/3] (2曲確認)", printed)
        self.assertIn("照合中... [2/3] (2曲確認)", printed)
        self.assertIn("照合中... [3/3] (3曲確認)", printed)

    def test_fetch_tracks_by_keywords_splits_failing_batch(self):
        calls = []

        def runner(script, timeout=0):
            calls.append(script)
            if script.count("name contains") > 1:
                raise RuntimeError("AppleScript failed: weird keyword")
            if 'contains "bad"' in script:
                raise RuntimeError("AppleScript failed: bad keyword")
            if 'contains "housewife"' in script:
                return self._row("P1", "Housewife", "Tate McRae")
            return ""

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tracks = it.fetch_tracks_by_keywords("Music", ["housewife", "bad", "suzuki"], runner=runner, batch_size=3)

        self.assertEqual([t["pid"] for t in tracks], ["P1"])
        self.assertEqual(len(calls), 4)  # 3件バッチ 1回 + 1件ずつ 3回
        self.assertIn("1キーワードずつ検索し直します", out.getvalue())
        self.assertIn("「bad」の検索に失敗したためスキップしました", out.getvalue())

    def test_fetch_tracks_by_keywords_timeout_falls_back_to_single_keywords(self):
        calls = []

        def runner(script, timeout=0):
            calls.append(script)
            if script.count("name contains") > 1:
                raise subprocess.TimeoutExpired("osascript", timeout)
            if 'contains "housewife"' in script:
                return self._row("P1", "Housewife", "Tate McRae")
            raise subprocess.TimeoutExpired("osascript", timeout)

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            tracks = it.fetch_tracks_by_keywords("Music", ["housewife", "slow"], runner=runner, batch_size=2)

        self.assertEqual([t["pid"] for t in tracks], ["P1"])
        self.assertEqual(len(calls), 3)  # 2件バッチ 1回 + 1件ずつ 2回
        self.assertIn("タイムアウトしたため、1キーワードずつ検索し直します", out.getvalue())
        self.assertIn("⚠ 「slow」の検索がタイムアウトしたためスキップしました", out.getvalue())

    def test_fetch_tracks_by_keywords_permission_error_raises_immediately(self):
        calls = []

        def runner(script, timeout=0):
            calls.append(script)
            raise RuntimeError("execution error: Not authorized to send Apple events to Music. (-1743)")

        with self.assertRaises(RuntimeError) as ctx:
            it.fetch_tracks_by_keywords("Music", ["housewife", "raindance"], runner=runner)
        self.assertEqual(len(calls), 1)  # 1件ずつ再試行せず、すぐエラー
        self.assertIn("許可がありません", str(ctx.exception))
        self.assertIn("オートメーション", str(ctx.exception))

    def test_fetch_tracks_by_keywords_empty_keywords(self):
        called = []
        tracks = it.fetch_tracks_by_keywords("Music", [], runner=lambda script, timeout=0: called.append(script) or "")
        self.assertEqual(tracks, [])
        self.assertEqual(called, [])

    def test_main_uses_keyword_search(self):
        captured = {}

        def fake_fetch(app_name, keywords, **kwargs):
            captured["app"] = app_name
            captured["keywords"] = list(keywords)
            return [
                {"pid": "P1", "name": "Housewife", "artist": "Tate McRae", "grouping": "#Pop"},
                {"pid": "P2", "name": "Random Song", "artist": "Nobody", "grouping": ""},
            ]

        out = io.StringIO()
        argv = ["itunes_snstrend_tagger.py", "--tracks", str(ROOT / "pickle_trend_tracks.json"), "--dry-run"]
        with mock.patch.object(it, "detect_music_app", return_value="Music"), \
                mock.patch.object(it, "fetch_tracks_by_keywords", side_effect=fake_fetch), \
                mock.patch.object(it, "fetch_music_tracks", side_effect=AssertionError("全曲読み出しは使わない")), \
                mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(out):
            code = it.main()

        self.assertEqual(code, 0)
        self.assertEqual(captured["app"], "Music")
        # 配信曲リストの曲数・タイトルに依存するため、実データから期待となるキーワード数を算出して比較する
        trend_tracks = json.loads((ROOT / "pickle_trend_tracks.json").read_text(encoding="utf-8"))
        self.assertEqual(len(captured["keywords"]), len(it.extract_search_keywords(trend_tracks)))
        self.assertIn("housewife", captured["keywords"])
        printed = out.getvalue()
        self.assertIn("[1] Tate McRae - Housewife", printed)
        self.assertIn("DRY-RUN", printed)

    def test_command_script_syntax_and_real_exit_code(self):
        cmd_path = ROOT / "3_tag_itunes_snstrend.command"
        res = subprocess.run(["bash", "-n", str(cmd_path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)

        script = cmd_path.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            cmd = d / "3_tag_itunes_snstrend.command"
            cmd.write_text(script, encoding="utf-8")
            (d / "itunes_snstrend_tagger.py").write_text(
                "import sys\nprint('エラー: テスト用')\nsys.exit(3)\n", encoding="utf-8")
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


if __name__ == "__main__":
    unittest.main()
