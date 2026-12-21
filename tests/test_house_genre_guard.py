#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""House 判定厳格化（JYT「Which One」を House にしない）のユニットテスト。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - プロンプトの genre ルールに House / Latin House の厳格ルールと JYT「Which One」の例がある
  - JYT - Which One（Clean / Original Mix など）が House と返ってきたら R & B に上書きされる
  - JYT - Which One (House Remix) / (House Edit) / (Club Mix) / (Tech House Remix) は House のまま
  - JYT の別曲や、他アーティストの House 曲には影響しない
  - main() の解析結果／キャッシュ済みの誤結果のどちらでも JYT - Which One は House にならない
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


class HouseGenreGuardPromptTests(unittest.TestCase):
    def test_prompt_contains_house_strictness_rule_and_jyt_example(self):
        prompt = dj.build_system_prompt(dj.load_hashtags_db(), [])
        self.assertIn("House / Latin House の厳格ルール", prompt)
        self.assertIn("four-on-the-floor", prompt)
        self.assertIn("BPM 118〜132", prompt)
        self.assertIn("BPM 90〜110", prompt)
        self.assertIn("JYT「Which One」", prompt)
        self.assertIn("(House Edit)", prompt)
        self.assertIn("(House Remix)", prompt)
        # genre のルール内（2. genre: 〜 3. year:）にあること
        genre_section = prompt.split("2. genre:")[1].split("3. year:")[0]
        self.assertIn("House / Latin House の厳格ルール", genre_section)
        self.assertIn("JYT「Which One」", genre_section)


class HouseGenreGuardFunctionTests(unittest.TestCase):
    def test_house_is_overridden_to_rnb_for_jyt_which_one(self):
        cases = [
            ("JYT", "Which One", ""),
            ("JYT", "Which One (Clean)", ""),
            ("JYT", "Which One (Original Mix)", ""),
            ("JYT", "Which One (Dirty)", ""),
            ("JYT", "Which One - Single", ""),
            ("JYT", "", "JYT - Which One.mp3"),
            ("JYT", "Which One", "JYT - Which One (Clean).mp3"),
            ("jyt", "which one", ""),
            ("J.Y.T.", "Which One", ""),
            ("JYT feat. Someone", "Which One", ""),
        ]
        for artist, title, filename in cases:
            with self.subTest(artist=artist, title=title, filename=filename):
                self.assertEqual(dj.apply_house_genre_guard("House", artist, title, filename), "R & B")

    def test_latin_house_is_also_overridden_for_jyt_which_one(self):
        self.assertEqual(dj.apply_house_genre_guard("Latin House", "JYT", "Which One"), "R & B")

    def test_house_remix_or_edit_marker_is_kept_as_house(self):
        cases = [
            ("JYT", "Which One (House Remix)", ""),
            ("JYT", "Which One (House Edit)", ""),
            ("JYT", "Which One (Tech House Remix)", ""),
            ("JYT", "Which One (Afro House Mix)", ""),
            ("JYT", "Which One (Club Mix)", ""),
            ("JYT", "", "JYT - Which One (House Remix).mp3"),
            ("JYT", "Which One", "JYT - Which One (House Edit).mp3"),
        ]
        for artist, title, filename in cases:
            with self.subTest(artist=artist, title=title, filename=filename):
                self.assertEqual(dj.apply_house_genre_guard("House", artist, title, filename), "House")

    def test_other_artists_and_tracks_are_not_changed(self):
        cases = [
            ("Chris Lake", "In The Air", "House"),
            ("Purple Disco Machine", "In The Dark", "House"),
            ("JYT", "Only You", "House"),
            ("Someone Else", "Which One", "House"),
            ("JYT feat. Someone", "Only You", "Latin House"),
        ]
        for artist, title, genre in cases:
            with self.subTest(artist=artist, title=title, genre=genre):
                self.assertEqual(dj.apply_house_genre_guard(genre, artist, title), genre)

    def test_non_house_genres_are_untouched(self):
        for genre in ("R & B", "Main Stream", "Dance", "Hip Hop", "Transition", ""):
            with self.subTest(genre=genre):
                self.assertEqual(dj.apply_house_genre_guard(genre, "JYT", "Which One"), genre)

    def test_artist_key_normalization(self):
        self.assertEqual(dj.normalize_house_artist_key("JYT"), "jyt")
        self.assertEqual(dj.normalize_house_artist_key(" J.Y.T. "), "jyt")
        self.assertEqual(dj.normalize_house_artist_key("JYT feat. Someone"), "jyt")
        self.assertEqual(dj.normalize_house_artist_key("JYT & Someone"), "jyt")
        self.assertEqual(dj.normalize_house_artist_key("JYTS"), "jyts")


