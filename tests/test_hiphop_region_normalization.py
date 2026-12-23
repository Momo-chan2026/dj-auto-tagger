#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Hip Hop 地域タグの4大エリア化（2026-12-23〜）のユニットテスト。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - プロンプトが米国 Hip Hop の地域タグを4大エリア（#EastCoast / #WestCoast / #South / #Midwest）に限定し、
    #Atlanta を選択肢から外し、都市・州名タグを grouping にも new_hashtags にも作らないよう明記している
  - 都市・州タグ（#Philadelphia / #Philly / #Atlanta / #Chicago / #LA など）が4大エリアへ変換される
  - 重複する4大エリアタグがまとめられる（#Philadelphia, #EastCoast, #Pop -> #EastCoast, #Pop）
  - #Canada / #UK や非地域タグ（#Pop / #Drill / #SNSTrend / #Christmas / #Navidad）はそのまま残る
  - is_blocked_city_region_hashtag() が都市・州タグだけをブロック対象にする
  - new_hashtags に入った都市・州タグは append_new_hashtags() で hashtags_db.csv に追加されない
  - main() の AI 出力・既存タグ・キャッシュ済み結果のいずれでも4大エリアに統一される
  - hashtags_db.csv に #Atlanta が無く、4大エリアの説明に主要都市が含まれる
  - dj_tagger.py が Python 3.9 互換（アノテーションに X | Y の Union 構文を使っていない）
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


def fake_read_audio_meta(path):
    return {
        "filename": path.name,
        "title": path.stem,
        "clean_title": path.stem,
        "artist": "OldArtist",
        "album_artist": "",
        "genre": "",
        "year": "",
        "grouping": "",
        "comment": "",
        "duration_sec": 200.0,
    }


def make_ai_result(item, genre, grouping="", comment="", transition_genre="", year="2024", new_hashtags=None):
    return {
        "index": item["index"],
        "title": item["title"],
        "artist_en": item["artist"],
        "album_artist_en": "",
        "genre": genre,
        "transition_genre": transition_genre,
        "year": year,
        "grouping": grouping,
        "comment": comment,
        "new_hashtags": new_hashtags if new_hashtags is not None else [],
    }


class HipHopRegionPromptTests(unittest.TestCase):
    def setUp(self):
        self.prompt = dj.build_system_prompt(dj.load_hashtags_db(), [])
        self.grouping_section = self.prompt.split("4. grouping:")[1].split("5. comment:")[0]

    def test_prompt_limits_us_hiphop_regions_to_four_major_areas(self):
        self.assertIn("4大エリア", self.grouping_section)
        for tag in ("#EastCoast", "#WestCoast", "#South", "#Midwest", "#Canada", "#UK"):
            self.assertIn(tag, self.grouping_section)
        # 旧選択肢リスト（#Atlanta を含む）が残っていない
        self.assertNotIn("`#South`, `#Atlanta`", self.grouping_section)
        # #Atlanta は使用禁止と明記
        self.assertIn("`#Atlanta` は使用禁止", self.grouping_section)

    def test_prompt_forbids_city_state_region_hashtags_in_grouping_and_new_hashtags(self):
        self.assertIn("都市名・州名レベルの地域タグは作らないでください", self.grouping_section)
        self.assertIn("`grouping` にも `new_hashtags` にも含めない", self.grouping_section)
        for example in ("#Philadelphia", "#Philly", "#Chicago", "#Detroit", "#Houston", "#Miami", "#NYC", "#BayArea", "#DMV"):
            self.assertIn(example, self.grouping_section)

    def test_prompt_has_mapping_examples_for_four_areas(self):
        mappings = (
            "NY / NJ / Philadelphia / Boston / DC / Baltimore / DMV / Virginia / Pennsylvania -> `#EastCoast`",
            "Atlanta / Houston / Miami / Memphis / New Orleans / Texas / Florida / Georgia / Louisiana / North Carolina -> `#South`",
            "Chicago / Detroit / St. Louis / Cleveland / Minneapolis / Ohio / Illinois / Michigan -> `#Midwest`",
            "LA / Compton / Long Beach / Bay Area / Oakland / San Francisco / San Diego / Seattle / California -> `#WestCoast`",
        )
        for line in mappings:
            self.assertIn(line, self.grouping_section)

    def test_hashtags_db_removes_atlanta_and_describes_four_areas(self):
        rows = {r["hashtag"]: r for r in dj.load_hashtags_db()}
        self.assertNotIn("#Atlanta", rows)
        for tag in ("#EastCoast", "#WestCoast", "#South", "#Midwest"):
            self.assertIn(tag, rows)
            self.assertIn("米国4大エリアの1つ", rows[tag]["description"])
        self.assertIn("Philadelphia", rows["#EastCoast"]["description"])
        self.assertIn("Atlanta", rows["#South"]["description"])
        self.assertIn("Houston", rows["#South"]["description"])
        self.assertIn("Miami", rows["#South"]["description"])
        self.assertIn("Chicago", rows["#Midwest"]["description"])
        self.assertIn("Detroit", rows["#Midwest"]["description"])
        self.assertIn("LA", rows["#WestCoast"]["description"])
        self.assertIn("Bay Area", rows["#WestCoast"]["description"])


