# -*- coding: utf-8 -*-
"""Offline tests for mapping packs onto videos."""
import pytest

from core.autosave import (BILINGUAL_RE, fanout_names, lang_tag, playback_candidates,
                           rename_map, writable)
from core.matcher import episode_marker


def test_episode_marker_variants():
    assert episode_marker("Show.S02E05.720p") == (2, 5)
    assert episode_marker("Show.S02.E05.720p") == (2, 5)  # dot-separated form
    assert episode_marker("第12集") == (None, 12)
    assert episode_marker("someone.EP3.x264") == (None, 3)
    assert episode_marker("Show.S00E05.Special") == (0, 5)
    assert episode_marker("某剧.第二季.第05集") == (2, 5)
    assert episode_marker("Movie.2010.1080p") == (None, None)
    assert episode_marker("[LoreLoli] Cat's Eye - 03 [BDRip 1440x1080 x264]") == (None, 3)
    assert episode_marker("[sam] Chainsaw Man - 03v2 [BD 1080p FLAC] [0E05A166]") == (None, 3)
    assert episode_marker("[sam] Chainsaw Man - 03V2 [BD]") == (None, 3)
    assert episode_marker("show.s02e05") == episode_marker("Show.Ep05.S02E05") == (2, 5)
    assert episode_marker("Show.S02EP05") == (2, 5)
    assert episode_marker("Neon Genesis Evangelion - 01 - 1080p Hi10p [462728C9]") == (None, 1)
    assert episode_marker("[Group] Title - 12.chs.ass") == (None, 12)
    for name in ("Movie.2010.DTS-HD.MA.5.1-Group", "Movie (2010) - 1080p",
                 "Movie (2010) DTS - 5.1", "Movie - 2019 [1080p]"):
        assert episode_marker(name) == (None, None), name


def test_rename_map_fansub_pack_onto_dash_numbered_videos():
    subs = [f"[U2-Rip] キャッツ・アイ 第{n:02d}話「x」(BDrip 1440x1080 H264 FLAC).srt"
            for n in (1, 2, 3)]
    videos = [f"[LoreLoli] Cat's Eye - {n:02d} [BDRip 1440x1080 x264 Hi10P FLAC]"
              for n in (1, 2, 3)] \
        + ["[LoreLoli] Cat's Eye 2nd Season - 37 [BDRip 1440x1080 x264 Hi10P FLAC]"]
    mapping = rename_map(subs, videos[2], videos)
    assert mapping == dict(zip(subs, videos[:3]))
    assert playback_candidates(mapping, videos[2]) == [subs[2]]
    assert sorted(fanout_names(mapping, subs[2], video_stem=videos[2])) == subs[:2]


def test_rename_map_single_subtitle():
    assert rename_map(["pack.ass"], "Movie.2010", ["other.mkv"]) == {"pack.ass": "Movie.2010"}
    # a language tag survives even a single rename, so a later twin download
    # cannot overwrite this file
    assert rename_map(["pack.chs.ass"], "Movie.2010", []) == {"pack.chs.ass": "Movie.2010.chs"}


def test_rename_map_pack_matches_sibling_episodes():
    subs = ["Show.S01E01.chs.ass", "Show.S01E02.chs.ass", "Show.S01E03.chs.ass"]
    siblings = ["Show.S01E01.720p", "Show.S01E02.720p", "Show.S01E03.720p", "notes.txt"]
    mapping = rename_map(subs, "Show.S01E02.720p", siblings)
    assert mapping == {
        "Show.S01E01.chs.ass": "Show.S01E01.720p.chs",
        "Show.S01E02.chs.ass": "Show.S01E02.720p.chs",
        "Show.S01E03.chs.ass": "Show.S01E03.720p.chs",
    }


