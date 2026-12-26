# -*- coding: utf-8 -*-
"""The SQLite cache: expiry, precedence, concurrency and recovery."""
import dataclasses
import os
import sqlite3
import subprocess
import sys
import threading
import zlib

import pytest

from core import cache as cache_module
from core.cache import (DOWNLOAD, SCHEMA_VERSION, SEARCH, WORK_TTL, Cache, media_key,
                        search_key)
from core.models import (MOVIE, SCOPE_SEASON, TV, ExternalId, MediaContext, SubtitleCandidate,
                         WorkCandidate)

LIB = os.path.join(os.path.dirname(__file__), "..", "resources", "lib")
DOUBAN = ExternalId("douban", "10586239", SCOPE_SEASON, season=4, source="subhd", confidence=0.9)
AUTO = WorkCandidate("subhd", "auto", title="绝命毒师 第四季", season=4, external_ids=[DOUBAN])
CHOSEN = WorkCandidate("subhd", "chosen", title="绝命毒师")
SUB = SubtitleCandidate("subhd", "s1", "Breaking.Bad.S04E01", download_ref="s1",
                        page_url="https://subhd.tv/a/s1", langs=["chs"], external_ids=[DOUBAN])


class Clock:
    time = 1_000_000.0

    def __call__(self):
        return self.time


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def logged():
    return []


@pytest.fixture
def cache(tmp_path, clock, logged):
    return Cache(str(tmp_path / "profile" / "cache.db"), now=clock, log=logged.append)


# ---- keys ----

def test_media_key_is_the_work_not_the_episode():
    show = MediaContext(TV, "Breaking Bad", year=2008, season=4, episode=1)
    same = MediaContext(TV, " breaking  BAD ", year=2008, season=4, episode=2)
    assert media_key(show) == media_key(same)
    others = [dataclasses.replace(show, **change) for change in (
        {"season": 5}, {"season": 0}, {"season": None}, {"year": 2009}, {"title": "Better"},
        {"media_type": MOVIE}, {"media_type": None})]
    assert len({media_key(m) for m in [show, *others]}) == 8


def test_media_key_without_a_title_keeps_items_apart():
    assert media_key(MediaContext(video_filename="a.mkv")) != media_key(
        MediaContext(video_filename="b.mkv"))


def test_search_key_covers_the_query_and_hides_the_settings():
    media = MediaContext(TV, "Breaking Bad", year=2008, season=4, episode=1)
    settings = {"token": "s3cret", "timeout": 10}
    key = search_key("assrt", settings, "", media)
    assert key == search_key("assrt", {"timeout": 10, "token": "s3cret"}, "", media)
    assert len(key) == 64 and "s3cret" not in key
    changed = [dataclasses.replace(media, **change) for change in (
        {"title": "X"}, {"aliases": ["绝命毒师"]}, {"year": 2009}, {"season": 5}, {"episode": 2},
        {"movie_hash": "8e245d9679d31e12"}, {"external_ids": [DOUBAN]})]
    keys = {key, search_key("zimuku", settings, "", media), search_key("assrt", {"token": "b"}, "", media),
            search_key("assrt", settings, "42", media), search_key("assrt", settings, ""),
            *(search_key("assrt", settings, "", m) for m in changed)}
    assert len(keys) == 12


# ---- works ----

def test_automatic_work_expires(cache, clock):
    assert cache.get_work("k", "subhd") is None
    cache.put_work("k", "subhd", AUTO, confirmed=False)
    assert cache.get_work("k", "subhd") == (AUTO, False)
    assert cache.get_work("k", "zimuku") is None
    clock.time += 30 * 24 * 3600
    assert cache.get_work("k", "subhd") is None


def test_confirmed_work_wins_and_stays(cache, clock):
    cache.put_work("k", "subhd", AUTO, confirmed=False)
    cache.put_work("k", "subhd", CHOSEN, confirmed=True)
    cache.put_work("k", "subhd", AUTO, confirmed=False)
    clock.time += 10 * WORK_TTL
    assert cache.get_work("k", "subhd") == (CHOSEN, True)
    cache.put_work("k", "subhd", AUTO, confirmed=True)
    assert cache.get_work("k", "subhd") == (AUTO, True)


