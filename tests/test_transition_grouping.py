#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Transition の元ジャンル補完（2026-12-29〜）のユニットテスト。

背景: ユーザー報告「ありがとう！あと、Transitionにグループが入ってない」
例: `100-126 Dembow - Luis R Transition　Brian Matrix`
    `100-130 Hoe Phase - Tall Boys Transition (Dirty)　Drake`
    `85-105 2 Hard 4 The Radio - DJcity Transition (Dirty)　Drake`
    `100-124 Don't Start Now - Tall Boys Transition　Dua Lipa`

Gemini が transition_genre を空で返す（または旧キャッシュに transition_genre が無い）と
grouping に何も入らなかった。infer_transition_genre() で優先順に補う:
  1. transition_genre
  2. 元ファイルの genre タグ
  3. 曲名・ファイル名のジャンル語
  4. 旧仕様の comment
  5. 既存 grouping のタグ（#EastCoast 等）
  6. アーティスト名のヒント（Drake -> Hip Hop 等）

あわせて、2026-12-29 ユーザー指定「Dembowは#Latin を最初に入れて」のルール
（通常の Dembow 曲と、Transition で元ジャンルが Dembow の曲は grouping の先頭に #Latin を置く）も
DembowLatinFirstTests でテストする。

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

DEMBOW_NAME = "100-126 Dembow - Luis R Transition" + FW + "Brian Matrix.mp3"
HOE_PHASE_NAME = "100-130 Hoe Phase - Tall Boys Transition (Dirty)" + FW + "Drake.mp3"
HARD4RADIO_NAME = "85-105 2 Hard 4 The Radio - DJcity Transition (Dirty)" + FW + "Drake.mp3"
DUA_LIPA_NAME = "100-124 Don't Start Now - Tall Boys Transition" + FW + "Dua Lipa.mp3"


def fake_read_audio_meta(path):
    """ファイル名から title / artist をざっくり作るテスト用メタデータ。"""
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


def tag_for(genre_name):
    return dj.format_transition_genre_tag(genre_name) if genre_name else ""