def test_rename_map_twins_keep_language_tags():
    subs = ["Show.S01E02.chs.ass", "Show.S01E02.cht.ass"]
    assert rename_map(subs, "Show.S01E02.720p", []) == {
        "Show.S01E02.chs.ass": "Show.S01E02.720p.chs",
        "Show.S01E02.cht.ass": "Show.S01E02.720p.cht",
    }


def test_rename_map_unmarked_pack_entry_skipped():
    mapping = rename_map(["readme.txt.srt", "Show.S01E02.chs.ass"],
                         "Show.S01E02.720p", [])
    assert mapping == {"Show.S01E02.chs.ass": "Show.S01E02.720p.chs"}


def test_rename_map_season_disambiguation():
    subs = ["t.S01E05.ass", "t.S02E05.ass"]
    siblings = ["Show.S01E05.mkv", "Show.S02E05.mkv"]
    mapping = rename_map(subs, "Show.S02E05.mkv", siblings, season=2)
    assert mapping["t.S01E05.ass"] == "Show.S01E05.mkv"
    assert mapping["t.S02E05.ass"] == "Show.S02E05.mkv"
    # specials (season 0) stay distinct from the playing season
    mapping = rename_map(["t.S00E05.ass", "t.S01E05.ass"], "Show.S01E05",
                         ["Show.S00E05", "Show.S01E05"], season=1)
    assert mapping == {"t.S00E05.ass": "Show.S00E05", "t.S01E05.ass": "Show.S01E05"}


def test_rename_map_movie_twins():
    subs = ["Inception.chs.srt", "Inception.cht.srt"]
    assert rename_map(subs, "Inception.2010", []) == {
        "Inception.chs.srt": "Inception.2010.chs",
        "Inception.cht.srt": "Inception.2010.cht",
    }


def test_playback_candidates_prefers_enabled_language():
    subs = ["Show.S01E02.chs.ass", "Show.S01E02.cht.ass"]
    mapping = rename_map(subs, "Show.S01E02.720p", [])
    assert playback_candidates(mapping, "Show.S01E02.720p")[0] == "Show.S01E02.chs.ass"
    assert playback_candidates(mapping, "Show.S01E02.720p",
                               preferred=("cht",))[0] == "Show.S01E02.cht.ass"


def test_playback_candidates_current_episode_and_no_match():
    subs = ["Show.S01E01.ass", "Show.S01E02.ass", "Show.S01E03.ass"]
    mapping = rename_map(subs, "Show.S01E02.720p", ["Show.S01E01.mkv", "Show.S01E03.mkv"])
    assert playback_candidates(mapping, "Show.S01E02.720p") == ["Show.S01E02.ass"]
    # nothing maps to the playing video -> caller falls back to the picker
    assert playback_candidates({}, "Show.S01E02.720p") == []
    assert playback_candidates(mapping, "Different.Video") == []


def test_playback_candidates_prefer_bilingual_twin():
    # mono file first in the archive: bilingual must still win
    subs = ["Show.S04E01.chs.srt", "Show.S04E01.eng.srt", "Show.S04E01.chs&eng.srt"]
    mapping = rename_map(subs, "Show.S04E01.1080p", [])
    assert playback_candidates(mapping, "Show.S04E01.1080p")[0] == "Show.S04E01.chs&eng.srt"
    # Chinese-styled tags too
    subs = ["Movie.简体.srt", "Movie.简英双语.srt", "Movie.英文.srt"]
    mapping = rename_map(subs, "Movie.2010", [])
    assert playback_candidates(mapping, "Movie.2010")[0] == "Movie.简英双语.srt"
    # no language-code hint at all: a bilingual mark still beats position
    subs = ["Movie.英文.srt", "Movie.中英.srt"]
    mapping = rename_map(subs, "Movie.2010", [])
    assert playback_candidates(mapping, "Movie.2010", preferred=("chs",))[0] == "Movie.中英.srt"


