#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Salsa アーティストの国タグ補正（Orquesta Salas -> [COL🇨🇴]）のユニットテスト。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - SALSA_ARTIST_COUNTRY_OVERRIDES に Orquesta Salas -> [COL🇨🇴] が登録されている
  - プロンプトの Salsa 国タグ説明に Orquesta Salas はペルーではなくコロンビアの注意書きがある
  - AIが [PER🇵🇪], Romantica を返しても [COL🇨🇴], Romantica に直る
  - 元ファイルの grouping に [PER🇵🇪], Dura が残っていても [COL🇨🇴], Dura に直る
    （2026-12-29〜 Salsa も #Latin が先頭に入るため、グループ欄は #Latin, [COL🇨🇴], ... になる）
  - "Orquesta Salas & Super Dengue" / "Orquesta Salas feat. ..." など共演表記でも一致する
  - [COL🇨🇴] の重複防止・サブジャンルや #SNSTrend の保持
  - 登録外のアーティスト（実際のペルー人Salsaアーティスト等）は [PER🇵🇪] のまま
  - main() の解析結果／キャッシュ済みの誤結果のどちらでも補正される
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
        "genre": "",
        "year": "",
        "grouping": "",
        "comment": "",
        "duration_sec": 200.0,
    }


class SalsaCountryOverrideFunctionTests(unittest.TestCase):
    def test_override_table_registers_orquesta_salas_as_colombia(self):
        self.assertEqual(dj.SALSA_ARTIST_COUNTRY_OVERRIDES.get("orquesta salas"), "[COL🇨🇴]")
        self.assertEqual(dj.find_salsa_country_override("Orquesta Salas"), "[COL🇨🇴]")

    def test_prompt_mentions_orquesta_salas_is_colombia(self):
        prompt = dj.build_system_prompt(dj.load_hashtags_db(), [])
        self.assertIn("Orquesta Salas はペルー [PER🇵🇪] ではなくコロンビア [COL🇨🇴] 出身です", prompt)
        # Salsa の国タグ説明の近くにあること
        salsa_section = prompt.split("Salsaの場合は国タグとサブジャンルを入れてください")[1]
        self.assertIn("Orquesta Salas", salsa_section.split("5. comment:")[0])

    def test_ai_peru_output_is_replaced_with_colombia(self):
        # AIが [PER🇵🇪], Romantica を返したケース
        self.assertEqual(
            dj.apply_salsa_country_override("[PER🇵🇪], Romantica", "Orquesta Salas"),
            "[COL🇨🇴], Romantica",
        )

    def test_existing_meta_peru_grouping_is_replaced(self):
        # 元ファイルの grouping に [PER🇵🇪], Dura が残っているケース
        self.assertEqual(
            dj.apply_salsa_country_override("[PER🇵🇪], Dura", "Orquesta Salas"),
            "[COL🇨🇴], Dura",
        )

    def test_featured_artist_and_collaboration_strings_match(self):
        for artist in (
            "Orquesta Salas & Super Dengue",
            "Orquesta Salas feat. Joe Arroyo",
            "Orquesta Salas ft. Super Dengue",
            "Super Dengue & Orquesta Salas",
            "ORQUESTA SALAS",
            "Orquesta  Salas",
        ):
            with self.subTest(artist=artist):
                self.assertEqual(dj.find_salsa_country_override(artist), "[COL🇨🇴]")
                self.assertEqual(
                    dj.apply_salsa_country_override("[PER🇵🇪], Romantica", artist),
                    "[COL🇨🇴], Romantica",
                )

    def test_no_duplicate_colombia_tag(self):
        self.assertEqual(
            dj.apply_salsa_country_override("[COL🇨🇴], [COL🇨🇴], Dura", "Orquesta Salas"),
            "[COL🇨🇴], Dura",
        )
        self.assertEqual(
            dj.apply_salsa_country_override("[PER🇵🇪], [COL🇨🇴], Dura", "Orquesta Salas"),
            "[COL🇨🇴], Dura",
        )
        self.assertEqual(
            dj.apply_salsa_country_override("[COL🇨🇴], Dura", "Orquesta Salas"),
            "[COL🇨🇴], Dura",
        )
        # 2回適用しても増えない（冪等）
        once = dj.apply_salsa_country_override("[PER🇵🇪], Dura", "Orquesta Salas")
        self.assertEqual(dj.apply_salsa_country_override(once, "Orquesta Salas"), "[COL🇨🇴], Dura")

    def test_country_tag_added_when_missing_and_other_tags_preserved(self):
        self.assertEqual(
            dj.apply_salsa_country_override("Dura, #SNSTrend", "Orquesta Salas"),
            "[COL🇨🇴], Dura, #SNSTrend",
        )
        self.assertEqual(
            dj.apply_salsa_country_override("[PER🇵🇪], Romantica, #SNSTrend", "Orquesta Salas"),
            "[COL🇨🇴], Romantica, #SNSTrend",
        )
        self.assertEqual(dj.apply_salsa_country_override("", "Orquesta Salas"), "[COL🇨🇴]")

    def test_other_artists_keep_their_peru_tag(self):
        for artist in (
            "Los Hermanos Yaipén",
            "Orquesta La Solución",
            "Giovanni Kaps",
            "Orquesta Salasgrande",  # 単語の境界が違うので一致しない
            "",
        ):
            with self.subTest(artist=artist):
                self.assertEqual(dj.find_salsa_country_override(artist), "")
                self.assertEqual(
                    dj.apply_salsa_country_override("[PER🇵🇪], Dura", artist),
                    "[PER🇵🇪], Dura",
                )


