#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""アルバムアーティスト（Album Artist）英語化のユニットテスト。

実行方法（dj-auto-tagger フォルダで）:
    python3 -m unittest discover -s tests -v

テストする内容:
  - resolve_album_artist_en() の判定ロジック
    （artist_dict.csv 優先・元の Artist と同じ表記 → 英語化後の Artist・Gemini の album_artist_en・
      日本のアーティストは触らない・Various Artists / V.A. は触らない・空欄は埋めない・
      すでに英語のアルバムアーティストは触らない）
  - 実ファイル（MP3 の TPE2 / M4A の aART / AIFF の TPE2）への読み書き
  - main() のプレビュー表示（Album Artist : 日本語 -> 英語）と tag_log.csv への出力
"""

import contextlib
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

try:
    from mutagen.id3 import ID3, TIT2, TPE1, TPE2
    from mutagen.mp4 import MP4
    from mutagen.aiff import AIFF
except ImportError:  # pragma: no cover
    ID3 = TPE1 = TPE2 = TIT2 = MP4 = AIFF = None


class ResolveAlbumArtistTests(unittest.TestCase):
    def setUp(self):
        self.artist_map = {"ファルッコ": "Farruko", "バッド・バニー": "Bad Bunny"}

    def resolve(self, album_artist, old_artist="ファルッコ", new_artist="Farruko",
                new_genre="Reggaeton", ai_album_artist_en="", artist_map=None):
        return dj.resolve_album_artist_en(
            album_artist, old_artist, new_artist, new_genre,
            ai_album_artist_en, self.artist_map if artist_map is None else artist_map,
        )

    def test_contains_japanese(self):
        self.assertTrue(dj.contains_japanese("ファルッコ"))
        self.assertTrue(dj.contains_japanese("宇多田ヒカル"))
        self.assertTrue(dj.contains_japanese("清水翔太"))
        self.assertTrue(dj.contains_japanese("ﾊﾞｯﾄﾞﾊﾞﾆｰ"))  # 半角カナ
        self.assertFalse(dj.contains_japanese("Farruko"))
        self.assertFalse(dj.contains_japanese("Bad Bunny"))
        self.assertFalse(dj.contains_japanese(""))
        self.assertFalse(dj.contains_japanese("V.A."))

    def test_is_various_artists(self):
        for name in ("Various Artists", "various artists", "V.A.", "V.A", "VA", "オムニバス"):
            self.assertTrue(dj.is_various_artists(name), name)
        for name in ("Farruko", "ファルッコ", "Bad Bunny"):
            self.assertFalse(dj.is_various_artists(name), name)

    def test_same_artist_as_original_uses_converted_artist(self):
        # よくあるケース: Artist も Album Artist も「ファルッコ」→ 両方 Farruko に
        self.assertEqual(self.resolve("ファルッコ"), "Farruko")
        # 中黒・スペース・feat. の有無の違いでも同じアーティストとみなす
        self.assertEqual(
            self.resolve("カルロス・ヴァイブス", old_artist="カルロス・ヴァイブス feat. ファルッコ",
                         new_artist="Carlos Vives feat. Farruko"),
            "Carlos Vives feat. Farruko",
        )

    def test_artist_dict_is_applied_to_album_artist(self):
        self.assertEqual(
            self.resolve("ファルッコ", old_artist="別の表記", new_artist="Other Artist"),
            "Farruko",
        )

    def test_ai_album_artist_en_used_for_different_katakana_artist(self):
        self.assertEqual(
            self.resolve("バッド・バニー", old_artist="ファルッコ", new_artist="Farruko",
                         ai_album_artist_en="Bad Bunny"),
            "Bad Bunny",
        )

    def test_unknown_different_japanese_artist_is_not_overwritten(self):
        # 別のアーティスト名で辞書・Gemini の答えもないときは、曲のアーティスト名を誤って入れない
        self.assertEqual(
            self.resolve("知らないカタカナ歌手", old_artist="ファルッコ",
                         new_artist="Farruko", ai_album_artist_en=""),
            "",
        )

    def test_japanese_artist_tracks_are_preserved(self):
        for genre in ("J-Pop", "J Rap"):
            self.assertEqual(
                self.resolve("宇多田ヒカル", old_artist="宇多田ヒカル",
                             new_artist="宇多田ヒカル", new_genre=genre),
                "",
                genre,
            )
        # Kids などでも、英語化後もアーティスト名が日本語なら日本のアーティストとして残す
        self.assertEqual(
            self.resolve("髙橋真梨子", old_artist="髙橋真梨子", new_artist="髙橋真梨子",
                         new_genre="Kids"),
            "",
        )
        # ジャンルが J-Pop / J Rap なら、たとえ英語名でもアルバムアーティストは変えない
        self.assertEqual(
            self.resolve("あいみょん", old_artist="あいみょん", new_artist="Aimyon",
                         new_genre="J-Pop"),
            "",
        )

    def test_various_artists_is_preserved(self):
        for name in ("Various Artists", "V.A.", "V.A", "VA", "オムニバス"):
            self.assertEqual(
                self.resolve(name, old_artist="Various Artists", new_artist="Various Artists",
                             new_genre="House"),
                "",
                name,
            )

    def test_empty_and_already_english_album_artist_untouched(self):
        self.assertEqual(self.resolve(""), "")
        self.assertEqual(self.resolve("Farruko", old_artist="ファルッコ", new_artist="Farruko"), "")

    def test_ai_result_with_japanese_is_not_written(self):
        self.assertEqual(
            self.resolve("知らないカタカナ歌手", old_artist="別の人", new_artist="Farruko",
                         ai_album_artist_en="知らないカタカナ歌手"),
            "",
        )


def _make_audio(ffmpeg, out_path, codec_args):
    cmd = [
        ffmpeg, "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.2",
    ] + list(codec_args) + [str(out_path)]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class AlbumArtistFileTests(unittest.TestCase):
    """実際の MP3 / M4A / AIFF ファイルを ffmpeg で作って読み書きを確認する。"""

    @classmethod
    def setUpClass(cls):
        cls.ffmpeg = dj.get_ffmpeg_exe()
        if not cls.ffmpeg:
            raise unittest.SkipTest("ffmpeg が見つからないため実ファイルのテストをスキップ")
        if ID3 is None:
            raise unittest.SkipTest("mutagen が利用できないためスキップ")

    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def _make_mp3(self, name="t.mp3"):
        p = self.tmp / name
        _make_audio(self.ffmpeg, p, ["-q:a", "9"])
        tags = ID3(p)
        tags["TIT2"] = TIT2(encoding=1, text="曲名")
        tags["TPE1"] = TPE1(encoding=1, text="ファルッコ")
        tags["TPE2"] = TPE2(encoding=1, text="ファルッコ")
        tags.save(p, v1=0, v2_version=3)
        return p

    def _make_m4a(self, name="t.m4a", album_artist="ファルッコ"):
        p = self.tmp / name
        _make_audio(self.ffmpeg, p, ["-c:a", "aac", "-b:a", "64k"])
        audio = MP4(p)
        if audio.tags is None:
            audio.add_tags()
        audio.tags["\xa9nam"] = ["曲名"]
        audio.tags["\xa9ART"] = ["ファルッコ"]
        if album_artist is not None:
            audio.tags["aART"] = [album_artist]
        audio.save()
        return p

    def _make_aiff(self, name="t.aiff"):
        p = self.tmp / name
        _make_audio(self.ffmpeg, p, [])
        audio = AIFF(p)
        if audio.tags is None:
            audio.add_tags()
        audio.tags["TPE1"] = TPE1(encoding=1, text="ファルッコ")
        audio.tags["TPE2"] = TPE2(encoding=1, text="ファルッコ")
        audio.save()
        return p

    def test_mp3_reads_and_converts_tpe2(self):
        p = self._make_mp3()
        self.assertEqual(dj.read_audio_meta(p)["album_artist"], "ファルッコ")

        dj.write_audio_meta(p, "", "Farruko", "Reggaeton", "", "", "", "Farruko")

        tags = ID3(p)
        self.assertEqual(tags.version, (2, 3, 0))
        self.assertEqual(tags["TPE1"].text, ["Farruko"])
        self.assertEqual(tags["TPE2"].text, ["Farruko"])
        self.assertEqual(int(tags["TPE2"].encoding), 1)  # UTF-16
        meta = dj.read_audio_meta(p)
        self.assertEqual(meta["artist"], "Farruko")
        self.assertEqual(meta["album_artist"], "Farruko")

    def test_m4a_reads_and_converts_aart(self):
        p = self._make_m4a()
        self.assertEqual(dj.read_audio_meta(p)["album_artist"], "ファルッコ")

        dj.write_audio_meta(p, "", "Farruko", "Reggaeton", "", "", "", "Farruko")

        audio = MP4(p)
        self.assertEqual(audio.tags["\xa9ART"], ["Farruko"])
        self.assertEqual(audio.tags["aART"], ["Farruko"])
        self.assertEqual(dj.read_audio_meta(p)["album_artist"], "Farruko")

    def test_aiff_reads_and_converts_tpe2(self):
        p = self._make_aiff()
        self.assertEqual(dj.read_audio_meta(p)["album_artist"], "ファルッコ")

        dj.write_audio_meta(p, "", "Farruko", "Reggaeton", "", "", "", "Farruko")

        audio = AIFF(p)
        self.assertEqual(audio.tags["TPE1"].text, ["Farruko"])
        self.assertEqual(audio.tags["TPE2"].text, ["Farruko"])
        self.assertEqual(int(audio.tags["TPE2"].encoding), 1)  # UTF-16
        self.assertEqual(dj.read_audio_meta(p)["album_artist"], "Farruko")

    def test_various_artists_preserved_in_files(self):
        mp3 = self._make_mp3("va.mp3")
        tags = ID3(mp3)
        tags["TPE2"] = TPE2(encoding=1, text="Various Artists")
        tags.save(mp3, v1=0, v2_version=3)
        m4a = self._make_m4a("va.m4a", album_artist="Various Artists")

        self.assertEqual(
            dj.resolve_album_artist_en("Various Artists", "ファルッコ", "Farruko", "House", "Various Artists", {}),
            "",
        )
        dj.write_audio_meta(mp3, "", "Farruko", "Reggaeton", "", "", "", "")
        dj.write_audio_meta(m4a, "", "Farruko", "Reggaeton", "", "", "", "")
        self.assertEqual(ID3(mp3)["TPE2"].text, ["Various Artists"])
        self.assertEqual(MP4(m4a).tags["aART"], ["Various Artists"])

    def test_japanese_artist_album_artist_left_untouched(self):
        mp3 = self._make_mp3("jp.mp3")
        tags = ID3(mp3)
        tags["TPE1"] = TPE1(encoding=1, text="宇多田ヒカル")
        tags["TPE2"] = TPE2(encoding=1, text="宇多田ヒカル")
        tags.save(mp3, v1=0, v2_version=3)

        new_album_artist = dj.resolve_album_artist_en(
            "宇多田ヒカル", "宇多田ヒカル", "宇多田ヒカル", "J-Pop", "", {}
        )
        self.assertEqual(new_album_artist, "")
        dj.write_audio_meta(mp3, "", "宇多田ヒカル", "J-Pop", "", "", "", new_album_artist)
        tags = ID3(mp3)
        self.assertEqual(tags["TPE1"].text, ["宇多田ヒカル"])
        self.assertEqual(tags["TPE2"].text, ["宇多田ヒカル"])

    def test_empty_album_artist_is_not_force_filled(self):
        p = self._make_mp3("no_aa.mp3")
        tags = ID3(p)
        del tags["TPE2"]
        tags.save(p, v1=0, v2_version=3)
        self.assertEqual(dj.read_audio_meta(p)["album_artist"], "")

        new_album_artist = dj.resolve_album_artist_en("", "ファルッコ", "Farruko", "Reggaeton", "", {})
        self.assertEqual(new_album_artist, "")
        dj.write_audio_meta(p, "", "Farruko", "Reggaeton", "", "", "", new_album_artist)
        self.assertNotIn("TPE2", ID3(p))


class AlbumArtistMainPreviewTests(unittest.TestCase):
    def test_preview_shows_album_artist_change_and_logs_it(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "tracks"
            folder.mkdir()
            (folder / "song1.mp3").write_bytes(b"fake audio 1")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            artist_path = Path(td) / "artist_dict.csv"
            artist_path.write_text("表記ゆれ・カタカナ,正しい英語表記\nファルッコ,Farruko\n", encoding="utf-8-sig")

            def fake_read(path):
                return {
                    "filename": path.name,
                    "title": "Song 1",
                    "clean_title": "Song 1",
                    "artist": "ファルッコ",
                    "album_artist": "ファルッコ",
                    "genre": "",
                    "year": "",
                    "grouping": "",
                    "comment": "",
                    "duration_sec": 200.0,
                }

            def fake_call(api_key, model, system_prompt, items, audio_clips=None, scheduler=None,
                          timeout=None, deadline=None):
                return [{
                    "index": it["index"],
                    "title": it["title"],
                    "artist_en": "Farruko",
                    "album_artist_en": "Farruko",
                    "genre": "Reggaeton",
                    "transition_genre": "",
                    "year": "2024",
                    "grouping": "",
                    "comment": "",
                    "new_hashtags": [],
                } for it in items]

            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--dry-run", "--no-audio", "--no-riddim-search",
                "--sleep", "0", "--no-cache",
            ]
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(dj, "CACHE_PATH", cache_path), \
                    mock.patch.object(dj, "ARTIST_DICT_PATH", artist_path), \
                    mock.patch.object(dj, "read_audio_meta", side_effect=fake_read), \
                    mock.patch.object(dj, "call_gemini", side_effect=fake_call), \
                    mock.patch.object(sys, "argv", argv), \
                    contextlib.redirect_stdout(out):
                dj.main()

            printed = out.getvalue()
            self.assertIn("Artist : ファルッコ -> Farruko", printed)
            self.assertIn("Album Artist : ファルッコ -> Farruko", printed)

            import csv
            with (folder / "tag_log.csv").open("r", encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["OldAlbumArtist"], "ファルッコ")
            self.assertEqual(rows[0]["NewAlbumArtist"], "Farruko")

            # --dry-run なのでファイルは書き換えられていない
            self.assertEqual((folder / "song1.mp3").read_bytes(), b"fake audio 1")

    def test_review_apply_passes_album_artist_to_writer(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "tracks"
            folder.mkdir()
            (folder / "song1.m4a").write_bytes(b"fake audio 1")
            cache_path = Path(td) / ".dj_tagger_cache.json"
            artist_path = Path(td) / "artist_dict.csv"
            artist_path.write_text("表記ゆれ・カタカナ,正しい英語表記\nファルッコ,Farruko\n", encoding="utf-8-sig")

            def fake_read(path):
                return {
                    "filename": path.name, "title": "Song 1", "clean_title": "Song 1",
                    "artist": "ファルッコ", "album_artist": "Various Artists",
                    "genre": "", "year": "", "grouping": "", "comment": "", "duration_sec": 200.0,
                }

            def fake_call(api_key, model, system_prompt, items, audio_clips=None, scheduler=None,
                          timeout=None, deadline=None):
                return [{
                    "index": it["index"], "title": it["title"], "artist_en": "Farruko",
                    "album_artist_en": "Various Artists", "genre": "Reggaeton", "transition_genre": "",
                    "year": "", "grouping": "", "comment": "", "new_hashtags": [],
                } for it in items]

            written = []

            def fake_write(fpath, *args):
                written.append((fpath.name, args))

            out = io.StringIO()
            argv = [
                "dj_tagger.py", str(folder), "--review", "--no-audio", "--no-riddim-search",
                "--no-year-search", "--sleep", "0", "--no-cache",
            ]
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "TESTKEY"}), \
                    mock.patch.object(dj, "CACHE_PATH", cache_path), \
                    mock.patch.object(dj, "ARTIST_DICT_PATH", artist_path), \
                    mock.patch.object(dj, "read_audio_meta", side_effect=fake_read), \
                    mock.patch.object(dj, "call_gemini", side_effect=fake_call), \
                    mock.patch.object(dj, "write_audio_meta", side_effect=fake_write), \
                    mock.patch.object(sys, "argv", argv), \
                    mock.patch("builtins.input", return_value="y"), \
                    contextlib.redirect_stdout(out):
                dj.main()

            self.assertEqual(len(written), 1)
            name, args = written[0]
            self.assertEqual(name, "song1.m4a")
            self.assertEqual(len(args), 7)  # new_title, artist, genre, year, grouping, comment, album_artist
            self.assertEqual(args[1], "Farruko")  # 新しい Artist
            self.assertEqual(args[6], "")  # Various Artists は変更しない
            self.assertNotIn("Album Artist :", out.getvalue())


if __name__ == "__main__":
    unittest.main()
