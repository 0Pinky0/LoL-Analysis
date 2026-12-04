"""Snowball BFS crawler tailored for Riot Match-V5 Arena (CHERRY) matches.

Strategy:
1. Seed player pool from:
   - Explicit Riot IDs (`Name#TAG`) via ACCOUNT-V1 (priority 100), OR
   - Explicit PUUIDs (priority 100), OR
   - Automatic League-V4 bootstrap on the target platform (priority 10).
2. Pop highest-priority un-crawled players and fetch their Arena match IDs (`queue=1700`).
3. Fetch each unseen match via MATCH-V5 (`/{matchId}` — no timeline).
4. Flush raw JSON payloads to sharded `.jsonl.zst` files (Bronze), mark fetched in SQLite,
   and enqueue all 16 participants from each Arena match back into `crawl_players` with
   priority 50 (`arena_bfs`). Because every Arena match exposes 15 more active Arena
   players, discovery rapidly locks onto active Arena lobbies.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from lol_analysis.clients.riot_api import (
    RiotAPIError,
    RiotAuthError,
    RiotClient,
    RiotNotFoundError,
)
from lol_analysis.config import Settings, platform_to_regional
from lol_analysis.static_data.sync import normalize_patch
from lol_analysis.storage.raw_store import RawShardWriter
from lol_analysis.storage.state_db import StateDB

logger = logging.getLogger(__name__)


@dataclass
class CrawlStats:
    platform: str
    regional: str
    seeds_added: int = 0
    players_queried: int = 0
    match_ids_discovered: int = 0
    matches_fetched: int = 0
    matches_skipped_non_arena: int = 0
    matches_skipped_patch: int = 0
    matches_failed: int = 0
    arena_players_discovered: int = 0
    patches_seen: set[str] = field(default_factory=set)
    stopped_reason: str = "completed"


class ArenaCrawler:
    """Resumable snowball BFS crawler for Arena matches."""

    def __init__(
        self,
        settings: Settings,
        client: RiotClient,
        state_db: StateDB,
        raw_writer: RawShardWriter,
    ) -> None:
        self.settings = settings
        self.client = client
        self.state_db = state_db
        self.raw_writer = raw_writer

    def add_seed_riot_ids(self, platform: str, riot_ids: list[str]) -> int:
        regional = platform_to_regional(platform)
        players: list[dict[str, Any]] = []
        for raw_rid in riot_ids:
            rid = raw_rid.strip()
            if "#" not in rid:
                logger.warning("Skipping invalid Riot ID (expected Name#TAG): %s", rid)
                continue
            game_name, tag_line = rid.split("#", 1)
            try:
                acc = self.client.get_account_by_riot_id(regional, game_name, tag_line)
                puuid = acc.get("puuid")
                if puuid:
                    players.append({"puuid": puuid, "riot_id": f"{game_name}#{tag_line}"})
            except RiotNotFoundError:
                logger.warning("Riot ID not found on %s: %s", regional, rid)
        return self.state_db.upsert_players(
            players,
            platform=platform,
            regional=regional,
            source="manual_seed",
            priority=100,
        )

    def add_seed_puuids(self, platform: str, puuids: list[str]) -> int:
        regional = platform_to_regional(platform)
        players = [{"puuid": p.strip()} for p in puuids if p.strip()]
        return self.state_db.upsert_players(
            players,
            platform=platform,
            regional=regional,
            source="manual_seed",
            priority=100,
        )

    def bootstrap_seeds_from_league(
        self,
        platform: str,
        page: int = 1,
        max_tiers: int = 5,
    ) -> int:
        """Pull active players from stratified League-V4 tiers to discover broad Arena matches."""
        regional = platform_to_regional(platform)
        queue = self.settings.arena.default_seed_queue
        tiers = self.settings.arena.default_seed_tiers[:max_tiers]
        total_added = 0
        for tier_idx, (tier, division) in enumerate(tiers):
            entries = self.client.get_league_entries(platform, queue, tier, division, page=page)
            # Sample up to 60 evenly spaced players per tier so seeds span all 5 tiers immediately
            step = max(1, len(entries) // 60) if len(entries) > 60 else 1
            sampled = entries[::step][:60]
            players = [{"puuid": e["puuid"]} for e in sampled if e.get("puuid")]
            added = self.state_db.upsert_players(
                players,
                platform=platform,
                regional=regional,
                source=f"league_seed_{tier.lower()}",
                priority=10 + (tier_idx % 3),
            )
            total_added += added
            logger.info(
                "Bootstrapped %d players from %s %s %s (page %d)",
                added,
                platform,
                tier,
                division,
                page,
            )
        return total_added

    def crawl(
        self,
        *,
        platform: str | None = None,
        max_matches: int = 50,
        queue_ids: list[int] | None = None,
        seed_riot_ids: list[str] | None = None,
        seed_puuids: list[str] | None = None,
        matches_per_player: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        patch_filter: str | None = None,
        flush_every: int = 10,
        on_progress: Callable[[CrawlStats], None] | None = None,
    ) -> CrawlStats:
        plat = (platform or self.settings.riot.default_platform).strip().lower()
        regional = platform_to_regional(plat)
        queues = queue_ids or self.settings.arena.queue_ids
        per_player = matches_per_player or self.settings.arena.matches_per_player_per_pass
        norm_patch_filter = normalize_patch(patch_filter) if patch_filter else None

        stats = CrawlStats(platform=plat, regional=regional)
        buffer_by_patch: dict[str, list[dict[str, Any]]] = defaultdict(list)
        seen_in_run: set[str] = set()

        def flush_buffers() -> None:
            for patch_key, payloads in list(buffer_by_patch.items()):
                if not payloads:
                    continue
                written = self.raw_writer.append_batch(plat, patch_key, payloads)
                shard_by_mid = dict(written)
                fetched_records: list[dict[str, Any]] = []
                discovered_players: list[dict[str, Any]] = []
                for payload in payloads:
                    meta = payload.get("metadata", {}) or {}
                    info = payload.get("info", {}) or {}
                    mid = str(meta.get("matchId", ""))
                    if not mid or mid not in shard_by_mid:
                        continue
                    fetched_records.append(
                        {
                            "match_id": mid,
                            "patch": patch_key,
                            "queue_id": info.get("queueId"),
                            "game_creation_ms": info.get("gameCreation"),
                            "game_duration_sec": info.get("gameDuration"),
                            "raw_shard_path": shard_by_mid[mid],
                        }
                    )
                    for part in info.get("participants", []) or []:
                        puuid = part.get("puuid")
                        if not puuid or puuid == "BOT":
                            continue
                        gname = part.get("riotIdGameName")
                        gtag = part.get("riotIdTagline")
                        rid = f"{gname}#{gtag}" if (gname and gtag) else None
                        discovered_players.append(
                            {"puuid": puuid, "riot_id": rid, "arena_inc": 1}
                        )

                self.state_db.mark_matches_fetched(fetched_records)
                if discovered_players:
                    new_p = self.state_db.upsert_players(
                        discovered_players,
                        platform=plat,
                        regional=regional,
                        source="arena_bfs",
                        priority=50,
                    )
                    stats.arena_players_discovered += new_p
                buffer_by_patch[patch_key].clear()

        try:
            # 1. Seed initialization
            all_rids = list(seed_riot_ids or [])
            if not all_rids and self.settings.arena.seed_riot_ids:
                all_rids.extend(self.settings.arena.seed_riot_ids)
            if all_rids:
                stats.seeds_added += self.add_seed_riot_ids(plat, all_rids)
            if seed_puuids:
                stats.seeds_added += self.add_seed_puuids(plat, seed_puuids)

            if self.state_db.count_players(plat) == 0:
                stats.seeds_added += self.bootstrap_seeds_from_league(plat)

            # 2. Main BFS discover + fetch loop
            league_bootstrap_page = 2
            empty_discovery_rounds = 0

            while stats.matches_fetched < max_matches:
                remaining = max_matches - stats.matches_fetched
                pending = self.state_db.get_pending_matches(
                    plat, limit=min(20, remaining), queue_ids=queues
                )

                if pending:
                    empty_discovery_rounds = 0
                    for task in pending:
                        if stats.matches_fetched >= max_matches:
                            break
                        if task.match_id in seen_in_run:
                            continue
                        seen_in_run.add(task.match_id)
                        try:
                            payload = self.client.get_match(regional, task.match_id)
                        except RiotNotFoundError as exc:
                            self.state_db.mark_match_skipped(task.match_id, str(exc))
                            stats.matches_failed += 1
                            continue
                        except RiotAuthError:
                            raise
                        except RiotAPIError as exc:
                            self.state_db.mark_match_failed(task.match_id, str(exc))
                            stats.matches_failed += 1
                            continue

                        info = payload.get("info", {}) or {}
                        game_mode = str(info.get("gameMode", ""))
                        qid = info.get("queueId")
                        if (
                            self.settings.arena.game_mode
                            and game_mode
                            and game_mode != self.settings.arena.game_mode
                            and (qid not in queues)
                        ):
                            self.state_db.mark_match_skipped(
                                task.match_id,
                                f"Non-Arena match (mode={game_mode}, queue={qid})",
                            )
                            stats.matches_skipped_non_arena += 1
                            continue

                        patch = normalize_patch(str(info.get("gameVersion", "unknown")))
                        if norm_patch_filter and patch != norm_patch_filter:
                            self.state_db.mark_match_skipped(
                                task.match_id,
                                f"Filtered patch={patch} (target={norm_patch_filter})",
                            )
                            stats.matches_skipped_patch += 1
                            continue

                        stats.patches_seen.add(patch)
                        buffer_by_patch[patch].append(payload)
                        stats.matches_fetched += 1

                        buffered_total = sum(len(v) for v in buffer_by_patch.values())
                        if buffered_total >= flush_every:
                            flush_buffers()

                        if on_progress:
                            on_progress(stats)
                    # Always flush at the end of a pending batch so SQLite marks fetched
                    # before the next get_pending_matches() call (prevents duplicate fetches)
                    flush_buffers()
                    continue

                # Need to discover more Arena match IDs from our player pool
                players = self.state_db.get_next_players_to_crawl(plat, limit=10)
                if not players:
                    # Top up with another page of League-V4 players if exhausted
                    if league_bootstrap_page <= 5:
                        added = self.bootstrap_seeds_from_league(
                            plat, page=league_bootstrap_page, max_tiers=1
                        )
                        league_bootstrap_page += 1
                        stats.seeds_added += added
                        if added > 0:
                            continue
                    stats.stopped_reason = "player_pool_exhausted"
                    break

                discovered_in_round = 0
                for ptask in players:
                    player_found = 0
                    for qid in queues:
                        try:
                            mids = self.client.get_match_ids_by_puuid(
                                regional,
                                ptask.puuid,
                                queue=qid,
                                start=0,
                                count=per_player,
                                start_time=start_time,
                                end_time=end_time,
                            )
                        except RiotNotFoundError:
                            continue
                        except RiotAuthError:
                            raise
                        except RiotAPIError as exc:
                            logger.warning(
                                "Failed fetching match IDs for player %s...: %s",
                                ptask.puuid[:12],
                                exc,
                            )
                            continue

                        if mids:
                            new_cnt = self.state_db.enqueue_match_ids(
                                mids, platform=plat, regional=regional, queue_id=qid
                            )
                            player_found += len(mids)
                            discovered_in_round += new_cnt
                            stats.match_ids_discovered += new_cnt

                    self.state_db.mark_player_crawled(ptask.puuid, found_arena_matches=player_found)
                    stats.players_queried += 1
                    if on_progress:
                        on_progress(stats)
                    # As soon as we have enough pending matches to satisfy the run, switch to fetching!
                    if discovered_in_round >= (max_matches - stats.matches_fetched):
                        break

                if discovered_in_round == 0:
                    empty_discovery_rounds += 1
                    if empty_discovery_rounds >= 10:
                        stats.stopped_reason = "no_arena_matches_found"
                        break

        except KeyboardInterrupt:
            stats.stopped_reason = "interrupted_by_user"
            logger.info("Crawl interrupted by user; flushing buffered matches safely...")
        except RiotAuthError:
            stats.stopped_reason = "auth_error"
            raise
        finally:
            flush_buffers()

        return stats
