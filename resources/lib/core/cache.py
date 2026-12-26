# -*- coding: utf-8 -*-
"""What outlives one search: what the user said is playing, which work that is
on each site, recent lists of subtitles, and which site to leave alone.

Several Kodi plugin processes and threads use the file at once, so every
operation has its own short-lived connection and transaction. Losing the
cache only costs requests: a damaged file is replaced, and when the disk
fails the cache behaves as empty.

No secrets and no signed URLs in here. Settings are only stored hashed, a
candidate's download_ref and page_url are a stable id and an official page by
contract.
"""
import contextlib
import hashlib
import json
import os
import sqlite3
import time
from dataclasses import asdict

from .http import noop_log
from .models import MOVIE, subtitle_from_dict, work_from_dict

# Raise it when a table, WorkCandidate, SubtitleCandidate or ExternalId changes.
SCHEMA_VERSION = 2
SCHEMA = (
    "CREATE TABLE works (item_key TEXT, provider TEXT, work TEXT, confirmed INTEGER, saved REAL,"
    " PRIMARY KEY (item_key, provider))",
    "CREATE TABLE corrections (item_key TEXT PRIMARY KEY, correction TEXT)",
    "CREATE TABLE searches (key TEXT PRIMARY KEY, subtitles TEXT, expires REAL)",
    "CREATE TABLE cooldowns (provider TEXT, kind TEXT, until REAL, PRIMARY KEY (provider, kind))",
)
WORK_TTL = 30 * 24 * 3600   # of a mapping nobody confirmed
BUSY_SECONDS = 3            # wait for another process's write
# Why a provider is left alone: a rate limit on searches or on downloads,
# which are counted apart, or no answer at all
SEARCH, DOWNLOAD, SILENCE = "search", "download", "silence"


def media_key(media):
    """Key of what is playing: a movie, or one season of a series."""
    # without any title the filename keeps unrelated items apart
    title = (media.titles or [media.video_filename])[0]
    season = None if media.media_type == MOVIE else media.season
    return "|".join((media.media_type or "unknown",
                     "" if media.year is None else str(media.year),
                     "" if season is None else str(season),
                     " ".join(title.casefold().split())))


def search_key(provider, settings, found_by, media=None):
    """Hash of everything that changes a list of subtitles. `found_by` is the
    work's id or the ids searched with; `media` is left out when the list does
    not depend on the episode. The settings may hold a key or a password, so
    they appear in no other form."""
    asked = media and [
        media.media_type, media.titles, media.year, media.season, media.episode,
        media.absolute_episode, media.video_filename, media.movie_hash,
        sorted(json.dumps(asdict(i), sort_keys=True) for i in media.external_ids)]
    return hashlib.sha256(json.dumps([provider, settings, found_by, asked],
                                     sort_keys=True).encode()).hexdigest()


