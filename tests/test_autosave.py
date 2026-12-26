# -*- coding: utf-8 -*-
"""Offline tests for mapping packs onto videos."""
import pytest

from core.autosave import (fanout_names, lang_tag, playback_candidates, rename_map, variant_rank,
                           writable)


def test_rename_map_fansub_pack_onto_dash_numbered_videos():
    subs = [f"[U2-Rip] キャッツ・アイ 第{n:02d}話「x」(BDrip 1440x1080 H264 FLAC).srt"
            for n in (1, 2, 3)]
    videos = [f"[LoreLoli] Cat's Eye - {n:02d} [BDRip 1440x1080 x264 Hi10P FLAC]"
              for n in (1, 2, 3)] \
        + ["[LoreLoli] Cat's Eye 2nd Season - 37 [BDRip 1440x1080 x264 Hi10P FLAC]"]
    mapping = rename_map(subs, videos[2], videos)
    assert mapping == dict(zip(subs, videos[:3]))
    assert playback_candidates(mapping, videos[2]) == [subs[2]]
    del mapping[subs[2]]
    assert sorted(fanout_names(mapping, subs[2])) == subs[:2]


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
    others = {name: mapping[name] for name in subs if "E02" not in name}
    out = fanout_names(others, "t.S01E02.chs&eng.srt")
    # one file per remaining episode: the picked variant, else the best one
    assert sorted(out) == ["t.S01E01.chs&eng.srt", "t.S01E03.chs.srt"]


def test_bilingual_markers():
    for name in ("X.chs&eng.ass", "X.cht+eng.ass", "X.chs.eng.srt", "X.eng&chs.srt",
                 "X.简英.srt", "X.繁英.ass", "X.中英双语.srt", "X.简体&英文.srt",
                 "X.简体中文&英文.srt", "X.中文&英文.srt"):
        assert not variant_rank(name)[1], name
    for name in ("X.chs.ass", "X.eng.srt", "X.England.chs.srt", "X.简体.srt"):
        assert variant_rank(name)[1], name


def test_lang_tag_composites():
    assert lang_tag("X.chs&eng.ass") == "chs&eng"
    assert lang_tag("X.cht+eng.ass") == "cht&eng"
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
    assert rename_map(subs, "Show.S01E05", videos) == {
        "E05.ass": "Show.S01E05", "E06.ass": "Show.S01E06"}
    # it may be season 1, or count through all seasons
    assert rename_map(subs, "Show.S02E05", videos) == {}
    assert rename_map(subs, "Show - 05", ["Show - 06"], season=2) == {}
    assert rename_map(subs, "Show.S00E05", videos) == {}


def test_the_season_that_the_site_states_counts_for_a_pack_without_one():
    subs = ["E05.ass", "E06.ass"]
    videos = ["Show.S01E05", "Show.S01E06", "Show.S02E05", "Show.S02E06"]
    assert rename_map(subs, "Show.S02E05", videos, filed=2) == {
        "E05.ass": "Show.S02E05", "E06.ass": "Show.S02E06"}
    assert rename_map(subs, "Show.S02E05", videos, filed=1) == {
        "E05.ass": "Show.S01E05", "E06.ass": "Show.S01E06"}
    assert set(rename_map(subs, "Show - 05", ["Show - 06"], filed=2)) == set(subs)
    # what the files say comes first; specials are numbered differently everywhere
    named = ["S01E05.ass", "S01E06.ass"]
    assert set(rename_map(named, "Show.S02E05", videos, filed=2).values()) == set(videos[:2])
    assert rename_map(subs, "Show.S00E05", videos, filed=0) == {}
    assert rename_map(subs, "Show.S01E05", videos, filed=0) == {}


def test_the_episode_that_kodi_knows_counts_for_a_name_without_one():
    subs, videos = ["S04E02.ass", "S04E03.ass"], ["Box Cutter", "Face Off"]
    assert rename_map(subs, "Face Off", videos, season=4, episode=3) == {subs[1]: "Face Off"}
    assert rename_map(subs[:1], "Face Off", videos, season=4, episode=3) == {}
    # the number in the name is the one that packs of such videos use
    assert rename_map(["31.ass", "03.ass"], "Show - 31", [], season=1, episode=3) == {
        "31.ass": "Show - 31"}
    twins = ["简体.ass", "英文.ass"]
    assert set(rename_map(twins, "Face Off", videos, season=4, episode=3)) == set(twins)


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


def test_single_subtitle_of_another_episode():
    assert rename_map(["t.S01E05.ass"], "Show.S02E05", []) == {}
    assert rename_map(["t.E05.ass"], "Show.S01E06", []) == {}
    assert rename_map(["t.E05.ass"], "Show.S01E05", []) == {"t.E05.ass": "Show.S01E05"}


def test_language_folders():
    subs = ["简体/S01E01.ass", "繁体/S01E01.ass", "简体/S01E02.ass", "繁体/S01E02.ass"]
    mapping = rename_map(subs, "Show.S01E01", ["Show.S01E02"])
    assert mapping[subs[1]] == "Show.S01E01.cht"
    assert playback_candidates(mapping, "Show.S01E01", preferred=("cht",))[0] == subs[1]
    others = {name: mapping[name] for name in subs[2:]}
    assert fanout_names(others, subs[1]) == [subs[3]]


def test_the_playing_video_comes_before_another_copy():
    files = ["S01E01.srt", "S01E02.srt"]
    assert rename_map(files, "Show.S01E01.1080p", ["Show.S01E01.720p"]) == {
        files[0]: "Show.S01E01.1080p"}


def test_twins_of_a_film():
    # an extra of the disc is not the film, and files that nothing tells apart are all kept
    assert set(rename_map(["Film.srt", "Film.OVA.srt"], "Film", [])) == {"Film.srt"}
    assert list(rename_map(["a.srt", "b.srt", "c.srt"], "Film", []).values()) == [
        "Film", "Film.2", "Film.3"]


def test_one_spelling_for_every_language_tag():
    for name, tag in (("[G][Show][05][CHS].ass", "chs"), ("[G][Show][05][BIG5].ass", "cht"),
                      ("X.简英.srt", "chs&eng"), ("X.中英.srt", "双语"), ("X.双语.srt", "双语"),
                      ("X.[JPTC].ass", "cht&jpn"), ("X.srt", "")):
        assert lang_tag(name) == tag, name


def test_names_of_one_show_in_one_or_two_languages():
    files = ["S01E05.srt", "S01E06.srt"]
    for playing, other in (("老友记.Friends.S01E05", "Friends.S01E06"),
                           ("The.Office.US.S01E05", "The.Office.S01E06")):
        assert rename_map(files, playing, [other]) == dict(zip(files, (playing, other)))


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