def test_choosing_anew_forgets_the_items_works_and_every_list(cache):
    cache.put_search("a", [SUB])
    for item, provider in (("k", "subhd"), ("k", "zimuku"), ("other", "subhd")):
        cache.put_work(item, provider, CHOSEN, confirmed=True)
    cache.put_correction("k", {"title": "x"})
    assert cache.get_search("a")
    cache.forget_works("k")
    assert cache.get_work("k", "subhd") is None and cache.get_work("k", "zimuku") is None
    assert cache.get_work("other", "subhd") and cache.get_search("a") is None
    assert cache.get_correction("k")


def test_a_correction_is_kept_per_item(cache):
    assert cache.get_correction("k") is None
    cache.put_correction("k", {"title": "Wrong"})
    cache.put_correction("k", {"title": "绝命毒师", "year": None, "season": 4})
    assert cache.get_correction("k") == {"title": "绝命毒师", "year": None, "season": 4}
    assert cache.get_correction("other") is None


# ---- searches and cooldowns ----

def test_search_round_trip_and_expiry(cache, clock):
    cache.put_search("q", [SUB], ttl=60)
    assert cache.get_search("q") == [SUB]
    clock.time += 60
    assert cache.get_search("q") is None


def test_expired_lists_are_deleted(cache, clock):
    cache.put_search("old", [SUB])
    clock.time += 10 ** 6
    cache.put_search("new", [SUB])
    assert cache._run(("SELECT key FROM searches", ())) == [("new",)]


def test_empty_search_is_refused(cache):
    with pytest.raises(ValueError):
        cache.put_search("q", [])


def test_page_url_keeps_its_query(cache):
    page = dataclasses.replace(SUB, page_url="https://assrt.net/sub/?searchword=abc")
    cache.put_search("q", [page])
    assert cache.get_search("q") == [page]


def test_cooldown_outlives_the_instance(cache, clock):
    assert cache.cooldown("assrt", SEARCH) == 0
    cache.set_cooldown("assrt", SEARCH, 60)
    clock.time += 20
    assert Cache(cache.path, now=clock).cooldown("assrt", SEARCH) == 40
    assert cache.cooldown("assrt", DOWNLOAD) == cache.cooldown("subhd", SEARCH) == 0
    clock.time += 50
    assert cache.cooldown("assrt", SEARCH) == 0


def test_clearing(cache):
    def fill():
        cache.put_work("k", "subhd", CHOSEN, confirmed=True)
        cache.put_correction("k", {"title": "x"})
        cache.put_search("q", [SUB])
        cache.set_cooldown("subhd", SEARCH, 60)

    fill()
    cache.clear()
    assert cache.get_search("q") is None
    assert cache.get_work("k", "subhd") is None and cache.cooldown("subhd", SEARCH) == 0
    assert cache.get_correction("k") is None


# ---- concurrency ----

WRITER = """
import sys
sys.path.insert(0, sys.argv[1])
from core.cache import Cache
from core.models import WorkCandidate
cache = Cache(sys.argv[2], log=print)
for n in range(50):
    cache.put_work(f"{sys.argv[3]}{n}", "subhd", WorkCandidate("subhd", str(n)), False)
"""


def assert_all_written(cache, writers):
    for writer in writers:
        for n in range(50):
            assert cache.get_work(f"{writer}{n}", "subhd")[0].provider_work_id == str(n)


