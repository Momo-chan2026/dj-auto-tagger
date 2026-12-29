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

あわせて、2026-12-29 ユーザー指定「Dembowは#Latin を最初に入れて」→「Reggaeton salsa bachata merengue cumbia も同じ仕様にしてね」→
同日ユーザー訂正「Transitionジャンルの曲限定で、原曲がこの６つのラテンジャンルに入るものは、#Latin をグループ欄に入れる、ということです」の
ルール（Transition で元ジャンルが Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia の曲だけ grouping の先頭に #Latin を置き、
通常の Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia の曲には付けない）も
DembowLatinFirstTests / LatinSixGenresFirstTests でテストする。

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
            self.assertEqual(by_name["t_meta_reggaeton.mp3"]["Grouping"], "#Latin, #Reggaeton")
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
    # 2026-12-29 ユーザー訂正: #Latin 先頭は Transition ジャンルの曲限定（元ジャンルが6ジャンルのいずれか）。
    # 通常の Dembow 曲（genre == "Dembow"）には #Latin を付けない・動かさない。
    def test_regular_dembow_is_not_altered(self):
        for genre in ("Dembow", "dembow", " DEMBOW ", "#Dembow"):
            for grouping in (
                "", "   ", None,
                "#Party, #Latin", "#Party, #latin", "#Latin", "#Latin, #Dembow", "#Latin, #Dembow, #Latin",
                "#Club", "#Club, #Party", "#Club, #Dembow", "#LatinPop, #Party", "#LatinHouse", "#LatinTrap",
            ):
                with self.subTest(genre=genre, grouping=grouping):
                    self.assertEqual(
                        dj.ensure_latin_first_for_dembow(grouping, genre),
                        grouping or "",
                    )

    def test_other_latin_prefixed_tags_are_not_treated_as_latin(self):
        # Transition（元ジャンル Dembow）では #LatinPop / #LatinHouse / #LatinTrap は #Latin とみなさない
        self.assertEqual(
            dj.ensure_latin_first_for_dembow("#LatinPop, #Party", "Transition", "Dembow"),
            "#Latin, #LatinPop, #Party",
        )
        self.assertEqual(
            dj.ensure_latin_first_for_dembow("#LatinHouse", "Transition", "Dembow"),
            "#Latin, #LatinHouse",
        )
        self.assertEqual(
            dj.ensure_latin_first_for_dembow("#LatinTrap", "Transition", "Dembow"),
            "#Latin, #LatinTrap",
        )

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
            ("#EastCoast", "Hip Hop", ""),
            ("", "House", ""),
            ("#Pop", "Main Stream", ""),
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

    def test_main_regular_dembow_tracks_are_not_altered(self):
        """通常の Dembow 曲（Transition ではない）には #Latin を付けない・動かさない（2026-12-29 ユーザー訂正）。"""
        cases = {
            "dembow_empty.mp3": ("", "", ""),
            "dembow_latin_later.mp3": ("#Party, #Latin", "", "#Party, #Latin"),
            "dembow_club.mp3": ("", "#Club", "#Club"),
            "dembow_latinpop.mp3": ("#LatinPop, #Party", "", "#LatinPop, #Party"),
            "dembow_existing_club_latin.mp3": ("#Club, #Latin", "#Party", "#Club, #Latin, #Party"),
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
        """Dembow 以外の対象外ジャンル（Hip Hop / House / Main Stream / Latin House 等）には #Latin を足したり動かしたりしない。"""
        specs = {
            "hiphop_eastcoast.mp3": ("Hip Hop", "#EastCoast", "", "#EastCoast"),
            "house_empty.mp3": ("House", "", "", ""),
            "transition_mainstream.mp3": ("Transition", "", "Main Stream", "#Pop"),
            "transition_latin.mp3": ("Transition", "#Party", "Latin", "#Party, #Latin"),
            "transition_hiphop.mp3": ("Transition", "#EastCoast", "Hip Hop", "#EastCoast, #HipHop"),
            "latinhouse_party.mp3": ("Latin House", "#Party, #Latin", "", "#Party, #Latin"),
            "latintrap_party_latin.mp3": ("Latin Trap", "#Party, #Latin", "", "#Party, #Latin"),
            "guaracha_party.mp3": ("Guaracha", "#Party", "", "#Party"),
            "moombahton_empty.mp3": ("Moombahton", "", "", ""),
            "chacha_party_latin.mp3": ("Chacha", "#Party, #Latin", "", "#Party, #Latin"),
            "world_empty.mp3": ("World", "", "", ""),
            "latin_afro_party.mp3": ("Latin Afro", "#Party", "", "#Party"),
            "soca_party.mp3": ("Soca", "#Party", "", "#Party"),
            "spanish_reggae_party.mp3": ("Spanish Reggae", "#Party", "", "#Party"),
            "dancehall_empty.mp3": ("Dancehall", "", "", ""),
            "reggae_party.mp3": ("Reggae", "#Party", "", "#Party"),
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

    def test_main_cached_regular_dembow_is_not_altered(self):
        """キャッシュ済みの通常 Dembow（#Party, #Latin）はそのまま（#Latin を先頭に移動しない、Gemini は呼ばない）。"""
        # （2026-12-29 ユーザー訂正：#Latin 先頭は Transition で元ジャンルが6ジャンルの曲限定）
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
            self.assertEqual(by_name["cached_dembow.mp3"]["Grouping"], "#Party, #Latin")


class LatinSixGenresFirstTests(unittest.TestCase):
    """Transition で元ジャンルがラテン6ジャンル（Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia）の曲は #Latin を最初に入れる。

    2026-12-29 ユーザー指定「Dembowは#Latin を最初に入れて」→「Reggaeton salsa bachata merengue cumbia も同じ仕様にしてね」→
    同日ユーザー訂正「Transitionジャンルの曲限定で、原曲がこの６つのラテンジャンルに入るものは、#Latin をグループ欄に入れる、ということです」。
    通常の Dembow / Reggaeton / Salsa / Bachata / Merengue / Cumbia の曲（Transition ではない）には付けない。
    """

    SIX = ("Dembow", "Reggaeton", "Salsa", "Bachata", "Merengue", "Cumbia")

    # --- 定数・判定ヘルパー ---
    def test_six_genres_constant_and_matching(self):
        self.assertEqual(set(dj.LATIN_FIRST_GENRES), set(self.SIX))
        for g in self.SIX:
            with self.subTest(g=g):
                self.assertTrue(dj.is_latin_first_genre(g))
                # 通常曲（genre がそのもの）は対象外。Transition で元ジャンルが6ジャンルのときだけ対象
                self.assertFalse(dj.is_latin_first_track(g))
                self.assertTrue(dj.is_latin_first_track("Transition", g))
                self.assertTrue(dj.is_latin_first_track("transition", g))
        self.assertFalse(dj.is_latin_first_track("Transition", "Hip Hop"))
        self.assertFalse(dj.is_latin_first_track("Transition", ""))
        self.assertFalse(dj.is_latin_first_track("Transition"))
        for other in (
            "Latin", "Latin House", "Latin Trap", "Latin Afro", "Guaracha", "Moombahton",
            "Chacha", "Soca", "World", "Hip Hop", "House", "R & B", "EDM", "Main Stream",
            "Reggae", "Dancehall", "Spanish Reggae", "Afrobeats", "Transition", "", None,
            "Dembowish", "Dembow Remix", "Salsa Remix", "Cumbia House", "Reggaetonish",
        ):
            with self.subTest(other=other):
                self.assertFalse(dj.is_latin_first_genre(other))

    def test_has_latin_first_genre_tag(self):
        for genre in self.SIX:
            with self.subTest(genre=genre):
                self.assertTrue(dj.has_latin_first_genre_tag("#Party, #" + genre))
                self.assertTrue(dj.has_latin_first_genre_tag("#" + genre.lower()))
        for grouping in ("#Latin", "#LatinPop", "#LatinHouse", "#LatinTrap", "#Party", "", None):
            with self.subTest(grouping=grouping):
                self.assertFalse(dj.has_latin_first_genre_tag(grouping))

    # --- ensure_latin_first() 単体 ---
    def test_each_six_genre_regular_tracks_are_not_altered(self):
        """通常の6ジャンル曲（Transition ではない）は grouping を一切変えない。"""
        for genre in self.SIX:
            for grouping in (
                "", "   ", None,
                "#Party, #Latin", "#Party, #latin", "#Party, #LATIN", "#Latin", "#Latin, #Latin",
                "#Party, #Latin, #Club, #Latin", "#Club", "#Club, #Party", "#Club, #Club, #Party",
                "#LatinPop, #Party", "#LatinHouse, #LatinTrap", "#Party, #" + genre,
            ):
                with self.subTest(genre=genre, grouping=grouping):
                    self.assertEqual(dj.ensure_latin_first(grouping, genre), grouping or "")

    def test_each_six_genre_transition_moves_existing_latin_to_front_without_duplicating(self):
        for genre in self.SIX:
            with self.subTest(genre=genre):
                self.assertEqual(dj.ensure_latin_first("#Party, #Latin", "Transition", genre), "#Latin, #Party")
                self.assertEqual(dj.ensure_latin_first("#Party, #latin", "Transition", genre), "#Latin, #Party")
                self.assertEqual(dj.ensure_latin_first("#Party, #LATIN", "Transition", genre), "#Latin, #Party")
                self.assertEqual(dj.ensure_latin_first("#Latin", "Transition", genre), "#Latin")
                self.assertEqual(dj.ensure_latin_first("#Latin, #Latin", "Transition", genre), "#Latin")
                self.assertEqual(
                    dj.ensure_latin_first("#Party, #Latin, #Club, #Latin", "Transition", genre),
                    "#Latin, #Party, #Club",
                )

    def test_each_six_genre_transition_prepends_latin_to_existing_tags(self):
        for genre in self.SIX:
            with self.subTest(genre=genre):
                self.assertEqual(dj.ensure_latin_first("#Club", "Transition", genre), "#Latin, #Club")
                self.assertEqual(
                    dj.ensure_latin_first("#Club, #Party", "Transition", genre), "#Latin, #Club, #Party"
                )
                self.assertEqual(
                    dj.ensure_latin_first("#Club, #Club, #Party", "Transition", genre), "#Latin, #Club, #Party"
                )

    def test_each_six_genre_case_spacing_and_accent_variants(self):
        variants = {
            "Dembow": ("Dembow", "dembow", " DEMBOW ", "#Dembow", "#dembow"),
            "Reggaeton": ("Reggaeton", "reggaeton", " REGGAETON ", "#Reggaeton", "Reggaetón", "reggaetón"),
            "Salsa": ("Salsa", "salsa", " SALSA ", "#Salsa", "#salsa"),
            "Bachata": ("Bachata", "bachata", " BACHATA ", "#Bachata"),
            "Merengue": ("Merengue", "merengue", " MERENGUE ", "#Merengue"),
            "Cumbia": ("Cumbia", "cumbia", " CUMBIA ", "#Cumbia"),
        }
        for genre, values in variants.items():
            for value in values:
                with self.subTest(genre=genre, value=value):
                    # Transition の元ジャンル表記ゆれとしては対象
                    self.assertEqual(dj.ensure_latin_first("#Club", "Transition", value), "#Latin, #Club")
                    # 通常曲の genre としては対象外
                    self.assertEqual(dj.ensure_latin_first("#Club", value), "#Club")

    def test_other_latin_prefixed_tags_are_not_treated_as_latin(self):
        for genre in self.SIX:
            with self.subTest(genre=genre):
                self.assertEqual(
                    dj.ensure_latin_first("#LatinPop, #Party", "Transition", genre),
                    "#Latin, #LatinPop, #Party",
                )
                self.assertEqual(
                    dj.ensure_latin_first("#LatinHouse, #LatinTrap", "Transition", genre),
                    "#Latin, #LatinHouse, #LatinTrap",
                )

    def test_transition_with_six_original_genres(self):
        for genre in self.SIX:
            tag = dj.format_transition_genre_tag(genre)
            with self.subTest(genre=genre):
                self.assertEqual(dj.ensure_latin_first("", "Transition", genre), "#Latin")
                self.assertEqual(dj.ensure_latin_first("#Party", "Transition", genre), "#Latin, #Party")
                self.assertEqual(
                    dj.ensure_latin_first("#Party, " + tag, "Transition", genre),
                    "#Latin, #Party, " + tag,
                )
                self.assertEqual(
                    dj.ensure_latin_first("#Party, #Latin, " + tag, "Transition", genre),
                    "#Latin, #Party, " + tag,
                )
                self.assertEqual(dj.ensure_latin_first("", "transition", genre), "#Latin")

    def test_transition_trans_genre_case_and_spacing_variants(self):
        for raw in ("Reggaeton", "reggaeton", "#Reggaeton", " REGGAETON ", "Reggaetón"):
            with self.subTest(raw=raw):
                self.assertEqual(dj.ensure_latin_first("#Club", "Transition", raw), "#Latin, #Club")
        for raw in ("salsa", "#Salsa", "bachata", "merengue", "cumbia", "dembow"):
            with self.subTest(raw=raw):
                self.assertEqual(dj.ensure_latin_first("#Club", "Transition", raw), "#Latin, #Club")

    def test_transition_existing_grouping_tag_triggers_latin_first(self):
        for genre in self.SIX:
            tag = "#" + genre
            with self.subTest(genre=genre):
                self.assertEqual(dj.ensure_latin_first("#Club, " + tag, "Transition", ""), "#Latin, #Club, " + tag)
                self.assertEqual(dj.ensure_latin_first(tag, "Transition", ""), "#Latin, " + tag)
                self.assertEqual(
                    dj.ensure_latin_first("#Party, #Latin, " + tag, "Transition", ""),
                    "#Latin, #Party, " + tag,
                )

    def test_salsa_country_tag_and_latinpop_rules_stay_intact(self):
        # 通常の Salsa には #Latin を付けない（2026-12-29 ユーザー訂正: Transition 限定）
        self.assertEqual(dj.ensure_latin_first("[COL🇨🇴], Romantica", "Salsa"), "[COL🇨🇴], Romantica")
        self.assertEqual(dj.ensure_latin_first("[PR🇵🇷], Dura, #Latin", "Salsa"), "[PR🇵🇷], Dura, #Latin")
        # Transition で元ジャンルが Salsa なら、国タグは #Latin の後ろに残る
        self.assertEqual(
            dj.ensure_latin_first("[COL🇨🇴], Romantica", "Transition", "Salsa"),
            "#Latin, [COL🇨🇴], Romantica",
        )
        self.assertEqual(
            dj.ensure_latin_first("[PR🇵🇷], Dura, #Latin", "Transition", "Salsa"),
            "#Latin, [PR🇵🇷], Dura",
        )
        # #LatinPop は #Latin とみなさず、除去もラテン6ジャンルの後処理とは別ルールのまま
        self.assertEqual(dj.strip_latinpop_tag("#LatinPop, [PR🇵🇷], Dura"), "[PR🇵🇷], Dura")
        self.assertEqual(
            dj.ensure_latin_first("#LatinPop, [PR🇵🇷], Dura", "Transition", "Bachata"),
            "#Latin, #LatinPop, [PR🇵🇷], Dura",
        )
        # 国タグ補正（apply_salsa_country_override）のあとでも、通常 Salsa はそのまま／Transition は #Latin が先頭
        overridden = dj.apply_salsa_country_override("[PER🇵🇪], Romantica", "Orquesta Salas")
        self.assertEqual(overridden, "[COL🇨🇴], Romantica")
        self.assertEqual(dj.ensure_latin_first(overridden, "Salsa"), "[COL🇨🇴], Romantica")
        self.assertEqual(
            dj.ensure_latin_first(overridden, "Transition", "Salsa"), "#Latin, [COL🇨🇴], Romantica"
        )
        inserted = dj.apply_salsa_country_override("", "Orquesta Salas")
        self.assertEqual(inserted, "[COL🇨🇴]")
        self.assertEqual(dj.ensure_latin_first(inserted, "Salsa"), "[COL🇨🇴]")
        # #LatinPop 除去（strip_latinpop_tag）のあと
        stripped = dj.strip_latinpop_tag("#LatinPop, #Sensual")
        self.assertEqual(dj.ensure_latin_first(stripped, "Bachata"), "#Sensual")
        self.assertEqual(dj.ensure_latin_first(stripped, "Transition", "Bachata"), "#Latin, #Sensual")
        # #SNSTrend が末尾に付いても、Transition なら #Latin が先頭のまま／通常 Bachata はそのまま
        with_trend = dj.ensure_snstrend_tag("#Sensual")
        self.assertEqual(
            dj.ensure_latin_first(with_trend, "Transition", "Bachata"), "#Latin, #Sensual, #SNSTrend"
        )
        self.assertEqual(dj.ensure_latin_first(with_trend, "Bachata"), "#Sensual, #SNSTrend")

    def test_non_target_genres_and_transitions_are_not_altered(self):
        cases = (
            ("#Party, #Latin", "Hip Hop", ""),
            ("", "House", ""),
            ("#Party, #Latin", "R & B", ""),
            ("#Party, #Latin", "EDM", ""),
            ("#Party, #Latin", "Main Stream", ""),
            ("#Party, #Latin", "Latin House", ""),
            ("#Party, #Latin", "Latin Trap", ""),
            ("#Party, #Latin", "Latin Afro", ""),
            ("#Party, #Latin", "Guaracha", ""),
            ("#Party, #Latin", "Moombahton", ""),
            ("#Party, #Latin", "Chacha", ""),
            ("#Party, #Latin", "Soca", ""),
            ("#Party, #Latin", "World", ""),
            ("#Party, #Latin", "Reggae", ""),
            ("#Party, #Latin", "Dancehall", ""),
            ("#Party, #Latin", "Spanish Reggae", ""),
            ("#Party, #Latin", "Afrobeats", ""),
            ("#Party, #Latin", "Latin", ""),
            ("#Party, #Latin", "Reggaetonish", ""),
            ("#Party, #Latin", "Salsa Remix", ""),
            ("#Party, #Latin", "Cumbia House", ""),
            ("#Party", "Transition", "Hip Hop"),
            ("#Party", "Transition", "Main Stream"),
            ("#Party, #Latin", "Transition", "Latin"),
            ("#Party", "Transition", "Latin House"),
            ("#Party", "Transition", "Latin Trap"),
            ("#Party", "Transition", "Guaracha"),
            ("#Party", "Transition", "Moombahton"),
            ("#HipHop", "Transition", ""),
            ("", "Transition", ""),
        )
        for grouping, genre, trans_genre in cases:
            with self.subTest(grouping=grouping, genre=genre, trans_genre=trans_genre):
                self.assertEqual(dj.ensure_latin_first(grouping, genre, trans_genre), grouping)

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

    def test_main_six_regular_genres_do_not_get_latin_first(self):
        """通常の6ジャンル曲（Transition ではない）は #Latin を付けない・動かさない（国タグ補正・#LatinPop 除去は従来どおり）。"""
        # name: (genre, meta grouping, AI grouping, expected grouping)
        cases = {
            "reggaeton_empty.mp3": ("Reggaeton", "", "", ""),
            "reggaeton_latin_later.mp3": ("Reggaeton", "#Party, #Latin", "", "#Party, #Latin"),
            "salsa_country.mp3": ("Salsa", "", "[COL🇨🇴], Romantica", "[COL🇨🇴], Romantica"),
            "salsa_latinpop_removed.mp3": ("Salsa", "#LatinPop, [PR🇵🇷]", "#LatinPop, Dura", "[PR🇵🇷], Dura"),
            "bachata_sensual.mp3": ("Bachata", "", "#Sensual, #LatinPop, #latin", "#Sensual, #latin"),
            "merengue_empty.mp3": ("Merengue", "", "", ""),
            "cumbia_party.mp3": ("Cumbia", "#Party", "#Latin, #DancePop", "#Party, #Latin, #DancePop"),
            "dembow_empty.mp3": ("Dembow", "", "", ""),
        }
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "six_regular"
            folder.mkdir()
            overrides = {}
            for i, (name, spec) in enumerate(cases.items()):
                (folder / name).write_bytes(b"audio-" + name.encode())
                overrides[name] = {
                    "title": "Song %d" % i, "artist": "Some Artist", "grouping": spec[1],
                }
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [
                    make_ai_result(items_i, cases[items_i["filename"]][0],
                                   grouping=cases[items_i["filename"]][2])
                    for items_i in items
                ]

            by_name, out = self._run_main(folder, cache_path, overrides, fake_call)
            for name, spec in cases.items():
                with self.subTest(name=name):
                    self.assertEqual(by_name[name]["Genre"], spec[0])
                    self.assertEqual(by_name[name]["Grouping"], spec[3])
                    self.assertFalse(by_name[name]["Grouping"].startswith("#Latin"), name)
                    if spec[0] in ("Salsa", "Bachata", "Merengue", "Cumbia"):
                        self.assertNotIn("#LatinPop", by_name[name]["Grouping"])

    def test_main_six_genre_transitions_get_latin_first(self):
        """Transition で元ジャンルが6ジャンルのいずれか → #Latin が先頭に来る（補完経路すべて）。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "six_transition"
            folder.mkdir()
            specs = {}  # name -> (meta overrides, ai transition_genre, expected grouping)
            for i, genre in enumerate(self.SIX):
                tag = dj.format_transition_genre_tag(genre)
                # (1) Gemini が transition_genre を返す ＋ 既存タグに #Latin が後ろにある
                specs["t_gemini_%d.mp3" % i] = (
                    {"title": "Song G%d (Transition)" % i, "artist": "Some Act", "genre": "Transition",
                     "grouping": "#Party, #Latin"},
                    genre,
                    "#Latin, #Party, " + tag,
                )
                # (2) 曲名のジャンル語から補完（transition_genre は空）
                specs["t_title_%d.mp3" % i] = (
                    {"title": "%s Transition" % genre, "artist": "Some Act", "genre": "Transition",
                     "grouping": ""},
                    "",
                    "#Latin, " + tag,
                )
                # (3) 元ファイルの genre タグから補完
                specs["t_meta_%d.mp3" % i] = (
                    {"title": "Song M%d (Transition)" % i, "artist": "Some Act", "genre": genre,
                     "grouping": ""},
                    "",
                    "#Latin, " + tag,
                )
                # (4) grouping にすでに元ジャンルの #タグがある（trans_genre も曲名ヒントも無し）
                specs["t_tag_%d.mp3" % i] = (
                    {"title": "Song T%d (Transition)" % i, "artist": "Some Act", "genre": "Transition",
                     "grouping": "#Party, " + tag},
                    "",
                    "#Latin, #Party, " + tag,
                )
                # (5) #Latin が後ろにある Transition（元ジャンルは Gemini）
                specs["t_latin_later_%d.mp3" % i] = (
                    {"title": "Song L%d (Transition)" % i, "artist": "Some Act", "genre": "Transition",
                     "grouping": "#Party, #latin"},
                    genre,
                    "#Latin, #Party, " + tag,
                )
            for name in specs:
                (folder / name).write_bytes(b"audio-" + name.encode())
            cache_path = Path(td) / ".dj_tagger_cache.json"
            overrides = {name: spec[0] for name, spec in specs.items()}

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                res = []
                for it in items:
                    trans = specs[it["filename"]][1]
                    res.append(make_ai_result(it, "Transition", grouping="", comment="", transition_genre=trans))
                return res

            by_name, out = self._run_main(folder, cache_path, overrides, fake_call)
            for name, spec in specs.items():
                with self.subTest(name=name):
                    self.assertEqual(by_name[name]["Genre"], "Transition")
                    self.assertEqual(by_name[name]["Grouping"], spec[2])
                    self.assertNotIn("#Transition", by_name[name]["Grouping"])

    def test_main_non_target_genres_and_transitions_are_not_altered(self):
        """6ジャンル以外（Hip Hop / House / R & B / EDM / Main Stream / Latin House 等）には触らない。"""
        # name: (AI genre, meta grouping, ai transition_genre, expected grouping)
        specs = {
            "hiphop.mp3": ("Hip Hop", "#EastCoast, #Party", "", "#EastCoast, #Party"),
            "house.mp3": ("House", "", "", ""),
            "rnb.mp3": ("R & B", "#Party, #Latin", "", "#Party, #Latin"),
            "edm.mp3": ("EDM", "#Party, #Latin", "", "#Party, #Latin"),
            "mainstream.mp3": ("Main Stream", "#LatinPop, #Pop", "", "#LatinPop, #Pop"),
            "latinhouse.mp3": ("Latin House", "#Party, #Latin", "", "#Party, #Latin"),
            "latintrap.mp3": ("Latin Trap", "#Party, #Latin", "", "#Party, #Latin"),
            "guaracha.mp3": ("Guaracha", "#Party", "", "#Party"),
            "moombahton.mp3": ("Moombahton", "#Party, #Latin", "", "#Party, #Latin"),
            "chacha.mp3": ("Chacha", "", "", ""),
            "world.mp3": ("World", "#Party, #Latin", "", "#Party, #Latin"),
            "t_hiphop.mp3": ("Transition", "#Party, #Latin", "Hip Hop", "#Party, #Latin, #HipHop"),
            "t_mainstream.mp3": ("Transition", "", "Main Stream", "#Pop"),
            "t_latin.mp3": ("Transition", "#Party", "Latin", "#Party, #Latin"),
            "t_latinhouse.mp3": ("Transition", "#Party", "Latin House", "#Party, #LatinHouse"),
        }
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "six_non_target"
            folder.mkdir()
            overrides = {}
            for i, (name, spec) in enumerate(specs.items()):
                (folder / name).write_bytes(b"audio-" + name.encode())
                overrides[name] = {
                    "title": "Song %d" % i, "artist": "Some Artist", "grouping": spec[1],
                }
                if spec[0] == "Transition":
                    overrides[name]["genre"] = "Transition"
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                res = []
                for it in items:
                    genre, _meta_group, trans, _expected = specs[it["filename"]]
                    res.append(make_ai_result(it, genre, grouping="", comment="", transition_genre=trans))
                return res

            by_name, out = self._run_main(folder, cache_path, overrides, fake_call)
            for name, spec in specs.items():
                with self.subTest(name=name):
                    self.assertEqual(by_name[name]["Genre"], spec[0])
                    self.assertEqual(by_name[name]["Grouping"], spec[3])

    def test_main_salsa_artist_country_override_keeps_country_without_latin(self):
        """Orquesta Salas の通常 Salsa は国タグ補正だけ（#Latin は付けない：Transition 限定の2026-12-29 ユーザー訂正）。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "salsa_override"
            folder.mkdir()
            name = "orquesta.mp3"
            (folder / name).write_bytes(b"audio-salsa")
            cache_path = Path(td) / ".dj_tagger_cache.json"

            def fake_call(api_key, model, system_prompt, items, audio_clips=None,
                          scheduler=None, timeout=None, deadline=None):
                return [make_ai_result(it, "Salsa", grouping="[PER🇵🇪], Romantica")
                        for it in items]

            by_name, out = self._run_main(
                folder, cache_path,
                {name: {"title": "Song", "artist": "Orquesta Salas"}},
                fake_call,
            )
            self.assertEqual(by_name[name]["Genre"], "Salsa")
            self.assertEqual(by_name[name]["Grouping"], "[COL🇨🇴], Romantica")
            self.assertNotIn("[PER🇵🇪]", by_name[name]["Grouping"])

    def test_main_cached_regular_reggaeton_is_not_altered(self):
        """キャッシュ済みの通常 Reggaeton（#Party, #Latin）はそのまま（#Latin を先頭に移動しない、Gemini は呼ばない）。"""
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td) / "cached_reggaeton"
            folder.mkdir()
            target = folder / "cached_reggaeton.mp3"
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
                                    "title": "Reggaeton Song",
                                    "artist_en": "Some Artist",
                                    "album_artist_en": "",
                                    "genre": "Reggaeton",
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
                folder, cache_path, {target.name: {"title": "Reggaeton Song"}},
                fail_if_called, extra_args=[],
            )
            self.assertIn("キャッシュから読込", out)
            self.assertEqual(by_name[target.name]["Genre"], "Reggaeton")
            self.assertEqual(by_name[target.name]["Grouping"], "#Party, #Latin")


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
