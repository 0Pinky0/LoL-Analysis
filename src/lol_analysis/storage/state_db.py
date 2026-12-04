"""SQLite crawl control, deduplication, and shard tracking store."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class PlayerTask:
    puuid: str
    platform: str
    regional: str
    riot_id: str | None
    source: str
    priority: int


@dataclass(frozen=True)
class MatchTask:
    match_id: str
    platform: str
    regional: str
    queue_id: int | None
    retry_count: int


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS crawl_players (
    puuid TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    regional TEXT NOT NULL,
    riot_id TEXT,
    source TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 10,
    arena_matches_seen INTEGER NOT NULL DEFAULT 0,
    last_crawled_at TEXT,
    last_match_creation_ms INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_players_crawl_order
    ON crawl_players (platform, last_crawled_at, priority DESC);

CREATE TABLE IF NOT EXISTS crawl_matches (
    match_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    regional TEXT NOT NULL,
    queue_id INTEGER,
    patch TEXT,
    game_creation_ms INTEGER,
    game_duration_sec INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    raw_shard_path TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    discovered_at TEXT NOT NULL,
    fetched_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_matches_status
    ON crawl_matches (platform, status, retry_count);

CREATE TABLE IF NOT EXISTS raw_shards (
    shard_path TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    patch TEXT NOT NULL,
    record_count INTEGER NOT NULL DEFAULT 0,
    etl_processed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS static_patches (
    patch TEXT PRIMARY KEY,
    ddragon_version TEXT NOT NULL,
    cdragon_version TEXT NOT NULL,
    synced_at TEXT NOT NULL
);
"""