class HouseGenreGuardMainTests(unittest.TestCase):
    def test_main_does_not_tag_jyt_which_one_as_house(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "house_guard"
            folder.mkdir()
            (folder / "jyt_which_one.mp3").write_bytes(b"audio1")
            (folder / "jyt_house_remix.mp3").write_bytes(b"audio2")
            (folder / "real_house.mp3").write_bytes(b"audio3")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                if path.name == "jyt_which_one.mp3":
                    meta["artist"] = "JYT"
                    meta["title"] = "Which One (Clean)"
                elif path.name == "jyt_house_remix.mp3":
                    meta["artist"] = "JYT"
                    meta["title"] = "Which One (House Remix)"
                else:
                    meta["artist"] = "Chris Lake"
                    meta["title"] = "In The Air"
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
                return [
                    {
                        "index": it["index"],
                        "title": it["title"],
                        "artist_en": it["artist"],
                        "album_artist_en": "",
                        "genre": "House",
                        "transition_genre": "",
                        "year": "2020",
                        "grouping": "#DancePop",
                        "comment": "",
                        "new_hashtags": [],
                    }
                    for it in items
                ]

            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--dry-run", "--no-audio", "--no-riddim-search",
                "--sleep", "0", "--no-cache",
            ]
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(dj, "CACHE_PATH", cache_path), \
                    mock.patch.object(dj, "read_audio_meta", side_effect=fake_meta), \
                    mock.patch.object(dj, "call_gemini", side_effect=fake_call_gemini), \
                    mock.patch.object(sys, "argv", argv), \
                    contextlib.redirect_stdout(out):
                dj.main()

            with (folder / "tag_log.csv").open(encoding="utf-8-sig", newline="") as f:
                by_name = {row["Filename"]: row for row in csv.DictReader(f)}
            self.assertEqual(by_name["jyt_which_one.mp3"]["Genre"], "R & B")
            self.assertEqual(by_name["jyt_house_remix.mp3"]["Genre"], "House")
            self.assertEqual(by_name["real_house.mp3"]["Genre"], "House")

    def test_main_fixes_house_result_loaded_from_cache(self):
        """キャッシュに残った House 判定も post-processing で R & B に直る。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "house_guard_cached"
            folder.mkdir()
            track = folder / "jyt_which_one_cached.mp3"
            track.write_bytes(b"audio-cached")
            cache_path = Path(td) / ".dj_tagger_cache.json"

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
                                    "title": "Which One",
                                    "artist_en": "JYT",
                                    "album_artist_en": "",
                                    "genre": "House",
                                    "transition_genre": "",
                                    "year": "2026",
                                    "grouping": "",
                                    "comment": "",
                                    "new_hashtags": [],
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
                meta["artist"] = "JYT"
                meta["title"] = "Which One"
                return meta

            def fail_if_called(*args, **kwargs):
                raise AssertionError("キャッシュがあるのに Gemini が呼ばれた")

            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--dry-run", "--no-audio", "--no-riddim-search",
                "--sleep", "0",
            ]
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(dj, "CACHE_PATH", cache_path), \
                    mock.patch.object(dj, "read_audio_meta", side_effect=fake_meta), \
                    mock.patch.object(dj, "call_gemini", side_effect=fail_if_called), \
                    mock.patch.object(sys, "argv", argv), \
                    contextlib.redirect_stdout(out):
                dj.main()

            self.assertIn("キャッシュから読込", out.getvalue())
            with (folder / "tag_log.csv").open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["Genre"], "R & B")


if __name__ == "__main__":
    unittest.main()
