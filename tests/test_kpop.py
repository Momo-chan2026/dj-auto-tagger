#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""K-Pop ジャンル対応と K-Pop 曲の曲調（スタイル）タグ（2026-12-31〜）のユニットテスト。

背景: ユーザー依頼
「Auto Tagger について、KPopの歌は、K-Popのジャンルになるようにして。
 可能であれば、曲調（#HipHop #Pop など）をグループにつけて」

テストする内容:
  - プロンプトが K-Pop の曲を genre `K-Pop` にするルール（World / Hip Hop / Main Stream 等にしない）
    と、grouping に曲調タグ（#HipHop / #Pop / #R&B 等）を入れるルールを明記している
  - KPop / Kpop / KPOP / K-POP / k-pop / Korean Pop 等の表記ゆれが K-Pop に正規化される
  - normalize_kpop_style_tags() が曲調タグの表記ゆれ統一・重複除去・#K-Pop の扱い・
    Hip Hop 地域タグの除去を行い、#SNSTrend / #Christmas など他のタグを保つ
  - Transition で元ジャンルが K-Pop のときは #K-Pop タグを1つ残し曲調タグと併用する
  - 既存ルール（Hip Hop 地域タグ4大エリア、#Latin 先頭ルール、Latin など）に回帰がない
  - main() を通した結合テスト
  - Python 3.9 構文互換

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v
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

FW = "\u3000"  # 全角スペース（ファイル名の Artist 区切りに使われている）
KPOP_TRANSITION_NAME = "100-124 K-Pop - Tall Boys Transition" + FW + "Some Group.mp3"
DEMBOW_NAME = "100-126 Dembow - Luis R Transition" + FW + "Brian Matrix.mp3"


def fake_read_audio_meta(path):
    stem = path.stem
    artist = ""
    title = stem
    if FW in stem:
        title, artist = stem.rsplit(FW, 1)
        title = title.strip()
        artist = artist.strip()
    return {
        "filename": path.name,
        "title": title,
        "clean_title": title,
        "artist": artist,
        "album_artist": "",
        "genre": "",
        "year": "",
        "grouping": "",
        "comment": "",
        "duration_sec": 200.0,
    }


def make_ai_result(item, genre, grouping="", comment="", transition_genre="", year="2024"):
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
        "new_hashtags": [],
    }


class KPopPromptTests(unittest.TestCase):
    def setUp(self):
        self.prompt = dj.build_system_prompt(dj.load_hashtags_db(), [])
        self.genre_section = self.prompt.split("2. genre:")[1].split("3. year:")[0]
        self.grouping_section = self.prompt.split("4. grouping:")[1].split("5. comment:")[0]

    def test_kpop_in_allowed_genres(self):
        self.assertIn("K-Pop", dj.ALLOWED_GENRES)

    def test_prompt_requires_kpop_genre_for_kpop_artists(self):
        section = self.genre_section
        self.assertIn("K-Pop ジャンルのルール（必須）", section)
        self.assertIn("必ず `genre` を **`K-Pop`** にしてください", section)
        self.assertIn("絶対に分類しないでください", section)
        for artist in (
            "BTS", "BLACKPINK", "NewJeans", "Stray Kids", "TWICE", "aespa",
            "SEVENTEEN", "LE SSERAFIM", "IVE", "(G)I-DLE", "NCT", "Red Velvet",
            "ITZY", "ATEEZ", "ENHYPEN", "TXT", "Jungkook", "Jennie", "Lisa", "Rosé",
        ):
            with self.subTest(artist=artist):
                self.assertIn(artist, section)
        self.assertIn("英語版リリース", section)
        self.assertIn("`Transition` の曲は従来どおり `genre` を `Transition`", section)
        self.assertIn("`transition_genre` に `K-Pop`", section)
        # 廃止した言い回し（#MainStream）をプロンプトに戻していないこと
        self.assertNotIn("#MainStream", section)

    def test_prompt_has_kpop_style_tag_rule_in_grouping(self):
        section = self.grouping_section
        self.assertIn("K-Pop の曲調（スタイル）タグ", section)
        for tag in (
            "#HipHop", "#Pop", "#R&B", "#EDM", "#House", "#Dance", "#Trap",
            "#Ballad", "#Funk", "#Afrobeats", "#JerseyClub", "#UKGarage",
        ):
            with self.subTest(tag=tag):
                self.assertIn(tag, section)
        self.assertIn("`#K-Pop` / `#KPop` タグを `grouping` に入れないでください", section)
        self.assertIn("`#K-Pop, #HipHop`", section)
        self.assertIn("Hip Hop の地域タグ（`#EastCoast` 等）は K-Pop の曲には付けないでください", section)
        self.assertIn("曲調が判断できない場合は無理に付けず空のままにしてください", section)
        # 従来の Transition テストと同じく #MainStream は書かない
        self.assertNotIn("#MainStream", section)