class SalsaCountryOverrideMainTests(unittest.TestCase):
    def test_main_fixes_ai_and_existing_peru_tags(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "salsa"
            folder.mkdir()
            (folder / "ai_wrong.mp3").write_bytes(b"audio1")
            (folder / "meta_wrong.mp3").write_bytes(b"audio2")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_meta(path):
                meta = fake_read_audio_meta(path)
                meta["artist"] = "Orquesta Salas"
                if path.name == "meta_wrong.mp3":
                    # すでに誤った国タグが付いたファイルを再解析するケース
                    meta["grouping"] = "[PER🇵🇪], Dura"
                return meta

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None, scheduler=None, timeout=None, deadline=None):
                res = []
                for it in items:
                    r = {
                        "index": it["index"],
                        "title": it["title"],
                        "artist_en": "Orquesta Salas",
                        "genre": "Salsa",
                        "transition_genre": "",
                        "year": "2020",
                        "grouping": "[PER🇵🇪], Romantica" if it["filename"] == "ai_wrong.mp3" else "[PER🇵🇪]",
                        "comment": "",
                        "new_hashtags": [],
                    }
                    res.append(r)
                return res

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
            self.assertEqual(by_name["ai_wrong.mp3"]["Grouping"], "#Latin, [COL🇨🇴], Romantica")
            self.assertEqual(by_name["meta_wrong.mp3"]["Grouping"], "#Latin, [COL🇨🇴], Dura")
            self.assertNotIn("[PER🇵🇪]", by_name["ai_wrong.mp3"]["Grouping"])
            self.assertNotIn("[PER🇵🇪]", by_name["meta_wrong.mp3"]["Grouping"])

    def test_main_fixes_wrong_result_loaded_from_cache(self):
        """キャッシュに残った誤判定（[PER🇵🇪]）も post-processing で [COL🇨🇴] に直る。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "salsa_cached"
            folder.mkdir()
            track = folder / "cached_wrong.mp3"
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
                                    "title": track.stem,
                                    "artist_en": "Orquesta Salas",
                                    "album_artist_en": "",
                                    "genre": "Salsa",
                                    "transition_genre": "",
                                    "year": "2020",
                                    "grouping": "[PER🇵🇪], Romantica",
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
                meta["artist"] = "Orquesta Salas"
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
            self.assertEqual(rows[0]["Grouping"], "#Latin, [COL🇨🇴], Romantica")


if __name__ == "__main__":
    unittest.main()
