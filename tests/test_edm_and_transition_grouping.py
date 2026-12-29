#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""EDM 判定厳格化（Kanye West の Hip Hop リミックスを EDM にしない）と
Transition 仕様変更（元ジャンルをコメントではなくグループに #タグで入れる）のユニットテスト。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - プロンプトに `EDM` の厳格ルール（Father Stretch My Hands / (EDM Remix) の例）がある
  - プロンプトの Transition ルールが「元ジャンルは grouping に #タグ、comment には入れない」になっている
  - format_transition_genre_tag() が "Hip Hop" -> "#HipHop" などに整形する（二重 # なし・空は空）
  - format_transition_genre_tag() が Main Stream / MainStream / #MainStream（大文字小文字問わず）-> "#Pop" にする
  - Transition で元ジャンルが Main Stream のとき、既存の #MainStream を残さず #Pop に置き換える（重複なし）
  - Kanye West / Ye の Father Stretch My Hands が EDM と判定されたら Hip Hop に上書きされる
  - (EDM Remix) / Dubstep / Future Bass の明示表記や実際の EDM 曲は EDM のまま
  - Hip Hop 地域タグが無ければ #Midwest を補い、既存の地域タグがあれば重複させない
  - main() の解析結果／キャッシュ済みの結果のどちらでも上記が反映される
  - main() で Transition の元ジャンルが grouping に入り、comment には入らない