class KPopGenreNormalizationTests(unittest.TestCase):
    def test_kpop_variants_resolve_to_kpop(self):
        for raw in (
            "K-Pop", "KPop", "Kpop", "KPOP", "K-POP", "k-pop", "kpop",
            "  k-pop  ", "Korean Pop", "korean pop", "KOREAN POP", "Korean",
            "Ｋ－ＰＯＰ",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(dj.resolve_genre(raw, ""), ("K-Pop", False))
                self.assertTrue(dj.is_kpop_genre(raw))

    def test_non_kpop_values_are_not_kpop(self):
        for raw in ("Pop", "Main Stream", "World", "Hip Hop", "R & B", "J-Pop", "Kids", ""):
            with self.subTest(raw=raw):
                self.assertFalse(dj.is_kpop_genre(raw))

    def test_meta_genre_kpop_variant_used_when_ai_genre_is_invalid(self):
        self.assertEqual(dj.resolve_genre("Pop", "KPop"), ("K-Pop", False))
        self.assertEqual(dj.resolve_genre("", "Korean Pop"), ("K-Pop", False))
        self.assertEqual(dj.resolve_genre("KPop", "Main Stream"), ("K-Pop", False))

    def test_canonical_transition_genre_accepts_kpop_variants(self):
        for raw in ("K-Pop", "KPop", "k-pop", "Korean Pop", "korean"):
            with self.subTest(raw=raw):
                self.assertEqual(dj.canonical_transition_genre(raw, dj.ALLOWED_GENRES), "K-Pop")

    def test_infer_transition_genre_kpop_sources(self):
        self.assertEqual(dj.infer_transition_genre("KPop", "", "", "", "", dj.ALLOWED_GENRES), "K-Pop")
        self.assertEqual(dj.infer_transition_genre("", "Korean Pop", "", "", "", dj.ALLOWED_GENRES), "K-Pop")
        self.assertEqual(dj.infer_transition_genre("", "", "K-Pop Transition", "", "", dj.ALLOWED_GENRES), "K-Pop")
        self.assertEqual(dj.infer_transition_genre("", "", "Korean Pop Transition", "", "", dj.ALLOWED_GENRES), "K-Pop")
        self.assertEqual(dj.infer_transition_genre("", "", "", "", "", dj.ALLOWED_GENRES, grouping="#K-Pop"), "K-Pop")
        self.assertEqual(dj.infer_transition_genre("", "", "", "", "", dj.ALLOWED_GENRES, grouping="#KPop"), "K-Pop")
        self.assertEqual(dj.format_transition_genre_tag("K-Pop"), "#K-Pop")


class NormalizeKPopStyleTagsTests(unittest.TestCase):
    def test_non_kpop_tracks_are_untouched(self):
        for genre, trans, grouping in (
            ("Hip Hop", "", "#Hip-Hop, #MainStream, #KPop"),
            ("Main Stream", "", "#MainStream, #Pop"),
            ("Transition", "Hip Hop", "#HipHop, #KPop"),
            ("Transition", "Latin", "#Latin, #Reggaeton"),
            ("R & B", "", "#Rnb"),
            ("J-Pop", "", "#CityPop"),
        ):
            with self.subTest(genre=genre, trans=trans, grouping=grouping):
                self.assertEqual(dj.normalize_kpop_style_tags(grouping, genre, trans), grouping)

    def test_style_tag_variants_are_canonicalized(self):
        cases = (
            ("#Hip-Hop", "#HipHop"),
            ("#Hip Hop", "#HipHop"),
            ("#hiphop", "#HipHop"),
            ("HipHop", "#HipHop"),
            ("#Hip-Hop/Rap", "#HipHop"),
            ("#MainStream", "#Pop"),
            ("Main Stream", "#Pop"),
            ("#pop", "#Pop"),
            ("#Rnb", "#R&B"),
            ("#R & B", "#R&B"),
            ("#R&B/Soul", "#R&B"),
            ("#edm", "#EDM"),
            ("#House", "#House"),
            ("#Dance", "#Dance"),
            ("#Trap", "#Trap"),
            ("#Ballad", "#Ballad"),
            ("#Funk", "#Funk"),
            ("#Afrobeat", "#Afrobeats"),
            ("#Jersey Club", "#JerseyClub"),
            ("#UK Garage", "#UKGarage"),
            ("#Dance Pop", "#DancePop"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(dj.normalize_kpop_style_tags(raw, "K-Pop"), expected)

    def test_duplicate_style_tags_are_deduplicated(self):
        self.assertEqual(
            dj.normalize_kpop_style_tags("#Pop, #pop, #MainStream, #P O P", "K-Pop"),
            "#Pop",
        )
        self.assertEqual(
            dj.normalize_kpop_style_tags("#HipHop, #Hip-Hop, #Hip Hop, #hiphop", "K-Pop"),
            "#HipHop",
        )

    def test_redundant_kpop_tag_removed_for_kpop_genre(self):
        self.assertEqual(dj.normalize_kpop_style_tags("#K-Pop, #HipHop", "K-Pop"), "#HipHop")
        self.assertEqual(dj.normalize_kpop_style_tags("#KPop, #Pop", "K-Pop"), "#Pop")
        self.assertEqual(dj.normalize_kpop_style_tags("#K-Pop", "K-Pop"), "")
        self.assertEqual(dj.normalize_kpop_style_tags("#Kpop, #k-pop", "KPop"), "")
        self.assertEqual(dj.normalize_kpop_style_tags("", "K-Pop"), "")

    def test_other_tags_are_preserved_alongside_style_tag(self):
        self.assertEqual(
            dj.normalize_kpop_style_tags("#SNSTrend, #Christmas, #Hip-Hop", "K-Pop"),
            "#SNSTrend, #Christmas, #HipHop",
        )
        self.assertEqual(
            dj.normalize_kpop_style_tags("#KPop, #SNSTrend, #Rnb", "K-Pop"),
            "#SNSTrend, #R&B",
        )
        self.assertEqual(
            dj.normalize_kpop_style_tags("#SNSTrend, #SNSTrend, #Indie", "K-Pop"),
            "#SNSTrend, #Indie",
        )

    def test_hiphop_region_tags_are_removed_for_kpop_tracks(self):
        self.assertEqual(
            dj.normalize_kpop_style_tags(
                "#EastCoast, #WestCoast, #South, #Midwest, #Canada, #UK, #Atlanta, #HipHop",
                "K-Pop",
            ),
            "#HipHop",
        )
        # #UKGarage は地域タグ #UK と別物なので残す
        self.assertEqual(
            dj.normalize_kpop_style_tags("#UK, #UKGarage", "K-Pop"),
            "#UKGarage",
        )

    def test_transition_with_kpop_original_keeps_kpop_tag_and_style_tag(self):
        self.assertEqual(
            dj.normalize_kpop_style_tags("#HipHop, #KPop", "Transition", "K-Pop"),
            "#HipHop, #K-Pop",
        )
        self.assertEqual(
            dj.normalize_kpop_style_tags("#K-Pop, #Hip-Hop", "Transition", "K-Pop"),
            "#K-Pop, #HipHop",
        )
        self.assertEqual(
            dj.normalize_kpop_style_tags("#KPop, #K-Pop, #HipHop", "Transition", "K-Pop"),
            "#K-Pop, #HipHop",
        )
        # 元ジャンルタグが無ければ末尾に補う
        self.assertEqual(
            dj.normalize_kpop_style_tags("#HipHop", "Transition", "K-Pop"),
            "#HipHop, #K-Pop",
        )
        # trans_genre が空でも grouping の #K-Pop から K-Pop 曲と判定して保持する
        self.assertEqual(
            dj.normalize_kpop_style_tags("#KPop, #Hip-Hop", "Transition", ""),
            "#K-Pop, #HipHop",
        )

    def test_is_kpop_track(self):
        self.assertTrue(dj.is_kpop_track("K-Pop"))
        self.assertTrue(dj.is_kpop_track("KPop"))
        self.assertTrue(dj.is_kpop_track("Transition", "K-Pop"))
        self.assertTrue(dj.is_kpop_track("Transition", "", "#K-Pop, #HipHop"))
        self.assertFalse(dj.is_kpop_track("Transition", "Hip Hop", "#HipHop"))
        self.assertFalse(dj.is_kpop_track("Hip Hop", "", "#K-Pop"))


class KPopMainIntegrationTests(unittest.TestCase):
    """main() を通した結合テスト（Gemini呼び出しはモック・ネットワーク不要）。"""

    def _run_main(self, folder, cache_path, fake_meta_overrides, fake_call, extra_args=None):
        def fake_meta(path):
            meta = fake_read_audio_meta(path)
            ov = fake_meta_overrides.get(path.name, {})
            if isinstance(ov, dict):
                meta.update(ov)
            return meta

        out = io.StringIO()
        argv = [
            "dj_tagger.py", str(folder), "--dry-run", "--no-audio", "--no-riddim-search",
            "--no-year-search", "--sleep", "0",
        ] + (extra_args if extra_args is not None else ["--no-cache"])
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                mock.patch.object(dj, "CACHE_PATH", cache_path), \
                mock.patch.object(dj, "read_audio_meta", side_effect=fake_meta), \
                mock.patch.object(dj, "call_gemini", side_effect=fake_call), \
                mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(out):
            dj.main()
        with (folder / "tag_log.csv").open(encoding="utf-8-sig", newline="") as f:
            return {row["Filename"]: row for row in csv.DictReader(f)}, out.getvalue()

    def test_main_kpop_variant_genre_and_style_tag_normalized(self):
        name = "Kpop Test Song A.mp3"
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "kpop"
            folder.mkdir()
            (folder / name).write_bytes(b"audio-kpop")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "KPop", grouping="#K-Pop, #Hip-Hop", comment="")
                        for it in items]

            by_name, _out = self._run_main(
                folder, cache_path,
                {name: {"title": "Kpop Test Song A", "artist": "Test Group", "genre": "Pop"}},
                fake_call,
            )
            row = by_name[name]
            self.assertEqual(row["Genre"], "K-Pop")
            self.assertEqual(row["Grouping"], "#HipHop")
            self.assertNotIn("#K-Pop", row["Grouping"])
            self.assertNotIn("#EastCoast", row["Grouping"])

    def test_main_kpop_keeps_existing_snstrend_and_other_tags(self):
        name = "Kpop Test Song B.mp3"
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "kpop_tags"
            folder.mkdir()
            (folder / name).write_bytes(b"audio-kpop-b")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Korean Pop", grouping="#MainStream, #Pop, #Rnb",
                                       comment="")
                        for it in items]

            by_name, _out = self._run_main(
                folder, cache_path,
                {name: {
                    "title": "Kpop Test Song B", "artist": "Test Group", "genre": "",
                    "grouping": "#SNSTrend, #Christmas",
                }},
                fake_call,
            )
            row = by_name[name]
            self.assertEqual(row["Genre"], "K-Pop")
            self.assertEqual(row["Grouping"], "#SNSTrend, #Christmas, #Pop, #R&B")

    def test_main_kpop_does_not_break_hiphop_region_rules(self):
        kpop_name = "Kpop Test Song C.mp3"
        hiphop_name = "Hiphop Test Song C.mp3"
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "mixed"
            folder.mkdir()
            for name in (kpop_name, hiphop_name):
                (folder / name).write_bytes(b"audio-c")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            ai = {
                kpop_name: ("K-Pop", "#Atlanta, #Trap, #KPop"),
                hiphop_name: ("Hip Hop", "#Atlanta, #Trap"),
            }

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, ai[it["filename"]][0], grouping=ai[it["filename"]][1],
                                       comment="")
                        for it in items]

            overrides = {
                kpop_name: {"title": "Kpop Test Song C", "artist": "Test Group"},
                hiphop_name: {"title": "Hiphop Test Song C", "artist": "Test Rapper"},
            }
            by_name, _out = self._run_main(folder, cache_path, overrides, fake_call)
            self.assertEqual(by_name[kpop_name]["Genre"], "K-Pop")
            self.assertEqual(by_name[kpop_name]["Grouping"], "#Trap")
            self.assertEqual(by_name[hiphop_name]["Genre"], "Hip Hop")
            self.assertEqual(by_name[hiphop_name]["Grouping"], "#South, #Trap")

    def test_main_transition_kpop_original_gets_kpop_tag_and_style_tag(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "kpop_transition"
            folder.mkdir()
            (folder / KPOP_TRANSITION_NAME).write_bytes(b"audio-kpop-trans")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Transition", grouping="#HipHop", comment="",
                                       transition_genre="")
                        for it in items]

            by_name, out = self._run_main(
                folder, cache_path, {KPOP_TRANSITION_NAME: {"genre": ""}}, fake_call,
            )
            row = by_name[KPOP_TRANSITION_NAME]
            self.assertEqual(row["Genre"], "Transition")
            self.assertEqual(row["Grouping"], "#HipHop, #K-Pop")
            self.assertEqual(row["Grouping"].count("#K-Pop"), 1)
            self.assertNotIn("#Latin", row["Grouping"])
            self.assertNotIn("#Transition", row["Grouping"])
            self.assertIn("Transition補完: #K-Pop", out)

    def test_main_latin_transition_rule_still_works(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "dembow_transition"
            folder.mkdir()
            (folder / DEMBOW_NAME).write_bytes(b"audio-dembow")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Transition", grouping="", comment="",
                                       transition_genre="")
                        for it in items]

            by_name, _out = self._run_main(
                folder, cache_path, {DEMBOW_NAME: {"genre": "Transition"}}, fake_call,
            )
            self.assertEqual(by_name[DEMBOW_NAME]["Genre"], "Transition")
            self.assertEqual(by_name[DEMBOW_NAME]["Grouping"], "#Latin, #Dembow")

    def test_main_kpop_empty_grouping_stays_empty(self):
        name = "Kpop Test Song D.mp3"
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "kpop_empty"
            folder.mkdir()
            (folder / name).write_bytes(b"audio-kpop-d")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "K-Pop", grouping="", comment="") for it in items]

            by_name, _out = self._run_main(
                folder, cache_path, {name: {"title": "Kpop Test Song D", "artist": "Test Group"}},
                fake_call,
            )
            self.assertEqual(by_name[name]["Genre"], "K-Pop")
            self.assertEqual(by_name[name]["Grouping"], "")


class KPopPython39CompatibilityTests(unittest.TestCase):
    def test_dj_tagger_and_kpop_test_parse_with_python39_grammar(self):
        for rel in ("dj_tagger.py", "tests/test_kpop.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(rel=rel):
                ast.parse(src, filename=rel, feature_version=(3, 9))

    def test_no_pep604_union_type_annotations(self):
        src = (ROOT / "dj_tagger.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        offenders = []

        def check_annotation(owner, ann):
            if ann is None:
                return
            for sub in ast.walk(ann):
                if isinstance(sub, ast.BinOp) and isinstance(sub.op, ast.BitOr):
                    offenders.append((owner, sub.lineno))

        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for a in list(node.args.args) + list(node.args.kwonlyargs) + list(node.args.posonlyargs):
                    check_annotation(node.name, a.annotation)
                for a in (node.args.vararg, node.args.kwarg):
                    if a is not None:
                        check_annotation(node.name, a.annotation)
                check_annotation(node.name, node.returns)
            elif isinstance(node, ast.AnnAssign):
                check_annotation("AnnAssign", node.annotation)

        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
