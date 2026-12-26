# -*- coding: utf-8 -*-
"""What outlives one search: which work a title is on each site, recent
search answers and rate limits.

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

from .http import noop_log
from .models import MOVIE, subtitle_from_dict, to_dict, work_from_dict

# Raise it when a table, WorkCandidate, SubtitleCandidate or ExternalId changes.
SCHEMA_VERSION = 1
SCHEMA = (
    "CREATE TABLE works (media_key TEXT, provider TEXT, work TEXT, confirmed INTEGER, saved REAL,"
    " PRIMARY KEY (media_key, provider))",
    "CREATE TABLE searches (key TEXT PRIMARY KEY, provider TEXT, subtitles TEXT, expires REAL)",
    "CREATE TABLE cooldowns (provider TEXT PRIMARY KEY, until REAL)",
)
WORK_TTL = 30 * 24 * 3600   # of a mapping nobody confirmed
BUSY_SECONDS = 3            # wait for another process's write


def media_key(media):
    """Key of the work being played: a movie, or one season of a series."""
    # without any title the filename keeps unrelated items apart
    title = (media.titles or [media.video_filename])[0]
    season = None if media.media_type == MOVIE else media.season
    return "|".join((media.media_type or "unknown",
                     "" if media.year is None else str(media.year),
                     "" if season is None else str(season),
                     " ".join(title.casefold().split())))


def search_key(media, provider, settings):
    """Hash of everything that changes a provider's answer. The settings may
    hold a key or a password, so they appear in no other form."""
    ids = sorted([i.namespace, i.value, i.scope, str(i.season), str(i.episode)]
                 for i in media.external_ids)
    parts = [provider, settings, media.media_type, media.titles, media.year, media.season,
             media.episode, media.absolute_episode, media.video_filename, media.movie_hash, ids]
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


class Cache:
    def __init__(self, path, now=time.time, log=noop_log):
        self.path, self.now, self.log = path, now, log

    # ---- works ----

    def get_work(self, media_key, provider):
        """(WorkCandidate, confirmed) or None."""
        rows = self._run(("SELECT work, confirmed FROM works WHERE media_key = ? AND provider = ?"
                          " AND (confirmed OR saved > ?)",
                          (media_key, provider, self.now() - WORK_TTL)))
        work = self._load(work_from_dict, rows)
        return (work, bool(rows[0][1])) if work else None

    def put_work(self, media_key, provider, work, confirmed):
        """Remember a mapping. One the user confirmed never expires and never
        gives way to an automatic one."""
        put = ("INSERT INTO works VALUES (?, ?, ?, ?, ?)"
               " ON CONFLICT (media_key, provider) DO UPDATE SET work = excluded.work,"
               " confirmed = excluded.confirmed, saved = excluded.saved"
               " WHERE excluded.confirmed >= works.confirmed",
               (media_key, provider, json.dumps(to_dict(work)), int(confirmed), self.now()))
        self._run(put, *([self._forget_searches(provider)] if confirmed else []))

    def drop_work(self, media_key, provider):
        self._run(("DELETE FROM works WHERE media_key = ? AND provider = ?", (media_key, provider)),
                  self._forget_searches(provider))

    @staticmethod
    def _forget_searches(provider):
        """The user corrected a work: answers found through the old one are wrong now."""
        return "DELETE FROM searches WHERE provider = ?", (provider,)

    # ---- searches ----

    def get_search(self, key):
        """List of SubtitleCandidates or None."""
        rows = self._run(("SELECT subtitles FROM searches WHERE key = ? AND expires > ?",
                          (key, self.now())))
        return self._load(lambda found: [subtitle_from_dict(s) for s in found], rows)

    def put_search(self, key, provider, subtitles, ttl=1800):
        """Remember a successful answer; failures and empty ones must be asked again."""
        if not subtitles:
            raise ValueError("only non-empty results are cached")
        now = self.now()
        self._run(("DELETE FROM searches WHERE expires <= ?", (now,)),
                  ("INSERT OR REPLACE INTO searches VALUES (?, ?, ?, ?)",
                   (key, provider, json.dumps([to_dict(s) for s in subtitles]), now + ttl)))

    # ---- rate limits ----

    def cooldown(self, provider):
        """Seconds until the provider may be asked again, 0 when it may now."""
        rows = self._run(("SELECT until FROM cooldowns WHERE provider = ?", (provider,)))
        return max(0, rows[0][0] - self.now()) if rows else 0

    def set_cooldown(self, provider, seconds):
        self._run(("INSERT OR REPLACE INTO cooldowns VALUES (?, ?)",
                   (provider, self.now() + seconds)))

    # ---- clearing ----

    def clear(self):
        """Empty everything, the user's confirmations included."""
        self._run(*((f"DELETE FROM {table}", ()) for table in ("works", "searches", "cooldowns")))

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