"""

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


class EdmAndTransitionPromptTests(unittest.TestCase):
    def setUp(self):
        self.prompt = dj.build_system_prompt(dj.load_hashtags_db(), [])
        self.genre_section = self.prompt.split("2. genre:")[1].split("3. year:")[0]
        self.grouping_section = self.prompt.split("4. grouping:")[1].split("5. comment:")[0]
        self.comment_section = self.prompt.split("5. comment:")[1].split("【出力JSON形式】")[0]

    def test_prompt_contains_edm_strictness_rule_with_kanye_example(self):
        self.assertIn("`EDM` の厳格ルール（必須）", self.genre_section)
        self.assertIn("Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix", self.genre_section)
        self.assertIn("Kanye West", self.genre_section)
        self.assertIn("(EDM Remix)", self.genre_section)
        self.assertIn("Big Room", self.genre_section)
        self.assertIn("Dubstep", self.genre_section)
        self.assertIn("Future Bass", self.genre_section)
        self.assertIn("Hip Hop / R & B の DJ Intro / Club Remix", self.genre_section)
        # 「絶対に EDM に分類しない」旨が明記されている
        self.assertIn("絶対に `EDM` に分類しないでください", self.genre_section)

    def test_prompt_transition_rule_puts_genre_into_grouping_not_comment(self):
        self.assertIn("Transition ジャンルの特別ルール", self.genre_section)
        self.assertIn("`grouping` に `#` タグとして入れてください", self.genre_section)
        self.assertIn("`comment` に入れず", self.genre_section)
        for example in ("#HipHop", "#Pop", "#R&B", "#Reggaeton", "#Latin", "#House", "#Dancehall"):
            self.assertIn(example, self.genre_section)
        self.assertIn("`Main Stream` -> `#Pop`", self.genre_section)
        self.assertNotIn("#MainStream", self.genre_section)
        self.assertIn("Transition のグループタグ（必須）", self.grouping_section)
        self.assertIn("#HipHop", self.grouping_section)
        self.assertIn("`Main Stream` -> `#Pop`", self.grouping_section)
        self.assertNotIn("#MainStream", self.grouping_section)
        self.assertIn("元ジャンルは `comment` には書かないでください", self.grouping_section)
        self.assertIn("Transition の元ジャンルは `comment` に入れないでください", self.comment_section)


class FormatTransitionGenreTagTests(unittest.TestCase):
    def test_spaces_are_removed_and_hash_added(self):
        cases = [
            ("Hip Hop", "#HipHop"),
            ("Main Stream", "#Pop"),
            ("R & B", "#R&B"),
            ("R&B", "#R&B"),
            ("J Rap", "#JRap"),
            ("Latin House", "#LatinHouse"),
            ("J-Pop", "#J-Pop"),
            ("K-Pop", "#K-Pop"),
            ("Reggaeton", "#Reggaeton"),
            ("Latin", "#Latin"),
            ("House", "#House"),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(dj.format_transition_genre_tag(raw), expected)

    def test_existing_hash_is_not_doubled(self):
        self.assertEqual(dj.format_transition_genre_tag("#Dancehall"), "#Dancehall")
        self.assertEqual(dj.format_transition_genre_tag("  #Hip Hop  "), "#HipHop")
        self.assertEqual(dj.format_transition_genre_tag("##MainStream"), "#Pop")

    def test_mainstream_variants_return_pop(self):
        # 大文字小文字・空白・# の有無を問わず Main Stream は #Pop
        for raw in (
            "Main Stream", "MainStream", "#MainStream", "main stream", "MAINSTREAM",
            "  Main  Stream  ", "##MainStream", "＃MainStream", "#main stream",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(dj.format_transition_genre_tag(raw), "#Pop")
            with self.subTest(raw=raw, check="is_mainstream_name"):
                self.assertTrue(dj.is_mainstream_name(raw))
        # 他のジャンルは #Pop にならない
        for raw, expected in (("Dance", "#Dance"), ("Dancehall", "#Dancehall"), ("Main", "#Main")):
            with self.subTest(raw=raw):
                self.assertEqual(dj.format_transition_genre_tag(raw), expected)
                self.assertFalse(dj.is_mainstream_name(raw))

    def test_strip_mainstream_tag(self):
        self.assertEqual(dj.strip_mainstream_tag("#MainStream"), "")
        self.assertEqual(dj.strip_mainstream_tag("#MainStream, #Pop"), "#Pop")
        self.assertEqual(dj.strip_mainstream_tag("#Pop, #mainstream, #Dance"), "#Pop, #Dance")
        self.assertEqual(dj.strip_mainstream_tag("#HipHop, #Pop"), "#HipHop, #Pop")
        self.assertEqual(dj.strip_mainstream_tag(""), "")

    def test_empty_and_blank_return_empty_string(self):
        for raw in ("", "   ", "#", "  #  ", None):
            with self.subTest(raw=raw):
                self.assertEqual(dj.format_transition_genre_tag(raw), "")


class EdmGenreGuardTests(unittest.TestCase):
    KANYE_TITLE = "Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix (Dirty)"

    def test_kanye_and_ye_father_stretch_edm_is_overridden_to_hiphop(self):
        cases = [
            ("Kanye West", self.KANYE_TITLE, ""),
            ("kanye west", self.KANYE_TITLE, ""),
            ("KANYE WEST", self.KANYE_TITLE, ""),
            ("Kanye West feat. Kid Cudi", self.KANYE_TITLE, ""),
            ("Kanye West & Kid Cudi", self.KANYE_TITLE, ""),
            ("Ye", self.KANYE_TITLE, ""),
            ("Ye feat. Kid Cudi", self.KANYE_TITLE, ""),
            ("Kanye West", "", "Kanye West - Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix (Dirty).mp3"),
            ("Ye", "", "Ye - Father Stretch My Hands Pt. 1 (Club Remix).mp3"),
            ("Kanye West", "Father Stretch My Hands Pt. 1", ""),
        ]
        for artist, title, filename in cases:
            with self.subTest(artist=artist, title=title, filename=filename):
                self.assertEqual(
                    dj.apply_edm_genre_guard("EDM", artist, title, filename),
                    "Hip Hop",
                )

    def test_explicit_edm_markers_keep_edm(self):
        cases = [
            ("Kanye West", "Father Stretch My Hands, Pt. 1 (EDM Remix)", ""),
            ("Kanye West", "Father Stretch My Hands, Pt. 1 (Dubstep Remix)", ""),
            ("Kanye West", "Father Stretch My Hands, Pt. 1 - Future Bass Mix", ""),
            ("Kanye West", "", "Kanye West - Father Stretch My Hands Pt. 1 (EDM Edit).mp3"),
            ("Ye", "Father Stretch My Hands (Future Bass Remix)", ""),
        ]
        for artist, title, filename in cases:
            with self.subTest(artist=artist, title=title, filename=filename):
                self.assertEqual(dj.apply_edm_genre_guard("EDM", artist, title, filename), "EDM")

    def test_other_artists_and_other_tracks_are_untouched(self):
        cases = [
            ("Martin Garrix", "Animals", ""),
            ("Skrillex", "Bangarang", ""),
            ("Kanye West", "Stronger", ""),
            ("Ye", "Black Skinhead", ""),
            ("Someone Else", "Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix", ""),
        ]
        for artist, title, filename in cases:
            with self.subTest(artist=artist, title=title, filename=filename):
                self.assertEqual(dj.apply_edm_genre_guard("EDM", artist, title, filename), "EDM")

    def test_non_edm_genres_are_untouched(self):
        for genre in ("Hip Hop", "R & B", "Main Stream", "Transition", ""):
            with self.subTest(genre=genre):
                self.assertEqual(
                    dj.apply_edm_genre_guard(genre, "Kanye West", self.KANYE_TITLE),
                    genre,
                )

    def test_ensure_midwest_tag(self):
        # 地域タグが無ければ #Midwest を足す
        self.assertEqual(
            dj.ensure_kanye_midwest_tag("#Pop", "Hip Hop", "Kanye West", self.KANYE_TITLE),
            "#Pop, #Midwest",
        )
        self.assertEqual(
            dj.ensure_kanye_midwest_tag("", "Hip Hop", "Ye", self.KANYE_TITLE),
            "#Midwest",
        )
        # 既存の Hip Hop 地域タグがあればそのまま（重複させない）
        self.assertEqual(
            dj.ensure_kanye_midwest_tag("#EastCoast, #Pop", "Hip Hop", "Kanye West", self.KANYE_TITLE),
            "#EastCoast, #Pop",
        )
        # #Midwest が既にあれば重複させない
        self.assertEqual(
            dj.ensure_kanye_midwest_tag("#Midwest, #Pop", "Hip Hop", "Kanye West", self.KANYE_TITLE),
            "#Midwest, #Pop",
        )
        # Hip Hop 以外・対象外アーティストには何もしない
        self.assertEqual(
            dj.ensure_kanye_midwest_tag("#Pop", "EDM", "Kanye West", self.KANYE_TITLE),
            "#Pop",
        )
        self.assertEqual(
            dj.ensure_kanye_midwest_tag("#Pop", "Hip Hop", "Someone Else", self.KANYE_TITLE),
            "#Pop",
        )

    def test_has_hiphop_region_tag(self):
        self.assertTrue(dj.has_hiphop_region_tag("#EastCoast, #Pop"))
        self.assertTrue(dj.has_hiphop_region_tag("durability, #midwest"))
        self.assertFalse(dj.has_hiphop_region_tag("#Pop, #DancePop"))
        self.assertFalse(dj.has_hiphop_region_tag(""))


class EdmAndTransitionMainTests(unittest.TestCase):
    def _run_main(self, folder, cache_path, fake_meta, fake_call, extra_args=None):
        out = io.StringIO()
        argv = [
            "dj_tagger.py", str(folder), "--dry-run", "--no-audio", "--no-riddim-search",
            "--sleep", "0",
        ] + (extra_args or [])
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                mock.patch.object(dj, "CACHE_PATH", cache_path), \
                mock.patch.object(dj, "read_audio_meta", side_effect=fake_meta), \
                mock.patch.object(dj, "call_gemini", side_effect=fake_call), \
                mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(out):
            dj.main()
        with (folder / "tag_log.csv").open(encoding="utf-8-sig", newline="") as f:
            return {row["Filename"]: row for row in csv.DictReader(f)}, out.getvalue()

    def test_main_overrides_kanye_father_stretch_edm_to_hiphop_with_midwest(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "edm_guard"
            folder.mkdir()
            for name in ("kanye_remix.mp3", "ye_remix.mp3", "kanye_edm_remix.mp3", "real_edm.mp3"):
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                if path.name == "kanye_remix.mp3":
                    meta["artist"] = "Kanye West"
                    meta["title"] = "Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix (Dirty)"
                elif path.name == "ye_remix.mp3":
                    meta["artist"] = "Ye"
                    meta["title"] = "Father Stretch My Hands Pt. 1 (Club Mix)"
                elif path.name == "kanye_edm_remix.mp3":
                    meta["artist"] = "Kanye West"
                    meta["title"] = "Father Stretch My Hands, Pt. 1 (EDM Remix)"
                else:
                    meta["artist"] = "Martin Garrix"
                    meta["title"] = "Animals"
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "EDM", grouping="#Pop") for it in items]

            by_name, _ = self._run_main(folder, cache_path, fake_meta, fake_call_gemini, ["--no-cache"])
            self.assertEqual(by_name["kanye_remix.mp3"]["Genre"], "Hip Hop")
            self.assertIn("#Midwest", by_name["kanye_remix.mp3"]["Grouping"])
            self.assertIn("#Pop", by_name["kanye_remix.mp3"]["Grouping"])
            self.assertEqual(by_name["ye_remix.mp3"]["Genre"], "Hip Hop")
            self.assertIn("#Midwest", by_name["ye_remix.mp3"]["Grouping"])
            # 明示的な EDM Remix と本物の EDM 曲は EDM のまま（#Midwest を付けない）
            self.assertEqual(by_name["kanye_edm_remix.mp3"]["Genre"], "EDM")
            self.assertNotIn("#Midwest", by_name["kanye_edm_remix.mp3"]["Grouping"])
            self.assertEqual(by_name["real_edm.mp3"]["Genre"], "EDM")
            self.assertNotIn("#Midwest", by_name["real_edm.mp3"]["Grouping"])

    def test_main_puts_transition_genre_in_grouping_not_comment(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "transition_grouping"
            folder.mkdir()
            names = [
                "t_hiphop.mp3", "t_reggaeton.mp3", "t_mainstream.mp3",
                "t_rnb.mp3", "t_dancehall.mp3", "normal.mp3",
            ]
            for name in names:
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"

            meta_overrides = {
                "t_hiphop.mp3": {"title": "Song A (Transition)", "comment": "🌱"},
                "t_reggaeton.mp3": {"title": "Song B (Transition)"},
                "t_mainstream.mp3": {"title": "Song C (Transition)"},
                "t_rnb.mp3": {"title": "Song D (Transition)"},
                "t_dancehall.mp3": {"title": "Song E (Transition)"},
                "normal.mp3": {"title": "Normal Song"},
            }

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                meta["artist"] = "Artist X"
                meta.update(meta_overrides.get(path.name, {}))
                return meta

            ai_specs = {
                "t_hiphop.mp3": ("Transition", "", "🍑", "Hip Hop"),
                "t_reggaeton.mp3": ("Transition", "", "", "Reggaeton"),
                "t_mainstream.mp3": ("Transition", "", "", "Main Stream"),
                "t_rnb.mp3": ("Transition", "", "", "R & B"),
                "t_dancehall.mp3": ("Transition", "", "", "#Dancehall"),
                "normal.mp3": ("Hip Hop", "#Pop", "", "Reggaeton"),
            }

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                results = []
                for it in items:
                    genre, grouping, comment, trans = ai_specs[it["filename"]]
                    results.append(make_ai_result(it, genre, grouping, comment, trans))
                return results

            by_name, _ = self._run_main(folder, cache_path, fake_meta, fake_call_gemini, ["--no-cache"])
            self.assertEqual(by_name["t_hiphop.mp3"]["Grouping"], "#HipHop")
            self.assertEqual(by_name["t_hiphop.mp3"]["Comment"], "🌱, 🍑")
            self.assertNotIn("Hip Hop", by_name["t_hiphop.mp3"]["Comment"])
            self.assertEqual(by_name["t_reggaeton.mp3"]["Grouping"], "#Latin, #Reggaeton")
            self.assertEqual(by_name["t_reggaeton.mp3"]["Comment"], "")
            self.assertEqual(by_name["t_mainstream.mp3"]["Grouping"], "#Pop")
            self.assertEqual(by_name["t_mainstream.mp3"]["Grouping"].count("#Pop"), 1)
            self.assertEqual(by_name["t_mainstream.mp3"]["Comment"], "")
            self.assertEqual(by_name["t_rnb.mp3"]["Grouping"], "#R&B")
            self.assertEqual(by_name["t_rnb.mp3"]["Comment"], "")
            self.assertEqual(by_name["t_dancehall.mp3"]["Grouping"], "#Dancehall")
            self.assertEqual(by_name["t_dancehall.mp3"]["Comment"], "")
            # Transition 以外の曲は transition_genre を無視（コメントにもグループにも入れない）
            self.assertEqual(by_name["normal.mp3"]["Grouping"], "#Pop")
            self.assertEqual(by_name["normal.mp3"]["Comment"], "")

    def test_main_transition_grouping_preserves_existing_tags_and_avoids_duplicates(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "transition_duplicate"
            folder.mkdir()
            (folder / "t_dup.mp3").write_bytes(b"audio1")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                meta["artist"] = "Artist X"
                meta["title"] = "Song (Transition)"
                meta["grouping"] = "#HipHop, #Pop"
                meta["comment"] = "#Dancehall"
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                return [
                    make_ai_result(it, "Transition", grouping="", comment="", transition_genre="Hip Hop")
                    for it in items
                ]

            by_name, _ = self._run_main(folder, cache_path, fake_meta, fake_call_gemini, ["--no-cache"])
            row = by_name["t_dup.mp3"]
            self.assertEqual(row["Grouping"], "#HipHop, #Pop")
            self.assertEqual(row["Grouping"].count("#HipHop"), 1)
            # 既存コメントはそのまま残し、元ジャンルを追加しない
            self.assertEqual(row["Comment"], "#Dancehall")

    def test_main_transition_mainstream_uses_pop_and_replaces_mainstream_tag(self):
        """Transition で元ジャンルが Main Stream のときは #Pop（既存の #MainStream は残さない・重複なし）。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "transition_mainstream_pop"
            folder.mkdir()
            names = ["has_old_tag.mp3", "has_pop.mp3", "ai_old_tag.mp3", "plain.mp3"]
            for name in names:
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"

            meta_overrides = {
                "has_old_tag.mp3": {"title": "Song A (Transition)", "grouping": "#MainStream"},
                "has_pop.mp3": {"title": "Song B (Transition)", "grouping": "#Pop"},
                "ai_old_tag.mp3": {"title": "Song C (Transition)"},
                "plain.mp3": {"title": "Song D (Transition)"},
            }
            ai_grouping = {
                "has_old_tag.mp3": "",
                "has_pop.mp3": "",
                "ai_old_tag.mp3": "#MainStream",
                "plain.mp3": "",
            }

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                meta["artist"] = "Artist X"
                meta.update(meta_overrides.get(path.name, {}))
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                return [
                    make_ai_result(it, "Transition", grouping=ai_grouping.get(it["filename"], ""),
                                   comment="", transition_genre="Main Stream")
                    for it in items
                ]

            by_name, _ = self._run_main(folder, cache_path, fake_meta, fake_call_gemini, ["--no-cache"])
            for n in names:
                with self.subTest(name=n):
                    self.assertEqual(by_name[n]["Grouping"], "#Pop")
                    self.assertEqual(by_name[n]["Grouping"].count("#Pop"), 1)
                    self.assertNotIn("#MainStream", by_name[n]["Grouping"])
                    self.assertEqual(by_name[n]["Comment"], "")

    def test_main_transition_mainstream_variants_use_pop(self):
        """transition_genre の表記ゆれ（MainStream / #MainStream / 小文字）も #Pop になる。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "transition_mainstream_variants"
            folder.mkdir()
            variants = ["MainStream", "#MainStream", "main stream", "MAINSTREAM"]
            names = ["v%d.mp3" % i for i in range(len(variants))]
            for name in names:
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"
            trans_by_name = dict(zip(names, variants))

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                meta["artist"] = "Artist X"
                meta["title"] = "Song (Transition)"
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                return [
                    make_ai_result(it, "Transition", grouping="", comment="",
                                   transition_genre=trans_by_name.get(it["filename"], ""))
                    for it in items
                ]

            by_name, _ = self._run_main(folder, cache_path, fake_meta, fake_call_gemini, ["--no-cache"])
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(by_name[name]["Grouping"], "#Pop")
                    self.assertEqual(by_name[name]["Comment"], "")

    def test_main_fixes_cached_edm_and_transition_results(self):
        """キャッシュに残った EDM / Transition の結果も post-processing で新仕様になる。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "cached_fix"
            folder.mkdir()
            kanye = folder / "kanye_cached.mp3"
            transition = folder / "transition_cached.mp3"
            kanye.write_bytes(b"audio-kanye")
            transition.write_bytes(b"audio-transition")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            db_rows = dj.load_hashtags_db()
            artist_dict = dj.load_artist_dict()
            sig_k = dj.cache_file_signature(kanye)
            sig_t = dj.cache_file_signature(transition)
            cache = {
                "version": dj.CACHE_VERSION,
                "folders": {
                    str(folder.resolve()): {
                        "rules": dj.cache_rules_for_run(dj.DEFAULT_MODEL, db_rows, artist_dict),
                        "tracks": {
                            kanye.name: {
                                "size": sig_k["size"],
                                "mtime": sig_k["mtime"],
                                "result": {
                                    "title": "Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix (Dirty)",
                                    "artist_en": "Kanye West",
                                    "album_artist_en": "",
                                    "genre": "EDM",
                                    "transition_genre": "",
                                    "year": "2016",
                                    "grouping": "#Pop",
                                    "comment": "",
                                    "new_hashtags": [],
                                },
                            },
                            transition.name: {
                                "size": sig_t["size"],
                                "mtime": sig_t["mtime"],
                                "result": {
                                    "title": "Song (Transition)",
                                    "artist_en": "Artist X",
                                    "album_artist_en": "",
                                    "genre": "Transition",
                                    "transition_genre": "Main Stream",
                                    "year": "2024",
                                    "grouping": "",
                                    "comment": "",
                                    "new_hashtags": [],
                                },
                            },
                        },
                        "updated_at": "",
                    }
                },
            }
            cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                if path.name == kanye.name:
                    meta["artist"] = "Kanye West"
                    meta["title"] = "Father Stretch My Hands, Pt. 1 - Lincoln Baio Remix (Dirty)"
                else:
                    meta["artist"] = "Artist X"
                    meta["title"] = "Song (Transition)"
                return meta

            def fail_if_called(*args, **kwargs):
                raise AssertionError("キャッシュがあるのに Gemini が呼ばれた")

            by_name, out = self._run_main(folder, cache_path, fake_meta, fail_if_called)
            self.assertIn("キャッシュから読込", out)
            self.assertEqual(by_name["kanye_cached.mp3"]["Genre"], "Hip Hop")
            self.assertIn("#Midwest", by_name["kanye_cached.mp3"]["Grouping"])
            self.assertEqual(by_name["transition_cached.mp3"]["Grouping"], "#Pop")
            self.assertEqual(by_name["transition_cached.mp3"]["Comment"], "")


if __name__ == "__main__":
    unittest.main()