def test_playback_candidates_best_first():
    subs = ["Movie.eng.srt", "Movie.chs.srt", "Movie.chs&eng.srt", "Movie.cht.srt"]
    mapping = rename_map(subs, "Movie.2010", [])
    assert playback_candidates(mapping, "Movie.2010") == [
        "Movie.chs&eng.srt", "Movie.chs.srt", "Movie.cht.srt", "Movie.eng.srt"]
    assert playback_candidates(mapping, "Other.Video") == []


def test_fanout_names_follows_picked_variant():
    subs = ["t.S01E01.chs.srt", "t.S01E01.chs&eng.srt",
            "t.S01E02.chs.srt", "t.S01E02.chs&eng.srt",
            "t.S01E03.chs.srt"]  # E03 lacks the bilingual twin
    siblings = ["Show.S01E01", "Show.S01E03"]
    mapping = rename_map(subs, "Show.S01E02", siblings)
    picked = "t.S01E02.chs&eng.srt"
    out = fanout_names(mapping, picked, video_stem="Show.S01E02")
    # one file per remaining episode: the picked variant, else the best one
    assert sorted(out) == ["t.S01E01.chs&eng.srt", "t.S01E03.chs.srt"]


def test_fanout_names_movie_twins_stay_home():
    subs = ["Movie.chs.srt", "Movie.chs&eng.srt"]
    mapping = rename_map(subs, "Movie.2010", [])
    # everything maps to the playing video: the player stores the pick,
    # nothing is copied out
    assert fanout_names(mapping, "Movie.chs&eng.srt", video_stem="Movie.2010") == []


def test_fanout_names_without_pick():
    subs = ["t.S01E01.srt", "t.S01E03.srt"]
    mapping = rename_map(subs, "Show.S01E02", ["Show.S01E01", "Show.S01E03"])
    # pack misses the playing episode: other episodes still fan out
    assert sorted(fanout_names(mapping, "", video_stem="Show.S01E02")) == subs


def test_bilingual_markers():
    for name in ("X.chs&eng.ass", "X.cht+eng.ass", "X.chs.eng.srt", "X.eng&chs.srt",
                 "X.简英.srt", "X.繁英.ass", "X.中英双语.srt", "X.简体&英文.srt",
                 "X.简体中文&英文.srt", "X.中文&英文.srt"):
        assert BILINGUAL_RE.search(name), name
    for name in ("X.chs.ass", "X.eng.srt", "X.England.chs.srt", "X.简体.srt"):
        assert not BILINGUAL_RE.search(name), name


def test_lang_tag_composites():
    assert lang_tag("X.chs&eng.ass") == "chs&eng"
    assert lang_tag("X.cht+eng.ass") == "cht+eng"
    assert lang_tag("X.chs.ass") == "chs"


def test_rename_map_composite_tag_distinct():
    subs = ["S.S01E02.chs&eng.ass", "S.S01E02.chs.ass"]
    mapping = rename_map(subs, "Show.S01E02", [])
    assert set(mapping.values()) == {"Show.S01E02.chs&eng", "Show.S01E02.chs"}


# ---- seasons, specials, several episodes ----

def test_pack_of_several_seasons_never_crosses():
    subs = ["t.S01E05.ass", "t.S02E05.ass", "t.E05.ass"]
    # only season 2 is in the folder; the file without a season stays out
    assert rename_map(subs, "Show.S02E05", ["Show.S02E06"]) == {"t.S02E05.ass": "Show.S02E05"}
    # the season Kodi knows counts when the video's name has none
    assert rename_map(subs, "Show - 05", [], season=1) == {"t.S01E05.ass": "Show - 05"}
    # nobody knows the season: ask
    assert rename_map(subs, "Show - 05", []) == {}


def test_pack_of_another_season_maps_nothing():
    subs = ["t.S01E05.ass", "t.S01E06.ass"]
    assert rename_map(subs, "Show.S02E05", ["Show.S02E06"]) == {}
    assert rename_map(subs, "Show - 05", ["Show - 06"], season=2) == {}
    # without any known season the only one in the pack is taken
    assert rename_map(subs, "Show - 05", []) == {"t.S01E05.ass": "Show - 05"}