class StateDB:
    """Crash-safe SQLite state machine for Arena match crawling & ETL tracking."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA busy_timeout=30000;")
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> StateDB:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    # --- Players ---

    def upsert_players(
        self,
        players: list[dict[str, Any]],
        platform: str,
        regional: str,
        source: str,
        priority: int,
    ) -> int:
        """Insert newly discovered players or upgrade priority when seen in an Arena match."""
        if not players:
            return 0
        now = _utc_now_iso()
        inserted = 0
        with self._conn:
            for p in players:
                puuid = p.get("puuid")
                if not puuid:
                    continue
                riot_id = p.get("riot_id")
                arena_inc = int(p.get("arena_inc", 0))
                cur = self._conn.execute(
                    """
                    INSERT INTO crawl_players (
                        puuid, platform, regional, riot_id, source, priority,
                        arena_matches_seen, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(puuid) DO UPDATE SET
                        riot_id = COALESCE(excluded.riot_id, crawl_players.riot_id),
                        priority = MAX(crawl_players.priority, excluded.priority),
                        arena_matches_seen = crawl_players.arena_matches_seen + excluded.arena_matches_seen
                    """,
                    (puuid, platform, regional, riot_id, source, priority, arena_inc, now),
                )
                if cur.rowcount == 1:
                    inserted += 1
        return inserted

    def get_next_players_to_crawl(
        self,
        platform: str,
        limit: int = 10,
        recrawl_after_hours: float = 12.0,
    ) -> list[PlayerTask]:
        cutoff = (datetime.now(UTC) - timedelta(hours=recrawl_after_hours)).isoformat()
        rows = self._conn.execute(
            """
            SELECT puuid, platform, regional, riot_id, source, priority
            FROM crawl_players
            WHERE platform = ?
              AND (last_crawled_at IS NULL OR last_crawled_at < ?)
            ORDER BY
                CASE WHEN last_crawled_at IS NULL THEN 0 ELSE 1 END ASC,
                priority DESC,
                arena_matches_seen DESC,
                last_crawled_at ASC
            LIMIT ?
            """,
            (platform, cutoff, limit),
        ).fetchall()
        return [
            PlayerTask(
                puuid=r["puuid"],
                platform=r["platform"],
                regional=r["regional"],
                riot_id=r["riot_id"],
                source=r["source"],
                priority=r["priority"],
            )
            for r in rows
        ]

    def mark_player_crawled(self, puuid: str, found_arena_matches: int = 0) -> None:
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                UPDATE crawl_players
                SET last_crawled_at = ?,
                    arena_matches_seen = arena_matches_seen + ?
                WHERE puuid = ?
                """,
                (now, found_arena_matches, puuid),
            )

    def count_players(self, platform: str | None = None) -> int:
        if platform:
            row = self._conn.execute(
                "SELECT COUNT(*) AS c FROM crawl_players WHERE platform = ?", (platform,)
            ).fetchone()
        else:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM crawl_players").fetchone()
        return int(row["c"]) if row else 0

    def clear_players(self, platform: str | None = None) -> int:
        """Clear cached PUUIDs (needed when switching to a different Riot App API key)."""
        with self._conn:
            if platform:
                cur = self._conn.execute(
                    "DELETE FROM crawl_players WHERE platform = ?", (platform,)
                )
            else:
                cur = self._conn.execute("DELETE FROM crawl_players")
            return int(cur.rowcount)

    # --- Matches ---

    def enqueue_match_ids(
        self,
        match_ids: list[str],
        platform: str,
        regional: str,
        queue_id: int | None = None,
    ) -> int:
        if not match_ids:
            return 0
        now = _utc_now_iso()
        new_count = 0
        with self._conn:
            for mid in match_ids:
                cur = self._conn.execute(
                    """
                    INSERT OR IGNORE INTO crawl_matches (
                        match_id, platform, regional, queue_id, status, discovered_at
                    ) VALUES (?, ?, ?, ?, 'pending', ?)
                    """,
                    (mid, platform, regional, queue_id, now),
                )
                if cur.rowcount == 1:
                    new_count += 1
        return new_count

    def get_pending_matches(
        self,
        platform: str,
        limit: int = 20,
        max_retries: int = 3,
        queue_ids: list[int] | None = None,
    ) -> list[MatchTask]:
        params: list[Any] = [platform, max_retries]
        queue_clause = ""
        if queue_ids:
            placeholders = ",".join("?" for _ in queue_ids)
            queue_clause = f"AND (queue_id IN ({placeholders}) OR queue_id IS NULL)"
            params.extend(int(q) for q in queue_ids)
        params.append(limit)
        rows = self._conn.execute(
            f"""
            SELECT match_id, platform, regional, queue_id, retry_count
            FROM crawl_matches
            WHERE platform = ?
              AND status IN ('pending', 'failed')
              AND retry_count < ?
              {queue_clause}
            ORDER BY status ASC, discovered_at ASC
            LIMIT ?
            """,
            params,
        ).fetchall()
        return [
            MatchTask(
                match_id=r["match_id"],
                platform=r["platform"],
                regional=r["regional"],
                queue_id=r["queue_id"],
                retry_count=r["retry_count"],
            )
            for r in rows
        ]

    def mark_matches_fetched(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        now = _utc_now_iso()
        with self._conn:
            for rec in records:
                self._conn.execute(
                    """
                    UPDATE crawl_matches
                    SET status = 'fetched',
                        patch = ?,
                        queue_id = COALESCE(?, queue_id),
                        game_creation_ms = ?,
                        game_duration_sec = ?,
                        raw_shard_path = ?,
                        last_error = NULL,
                        fetched_at = ?
                    WHERE match_id = ?
                    """,
                    (
                        rec["patch"],
                        rec.get("queue_id"),
                        rec.get("game_creation_ms"),
                        rec.get("game_duration_sec"),
                        rec["raw_shard_path"],
                        now,
                        rec["match_id"],
                    ),
                )

    def mark_match_failed(self, match_id: str, error_message: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                UPDATE crawl_matches
                SET status = 'failed',
                    retry_count = retry_count + 1,
                    last_error = ?
                WHERE match_id = ?
                """,
                (error_message[:500], match_id),
            )

    def mark_match_skipped(self, match_id: str, reason: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                UPDATE crawl_matches
                SET status = 'skipped',
                    last_error = ?
                WHERE match_id = ?
                """,
                (reason[:500], match_id),
            )

    # --- Raw Shards & Static Patches ---

    def record_shard_append(
        self,
        shard_path: str,
        platform: str,
        patch: str,
        added_count: int,
    ) -> None:
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO raw_shards (
                    shard_path, platform, patch, record_count, etl_processed, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(shard_path) DO UPDATE SET
                    record_count = raw_shards.record_count + excluded.record_count,
                    etl_processed = 0,
                    updated_at = excluded.updated_at
                """,
                (shard_path, platform, patch, added_count, now, now),
            )

    def get_active_shard(
        self,
        platform: str,
        patch: str,
        max_records: int,
    ) -> tuple[str, int] | None:
        row = self._conn.execute(
            """
            SELECT shard_path, record_count
            FROM raw_shards
            WHERE platform = ? AND patch = ? AND record_count < ?
            ORDER BY shard_path DESC
            LIMIT 1
            """,
            (platform, patch, max_records),
        ).fetchone()
        if row:
            return str(row["shard_path"]), int(row["record_count"])
        return None

    def count_shards_for_partition(self, platform: str, patch: str) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) AS c FROM raw_shards WHERE platform = ? AND patch = ?",
            (platform, patch),
        ).fetchone()
        return int(row["c"]) if row else 0

    def record_static_patch(
        self,
        patch: str,
        ddragon_version: str,
        cdragon_version: str,
    ) -> None:
        now = _utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO static_patches (patch, ddragon_version, cdragon_version, synced_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(patch) DO UPDATE SET
                    ddragon_version = excluded.ddragon_version,
                    cdragon_version = excluded.cdragon_version,
                    synced_at = excluded.synced_at
                """,
                (patch, ddragon_version, cdragon_version, now),
            )

    def get_summary_stats(self) -> dict[str, Any]:
        player_rows = self._conn.execute(
            "SELECT platform, COUNT(*) AS cnt, SUM(CASE WHEN last_crawled_at IS NOT NULL THEN 1 ELSE 0 END) AS crawled FROM crawl_players GROUP BY platform"
        ).fetchall()
        match_rows = self._conn.execute(
            "SELECT platform, status, COUNT(*) AS cnt FROM crawl_matches GROUP BY platform, status"
        ).fetchall()
        patch_rows = self._conn.execute(
            "SELECT patch, COUNT(*) AS cnt FROM crawl_matches WHERE status = 'fetched' GROUP BY patch ORDER BY patch DESC"
        ).fetchall()
        shard_row = self._conn.execute(
            "SELECT COUNT(*) AS shards, COALESCE(SUM(record_count), 0) AS records FROM raw_shards"
        ).fetchone()
        static_rows = self._conn.execute(
            "SELECT patch, ddragon_version, cdragon_version, synced_at FROM static_patches ORDER BY patch DESC"
        ).fetchall()
        return {
            "players_by_platform": [dict(r) for r in player_rows],
            "matches_by_status": [dict(r) for r in match_rows],
            "fetched_by_patch": [dict(r) for r in patch_rows],
            "raw_shards": dict(shard_row) if shard_row else {"shards": 0, "records": 0},
            "static_patches": [dict(r) for r in static_rows],
        }