def test_two_threads_write(cache, logged):
    def write(name):
        for n in range(50):
            cache.put_work(f"{name}{n}", "subhd", WorkCandidate("subhd", str(n)), False)

    threads = [threading.Thread(target=write, args=(name,)) for name in "ab"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert logged == []
    assert_all_written(cache, "ab")


def test_two_processes_write(tmp_path):
    path = str(tmp_path / "cache.db")
    writers = [subprocess.Popen([sys.executable, "-c", WRITER, LIB, path, name],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
               for name in "ab"]
    assert [w.communicate(timeout=60)[0] for w in writers] == [b"", b""]
    assert_all_written(Cache(path), "ab")


# ---- recovery ----

def damage_header(path):
    with open(path, "wb") as f:
        f.write(b"this is not a database" * 100)


def damage_pages(path):
    """Keep the header page, so that the file still opens as a database."""
    with open(path, "r+b") as f:
        f.seek(4096)
        f.write(b"\xff" * (os.path.getsize(path) - 4096))


@pytest.mark.parametrize("damage", [damage_header, damage_pages])
def test_damaged_file_is_replaced(cache, logged, damage):
    cache.put_work("k", "subhd", AUTO, confirmed=False)
    damage(cache.path)
    assert cache.get_work("k", "subhd") is None
    assert logged == ["cache: damaged file replaced"]
    cache.put_work("k", "subhd", AUTO, confirmed=False)
    assert cache.get_work("k", "subhd") == (AUTO, False)


@pytest.mark.parametrize("row", ["{", "null", "[1]", '{"provider": "subhd", "later": 1}'])
def test_an_unreadable_row_is_no_entry(cache, logged, row):
    cache.put_work("k", "subhd", AUTO, confirmed=False)
    cache.put_search("q", [SUB])
    cache.put_correction("k", {"title": "x"})
    conn = sqlite3.connect(cache.path)
    with conn:
        conn.execute("UPDATE works SET work = ?", (row,))
        conn.execute("UPDATE searches SET subtitles = ?", (row,))
        conn.execute("UPDATE corrections SET correction = '{'")
    conn.close()
    assert cache.get_work("k", "subhd") is None and cache.get_search("q") is None
    assert cache.get_correction("k") is None
    assert logged == ["cache: unreadable entry ignored"] * 3
    cache.put_work("k", "subhd", AUTO, confirmed=False)
    assert cache.get_work("k", "subhd") == (AUTO, False)


def test_other_version_is_replaced(cache):
    cache.put_work("k", "subhd", AUTO, confirmed=True)
    conn = sqlite3.connect(cache.path)
    conn.execute("CREATE TABLE later (x)")
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    conn.close()
    assert cache.get_work("k", "subhd") is None
    conn = sqlite3.connect(cache.path)
    tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE sql NOTNULL")}
    conn.close()
    assert tables == {"works", "corrections", "searches", "cooldowns"}


def assert_behaves_as_empty(cache, logged):
    cache.put_work("k", "subhd", AUTO, confirmed=True)
    cache.put_search("q", [SUB])
    cache.set_cooldown("subhd", SEARCH, 60)
    cache.clear()
    assert cache.get_work("k", "subhd") is None
    assert cache.get_search("q") is None
    assert cache.cooldown("subhd", SEARCH) == 0
    assert len(logged) == 7
    assert all(m.startswith("cache: not available") and "\n" not in m for m in logged)
    assert not any(os.path.dirname(cache.path) in m for m in logged)


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs file modes")
@pytest.mark.parametrize("sub", ["", "profile"])
def test_unwritable_directory(tmp_path, logged, sub):
    tmp_path.chmod(0o500)
    try:
        assert_behaves_as_empty(Cache(str(tmp_path / sub / "cache.db"), log=logged.append), logged)
    finally:
        tmp_path.chmod(0o700)


def test_locked_database_is_not_taken_for_a_damaged_one(cache, logged, monkeypatch):
    monkeypatch.setattr(cache_module, "BUSY_SECONDS", 0.05)
    cache.put_work("k", "subhd", CHOSEN, confirmed=True)
    other = sqlite3.connect(cache.path)
    other.execute("BEGIN EXCLUSIVE")
    assert cache.get_work("k", "subhd") is None
    other.close()
    assert logged == ["cache: not available (database is locked)"]
    assert cache.get_work("k", "subhd") == (CHOSEN, True)


def test_stored_models_match_the_schema_version():
    """When this fails, raise SCHEMA_VERSION (old rows no longer load) and update the checksum."""
    names = [[f.name for f in dataclasses.fields(m)]
             for m in (WorkCandidate, SubtitleCandidate, ExternalId)]
    assert (SCHEMA_VERSION, zlib.crc32(repr(names).encode())) == (3, 2009435934)
