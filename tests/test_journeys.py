# -*- coding: utf-8 -*-
"""What a user goes through, from Kodi's call down to the requests to the sites (needs
Kodistubs). Each journey states what is seen and how many requests it costs."""
import os

import pytest

pytest.importorskip("xbmc")  # Kodistubs provides the xbmc modules

from kodi import plugin

from .fake_world import Sub, Work, World, rar, srt, zipped

SITES = ["Zimuku", "ASSRT", "SubHD", "OpenSubtitles"]
SHOW = {"originaltitle": "Breaking Bad", "year": 2008, "uniqueid": {"imdb": "tt0903747"}}


@pytest.fixture
def world(monkeypatch, tmp_path):
    return World(monkeypatch, tmp_path)


def sites(rows):
    """The site of every row, in order."""
    return [row[1:].split("]")[0] for row in rows]


def season(number, *packs):
    title = f"绝命毒师 第{'零一二三四五'[number]}季 Breaking Bad"
    episodes = [Sub(f"{number}{e:02d}", f"Breaking.Bad.S0{number}E{e:02d}.720p.srt", e,
                    srt(f"S0{number}E{e:02d}")) for e in (1, 5, 12, 13)]
    return Work(f"492738{number}", title, 2007 + number, True, episodes + [*packs])


def breaking_bad(world, episode=13, *packs):
    """Episode of season 4 from the library, which all four sites have."""
    world.play(f"tv/Breaking.Bad.S04E{episode}.mkv", show=SHOW, TVShowTitle="绝命毒师",
               Title="Face Off", Season=4, Episode=episode, Year=2011)
    if not world.web.works:
        world.web.works = [season(n, *(packs if n == 4 else ())) for n in (2, 4, 5)]
        for e in (12, 13):
            world.web.assrt_row(e, f"Breaking.Bad.S04E{e}.HDTV")
            world.web.os_row(e, f"Breaking.Bad.S04E{e}.WEB", feature_type="Episode",
                             season_number=4, episode_number=e, parent_imdb_id=903747)


def film(number, title, year, minutes=160, **fields):
    name = f"{title.split()[-1]}.{year}.srt"
    return Work(number, title, year, subs=[Sub(number + "0", name, None, srt(name, minutes))],
                **fields)


INTERSTELLAR = film("1889243", "星际穿越 Interstellar", 2014)


def test_an_episode_of_the_library_and_the_next(world):
    breaking_bad(world)
    rows = world.search()
    assert sites(rows) == SITES and all("S04E13" in row for row in rows)
    assert not world.seen
    assert world.requests == {"zimuku": 2, "assrt": 2, "subhd": 2, "opensubtitles": 1}
    assert world.search() == rows and not world.requests
    breaking_bad(world, 12)
    rows = world.search()
    assert sites(rows) == SITES and all("S04E12" in row for row in rows)
    # the lists of the works were kept, the text searches are made for each episode
    assert world.requests == {"assrt": 2, "opensubtitles": 1} and not world.seen


def test_one_download_after_another(world):
    breaking_bad(world)
    world.search()
    assert "S04E13" in world.download("Zimuku")
    assert world.requests == {"zimuku": 3} and not world.seen
    first = world.loaded
    assert "HDTV" in world.download("ASSRT")
    assert os.path.exists(world.loaded) and not os.path.exists(first)


def test_a_season_pack_in_a_rar(world):
    pack = {f"Breaking.Bad.S04E{e}.chs.srt": srt(f"pack {e}") for e in (11, 12, 13)}
    breaking_bad(world, 13, Sub("499", "Breaking.Bad.S04.BluRay", "pack",
                                rar({**pack, "readme.txt": b"hi", "font.ttf": b"x"})))
    tv = world.root / "tv"
    for e in (11, 12):
        (tv / f"Breaking.Bad.S04E{e}.mkv").touch()
    world.search()
    assert "pack 13" in world.download("S04.BluRay") and not world.seen
    assert {p.name: "pack " + p.name[17:19] in p.read_text(encoding="utf-8")
            for p in tv.glob("*.srt")} == {"Breaking.Bad.S04E11.chs.srt": True,
                                           "Breaking.Bad.S04E12.chs.srt": True}
    # the next episode: what is there stays, and the user is told
    breaking_bad(world, 12)
    world.search()
    assert "pack 12" in world.download("S04.BluRay")
    assert world.seen == ["已保留其他集原有的 1 个字幕"]


def anime(world, episode):
    world.play(f"anime/[G] Sousou no Frieren - {episode:02d} [1080p].mkv", 24)


def test_an_anime_whose_season_nobody_states(world):
    def work(number, mark, year, *episodes):
        return Work(number, f"葬送的芙莉莲{mark} Sousou no Frieren", year, True, [
            Sub(f"{number}{e}", f"[G] Sousou no Frieren - {e:02d}.srt", e, srt(str(e), 24))
            for e in episodes])

    world.web.works = [work("50001", "", 2023, 3, 28), work("50002", " 第二季", 2026, 3)]
    anime(world, 28)
    rows = world.search(answers=["2023"])
    assert sites(rows) == ["Zimuku", "SubHD"] and all("- 28" in row for row in rows)
    (_, *offered), = world.seen
    assert len(offered) == 2        # the same two of the other site are not listed again
    assert world.search() == rows and not world.seen
    assert not world.requests["zimuku"] + world.requests["subhd"]
    anime(world, 3)
    assert sites(world.search()) == ["Zimuku", "SubHD"] and not world.seen