@pytest.mark.parametrize("one, two", [("Season 1", "Season 2"), ("S01", "S02"),
                                      ("第一季", "第二季"),
                                      ("Show 1st Season", "Show 2nd Season")])
def test_season_comes_from_the_folder(one, two):
    subs = [f"{one}/05.E05.ass", f"{two}/05.E05.ass"]
    assert rename_map(subs, "Show.S02E05", ["Show.S01E05"]) == {
        subs[0]: "Show.S01E05", subs[1]: "Show.S02E05"}


def test_seasonless_pack_follows_the_playing_season():
    subs = ["E05.ass", "E06.ass"]
    videos = ["Show.S01E05", "Show.S01E06", "Show.S02E05", "Show.S02E06"]
    assert rename_map(subs, "Show.S02E05", videos) == {
        "E05.ass": "Show.S02E05", "E06.ass": "Show.S02E06"}
    assert rename_map(subs, "Show.S00E05", videos) == {}


def test_two_equal_videos_are_left_out():
    subs = ["E05.ass", "E06.ass"]
    assert rename_map(subs, "Show - 05", ["Show - 06 [720p]", "Show - 06 [1080p]"]) == {
        "E05.ass": "Show - 05"}


@pytest.mark.parametrize("special", ["[G] Show OVA - 05.ass", "[G] Show SP - 05.ass", "SP/E05.ass",
                                     "Specials/E05.ass", "番外 第05集.ass", "Show.S00E05.ass",
                                     "[G][Show][NCOP][05].ass", "Show Special - 05.ass"])
def test_special_files_never_map_to_a_regular_episode(special):
    assert rename_map([special, "E06.ass"], "Show.S01E05", ["Show.S01E06"]).get(special) is None
    assert rename_map([special], "Show.S01E05", []) == {}


def test_regular_files_never_map_to_a_special_video():
    assert rename_map(["E05.ass", "E06.ass"], "[G] Show OVA - 05", []) == {}
    assert rename_map(["E05.ass"], "[G] Show OVA - 05", []) == {}
    assert rename_map(["pack.ass"], "[G] Show OVA - 05", []) == {"pack.ass": "[G] Show OVA - 05"}


def test_special_as_a_title_word():
    subs = ["Special.Ops.S01E05.ass", "Special.Ops.S01E06.ass"]
    assert rename_map(subs, "Lioness.S01E05", []) == {subs[0]: "Lioness.S01E05"}


@pytest.mark.parametrize("name", ["t.S01E01-E02.ass", "t.S01E01E02.ass", "t.S01E01-02.ass",
                                  "t.S01E01-S01E02.ass", "第01-02集.ass", "t.S01E01-E02v2.ass"])
def test_file_of_several_episodes(name):
    # left for the manual pick, except for a video of the same episodes
    subs = [name, "t.S01E03.ass"]
    assert rename_map(subs, "Show.S01E01", ["Show.S01E02", "Show.S01E03"]) == {
        "t.S01E03.ass": "Show.S01E03"}
    assert rename_map(subs, "Show.S01E01-E02", [])[name] == "Show.S01E01-E02"
    # alone, it fits every episode it covers
    assert rename_map([name], "Show.S01E02", []) == {name: "Show.S01E02"}
    assert rename_map([name], "Show.S01E03", []) == {}


@pytest.mark.parametrize("name", ["t.S01E01-1080p.ass", "t.S01E01-10bit.ass", "t.S01E01-5.1.ass",
                                  "t.Ep01.S01E01.ass"])
def test_release_tags_are_no_episode_range(name):
    assert rename_map([name, "t.S01E02.ass"], "Show.S01E01", []) == {name: "Show.S01E01"}


