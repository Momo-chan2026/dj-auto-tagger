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
"""

import ast
import contextlib
import csv
import io
import json
import os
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


if __name__ == "__main__":
    unittest.main()