def test_a_wrong_pick_is_undone_by_typing_the_title(world):
    world.web.works = [film("61", "某片 Something", 2012), film("62", "某片 Something", 2019)]
    world.play("m/某片.mkv", 160)
    assert all("2012" in row for row in world.search(answers=["2012"]))
    assert all("2012" in row for row in world.search()) and not world.seen
    for year in ("2019", "2012", "2019"):       # every time, not only the first
        assert all(year in row for row in world.search("某片", answers=[year]))
    rows = world.search()
    assert sites(rows) == ["Zimuku", "SubHD"] and all("2019" in row for row in rows)
    assert not world.seen
    assert all("2012" in row for row in world.search("某片 2012")) and not world.seen


@pytest.mark.parametrize("text, found", [("Breaking Bad S02E05", "S02E05"), ("S05E01", "S05E01")])
def test_a_typed_title_is_looked_up_once(world, text, found):
    breaking_bad(world)
    rows = world.search()
    assert all(found in row for row in world.search(text)) and world.rows and not world.seen
    # neither this episode nor the next is searched by what was typed
    assert world.search() == rows and not world.requests
    breaking_bad(world, 12)
    assert all("S04E12" in row for row in world.search())


def test_a_typed_episode_keeps_the_chosen_work(world):
    breaking_bad(world)
    rows = world.search()
    assert all("S04E12" in row for row in world.search("E12")) and world.rows
    assert not {"zimuku", "subhd"} & set(world.requests)
    assert world.search() == rows and not world.requests


def test_a_file_without_a_title_is_asked_about_and_remembered(world):
    world.web.works = [INTERSTELLAR]
    world.play("Download/1.mkv", 160)
    rows = world.search(answers=[True, "片名", "星际穿越", "类型", "电影", "开始搜索"])
    assert sites(rows) == ["Zimuku", "SubHD"]
    assert world.requests == {"zimuku": 2, "subhd": 2, "assrt": 2, "opensubtitles": 2}
    # by now all names are known, so that nobody is asked twice
    assert world.search() == rows and not world.seen
    assert world.requests == {"assrt": 2, "opensubtitles": 1}


def test_a_film_with_a_longer_title_is_no_question_when_the_film_was_found(world):
    world.web.works = [film("1889243", "星际穿越 Interstellar", 2014, on=("zimuku",)),
                       film("260", "星际穿越中的科学 The Science of Interstellar", 2014, on=("subhd",))]
    world.play("m/星际穿越.2014.mkv", 160)
    assert sites(world.search()) == ["Zimuku"] and not world.seen


def test_a_site_that_is_down(world):
    breaking_bad(world)
    world.web.down = {"zimuku"}
    assert sites(world.search()) == SITES[1:]
    assert world.seen == ["Zimuku: 超时"] and world.requests["zimuku"] == 1
    world.web.down = set()
    assert sites(world.search()) == SITES and not world.seen


def test_the_user_is_told_once_which_site_is_slow(world, monkeypatch):
    monkeypatch.setattr(plugin, "PATIENCE", 0.3)
    breaking_bad(world)
    world.web.slow = {"zimuku": 0.5}
    assert sites(world.search()) == SITES and world.seen == ["仍在等待 Zimuku 响应"]


def test_a_challenge_leads_to_the_phone(world):
    world.web.works, world.web.challenge = [INTERSTELLAR], True
    world.play("m/Interstellar.2014.mkv", 160)
    world.search()
    assert world.download("Zimuku", answers=[False]) is None
    (question,), = world.seen
    assert question.startswith("无法从 Zimuku 自动下载（需要人工验证）")
    world.uploads = [("page.html", b"<html>please verify</html>"),
                     ("片.zip", zipped({"Interstellar.srt": srt("from the phone", 160)}))]
    assert "from the phone" in world.download("Zimuku", answers=[True])
    assert world.phone == [422, 200] and world.requests == {"zimuku": 2}
    assert any("a page or a message" in line for line in world.logs)


def test_subhd_goes_to_the_phone_without_a_request(world):
    world.web.works = [INTERSTELLAR]
    world.play("m/Interstellar.2014.mkv", 160)
    world.search()
    world.uploads = [("Other.srt", srt("too short", 90))]
    assert world.download("SubHD", answers=[True, False]) is None
    assert "1:29:00" in world.seen[1][0] and not world.requests


def test_a_subtitle_of_the_users_own(world):
    world.play("m/Interstellar.2014.mkv", 160)
    assert world.search(answers=[False]) == [] and world.upload     # no site has any
    world.uploads = [("mine.zip", zipped({"Interstellar.srt": srt("my own", 160)}))]
    assert "my own" in world.download("从手机上传字幕")
    assert world.phone == [200] and not world.requests and not world.seen


def test_no_upload_row_for_kodi_to_choose_by_itself(world):
    world.kodi_settings["subtitles.downloadfirst"] = True
    world.play("m/Interstellar.2014.mkv", 160)
    assert world.search(answers=[False]) == [] and not world.upload
    world.web.works = [INTERSTELLAR]
    assert world.search() and world.upload


def test_closing_the_window_ends_a_search(world):
    breaking_bad(world)
    world.web.on_request = lambda: setattr(world, "window", False)
    assert world.search() == [] and not world.seen
    world.web.on_request, world.window = lambda: None, True
    assert sites(world.search()) == SITES


def test_leaving_the_question_leads_to_the_title(world):
    world.web.works = [film("61", "某片 Something", 2012), film("62", "某片 Something", 2019)]
    world.play("m/某片.mkv", 160)
    assert world.search(answers=[None, True, None]) == []
    assert [shown[0] for shown in world.seen][0::2] == ["选择正在播放的影片", "修改影片信息"]
    assert len(world.search(answers=["2019"])) == 2      # nothing was remembered