class Cache:
    def __init__(self, path, now=time.time, log=noop_log):
        self.path, self.now, self.log = path, now, log

    # ---- works and corrections, by media_key of the playing item ----

    def get_work(self, item_key, provider):
        """(WorkCandidate, confirmed) or None."""
        rows = self._run(("SELECT work, confirmed FROM works WHERE item_key = ? AND provider = ?"
                          " AND (confirmed OR saved > ?)",
                          (item_key, provider, self.now() - WORK_TTL)))
        work = self._load(work_from_dict, rows)
        return (work, bool(rows[0][1])) if work else None

    def put_work(self, item_key, provider, work, confirmed):
        """Remember a mapping. One the user confirmed never expires and never
        gives way to an automatic one."""
        self._run(("INSERT INTO works VALUES (?, ?, ?, ?, ?)"
                   " ON CONFLICT (item_key, provider) DO UPDATE SET work = excluded.work,"
                   " confirmed = excluded.confirmed, saved = excluded.saved"
                   " WHERE excluded.confirmed >= works.confirmed",
                   (item_key, provider, json.dumps(asdict(work)), int(confirmed), self.now())))

    def forget_works(self, item_key):
        """Let the item's works be chosen anew, because the user says so. The
        lists go too: some were found by names that a wrong work had taught."""
        self._run(("DELETE FROM works WHERE item_key = ?", (item_key,)),
                  ("DELETE FROM searches", ()))

    def get_correction(self, item_key):
        """What the user said the item is, as a dict, or None."""
        return self._load(dict, self._run(
            ("SELECT correction FROM corrections WHERE item_key = ?", (item_key,))))

    def put_correction(self, item_key, correction):
        self._run(("INSERT OR REPLACE INTO corrections VALUES (?, ?)",
                   (item_key, json.dumps(correction))))

    # ---- lists of subtitles ----

    def get_search(self, key):
        """List of SubtitleCandidates or None."""
        rows = self._run(("SELECT subtitles FROM searches WHERE key = ? AND expires > ?",
                          (key, self.now())))
        return self._load(lambda found: [subtitle_from_dict(s) for s in found], rows)

    def put_search(self, key, subtitles, ttl=1800):
        """Remember a successful answer; failures and empty ones must be asked again."""
        if not subtitles:
            raise ValueError("only non-empty results are cached")
        now = self.now()
        self._run(("DELETE FROM searches WHERE expires <= ?", (now,)),
                  ("INSERT OR REPLACE INTO searches VALUES (?, ?, ?)",
                   (key, json.dumps([asdict(s) for s in subtitles]), now + ttl)))

    # ---- cooldowns ----

    def cooldown(self, provider, kind):
        """Seconds until the provider may be asked again, 0 when it may now."""
        rows = self._run(("SELECT until FROM cooldowns WHERE provider = ? AND kind = ?",
                          (provider, kind)))
        return max(0, rows[0][0] - self.now()) if rows else 0

    def set_cooldown(self, provider, kind, seconds):
        self._run(("INSERT OR REPLACE INTO cooldowns VALUES (?, ?, ?)",
                   (provider, kind, self.now() + seconds)))

    # ---- clearing ----

    def clear(self):
        """Empty everything, what the user said included."""
        self._run(*((f"DELETE FROM {table}", ())
                    for table in ("works", "corrections", "searches", "cooldowns")))

    # ---- database ----

    def _load(self, build, rows):
        """The stored object of the first row, None when there is none or it is unreadable."""
        try:
            return build(json.loads(rows[0][0])) if rows else None
        except (ValueError, TypeError, KeyError):
            self.log("cache: unreadable entry ignored")
            return None

    def _run(self, *statements):
        """Run (sql, parameters) pairs in one transaction; the rows of the
        last one, or [] when the disk or the database fails."""
        try:
            try:
                return self._transaction(statements)
            except sqlite3.DatabaseError as e:
                # The subclasses are trouble around the file (locked, read-only,
                # disk full); the bare class means that its content is unusable.
                if type(e) is not sqlite3.DatabaseError:
                    raise
                self.log("cache: damaged file replaced")
                for path in (self.path, self.path + "-journal"):
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(path)
                return self._transaction(statements)
        except (OSError, sqlite3.Error) as e:
            # strerror, because str() of an OSError names the path
            self.log(f"cache: not available ({getattr(e, 'strerror', None) or e})")
            return []

    def _transaction(self, statements):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with contextlib.closing(sqlite3.connect(self.path, timeout=BUSY_SECONDS)) as conn, conn:
            if self._version(conn) != SCHEMA_VERSION:
                self._create(conn)
            for sql, parameters in statements:
                rows = conn.execute(sql, parameters).fetchall()
            return rows

    @staticmethod
    def _version(conn):
        return conn.execute("PRAGMA user_version").fetchone()[0]

    def _create(self, conn):
        """Replace whatever tables there are; for a new file there are none."""
        conn.execute("BEGIN IMMEDIATE")
        if self._version(conn) == SCHEMA_VERSION:   # another process was faster
            return
        for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'"
                                     " AND name NOT LIKE 'sqlite_%'").fetchall():
            conn.execute(f'DROP TABLE "{table}"')
        for sql in SCHEMA:
            conn.execute(sql)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
