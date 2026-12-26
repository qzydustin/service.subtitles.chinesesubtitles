# -*- coding: utf-8 -*-
"""How well names are read, on names of other projects and our own (corpus/NOTICE.md).

`python tests/test_corpus.py` prints the table; with `--misses` also the
development names read wrong, with `--update` it rewrites corpus/open.tsv.
"""
import collections
import csv
import os
import re
import sys
import time

if __name__ == "__main__":
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    "..", "resources", "lib"))
from core.names import parse

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "corpus")
FIELDS = ("seasons", "episodes", "title")
SLOWEST = 0.05      # seconds a name may take, generous for a busy machine
# held-out names read right, per field: these may only rise
FLOORS = {
    ("anitopy", "episodes"): 61,
    ("anitopy", "seasons"): 68,
    ("anitopy", "title"): 62,
    ("guessit-episodes", "episodes"): 193,
    ("guessit-episodes", "seasons"): 190,
    ("guessit-episodes", "title"): 172,
    ("guessit-movies", "episodes"): 102,
    ("guessit-movies", "seasons"): 103,
    ("guessit-movies", "title"): 88,
    ("guessit-various", "episodes"): 77,
    ("guessit-various", "seasons"): 79,
    ("guessit-various", "title"): 61,
    ("sonarr-AbsoluteEpisodeNumber", "episodes"): 54,
    ("sonarr-AbsoluteEpisodeNumber", "seasons"): 58,
    ("sonarr-AbsoluteEpisodeNumber", "title"): 52,
    ("sonarr-MiniSeriesEpisode", "episodes"): 4,
    ("sonarr-MiniSeriesEpisode", "seasons"): 5,
    ("sonarr-MiniSeriesEpisode", "title"): 5,
    ("sonarr-MultiEpisode", "episodes"): 27,
    ("sonarr-MultiEpisode", "seasons"): 26,
    ("sonarr-MultiEpisode", "title"): 27,
    ("sonarr-Season", "episodes"): 31,
    ("sonarr-Season", "seasons"): 28,
    ("sonarr-Season", "title"): 31,
    ("sonarr-SingleEpisode", "episodes"): 62,
    ("sonarr-SingleEpisode", "seasons"): 61,
    ("sonarr-SingleEpisode", "title"): 68,
    ("sonarr-Unicode", "episodes"): 26,
    ("sonarr-Unicode", "seasons"): 26,
    ("sonarr-Unicode", "title"): 26,
}


def read(name):
    """(seasons, episodes, titles, year) of a name."""
    found = parse(name)
    return found.seasons, found.episodes, found.titles, found.year


def rows(file):
    with open(os.path.join(HERE, file), encoding="utf-8", newline="") as f:
        next(f)     # the note
        yield from csv.DictReader(f, delimiter="\t")


def key(text):
    return re.sub(r"[\W_]+", " ", str(text)).strip().casefold()


def misses(row):
    """The fields of a corpus row that are read wrong."""
    seasons, episodes, titles, year = read(row["name"])
    if row["seasons"] != "-":
        want = [int(n) for n in row["seasons"].split()]
        # no season and season 1 are the same statement
        if sorted(seasons) != want and not (not want and tuple(seasons) == (1,)):
            yield "seasons", seasons
        if sorted(episodes) != [int(n) for n in row["episodes"].split()]:
            yield "episodes", episodes
    if row["title"] != "-":
        joined = " ".join(titles)
        # some corpora keep the year in the title, some want one of two titles
        forms = {key(form) for title in (*titles, joined) for form in (title, f"{title} {year}")}
        if key(row["title"]) not in forms:
            yield "title", titles


def count(file):
    """Names per (source, field): [read right, all]."""
    totals = collections.defaultdict(lambda: [0, 0])
    for row in rows(file):
        wrong = {field for field, _ in misses(row)}
        for field in FIELDS:
            if row[field if field != "episodes" else "seasons"] != "-":
                totals[row["source"], field][0] += field not in wrong
                totals[row["source"], field][1] += 1
    return totals


def wrong_names():
    return {(row["name"], field) for file in ("foreign-dev.tsv", "own.tsv")
            for row in rows(file) for field, _ in misses(row)}


def test_no_name_got_worse():
    with open(os.path.join(HERE, "open.tsv"), encoding="utf-8", newline="") as f:
        known = {tuple(row) for row in csv.reader(f, delimiter="\t")}
    assert not wrong_names() - known


def test_held_out_names():
    totals = count("foreign-heldout.tsv")
    assert {place: totals[place][0] for place in FLOORS if totals[place][0] < FLOORS[place]} == {}


def test_no_name_is_slow():
    for file in ("foreign-dev.tsv", "foreign-heldout.tsv", "own.tsv"):
        for row in rows(file):
            start = time.perf_counter()
            read(row["name"])
            assert time.perf_counter() - start < SLOWEST, row["name"]


if __name__ == "__main__":
    for file in ("foreign-dev.tsv", "foreign-heldout.tsv", "own.tsv"):
        totals = count(file)
        print(f"\n{file:32}" + "".join(f"{field:>18}" for field in FIELDS))
        for source in sorted({source for source, _ in totals}):
            cells = (totals.get((source, field), (0, 0)) for field in FIELDS)
            print(f"{source:32}" + "".join(
                f"{right:>8}/{total:<4}{100 * right // total:>4}%" if total else " " * 18
                for right, total in cells))
    if "--misses" in sys.argv:
        for file in ("foreign-dev.tsv", "own.tsv"):
            for row in rows(file):
                for field, got in misses(row):
                    print(row["source"], field, row["name"], row[field], got, sep="\t")
    if "--update" in sys.argv:
        with open(os.path.join(HERE, "open.tsv"), "w", encoding="utf-8", newline="") as f:
            csv.writer(f, delimiter="\t", lineterminator="\n").writerows(sorted(wrong_names()))
    if "--floors" in sys.argv:
        for place, (right, _) in sorted(count("foreign-heldout.tsv").items()):
            print(f"    {place}: {right},")