@pytest.mark.parametrize("folder", ["特典", "番外篇", "番外篇/简体", "Show OVA", "Season 1 Specials",
                                    "SPs", "[Show][OVA][1080p]", "Season 0"])
def test_folders_of_specials(folder):
    subs = ["正片/第05集.ass", f"{folder}/第05集.ass", f"{folder}/第06集.ass"]
    assert rename_map(subs, "Show.S01E05", ["Show.S01E06"]) == {subs[0]: "Show.S01E05"}


@pytest.mark.parametrize("folder", ["[Show][TV+SP]", "Show [01-12+OVA]", "SP.S01",
                                    "Special.Ops.S01"])
def test_folders_that_only_mention_specials(folder):
    subs = [f"{folder}/E05.ass", f"{folder}/E06.ass"]
    assert rename_map(subs, "Show.S01E05", []) == {subs[0]: "Show.S01E05"}


@pytest.mark.parametrize("name", ["庆余年EP%s", "One Piece - 107%s", "Title 第%s集", "SP.S01E0%s"])
def test_every_episode_form_tells_files_apart(name):
    five, six = (name % n for n in (("五", "六") if "第" in name else ("5", "6")))
    assert rename_map([five + ".ass", six + ".ass"], five, [six]) == {
        five + ".ass": five, six + ".ass": six}
    assert rename_map([six + ".ass"], five, []) == {}


def test_long_pack_without_seasons_is_not_the_playing_later_season():
    subs = [f"[G] Show - {n:02}.ass" for n in range(1, 51)]
    assert rename_map(subs, "Show.S02E05", ["Show.S02E06"]) == {}
    assert rename_map(subs[:24], "Show.S02E05", []) == {subs[4]: "Show.S02E05"}
    assert rename_map(subs, "Show.S01E05", []) == {subs[4]: "Show.S01E05"}


def test_single_subtitle_of_another_episode():
    assert rename_map(["t.S01E05.ass"], "Show.S02E05", []) == {}
    assert rename_map(["t.E05.ass"], "Show.S01E06", []) == {}
    assert rename_map(["t.E05.ass"], "Show.S01E05", []) == {"t.E05.ass": "Show.S01E05"}


def test_language_folders():
    subs = ["简体/S01E01.ass", "繁体/S01E01.ass", "简体/S01E02.ass", "繁体/S01E02.ass"]
    mapping = rename_map(subs, "Show.S01E01", ["Show.S01E02"])
    assert mapping[subs[1]] == "Show.S01E01.繁体"
    assert playback_candidates(mapping, "Show.S01E01", preferred=("cht",))[0] == subs[1]
    assert fanout_names(mapping, subs[1], video_stem="Show.S01E01") == [subs[3]]


def test_writable_keeps_existing_files():
    existing = {"Show.S01E01.ass", "Cafe\u0301.srt"}
    assert writable(["show.s01e01.ASS", "Show.S01E02.ass", "Caf\u00e9.srt"], existing) == [
        "Show.S01E02.ass"]


@pytest.mark.parametrize("playing, other, same", [
    ("ShowA.S01E01", "ShowB.S01E02", False),
    ("[G] Foo - 01", "[X] Bar - 02", False),
    ("Battlestar.Galactica.2003.S01E01", "Battlestar.Galactica.1978.S01E02", False),
    ("Show.S01E01.Pilot.1080p.WEB-DL-A", "show S01E02 720p HDTV-B", True),
    ("狂飙.S01E01", "狂飙 第02集", True),
    ("E01", "E02", True)])
def test_a_pack_stays_with_its_show(playing, other, same):
    files = ["S01E01.srt", "S01E02.srt"]
    mapping = rename_map(files, playing, [playing, other], season=1)
    assert mapping[files[0]] == playing and (mapping.get(files[1]) == other) is same


def test_a_vobsub_pair_needs_both_names_free():
    assert writable(["a.sub", "b.sub", "c.srt"], ["A.idx", "c.idx"]) == ["b.sub", "c.srt"]