class NormalizeHipHopRegionTagsTests(unittest.TestCase):
    def test_east_coast_city_tags_map_to_eastcoast(self):
        for tag in ("#Philadelphia", "#Philly", "#Phila", "#NewYork", "#NYC", "#Brooklyn", "#NewJersey", "#NJ",
                    "#Boston", "#DC", "#Baltimore", "#DMV", "#Virginia", "#Pennsylvania", "#Harlem", "#Bronx", "#Queens"):
            with self.subTest(tag=tag):
                self.assertEqual(dj.normalize_hiphop_region_tags(tag), "#EastCoast")

    def test_south_city_tags_map_to_south(self):
        for tag in ("#Atlanta", "#ATL", "#Houston", "#Miami", "#Memphis", "#NewOrleans", "#Texas", "#Florida",
                    "#Georgia", "#Louisiana", "#NorthCarolina", "#Dallas", "#New Orleans"):
            with self.subTest(tag=tag):
                self.assertEqual(dj.normalize_hiphop_region_tags(tag), "#South")

    def test_midwest_city_tags_map_to_midwest(self):
        for tag in ("#Chicago", "#Detroit", "#StLouis", "#St. Louis", "#SaintLouis", "#Cleveland", "#Minneapolis",
                    "#Ohio", "#Illinois", "#Michigan", "#Milwaukee"):
            with self.subTest(tag=tag):
                self.assertEqual(dj.normalize_hiphop_region_tags(tag), "#Midwest")

    def test_west_coast_city_tags_map_to_westcoast(self):
        for tag in ("#LA", "#LosAngeles", "#Compton", "#LongBeach", "#BayArea", "#Oakland", "#SanFrancisco",
                    "#SanDiego", "#Seattle", "#California", "#Sacramento", "#LasVegas"):
            with self.subTest(tag=tag):
                self.assertEqual(dj.normalize_hiphop_region_tags(tag), "#WestCoast")

    def test_case_and_spacing_variants(self):
        for raw, expected in (
            ("#philadelphia", "#EastCoast"),
            ("#PHILLY", "#EastCoast"),
            ("#new york", "#EastCoast"),
            ("#st-louis", "#Midwest"),
            ("# los angeles ", "#WestCoast"),
            ("＃Chicago", "#Midwest"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(dj.normalize_hiphop_region_tags(raw), expected)

    def test_deduplication_preserves_order(self):
        self.assertEqual(
            dj.normalize_hiphop_region_tags("#Philadelphia, #EastCoast, #Pop"),
            "#EastCoast, #Pop",
        )
        self.assertEqual(
            dj.normalize_hiphop_region_tags("#South, #Atlanta, #ATL, #Houston, #Drill"),
            "#South, #Drill",
        )
        self.assertEqual(
            dj.normalize_hiphop_region_tags("#Pop, #Chicago, #Midwest, #SNSTrend"),
            "#Pop, #Midwest, #SNSTrend",
        )

    def test_non_us_and_non_region_tags_remain_untouched(self):
        self.assertEqual(
            dj.normalize_hiphop_region_tags("#Canada, #UK, #Pop, #Drill, #SNSTrend, #Christmas, #Navidad"),
            "#Canada, #UK, #Pop, #Drill, #SNSTrend, #Christmas, #Navidad",
        )
        self.assertEqual(dj.normalize_hiphop_region_tags("#Canada"), "#Canada")
        self.assertEqual(dj.normalize_hiphop_region_tags("#UK"), "#UK")

    def test_empty_and_blank(self):
        self.assertEqual(dj.normalize_hiphop_region_tags(""), "")
        self.assertEqual(dj.normalize_hiphop_region_tags(None), "")
        self.assertEqual(dj.normalize_hiphop_region_tags("  "), "")

    def test_is_blocked_city_region_hashtag(self):
        for tag in ("#Philadelphia", "#Philly", "#Atlanta", "#ATL", "#Chicago", "#Detroit", "#StLouis",
                    "#Houston", "#Miami", "#Memphis", "#NewOrleans", "#Texas", "#Florida", "#Georgia",
                    "#Louisiana", "#NewYork", "#NYC", "#Brooklyn", "#Queens", "#Bronx", "#Harlem",
                    "#NewJersey", "#NJ", "#Boston", "#Baltimore", "#DC", "#DMV", "#Virginia",
                    "#Pennsylvania", "#NorthCarolina", "#LA", "#LosAngeles", "#Compton", "#LongBeach",
                    "#BayArea", "#Oakland", "#SanFrancisco", "#SanDiego", "#Seattle", "#California",
                    "#Ohio", "#Michigan", "#Illinois"):
            with self.subTest(tag=tag):
                self.assertTrue(dj.is_blocked_city_region_hashtag(tag))
        for tag in ("#EastCoast", "#WestCoast", "#South", "#Midwest", "#Canada", "#UK", "#Pop", "#Drill",
                    "#SNSTrend", "#Christmas", "#Navidad", "", "#"):
            with self.subTest(tag=tag):
                self.assertFalse(dj.is_blocked_city_region_hashtag(tag))


class NewHashtagsFilterTests(unittest.TestCase):
    def test_append_new_hashtags_filters_blocked_city_region_tags(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "hashtags_db.csv"
            with db_path.open("w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["hashtag", "description", "example_genres"], lineterminator="\n")
                w.writeheader()
                w.writerow({"hashtag": "#EastCoast", "description": "d", "example_genres": "Hip Hop"})
                w.writerow({"hashtag": "#Pop", "description": "d", "example_genres": "Hip Hop"})
            db_rows = [
                {"hashtag": "#EastCoast", "description": "d", "example_genres": "Hip Hop"},
                {"hashtag": "#Pop", "description": "d", "example_genres": "Hip Hop"},
            ]
            new_tags = [
                {"hashtag": "#Philadelphia", "description": "x", "example_genres": "Hip Hop"},
                {"hashtag": "#Philly", "description": "x", "example_genres": "Hip Hop"},
                {"hashtag": "#Atlanta", "description": "x", "example_genres": "Hip Hop"},
                {"hashtag": "#Chicago", "description": "x", "example_genres": "Hip Hop"},
                {"hashtag": "#LA", "description": "x", "example_genres": "Hip Hop"},
                {"hashtag": "#TrapMetal", "description": "新しい非地域タグ", "example_genres": "Hip Hop"},
            ]
            with mock.patch.object(dj, "HASHTAGS_DB_PATH", db_path):
                added = dj.append_new_hashtags(db_rows, new_tags)
            self.assertEqual(added, 1)
            with db_path.open("r", encoding="utf-8-sig", newline="") as f:
                tags = [r["hashtag"] for r in csv.DictReader(f)]
            self.assertIn("#TrapMetal", tags)
            for blocked in ("#Philadelphia", "#Philly", "#Atlanta", "#Chicago", "#LA"):
                self.assertNotIn(blocked, tags)


class HipHopRegionMainTests(unittest.TestCase):
    def _run_main(self, folder, cache_path, db_path, fake_meta, fake_call, extra_args=None):
        out = io.StringIO()
        argv = [
            "dj_tagger.py", str(folder), "--dry-run", "--no-audio", "--no-riddim-search",
            "--sleep", "0",
        ] + (extra_args or [])
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                mock.patch.object(dj, "CACHE_PATH", cache_path), \
                mock.patch.object(dj, "HASHTAGS_DB_PATH", db_path), \
                mock.patch.object(dj, "read_audio_meta", side_effect=fake_meta), \
                mock.patch.object(dj, "call_gemini", side_effect=fake_call), \
                mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(out):
            dj.main()
        with (folder / "tag_log.csv").open(encoding="utf-8-sig", newline="") as f:
            return {row["Filename"]: row for row in csv.DictReader(f)}, out.getvalue()

    def _make_temp_db(self, td):
        db_path = Path(td) / "hashtags_db.csv"
        source = ROOT / "hashtags_db.csv"
        db_path.write_bytes(source.read_bytes())
        return db_path

    def test_main_normalizes_ai_city_tags_and_filters_new_hashtags(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "hiphop_ai"
            folder.mkdir()
            for name in ("philly_rap.mp3", "atl_trap.mp3", "chi_drill.mp3", "la_gfunk.mp3"):
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"
            db_path = self._make_temp_db(td)

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                meta["artist"] = "Test Artist"
                meta["title"] = path.stem
                return meta

            specs = {
                "philly_rap.mp3": ("#Philadelphia, #Pop", [{"hashtag": "#Philadelphia", "description": "x", "example_genres": "Hip Hop"}]),
                "atl_trap.mp3": ("#Atlanta, #Drill", [{"hashtag": "#ATL", "description": "x", "example_genres": "Hip Hop"}]),
                "chi_drill.mp3": ("#Chicago, #Drill", [{"hashtag": "#ChiTown", "description": "x", "example_genres": "Hip Hop"}]),
                "la_gfunk.mp3": ("#LA, #WestCoast, #Pop", [{"hashtag": "#RNBRegional", "description": "新しいタグ", "example_genres": "R & B"}]),
            }

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                results = []
                for it in items:
                    grouping, new_tags = specs[it["filename"]]
                    results.append(make_ai_result(it, "Hip Hop", grouping=grouping, new_hashtags=new_tags))
                return results

            by_name, _ = self._run_main(folder, cache_path, db_path, fake_meta, fake_call_gemini, ["--no-cache"])
            self.assertEqual(by_name["philly_rap.mp3"]["Grouping"], "#EastCoast, #Pop")
            self.assertEqual(by_name["atl_trap.mp3"]["Grouping"], "#South, #Drill")
            self.assertEqual(by_name["chi_drill.mp3"]["Grouping"], "#Midwest, #Drill")
            self.assertEqual(by_name["la_gfunk.mp3"]["Grouping"], "#WestCoast, #Pop")
            self.assertEqual(by_name["la_gfunk.mp3"]["Grouping"].count("#WestCoast"), 1)

            with db_path.open("r", encoding="utf-8-sig", newline="") as f:
                db_tags = [r["hashtag"] for r in csv.DictReader(f)]
            for blocked in ("#Philadelphia", "#ATL", "#Chicago", "#ChiTown", "#LA"):
                self.assertNotIn(blocked, db_tags)
            # 地域タグではない新タグは追加される
            self.assertIn("#RNBRegional", db_tags)

    def test_main_normalizes_existing_grouping_city_tags(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "hiphop_existing"
            folder.mkdir()
            (folder / "old_tag.mp3").write_bytes(b"audio-old")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            db_path = self._make_temp_db(td)

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                meta["artist"] = "Test Artist"
                meta["title"] = "Old Tag"
                meta["grouping"] = "#Atlanta, #Pop, #UK"
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Hip Hop", grouping="#South") for it in items]

            by_name, _ = self._run_main(folder, cache_path, db_path, fake_meta, fake_call_gemini, ["--no-cache"])
            # 既存の #Atlanta は #South に置換され、AI の #South と重複しない
            self.assertEqual(by_name["old_tag.mp3"]["Grouping"], "#South, #Pop, #UK")

    def test_main_normalizes_cached_city_tag_result_without_calling_gemini(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "hiphop_cached"
            folder.mkdir()
            track = folder / "cached_philly.mp3"
            track.write_bytes(b"audio-cached")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            db_path = self._make_temp_db(td)

            db_rows = dj.load_hashtags_db()
            artist_dict = dj.load_artist_dict()
            sig = dj.cache_file_signature(track)
            cache = {
                "version": dj.CACHE_VERSION,
                "folders": {
                    str(folder.resolve()): {
                        "rules": dj.cache_rules_for_run(dj.DEFAULT_MODEL, db_rows, artist_dict),
                        "tracks": {
                            track.name: {
                                "size": sig["size"],
                                "mtime": sig["mtime"],
                                "result": {
                                    "title": "Cached Philly",
                                    "artist_en": "Test Artist",
                                    "album_artist_en": "",
                                    "genre": "Hip Hop",
                                    "transition_genre": "",
                                    "year": "2024",
                                    "grouping": "#Philadelphia, #Christmas",
                                    "comment": "",
                                    "new_hashtags": [{"hashtag": "#Philly", "description": "x", "example_genres": "Hip Hop"}],
                                },
                            }
                        },
                        "updated_at": "",
                    }
                },
            }
            cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                meta["artist"] = "Test Artist"
                meta["title"] = "Cached Philly"
                return meta

            def fail_if_called(*args, **kwargs):
                raise AssertionError("キャッシュがあるのに Gemini が呼ばれた")

            by_name, _ = self._run_main(folder, cache_path, db_path, fake_meta, fail_if_called)
            self.assertEqual(by_name["cached_philly.mp3"]["Grouping"], "#EastCoast, #Christmas")
            with db_path.open("r", encoding="utf-8-sig", newline="") as f:
                db_tags = [r["hashtag"] for r in csv.DictReader(f)]
            self.assertNotIn("#Philly", db_tags)


class Python39CompatibilityTests(unittest.TestCase):
    def test_no_pep604_union_in_annotations(self):
        """Python 3.9 では評価時にエラーになる `X | Y` 形式のアノテーションが無いこと。"""
        tree = ast.parse((ROOT / "dj_tagger.py").read_text(encoding="utf-8"))

        def contains_bitor_union(node):
            for child in ast.walk(node):
                if isinstance(child, ast.BinOp) and isinstance(child.op, ast.BitOr):
                    return True
            return False

        offenders = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for arg in list(node.args.args) + list(node.args.kwonlyargs) + list(node.args.posonlyargs):
                    if arg.annotation is not None and contains_bitor_union(arg.annotation):
                        offenders.append("%s:%s" % (node.name, arg.arg))
                if node.returns is not None and contains_bitor_union(node.returns):
                    offenders.append("%s:return" % node.name)
            elif isinstance(node, ast.AnnAssign) and node.annotation is not None:
                if contains_bitor_union(node.annotation):
                    offenders.append("AnnAssign@line%d" % node.lineno)
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