class InferTransitionGenreTests(unittest.TestCase):
    """infer_transition_genre() 単体のテスト。"""

    def _infer(self, **kwargs):
        params = {
            "trans_genre": "",
            "meta_genre": "",
            "title": "",
            "filename": "",
            "comment": "",
            "allowed_genres": dj.ALLOWED_GENRES,
            "artist": "",
            "grouping": "",
        }
        params.update(kwargs)
        return dj.infer_transition_genre(
            params["trans_genre"], params["meta_genre"], params["title"], params["filename"],
            params["comment"], params["allowed_genres"], artist=params["artist"],
            grouping=params["grouping"],
        )

    # --- 1. Gemini の transition_genre ---
    def test_gemini_transition_genre_is_used_first(self):
        g = self._infer(trans_genre="Dembow", title="Whatever (Transition)")
        self.assertEqual(g, "Dembow")
        self.assertEqual(tag_for(g), "#Dembow")

    def test_gemini_transition_genre_uses_canonical_spelling(self):
        for raw, expected in (
            ("hip hop", "Hip Hop"),
            ("Hip-Hop", "Hip Hop"),
            ("#HipHop", "Hip Hop"),
            ("R&B", "R & B"),
            ("r & b", "R & B"),
            ("reggaetón", "Reggaeton"),
            ("Main Stream", "Main Stream"),
            ("mainstream", "Main Stream"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(self._infer(trans_genre=raw), expected)
        # 許可リストに無い未知の名前でも、明らかな失敗値でなければ AI の判断をそのまま使う
        self.assertEqual(self._infer(trans_genre="raggaeton"), "raggaeton")

    def test_gemini_transition_genre_beats_other_sources(self):
        # transition_genre があるときはタイトルの Dembow 等より優先（AIの判断を尊重）
        g = self._infer(trans_genre="Dancehall", title="100-126 Dembow - Luis R Transition")
        self.assertEqual(tag_for(g), "#Dancehall")

    def test_gemini_transition_name_or_junk_is_ignored(self):
        # transition_genre が "Transition" や空・ゴミ値なら次の手がかりへ
        for raw in ("", "   ", "Transition", "#Transition", "transition", "Other", "Unknown", "不明", "なし"):
            with self.subTest(raw=raw):
                g = self._infer(trans_genre=raw, title="100-126 Dembow - Luis R Transition")
                self.assertEqual(g, "Dembow")
                self.assertEqual(tag_for(g), "#Dembow")

    # --- 2. 元ファイルの genre タグ ---
    def test_empty_transition_genre_uses_meta_genre(self):
        g = self._infer(meta_genre="Reggaeton", title="Song (Transition)")
        self.assertEqual(g, "Reggaeton")
        self.assertEqual(tag_for(g), "#Reggaeton")

    def test_meta_genre_pop_maps_to_main_stream_tag_pop(self):
        g = self._infer(meta_genre="Pop", title="Song (Transition)")
        self.assertEqual(g, "Main Stream")
        self.assertEqual(tag_for(g), "#Pop")

    def test_meta_genre_itunes_style_aliases(self):
        for meta_genre, expected_tag in (
            ("Hip Hop", "#HipHop"),
            ("Hip-Hop/Rap", "#HipHop"),
            ("R&B/Soul", "#R&B"),
            ("R&B", "#R&B"),
            ("Reggaetón", "#Reggaeton"),
            ("Latin", "#Latin"),
            ("Latin House", "#LatinHouse"),
            ("Dancehall", "#Dancehall"),
            ("Afrobeat", "#Afrobeats"),
        ):
            with self.subTest(meta_genre=meta_genre):
                g = self._infer(meta_genre=meta_genre, title="Song (Transition)")
                self.assertEqual(tag_for(g), expected_tag)

    def test_meta_genre_transition_or_junk_is_ignored(self):
        for meta_genre in ("Transition", "transition", "Other", "Unknown", "", "  "):
            with self.subTest(meta_genre=meta_genre):
                g = self._infer(meta_genre=meta_genre, title="Song (Transition)")
                self.assertEqual(g, "")

    # --- 3. 曲名・ファイル名のジャンル語 ---
    def test_dembow_from_title_and_filename_fullwidth_space(self):
        g = self._infer(
            title="100-126 Dembow - Luis R Transition" + FW + "Brian Matrix",
            filename=DEMBOW_NAME,
        )
        self.assertEqual(g, "Dembow")
        self.assertEqual(tag_for(g), "#Dembow")

    def test_dembow_from_filename_only(self):
        g = self._infer(filename=DEMBOW_NAME)
        self.assertEqual(tag_for(g), "#Dembow")

    def test_keyword_variants(self):
        cases = (
            ("Hip Hop Transition", "#HipHop"),
            ("Hip-Hop Transition", "#HipHop"),
            ("HIPHOP TRANSITION", "#HipHop"),
            ("R&B Transition", "#R&B"),
            ("R & B Transition", "#R&B"),
            ("Dancehall Transition", "#Dancehall"),
            ("Reggae Transition", "#Reggae"),
            ("Afrobeats Transition", "#Afrobeats"),
            ("Guaracha Transition", "#Guaracha"),
            ("Moombahton Transition", "#Moombahton"),
            ("Salsa Transition", "#Salsa"),
            ("Bachata Transition", "#Bachata"),
            ("Merengue Transition", "#Merengue"),
            ("Cumbia Transition", "#Cumbia"),
            ("Soca Transition", "#Soca"),
            ("EDM Transition", "#EDM"),
            ("Latin Trap Transition", "#LatinTrap"),
            ("Dembow Transition", "#Dembow"),
        )
        for title, expected in cases:
            with self.subTest(title=title):
                g = self._infer(title=title, filename=title + ".mp3")
                self.assertEqual(tag_for(g), expected)

    def test_multiword_genre_beats_single_word(self):
        # Latin House が House / Latin より優先される
        for text, expected in (
            ("Latin House Transition", "#LatinHouse"),
            ("Latin House - Artist (Transition)", "#LatinHouse"),
            ("Latin Trap Transition", "#LatinTrap"),
            ("Latin Afro Transition", "#LatinAfro"),
            ("Spanish Reggae Transition", "#SpanishReggae"),
            ("Spanish Rap Transition", "#SpanishRap"),
            ("Latin Transition", "#Latin"),
            ("House Transition", "#House"),
        ):
            with self.subTest(text=text):
                g = self._infer(title=text)
                self.assertEqual(tag_for(g), expected)

    def test_short_or_partial_words_do_not_false_match(self):
        # 単語の一部・紛らわしい語では反応しない
        for text in (
            "Warehouse Party (Transition)",
            "Social Club (Transition)",
            "Reggaetonero (Transition)",
            "Discoteque (Transition)",
            "Soda Pop (Transition)",
            "Pop That (Transition)",
            "Dance With Me (Transition)",
            "Rock With You (Transition)",
            "100-124 Tall Boys Transition",
        ):
            with self.subTest(text=text):
                self.assertEqual(self._infer(title=text), "", text)

    def test_keyword_match_is_word_bounded(self):
        # 語として完全に一致したときだけ拾う（単語の一部では反応しない）
        self.assertEqual(self._infer(title="Dembow (Transition)"), "Dembow")
        self.assertEqual(self._infer(title="Dembowish (Transition)"), "")
        self.assertEqual(self._infer(title="Salsas (Transition)"), "")

    def test_transition_itself_never_matched_as_genre(self):
        g = self._infer(title="100-124 Tall Boys Transition", filename="x Transition.mp3")
        self.assertEqual(g, "")

    # --- 4. 旧仕様の comment ---
    def test_legacy_comment_with_exact_genre(self):
        g = self._infer(comment="Hip Hop", title="Song (Transition)")
        self.assertEqual(g, "Hip Hop")
        self.assertEqual(tag_for(g), "#HipHop")

    def test_legacy_comment_with_genre_and_emoji(self):
        g = self._infer(comment="Hip Hop, 🌱", title="Song (Transition)")
        self.assertEqual(tag_for(g), "#HipHop")

    def test_legacy_comment_free_text_or_emoji_is_not_used(self):
        for comment in ("🌱", "🍑", "TikTokでバズった曲", "party starter", "Hip Hop mix", ""):
            with self.subTest(comment=comment):
                g = self._infer(comment=comment, title="Song (Transition)")
                self.assertEqual(g, "")

    def test_legacy_comment_accepts_list_and_ignores_ai_comment(self):
        g = self._infer(comment=["🍑", "Reggaeton"], title="Song (Transition)")
        self.assertEqual(tag_for(g), "#Reggaeton")
        g2 = self._infer(comment=["🌱", "🌱"], title="Song (Transition)")
        self.assertEqual(g2, "")

    # --- 5. 既存 grouping ---
    def test_existing_grouping_region_tag_implies_hiphop(self):
        g = self._infer(grouping="#EastCoast, #Pop", title="Song (Transition)")
        self.assertEqual(g, "Hip Hop")
        self.assertEqual(tag_for(g), "#HipHop")

    def test_existing_grouping_ambiguous_tag_is_not_used(self):
        for grouping in ("#Pop", "#DancePop", "#SNSTrend", ""):
            with self.subTest(grouping=grouping):
                self.assertEqual(self._infer(grouping=grouping, title="Song (Transition)"), "")

    # --- 6. アーティスト名のヒント ---
    def test_artist_hint_drake_is_hiphop(self):
        g = self._infer(artist="Drake", title="100-130 Hoe Phase - Tall Boys Transition (Dirty)")
        self.assertEqual(g, "Hip Hop")
        self.assertEqual(tag_for(g), "#HipHop")

    def test_artist_hint_dua_lipa_is_main_stream(self):
        g = self._infer(artist="Dua Lipa", title="100-124 Don't Start Now - Tall Boys Transition")
        self.assertEqual(g, "Main Stream")
        self.assertEqual(tag_for(g), "#Pop")

    def test_artist_hint_handles_feat_casing_and_accents(self):
        self.assertEqual(self._infer(artist="Drake feat. Rihanna"), "Hip Hop")
        self.assertEqual(self._infer(artist="dua lipa"), "Main Stream")
        self.assertEqual(self._infer(artist="The Weeknd & Ariana Grande"), "R & B")
        self.assertEqual(self._infer(artist="Beyoncé"), "R & B")

    def test_artist_hint_does_not_match_unknown_artist(self):
        self.assertEqual(self._infer(artist="Some Unknown Act"), "")

    # --- 優先順位 ---
    def test_priority_order_meta_genre_beats_title_keyword(self):
        g = self._infer(meta_genre="Reggaeton", title="Dembow Transition")
        self.assertEqual(g, "Reggaeton")

    def test_priority_order_title_keyword_beats_legacy_comment(self):
        g = self._infer(title="Dembow Transition", comment="Hip Hop")
        self.assertEqual(g, "Dembow")

    def test_priority_order_legacy_comment_beats_artist_hint(self):
        g = self._infer(comment="Dancehall", artist="Drake", title="Song (Transition)")
        self.assertEqual(g, "Dancehall")

    def test_never_returns_transition(self):
        for kwargs in (
            {"trans_genre": "Transition"},
            {"trans_genre": "#Transition"},
            {"meta_genre": "Transition"},
            {"title": "Transition", "filename": "Transition.mp3"},
            {"comment": "Transition"},
            {"grouping": "#Transition"},
        ):
            with self.subTest(kwargs=kwargs):
                g = self._infer(**kwargs)
                self.assertNotEqual(g.strip().lower().lstrip("#"), "transition", kwargs)
                self.assertNotEqual(tag_for(g).lower(), "#transition")


class TransitionGroupingMainTests(unittest.TestCase):
    """main() を通した結合テスト（Gemini呼び出しはモック・ネットワーク不要）。"""

    def _run_main(self, folder, cache_path, fake_meta_overrides, fake_call, extra_args=None):
        def fake_meta(path):
            meta = fake_read_audio_meta(path)
            ov = fake_meta_overrides.get(path.name, {})
            if isinstance(ov, dict):
                meta.update({k: v for k, v in ov.items() if k != "skip_type_check"})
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

    def test_main_dembow_transition_exact_example_gets_dembow(self):
        """ユーザー例: 100-126 Dembow - Luis R Transition　Brian Matrix（AIの transition_genre が空）。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "dembow_transition"
            folder.mkdir()
            (folder / DEMBOW_NAME).write_bytes(b"audio-dembow")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Transition", grouping="", comment="", transition_genre="")
                        for it in items]

            by_name, out = self._run_main(folder, cache_path, {DEMBOW_NAME: {"genre": "Transition"}}, fake_call_gemini)
            row = by_name[DEMBOW_NAME]
            self.assertEqual(row["Genre"], "Transition")
            # Dembow は #Latin を先頭に付ける（2026-12-29 ユーザー指定）
            self.assertEqual(row["Grouping"], "#Latin, #Dembow")
            self.assertEqual(row["Comment"], "")
            self.assertNotIn("#Transition", row["Grouping"])
            self.assertIn("Transition補完: #Dembow", out)

    def test_main_drake_transitions_without_genre_keyword_use_artist_hint(self):
        """ユーザー例: Hoe Phase / 2 Hard 4 The Radio（曲名にジャンル語がない Drake の Transition）。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "drake_transitions"
            folder.mkdir()
            for name in (HOE_PHASE_NAME, HARD4RADIO_NAME):
                (folder / name).write_bytes(b"audio-" + name.encode("utf-8"))
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Transition", grouping="", comment="", transition_genre="")
                        for it in items]

            overrides = {name: {"genre": ""} for name in (HOE_PHASE_NAME, HARD4RADIO_NAME)}
            by_name, out = self._run_main(folder, cache_path, overrides, fake_call_gemini)
            for name in (HOE_PHASE_NAME, HARD4RADIO_NAME):
                with self.subTest(name=name):
                    self.assertEqual(by_name[name]["Genre"], "Transition")
                    self.assertEqual(by_name[name]["Grouping"], "#HipHop")
                    self.assertIn("Transition補完: #HipHop", out)

    def test_main_dua_lipa_transition_gets_pop_not_mainstream(self):
        """ユーザー例: 100-124 Don't Start Now - Tall Boys Transition　Dua Lipa → Main Stream なので #Pop。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "dua_transition"
            folder.mkdir()
            (folder / DUA_LIPA_NAME).write_bytes(b"audio-dua")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Transition", grouping="", comment="", transition_genre="")
                        for it in items]

            by_name, out = self._run_main(folder, cache_path, {DUA_LIPA_NAME: {"genre": ""}}, fake_call_gemini)
            row = by_name[DUA_LIPA_NAME]
            self.assertEqual(row["Genre"], "Transition")
            self.assertEqual(row["Grouping"], "#Pop")
            self.assertEqual(row["Grouping"].count("#Pop"), 1)
            self.assertNotIn("#MainStream", row["Grouping"])
            self.assertIn("Transition補完: #Pop", out)

    def test_main_fallback_sources_meta_genre_comment_and_ai(self):
        """meta genre / 旧 comment / 既存 #MainStream の置換 も main() で反映される。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "fallback_sources"
            folder.mkdir()
            names = [
                "t_meta_reggaeton.mp3", "t_comment_hiphop.mp3", "t_ai_dembow.mp3",
                "t_meta_pop_old_mainstream.mp3", "t_none.mp3",
            ]
            for name in names:
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"

            overrides = {
                "t_meta_reggaeton.mp3": {"title": "Song A (Transition)", "artist": "Some Act", "genre": "Reggaeton"},
                "t_comment_hiphop.mp3": {"title": "Song B (Transition)", "artist": "Some Act", "comment": "Hip Hop, 🌱"},
                "t_ai_dembow.mp3": {"title": "Song C (Transition)", "artist": "Some Act"},
                "t_meta_pop_old_mainstream.mp3": {
                    "title": "Song D (Transition)", "artist": "Some Act", "genre": "Pop",
                    "grouping": "#MainStream",
                },
                "t_none.mp3": {"title": "100-124 Tall Boys Transition", "artist": "Some Act"},
            }
            ai_trans = {"t_ai_dembow.mp3": "Dembow"}

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Transition", grouping="", comment="",
                                       transition_genre=ai_trans.get(it["filename"], ""))
                        for it in items]

            by_name, out = self._run_main(folder, cache_path, overrides, fake_call_gemini)
            self.assertEqual(by_name["t_meta_reggaeton.mp3"]["Grouping"], "#Reggaeton")
            self.assertEqual(by_name["t_comment_hiphop.mp3"]["Grouping"], "#HipHop")
            self.assertEqual(by_name["t_ai_dembow.mp3"]["Grouping"], "#Latin, #Dembow")
            self.assertEqual(by_name["t_meta_pop_old_mainstream.mp3"]["Grouping"], "#Pop")
            self.assertNotIn("#MainStream", by_name["t_meta_pop_old_mainstream.mp3"]["Grouping"])
            # 手がかりが何も無い曲は空のまま（#Transition は絶対に付けない）
            self.assertEqual(by_name["t_none.mp3"]["Grouping"], "")
            self.assertNotIn("#Transition", out)
            # AI が transition_genre を返した曲は「補完」ではない
            self.assertNotIn("Transition補完: #Dembow", out)
            # 旧コメントはそのまま残る（元ジャンルを comment に足さない）
            self.assertEqual(by_name["t_comment_hiphop.mp3"]["Comment"], "Hip Hop, 🌱")

    def test_main_does_not_touch_non_transition_tracks(self):
        """Transition 以外の曲には一切影響しない（タイトルの Dembow 等も拾わない）。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "non_transition"
            folder.mkdir()
            name = "100-126 Dembow - Luis R Transition" + FW + "Brian Matrix.mp3"
            other = "plain.mp3"
            for n in (name, other):
                (folder / n).write_bytes(b"audio-" + n.encode("utf-8"))
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call_gemini(api_key, model, system_prompt, items, audio_clips=None,
                                 scheduler=None, timeout=None, deadline=None):
                res = []
                for it in items:
                    if it["filename"] == name:
                        res.append(make_ai_result(it, "Hip Hop", grouping="", comment="", transition_genre="Drake"))
                    else:
                        res.append(make_ai_result(it, "House", grouping="", comment="", transition_genre=""))
                return res

            by_name, out = self._run_main(folder, cache_path, {}, fake_call_gemini)
            self.assertEqual(by_name[name]["Genre"], "Hip Hop")
            self.assertEqual(by_name[name]["Grouping"], "")
            self.assertEqual(by_name[other]["Genre"], "House")
            self.assertEqual(by_name[other]["Grouping"], "")
            self.assertNotIn("Transition補完", out)

    def test_main_cached_old_json_without_transition_genre_key_is_fixed(self):
        """旧キャッシュ（transition_genre キーが無い JSON）でもフォールバックで grouping が入る。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "cached_missing_key"
            folder.mkdir()
            target = folder / DEMBOW_NAME
            target.write_bytes(b"audio-cached")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            db_rows = dj.load_hashtags_db()
            artist_dict = dj.load_artist_dict()
            sig = dj.cache_file_signature(target)
            cache = {
                "version": dj.CACHE_VERSION,
                "folders": {
                    str(folder.resolve()): {
                        "rules": dj.cache_rules_for_run(dj.DEFAULT_MODEL, db_rows, artist_dict),
                        "tracks": {
                            target.name: {
                                "size": sig["size"],
                                "mtime": sig["mtime"],
                                "result": {
                                    "title": "100-126 Dembow - Luis R Transition" + FW + "Brian Matrix",
                                    "artist_en": "Brian Matrix",
                                    "album_artist_en": "",
                                    "genre": "Transition",
                                    "year": "2024",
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

            def fail_if_called(*args, **kwargs):
                raise AssertionError("キャッシュがあるのに Gemini が呼ばれた")

            by_name, out = self._run_main(
                folder, cache_path, {DEMBOW_NAME: {"genre": "Transition"}}, fail_if_called, extra_args=[]
            )
            self.assertIn("キャッシュから読込", out)
            self.assertEqual(by_name[DEMBOW_NAME]["Genre"], "Transition")
            self.assertEqual(by_name[DEMBOW_NAME]["Grouping"], "#Latin, #Dembow")
            self.assertIn("Transition補完: #Dembow", out)


class DembowLatinFirstTests(unittest.TestCase):
    """Dembow は #Latin を最初に入れる（2026-12-29 ユーザー指定「Dembowは#Latin を最初に入れて」）のテスト。"""

    # --- ensure_latin_first_for_dembow() 単体 ---
    def test_regular_dembow_empty_grouping_gets_latin(self):
        self.assertEqual(dj.ensure_latin_first_for_dembow("", "Dembow"), "#Latin")
        self.assertEqual(dj.ensure_latin_first_for_dembow("   ", "Dembow"), "#Latin")
        self.assertEqual(dj.ensure_latin_first_for_dembow(None, "Dembow"), "#Latin")

    def test_regular_dembow_moves_existing_latin_to_front_without_duplicating(self):
        self.assertEqual(dj.ensure_latin_first_for_dembow("#Party, #Latin", "Dembow"), "#Latin, #Party")
        self.assertEqual(dj.ensure_latin_first_for_dembow("#Party, #latin", "Dembow"), "#Latin, #Party")
        self.assertEqual(dj.ensure_latin_first_for_dembow("#Latin", "Dembow"), "#Latin")
        self.assertEqual(dj.ensure_latin_first_for_dembow("#Latin, #Dembow", "Dembow"), "#Latin, #Dembow")
        self.assertEqual(dj.ensure_latin_first_for_dembow("#Latin, #Dembow, #Latin", "Dembow"), "#Latin, #Dembow")

    def test_regular_dembow_prepends_latin_to_existing_tags(self):
        self.assertEqual(dj.ensure_latin_first_for_dembow("#Club", "Dembow"), "#Latin, #Club")
        self.assertEqual(dj.ensure_latin_first_for_dembow("#Club, #Party", "Dembow"), "#Latin, #Club, #Party")
        self.assertEqual(dj.ensure_latin_first_for_dembow("#Club, #Dembow", "Dembow"), "#Latin, #Club, #Dembow")

    def test_other_latin_prefixed_tags_are_not_treated_as_latin(self):
        self.assertEqual(
            dj.ensure_latin_first_for_dembow("#LatinPop, #Party", "Dembow"), "#Latin, #LatinPop, #Party"
        )
        self.assertEqual(dj.ensure_latin_first_for_dembow("#LatinHouse", "Dembow"), "#Latin, #LatinHouse")
        self.assertEqual(dj.ensure_latin_first_for_dembow("#LatinTrap", "Dembow"), "#Latin, #LatinTrap")

    def test_dembow_case_and_spacing_variants(self):
        for genre in ("Dembow", "dembow", " DEMBOW ", "#Dembow"):
            with self.subTest(genre=genre):
                self.assertEqual(dj.ensure_latin_first_for_dembow("#Club", genre), "#Latin, #Club")

    def test_transition_with_dembow_original_genre(self):
        for trans_genre in ("Dembow", "dembow", "#Dembow", "#dembow", " DEMBOW "):
            with self.subTest(trans_genre=trans_genre):
                self.assertEqual(
                    dj.ensure_latin_first_for_dembow("#Dembow", "Transition", trans_genre),
                    "#Latin, #Dembow",
                )
        self.assertEqual(
            dj.ensure_latin_first_for_dembow("#Party, #Latin, #Dembow", "Transition", "Dembow"),
            "#Latin, #Party, #Dembow",
        )
        self.assertEqual(dj.ensure_latin_first_for_dembow("", "Transition", "Dembow"), "#Latin")
        # Transition の既存 grouping に #Dembow タグがある場合も対象
        self.assertEqual(
            dj.ensure_latin_first_for_dembow("#Club, #Dembow", "Transition", ""),
            "#Latin, #Club, #Dembow",
        )

    def test_non_dembow_tracks_are_not_altered(self):
        cases = (
            ("#Club", "Reggaeton", ""),
            ("#Party, #Latin", "Reggaeton", ""),
            ("#EastCoast", "Hip Hop", ""),
            ("", "House", ""),
            ("#Pop", "Main Stream", ""),
            ("#Reggaeton", "Transition", "Reggaeton"),
            ("#HipHop", "Transition", "Hip Hop"),
            ("#Pop", "Transition", "Main Stream"),
            ("#Party, #Latin", "Transition", "Latin"),
            ("#Party", "Transition", "Latin"),
            ("", "Transition", ""),
            ("#Party, #Latin", "Dembowish", ""),
            ("#Party, #Latin", "Dembow Remix", ""),
            ("#Party, #Latin", "Latin", ""),
        )
        for grouping, genre, trans_genre in cases:
            with self.subTest(grouping=grouping, genre=genre, trans_genre=trans_genre):
                self.assertEqual(dj.ensure_latin_first_for_dembow(grouping, genre, trans_genre), grouping)

    # --- main() を通した結合テスト ---
    def _run_main(self, folder, cache_path, overrides, fake_call, extra_args=None):
        def fake_meta(path):
            meta = fake_read_audio_meta(path)
            ov = overrides.get(path.name, {})
            if isinstance(ov, dict):
                meta.update({k: v for k, v in ov.items() if k != "skip_type_check"})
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

    def test_main_regular_dembow_tracks_get_latin_first(self):
        """通常の Dembow 曲（AI出力・既存タグ・両方）で #Latin が先頭に来る。"""
        cases = {
            "dembow_empty.mp3": ("", "", "#Latin"),
            "dembow_latin_later.mp3": ("#Party, #Latin", "", "#Latin, #Party"),
            "dembow_club.mp3": ("", "#Club", "#Latin, #Club"),
            "dembow_latinpop.mp3": ("#LatinPop, #Party", "", "#Latin, #LatinPop, #Party"),
            "dembow_existing_club_latin.mp3": ("#Club, #Latin", "#Party", "#Latin, #Club, #Party"),
        }
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "dembow_regular"
            folder.mkdir()
            for name in cases:
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"
            overrides = {
                name: {"title": name[:-4].replace("_", " "), "artist": "Some Artist", "grouping": spec[0]}
                for name, spec in cases.items()
            }

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [
                    make_ai_result(it, "Dembow", grouping=cases[it["filename"]][1])
                    for it in items
                ]

            by_name, out = self._run_main(folder, cache_path, overrides, fake_call)
            for name, spec in cases.items():
                with self.subTest(name=name):
                    self.assertEqual(by_name[name]["Genre"], "Dembow")
                    self.assertEqual(by_name[name]["Grouping"], spec[2])

    def test_main_dembow_transition_exact_example_gets_latin_then_dembow(self):
        """ユーザー例: 100-126 Dembow - Luis R Transition　Brian Matrix -> #Latin, #Dembow（AIの transition_genre が空）。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "dembow_transition_latin"
            folder.mkdir()
            (folder / DEMBOW_NAME).write_bytes(b"audio-dembow")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Transition", grouping="", comment="", transition_genre="")
                        for it in items]

            by_name, out = self._run_main(folder, cache_path, {DEMBOW_NAME: {"genre": "Transition"}}, fake_call)
            row = by_name[DEMBOW_NAME]
            self.assertEqual(row["Genre"], "Transition")
            self.assertEqual(row["Grouping"], "#Latin, #Dembow")
            self.assertEqual(row["Grouping"].count("#Latin"), 1)
            self.assertIn("Transition補完: #Dembow", out)

    def test_main_dembow_transition_with_gemini_genre_and_existing_tags(self):
        """Transition で AI が transition_genre=Dembow を返した場合・既存タグがある場合も #Latin が先頭。"""
        # (metaのgrouping, AIのgrouping, AIのtransition_genre, 期待するGrouping)
        cases = {
            "t_gemini_dembow.mp3": ("", "#Club, #Latin", "Dembow", "#Latin, #Club, #Dembow"),
            "t_title_dembow.mp3": ("#Party, #Latin", "", "", "#Latin, #Party, #Dembow"),
            "t_dembow_latin_in_ai.mp3": ("", "#Party, #Latin", "#dembow", "#Latin, #Party, #Dembow"),
        }
        titles = {
            "t_gemini_dembow.mp3": "Song A (Transition)",
            "t_title_dembow.mp3": "100-126 Dembow - Luis R Transition",
            "t_dembow_latin_in_ai.mp3": "Song C (Transition)",
        }
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "dembow_transition_variants"
            folder.mkdir()
            for name in cases:
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"
            overrides = {
                name: {"title": titles[name], "artist": "Brian Matrix", "genre": "Transition", "grouping": spec[0]}
                for name, spec in cases.items()
            }

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                res = []
                for it in items:
                    _meta_group, ai_group, trans, _expected = cases[it["filename"]]
                    res.append(make_ai_result(
                        it, "Transition", grouping=ai_group, comment="", transition_genre=trans
                    ))
                return res

            by_name, out = self._run_main(folder, cache_path, overrides, fake_call)
            for name, spec in cases.items():
                with self.subTest(name=name):
                    self.assertEqual(by_name[name]["Genre"], "Transition")
                    self.assertEqual(by_name[name]["Grouping"], spec[3])
                    self.assertNotIn("#Transition", by_name[name]["Grouping"])

    def test_main_non_dembow_tracks_are_not_altered(self):
        """Dembow 以外（Reggaeton / Hip Hop / House / Transition の各元ジャンル）には #Latin を足したり動かしたりしない。"""
        specs = {
            "reggaeton_party_latin.mp3": ("Reggaeton", "#Party, #Latin", "", "#Party, #Latin"),
            "hiphop_eastcoast.mp3": ("Hip Hop", "#EastCoast", "", "#EastCoast"),
            "house_empty.mp3": ("House", "", "", ""),
            "transition_reggaeton.mp3": ("Transition", "#Party", "Reggaeton", "#Party, #Reggaeton"),
            "transition_mainstream.mp3": ("Transition", "", "Main Stream", "#Pop"),
            "transition_latin.mp3": ("Transition", "#Party", "Latin", "#Party, #Latin"),
            "transition_hiphop.mp3": ("Transition", "#EastCoast", "Hip Hop", "#EastCoast, #HipHop"),
        }
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "non_dembow"
            folder.mkdir()
            for name in specs:
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"
            overrides = {
                name: {"title": "Song " + str(i), "artist": "Some Artist", "grouping": spec[1]}
                for i, (name, spec) in enumerate(specs.items())
            }

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                res = []
                for it in items:
                    genre, _meta_group, trans, _expected = specs[it["filename"]]
                    res.append(make_ai_result(
                        it, genre, grouping="", comment="", transition_genre=trans
                    ))
                return res

            by_name, out = self._run_main(folder, cache_path, overrides, fake_call)
            for name, spec in specs.items():
                with self.subTest(name=name):
                    self.assertEqual(by_name[name]["Genre"], spec[0])
                    self.assertEqual(by_name[name]["Grouping"], spec[3])

    def test_main_cached_dembow_result_without_latin_is_fixed(self):
        """旧キャッシュ（Dembow で grouping が空）でも #Latin が先頭に入る（Gemini は呼ばない）。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "cached_dembow"
            folder.mkdir()
            target = folder / "cached_dembow.mp3"
            target.write_bytes(b"audio-cached")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            db_rows = dj.load_hashtags_db()
            artist_dict = dj.load_artist_dict()
            sig = dj.cache_file_signature(target)
            cache = {
                "version": dj.CACHE_VERSION,
                "folders": {
                    str(folder.resolve()): {
                        "rules": dj.cache_rules_for_run(dj.DEFAULT_MODEL, db_rows, artist_dict),
                        "tracks": {
                            target.name: {
                                "size": sig["size"],
                                "mtime": sig["mtime"],
                                "result": {
                                    "title": "Dembow Song",
                                    "artist_en": "Some Artist",
                                    "album_artist_en": "",
                                    "genre": "Dembow",
                                    "year": "2024",
                                    "grouping": "#Party, #Latin",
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

            def fail_if_called(*args, **kwargs):
                raise AssertionError("キャッシュがあるのに Gemini が呼ばれた")

            by_name, out = self._run_main(
                folder, cache_path, {"cached_dembow.mp3": {"title": "Dembow Song"}},
                fail_if_called, extra_args=[]
            )
            self.assertIn("キャッシュから読込", out)
            self.assertEqual(by_name["cached_dembow.mp3"]["Genre"], "Dembow")
            self.assertEqual(by_name["cached_dembow.mp3"]["Grouping"], "#Latin, #Party")


class ResolveGenreTransitionTests(unittest.TestCase):
    def test_transition_case_and_spacing_variants_are_recognised(self):
        for raw in ("Transition", "transition", "TRANSITION", " transition ", "＃Transition".lstrip("＃")):
            with self.subTest(raw=raw):
                self.assertEqual(dj.resolve_genre(raw, ""), ("Transition", False))

    def test_other_genres_unaffected(self):
        self.assertEqual(dj.resolve_genre("Pop", "House"), ("House", False))
        self.assertEqual(dj.resolve_genre("hip hop", ""), ("Hip Hop", False))
        self.assertEqual(dj.resolve_genre("Holiday", ""), ("Main Stream", False))


class Python39CompatibilityTests(unittest.TestCase):
    def test_dj_tagger_and_test_parse_with_python39_grammar(self):
        for rel in ("dj_tagger.py", "tests/test_transition_grouping.py"):
            src = (ROOT / rel).read_text(encoding="utf-8")
            with self.subTest(rel=rel):
                ast.parse(src, filename=rel, feature_version=(3, 9))

    def test_no_pep604_union_type_annotations_in_code(self):
        # `X | Y` の型注釈は Python 3.10 以降でしか動かないので使っていないか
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
