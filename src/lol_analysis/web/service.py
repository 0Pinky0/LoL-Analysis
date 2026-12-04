"""Thread-safe DuckDB + Riot API query service for the Riot-compliant Arena Web Demo.

Supports 3v3v3v3v3v3 Arena (Queue 1750 / 1740: 18 players, 6 teams of 3, Top 3 wins)
as well as historical 2v2x8 Arena (Queue 1700: 16 players, 8 teams of 2, Top 4 wins).

Strict Riot Games Developer Policy compliance:
- Champion, teammate-pair synergy, and full 3-champion squad composition stats are exposed.
- Single-match personal history (including the augments/items chosen in that specific game)
  is exposed for player match review.
- Augment & Arena-item win rates, average placements, or statistical tier lists are
  STRICTLY EXCLUDED from all public web API responses.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict
from typing import Any

import duckdb

from lol_analysis.clients.riot_api import (
    RiotAPIError,
    RiotAuthError,
    RiotClient,
    RiotNotFoundError,
)
from lol_analysis.config import PLATFORM_TO_REGIONAL, Settings, platform_to_regional
from lol_analysis.etl.arena_etl import parse_arena_match
from lol_analysis.static_data.sync import DDRAGON_BASE

logger = logging.getLogger(__name__)

CDRAGON_PLUGIN_DEFAULT = (
    "https://raw.communitydragon.org/latest/plugins/rcp-be-lol-game-data/global/default/"
)
CDRAGON_GAME_BASE = "https://raw.communitydragon.org/latest/game/"

QUEUE_LABELS: dict[int, str] = {
    1750: "斗魂竞技场 3×6 (18人6队)",
    1740: "勇敢斗魂 3×6 (18人6队)",
    1700: "经典斗魂 2×8 (16人8队)",
    1710: "斗魂竞技场 (1710)",
}

SILVER_WEB_TABLES = [
    "dim_champions",
    "dim_items",
    "dim_augments",
    "dim_queues",
    "dim_summoner_spells",
    "fact_arena_matches",
    "fact_arena_bans",
    "fact_arena_subteams",
    "fact_arena_synergy_pairs",
    "fact_arena_participants",
]


def build_champion_icon_url(ddragon_version: str, champion_key: str) -> str:
    if not champion_key:
        return ""
    return f"{DDRAGON_BASE}/cdn/{ddragon_version}/img/champion/{champion_key}.png"


def build_cdragon_asset_url(raw_path: str | None) -> str:
    """Convert CDragon icon paths into browser-loadable HTTPS URLs."""
    if not raw_path:
        return ""
    path = raw_path.strip()
    if path.startswith("http://") or path.startswith("https://"):
        return path
    lower = path.lower()
    prefix = "/lol-game-data/assets/"
    if lower.startswith(prefix):
        return f"{CDRAGON_PLUGIN_DEFAULT}{lower[len(prefix):]}"
    if lower.startswith("assets/"):
        return f"{CDRAGON_GAME_BASE}{lower}"
    if lower.startswith("/assets/"):
        return f"{CDRAGON_GAME_BASE}{lower[1:]}"
    return ""


def _read_ddragon_version_for_patch(settings: Settings, patch: str) -> str:
    manifest_path = settings.static_dir_path / "raw" / patch / "manifest.json"
    if manifest_path.exists():
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            ver = str(data.get("ddragon_version", "")).strip()
            if ver:
                return ver
        except Exception:
            pass
    return f"{patch}.1" if "." in patch else "16.23.1"


def _parse_int_list_json(raw: Any) -> list[int]:
    if isinstance(raw, list):
        return [int(x) for x in raw if str(x).lstrip("-").isdigit() and int(x) > 0]
    if isinstance(raw, str) and raw.strip():
        try:
            arr = json.loads(raw)
            if isinstance(arr, list):
                return [int(x) for x in arr if str(x).lstrip("-").isdigit() and int(x) > 0]
        except Exception:
            pass
    return []


class _TTLCache:
    def __init__(self, ttl_seconds: int = 600, max_entries: int = 256) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._data: dict[str, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if now >= expires_at:
                self._data.pop(key, None)
                return None
            return value

    def set(self, key: str, value: Any) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._data) >= self._max:
                oldest_key = min(self._data, key=lambda k: self._data[k][0])
                self._data.pop(oldest_key, None)
            self._data[key] = (now + self._ttl, value)


class ArenaWebService:
    """Read-only analytical & live-review service backed by in-memory DuckDB over Silver Parquets."""

    def __init__(
        self,
        settings: Settings,
        riot_client_factory: Any | None = None,
    ) -> None:
        self.settings = settings
        self._riot_client_factory = riot_client_factory
        self._lock = threading.RLock()
        self._conn = duckdb.connect(":memory:")
        self._conn.execute("SET memory_limit='128MB';")
        self._conn.execute("SET threads=1;")
        self._views: set[str] = set()
        self._advisors: dict[str, Any] = {}
        self._player_cache = _TTLCache(ttl_seconds=settings.web.player_cache_ttl_seconds)
        self._live_match_cache = _TTLCache(
            ttl_seconds=max(settings.web.player_cache_ttl_seconds, 1800),
            max_entries=512,
        )
        self.reload_views()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def reload_views(self) -> list[str]:
        """Register in-memory views over Silver Parquet files (no lock conflict with crawler)."""
        with self._lock:
            registered: set[str] = set()
            for tbl in SILVER_WEB_TABLES:
                tbl_dir = self.settings.silver_dir_path / tbl
                if not tbl_dir.exists() or not any(tbl_dir.rglob("*.parquet")):
                    continue
                glob_expr = (tbl_dir / "**" / "*.parquet").as_posix()
                self._conn.execute(
                    f"""
                    CREATE OR REPLACE VIEW {tbl} AS
                    SELECT * FROM read_parquet('{glob_expr}', hive_partitioning = true, union_by_name = true)
                    """
                )
                registered.add(tbl)
            self._views = registered
            return sorted(registered)

    def _query_dicts(self, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
        with self._lock:
            cur = self._conn.execute(sql, params or [])
            cols = [desc[0] for desc in (cur.description or [])]
            return [dict(zip(cols, row, strict=False)) for row in cur.fetchall()]

    def _list_patches(self) -> tuple[list[str], list[str]]:
        match_patches: list[str] = []
        static_patches: list[str] = []
        if "fact_arena_matches" in self._views:
            rows = self._query_dicts(
                "SELECT DISTINCT patch FROM fact_arena_matches ORDER BY patch DESC"
            )
            match_patches = [str(r["patch"]) for r in rows]
        if "dim_champions" in self._views:
            rows = self._query_dicts("SELECT DISTINCT patch FROM dim_champions ORDER BY patch DESC")
            static_patches = [str(r["patch"]) for r in rows]
        return match_patches, static_patches

    def _resolve_static_patch(self, preferred_patch: str | None) -> str:
        match_patches, static_patches = self._list_patches()
        if preferred_patch and preferred_patch in static_patches:
            return preferred_patch
        if match_patches and match_patches[0] in static_patches:
            return match_patches[0]
        if static_patches:
            return static_patches[0]
        return preferred_patch or "16.23"

    def _load_static_lookups(
        self, patch: str
    ) -> tuple[str, dict[int, dict[str, Any]], dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
        resolved_patch = self._resolve_static_patch(patch)
        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved_patch)
        champs: dict[int, dict[str, Any]] = {}
        augs: dict[int, dict[str, Any]] = {}
        items: dict[int, dict[str, Any]] = {}

        if "dim_champions" in self._views:
            for r in self._query_dicts(
                "SELECT champion_id, champion_key, name_zh, name_en FROM dim_champions WHERE patch = ?",
                [resolved_patch],
            ):
                cid = int(r["champion_id"])
                champs[cid] = {
                    "champion_id": cid,
                    "champion_key": r["champion_key"],
                    "name_zh": r["name_zh"],
                    "name_en": r["name_en"],
                    "icon_url": build_champion_icon_url(dd_ver, str(r["champion_key"])),
                }

        if "dim_augments" in self._views:
            for r in self._query_dicts(
                """
                SELECT augment_id, name_zh, name_en, rarity, rarity_zh, desc_zh, icon_small, icon_large
                FROM dim_augments
                WHERE patch = ?
                """,
                [resolved_patch],
            ):
                aid = int(r["augment_id"])
                augs[aid] = {
                    "augment_id": aid,
                    "name_zh": r["name_zh"] or r["name_en"] or str(aid),
                    "name_en": r["name_en"] or "",
                    "rarity": r["rarity"],
                    "rarity_zh": r["rarity_zh"],
                    "desc_zh": r["desc_zh"] or "",
                    "icon_url": build_cdragon_asset_url(r["icon_small"] or r["icon_large"]),
                }

        if "dim_items" in self._views:
            for r in self._query_dicts(
                """
                SELECT item_id, name_zh, name_en, item_category, price_total, description_plain, icon_path
                FROM dim_items
                WHERE patch = ?
                """,
                [resolved_patch],
            ):
                iid = int(r["item_id"])
                icon = build_cdragon_asset_url(r["icon_path"])
                if not icon and r["icon_path"]:
                    icon = f"{DDRAGON_BASE}/cdn/{dd_ver}/img/item/{r['icon_path']}"
                items[iid] = {
                    "item_id": iid,
                    "name_zh": r["name_zh"] or r["name_en"] or str(iid),
                    "name_en": r["name_en"] or "",
                    "item_category": r["item_category"],
                    "price_total": int(r["price_total"] or 0),
                    "description_plain": r["description_plain"] or "",
                    "icon_url": icon,
                }

        return dd_ver, champs, augs, items

    # --- Public Compliant Read Methods ---

    def get_health(self) -> dict[str, Any]:
        match_patches, static_patches = self._list_patches()
        total_matches = 0
        if "fact_arena_matches" in self._views:
            rows = self._query_dicts("SELECT COUNT(*) AS cnt FROM fact_arena_matches")
            total_matches = int(rows[0]["cnt"]) if rows else 0
        return {
            "status": "ok",
            "app_name": self.settings.web.app_name,
            "match_patches": match_patches,
            "static_patches": static_patches,
            "matches_indexed": total_matches,
            "riot_api_configured": self.settings.try_load_api_key() is not None,
            "riot_txt_configured": self.settings.load_riot_txt() is not None,
        }

    def get_overview(self) -> dict[str, Any]:
        match_patches, static_patches = self._list_patches()
        default_patch = (
            match_patches[0] if match_patches else (static_patches[0] if static_patches else "")
        )
        dd_ver = _read_ddragon_version_for_patch(self.settings, default_patch or "16.23")

        totals = {
            "total_matches": 0,
            "valid_matches": 0,
            "unique_players": 0,
            "champions_cataloged": 0,
            "augments_cataloged": 0,
            "arena_items_cataloged": 0,
        }
        patch_breakdown: list[dict[str, Any]] = []
        available_queues: list[dict[str, Any]] = []
        sample_players: list[dict[str, Any]] = []

        if "fact_arena_matches" in self._views:
            patch_breakdown = self._query_dicts(
                """
                SELECT
                    patch,
                    queue_id,
                    platform,
                    MAX(team_size) AS team_size,
                    COUNT(*) AS total_matches,
                    SUM(CASE WHEN is_valid_match THEN 1 ELSE 0 END) AS valid_matches,
                    ROUND(AVG(game_duration_sec) / 60.0, 1) AS avg_duration_min
                FROM fact_arena_matches
                GROUP BY patch, queue_id, platform
                ORDER BY patch DESC, queue_id DESC, total_matches DESC
                """
            )
            totals["total_matches"] = sum(int(r["total_matches"]) for r in patch_breakdown)
            totals["valid_matches"] = sum(int(r["valid_matches"]) for r in patch_breakdown)

            q_rows = self._query_dicts(
                """
                SELECT
                    queue_id,
                    MAX(team_size) AS team_size,
                    COUNT(*) AS total_matches
                FROM fact_arena_matches
                GROUP BY queue_id
                ORDER BY queue_id DESC
                """
            )
            for qr in q_rows:
                qid = int(qr["queue_id"])
                available_queues.append(
                    {
                        "queue_id": qid,
                        "team_size": int(qr["team_size"] or 3),
                        "label": QUEUE_LABELS.get(qid, f"Queue {qid}"),
                        "total_matches": int(qr["total_matches"]),
                    }
                )

        if "fact_arena_participants" in self._views:
            p_cnt = self._query_dicts(
                "SELECT COUNT(DISTINCT puuid) AS cnt FROM fact_arena_participants WHERE puuid != ''"
            )
            totals["unique_players"] = int(p_cnt[0]["cnt"]) if p_cnt else 0
            sample_players = self._query_dicts(
                """
                SELECT
                    riot_id,
                    platform,
                    MAX(team_size) AS team_size,
                    COUNT(*) AS games,
                    ROUND(AVG(placement), 2) AS avg_placement
                FROM fact_arena_participants
                WHERE riot_id LIKE '%#%'
                GROUP BY riot_id, platform
                ORDER BY MAX(team_size) DESC, games DESC, avg_placement ASC
                LIMIT 8
                """
            )

        static_ref_patch = self._resolve_static_patch(default_patch)
        if "dim_champions" in self._views:
            r = self._query_dicts(
                "SELECT COUNT(*) AS cnt FROM dim_champions WHERE patch = ?", [static_ref_patch]
            )
            totals["champions_cataloged"] = int(r[0]["cnt"]) if r else 0
        if "dim_augments" in self._views:
            r = self._query_dicts(
                "SELECT COUNT(*) AS cnt FROM dim_augments WHERE patch = ? AND in_arena_core = TRUE",
                [static_ref_patch],
            )
            totals["augments_cataloged"] = int(r[0]["cnt"]) if r else 0
        if "dim_items" in self._views:
            r = self._query_dicts(
                "SELECT COUNT(*) AS cnt FROM dim_items WHERE patch = ? AND is_arena_item = TRUE",
                [static_ref_patch],
            )
            totals["arena_items_cataloged"] = int(r[0]["cnt"]) if r else 0

        default_queue_id = available_queues[0]["queue_id"] if available_queues else 1750
        return {
            "app_name": self.settings.web.app_name,
            "default_patch": default_patch,
            "default_queue_id": default_queue_id,
            "match_patches": match_patches,
            "static_patches": static_patches,
            "available_queues": available_queues,
            "ddragon_version": dd_ver,
            "platforms": sorted(PLATFORM_TO_REGIONAL.keys()),
            "riot_api_configured": self.settings.try_load_api_key() is not None,
            "totals": totals,
            "patch_breakdown": patch_breakdown,
            "sample_players": sample_players,
        }

    def get_champion_stats(
        self,
        *,
        patch: str | None = None,
        queue_id: int | None = None,
        min_games: int = 1,
        search: str = "",
        sort_by: str = "avg_placement",
        limit: int = 200,
    ) -> dict[str, Any]:
        if not {"fact_arena_matches", "fact_arena_participants"}.issubset(self._views):
            return {"patch": patch or "", "queue_id": queue_id, "team_size": 3, "total_matches": 0, "items": []}

        match_patches, _ = self._list_patches()
        selected_patch = patch or (match_patches[0] if match_patches else "")
        dd_ver = _read_ddragon_version_for_patch(self.settings, selected_patch or "16.23")

        m_clauses = ["is_valid_match = TRUE"]
        m_params: list[Any] = []
        if selected_patch:
            m_clauses.append("patch = ?")
            m_params.append(selected_patch)
        if queue_id is not None:
            m_clauses.append("queue_id = ?")
            m_params.append(queue_id)

        meta_rows = self._query_dicts(
            f"SELECT COUNT(*) AS cnt, COALESCE(MAX(team_size), 3) AS team_size, COALESCE(MAX(top_half_cutoff), 3) AS cutoff FROM fact_arena_matches WHERE {' AND '.join(m_clauses)}",
            m_params,
        )
        total_matches = int(meta_rows[0]["cnt"]) if meta_rows else 0
        team_size = int(meta_rows[0]["team_size"]) if meta_rows else 3
        top_half_cutoff = int(meta_rows[0]["cutoff"]) if meta_rows else 3

        p_clauses = ["m.is_valid_match = TRUE", "p.placement > 0"]
        p_params: list[Any] = []
        if selected_patch:
            p_clauses.append("p.patch = ?")
            p_params.append(selected_patch)
        if queue_id is not None:
            p_clauses.append("p.queue_id = ?")
            p_params.append(queue_id)

        champ_join = (
            "LEFT JOIN dim_champions dc ON p.patch = dc.patch AND p.champion_id = dc.champion_id"
            if "dim_champions" in self._views
            else ""
        )

        b_clauses = ["m.is_valid_match = TRUE"]
        b_params: list[Any] = []
        if selected_patch:
            b_clauses.append("b.patch = ?")
            b_params.append(selected_patch)
        if queue_id is not None:
            b_clauses.append("b.queue_id = ?")
            b_params.append(queue_id)

        ban_cte = (
            f"""
            ban_agg AS (
                SELECT
                    b.champion_id,
                    COUNT(DISTINCT b.match_id) AS matches_banned,
                    COUNT(*) AS ban_votes
                FROM fact_arena_bans b
                INNER JOIN fact_arena_matches m ON b.match_id = m.match_id
                WHERE {' AND '.join(b_clauses)}
                GROUP BY b.champion_id
            ),
            """
            if "fact_arena_bans" in self._views
            else "ban_agg AS (SELECT CAST(NULL AS INTEGER) AS champion_id, 0 AS matches_banned, 0 AS ban_votes WHERE FALSE),"
        )
        sql_params = (b_params if "fact_arena_bans" in self._views else []) + p_params

        sort_map = {
            "avg_placement": "avg_placement ASC, games DESC",
            "win_rate": "win_rate DESC, games DESC",
            "top4_rate": "win_rate DESC, games DESC",
            "top1_rate": "top1_rate DESC, games DESC",
            "games": "games DESC, avg_placement ASC",
            "ban_rate": "ban_rate DESC, games DESC",
            "avg_damage": "avg_damage DESC, games DESC",
            "avg_dpm": "avg_dpm DESC, games DESC",
        }
        order_clause = sort_map.get(sort_by, sort_map["avg_placement"])

        name_zh_expr = (
            "COALESCE(dc.name_zh, p.champion_name)"
            if "dim_champions" in self._views
            else "p.champion_name"
        )
        name_en_expr = (
            "COALESCE(dc.name_en, p.champion_name)"
            if "dim_champions" in self._views
            else "p.champion_name"
        )
        key_expr = (
            "COALESCE(dc.champion_key, p.champion_name)"
            if "dim_champions" in self._views
            else "p.champion_name"
        )

        rows = self._query_dicts(
            f"""
            WITH {ban_cte}
            champ_agg AS (
                SELECT
                    p.champion_id,
                    ANY_VALUE({key_expr}) AS champion_key,
                    ANY_VALUE({name_zh_expr}) AS name_zh,
                    ANY_VALUE({name_en_expr}) AS name_en,
                    COUNT(*) AS games,
                    ROUND(AVG(p.placement), 2) AS avg_placement,
                    ROUND(AVG(CASE WHEN p.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                    ROUND(AVG(CASE WHEN p.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                    ROUND(AVG(CASE WHEN p.is_top4 THEN 1.0 ELSE 0.0 END), 4) AS top4_rate,
                    ROUND(AVG(p.kills), 1) AS avg_kills,
                    ROUND(AVG(p.deaths), 1) AS avg_deaths,
                    ROUND(AVG(p.assists), 1) AS avg_assists,
                    ROUND(AVG(p.damage_to_champions), 0) AS avg_damage,
                    ROUND(AVG(p.damage_to_champions * 60.0 / NULLIF(p.time_played_sec, 0)), 0) AS avg_dpm,
                    ROUND(AVG(p.heals_on_teammates + p.shielded_on_teammates), 0) AS avg_heal_shield
                FROM fact_arena_participants p
                INNER JOIN fact_arena_matches m ON p.match_id = m.match_id
                {champ_join}
                WHERE {' AND '.join(p_clauses)}
                GROUP BY p.champion_id
            )
            SELECT
                c.*,
                COALESCE(b.matches_banned, 0) AS matches_banned,
                COALESCE(b.ban_votes, 0) AS ban_votes,
                ROUND(COALESCE(b.matches_banned, 0) * 1.0 / NULLIF({max(total_matches, 1)}, 0), 4) AS ban_rate
            FROM champ_agg c
            LEFT JOIN ban_agg b ON c.champion_id = b.champion_id
            WHERE c.games >= ?
            ORDER BY {order_clause}
            LIMIT ?
            """,
            [*sql_params, max(1, min_games), max(1, min(limit, 300))],
        )

        q = search.strip().lower()
        # Optionally enrich with realized 3x6 archetype & polymorphism entropy if Gold research exists
        adv_lookup: dict[int, dict[str, Any]] = {}
        adv = self._get_advisor(selected_patch or "16.23")
        if adv is not None:
            adv_lookup = adv.champions

        items: list[dict[str, Any]] = []
        for r in rows:
            cid = int(r["champion_id"])
            cinfo = adv_lookup.get(cid, {})
            title_zh = str(cinfo.get("title_zh") or "")
            if (
                q
                and q not in str(r["name_zh"]).lower()
                and q not in str(r["name_en"]).lower()
                and q not in title_zh.lower()
            ):
                continue
            r["icon_url"] = build_champion_icon_url(dd_ver, str(r["champion_key"]))
            r["title_zh"] = title_zh
            r["top1_archetype"] = str(cinfo.get("top1_archetype") or "")
            r["official_subclass"] = str(cinfo.get("official_subclass") or "")
            r["polymorphism_entropy"] = (
                round(float(cinfo["polymorphism_entropy"]), 3)
                if "polymorphism_entropy" in cinfo
                else None
            )
            items.append(r)

        return {
            "patch": selected_patch,
            "queue_id": queue_id,
            "team_size": team_size,
            "top_half_cutoff": top_half_cutoff,
            "total_matches": total_matches,
            "items": items,
        }

    def get_duo_stats(
        self,
        *,
        patch: str | None = None,
        queue_id: int | None = None,
        min_games: int = 1,
        search: str = "",
        limit: int = 60,
    ) -> dict[str, Any]:
        """Teammate 2-champion synergy cores (exploded from 3-man squads in 3x6, or duos in 2x8)."""
        source_tbl = (
            "fact_arena_synergy_pairs"
            if "fact_arena_synergy_pairs" in self._views
            else "fact_arena_subteams"
        )
        if not {"fact_arena_matches", source_tbl}.issubset(self._views):
            return {"patch": patch or "", "queue_id": queue_id, "items": []}

        match_patches, _ = self._list_patches()
        selected_patch = patch or (match_patches[0] if match_patches else "")
        dd_ver = _read_ddragon_version_for_patch(self.settings, selected_patch or "16.23")

        clauses = ["m.is_valid_match = TRUE", "s.placement > 0"]
        params: list[Any] = []
        if selected_patch:
            clauses.append("s.patch = ?")
            params.append(selected_patch)
        if queue_id is not None:
            clauses.append("s.queue_id = ?")
            params.append(queue_id)

        key_col = "pair_key" if source_tbl == "fact_arena_synergy_pairs" else "duo_key"
        has_dim = "dim_champions" in self._views
        duo_join = (
            """
            LEFT JOIN dim_champions dc1 ON s.patch = dc1.patch AND s.champion_id_1 = dc1.champion_id
            LEFT JOIN dim_champions dc2 ON s.patch = dc2.patch AND s.champion_id_2 = dc2.champion_id
            """
            if has_dim
            else ""
        )
        rows = self._query_dicts(
            f"""
            SELECT
                s.{key_col} AS pair_key,
                s.champion_id_1,
                s.champion_id_2,
                MAX(s.team_size) AS team_size,
                ANY_VALUE({'COALESCE(dc1.champion_key, \'\')' if has_dim else '\'\''}) AS key_1,
                ANY_VALUE({'COALESCE(dc2.champion_key, \'\')' if has_dim else '\'\''}) AS key_2,
                ANY_VALUE({'COALESCE(dc1.name_zh, CAST(s.champion_id_1 AS VARCHAR))' if has_dim else 'CAST(s.champion_id_1 AS VARCHAR)'}) AS champ_1_zh,
                ANY_VALUE({'COALESCE(dc2.name_zh, CAST(s.champion_id_2 AS VARCHAR))' if has_dim else 'CAST(s.champion_id_2 AS VARCHAR)'}) AS champ_2_zh,
                ANY_VALUE({'COALESCE(dc1.name_en, \'\')' if has_dim else '\'\''}) AS champ_1_en,
                ANY_VALUE({'COALESCE(dc2.name_en, \'\')' if has_dim else '\'\''}) AS champ_2_en,
                COUNT(*) AS games,
                ROUND(AVG(s.placement), 2) AS avg_placement,
                ROUND(AVG(CASE WHEN s.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                ROUND(AVG(CASE WHEN s.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                ROUND(AVG(CASE WHEN s.is_top4 THEN 1.0 ELSE 0.0 END), 4) AS top4_rate,
                ROUND(AVG(s.team_damage_to_champions), 0) AS avg_team_damage
            FROM {source_tbl} s
            INNER JOIN fact_arena_matches m ON s.match_id = m.match_id
            {duo_join}
            WHERE {' AND '.join(clauses)}
            GROUP BY s.{key_col}, s.champion_id_1, s.champion_id_2
            HAVING COUNT(*) >= ?
            ORDER BY games DESC, avg_placement ASC
            LIMIT ?
            """,
            [*params, max(1, min_games), max(1, min(limit, 200))],
        )

        q = search.strip().lower()
        items: list[dict[str, Any]] = []
        for r in rows:
            haystack = (
                f"{r['champ_1_zh']} {r['champ_2_zh']} {r['champ_1_en']} {r['champ_2_en']}".lower()
            )
            if q and q not in haystack:
                continue
            r["icon_1_url"] = build_champion_icon_url(dd_ver, str(r["key_1"]))
            r["icon_2_url"] = build_champion_icon_url(dd_ver, str(r["key_2"]))
            items.append(r)

        return {"patch": selected_patch, "queue_id": queue_id, "items": items}

    def get_comp_stats(
        self,
        *,
        patch: str | None = None,
        queue_id: int | None = None,
        team_size: int | None = None,
        min_games: int = 1,
        search: str = "",
        limit: int = 60,
    ) -> dict[str, Any]:
        """Full 3-champion squad (or legacy 2-champion duo) team composition stats."""
        if not {"fact_arena_matches", "fact_arena_subteams"}.issubset(self._views):
            return {"patch": patch or "", "queue_id": queue_id, "items": []}

        match_patches, _ = self._list_patches()
        selected_patch = patch or (match_patches[0] if match_patches else "")
        dd_ver = _read_ddragon_version_for_patch(self.settings, selected_patch or "16.23")

        clauses = ["m.is_valid_match = TRUE", "s.placement > 0"]
        params: list[Any] = []
        if selected_patch:
            clauses.append("s.patch = ?")
            params.append(selected_patch)
        if queue_id is not None:
            clauses.append("s.queue_id = ?")
            params.append(queue_id)
        if team_size is not None:
            clauses.append("s.team_size = ?")
            params.append(team_size)

        has_dim = "dim_champions" in self._views
        comp_join = (
            """
            LEFT JOIN dim_champions dc1 ON s.patch = dc1.patch AND s.champion_id_1 = dc1.champion_id
            LEFT JOIN dim_champions dc2 ON s.patch = dc2.patch AND s.champion_id_2 = dc2.champion_id
            LEFT JOIN dim_champions dc3 ON s.patch = dc3.patch AND s.champion_id_3 = dc3.champion_id
            """
            if has_dim
            else ""
        )
        rows = self._query_dicts(
            f"""
            SELECT
                s.comp_key,
                s.team_size,
                s.champion_id_1,
                s.champion_id_2,
                s.champion_id_3,
                ANY_VALUE({'COALESCE(dc1.champion_key, \'\')' if has_dim else '\'\''}) AS key_1,
                ANY_VALUE({'COALESCE(dc2.champion_key, \'\')' if has_dim else '\'\''}) AS key_2,
                ANY_VALUE({'COALESCE(dc3.champion_key, \'\')' if has_dim else '\'\''}) AS key_3,
                ANY_VALUE({'COALESCE(dc1.name_zh, CAST(s.champion_id_1 AS VARCHAR))' if has_dim else 'CAST(s.champion_id_1 AS VARCHAR)'}) AS champ_1_zh,
                ANY_VALUE({'COALESCE(dc2.name_zh, CAST(s.champion_id_2 AS VARCHAR))' if has_dim else 'CAST(s.champion_id_2 AS VARCHAR)'}) AS champ_2_zh,
                ANY_VALUE({'CASE WHEN s.champion_id_3 > 0 THEN COALESCE(dc3.name_zh, CAST(s.champion_id_3 AS VARCHAR)) ELSE \'\' END' if has_dim else 'CASE WHEN s.champion_id_3 > 0 THEN CAST(s.champion_id_3 AS VARCHAR) ELSE \'\' END'}) AS champ_3_zh,
                ANY_VALUE({'COALESCE(dc1.name_en, \'\')' if has_dim else '\'\''}) AS champ_1_en,
                ANY_VALUE({'COALESCE(dc2.name_en, \'\')' if has_dim else '\'\''}) AS champ_2_en,
                ANY_VALUE({'COALESCE(dc3.name_en, \'\')' if has_dim else '\'\''}) AS champ_3_en,
                COUNT(*) AS games,
                ROUND(AVG(s.placement), 2) AS avg_placement,
                ROUND(AVG(CASE WHEN s.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                ROUND(AVG(CASE WHEN s.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                ROUND(AVG(s.team_damage_to_champions), 0) AS avg_team_damage
            FROM fact_arena_subteams s
            INNER JOIN fact_arena_matches m ON s.match_id = m.match_id
            {comp_join}
            WHERE {' AND '.join(clauses)}
            GROUP BY s.comp_key, s.team_size, s.champion_id_1, s.champion_id_2, s.champion_id_3
            HAVING COUNT(*) >= ?
            ORDER BY games DESC, avg_placement ASC
            LIMIT ?
            """,
            [*params, max(1, min_games), max(1, min(limit, 200))],
        )

        q = search.strip().lower()
        items: list[dict[str, Any]] = []
        for r in rows:
            haystack = (
                f"{r['champ_1_zh']} {r['champ_2_zh']} {r['champ_3_zh']} "
                f"{r['champ_1_en']} {r['champ_2_en']} {r['champ_3_en']}"
            ).lower()
            if q and q not in haystack:
                continue
            members = [
                {
                    "champion_id": int(r["champion_id_1"]),
                    "name_zh": r["champ_1_zh"],
                    "icon_url": build_champion_icon_url(dd_ver, str(r["key_1"])),
                },
                {
                    "champion_id": int(r["champion_id_2"]),
                    "name_zh": r["champ_2_zh"],
                    "icon_url": build_champion_icon_url(dd_ver, str(r["key_2"])),
                },
            ]
            if int(r["champion_id_3"] or 0) > 0:
                members.append(
                    {
                        "champion_id": int(r["champion_id_3"]),
                        "name_zh": r["champ_3_zh"],
                        "icon_url": build_champion_icon_url(dd_ver, str(r["key_3"])),
                    }
                )
            items.append(
                {
                    "comp_key": r["comp_key"],
                    "team_size": int(r["team_size"]),
                    "members": members,
                    "games": int(r["games"]),
                    "avg_placement": float(r["avg_placement"]),
                    "top1_rate": float(r["top1_rate"]),
                    "win_rate": float(r["win_rate"]),
                    "avg_team_damage": float(r["avg_team_damage"] or 0),
                }
            )

        return {"patch": selected_patch, "queue_id": queue_id, "items": items}

    def get_codex_augments(
        self,
        *,
        patch: str | None = None,
        rarity: str = "",
        arena_only: bool = True,
        search: str = "",
    ) -> dict[str, Any]:
        """Pure Encyclopedia endpoint for Arena Augments — STRICTLY NO winrate/placement metrics."""
        if "dim_augments" not in self._views:
            return {"patch": patch or "", "items": []}

        resolved_patch = self._resolve_static_patch(patch)
        clauses = ["patch = ?"]
        params: list[Any] = [resolved_patch]
        if arena_only:
            clauses.append("in_arena_core = TRUE")
        if rarity:
            clauses.append("rarity = ?")
            params.append(rarity)

        rows = self._query_dicts(
            f"""
            SELECT
                augment_id,
                api_name,
                name_zh,
                name_en,
                rarity,
                rarity_zh,
                in_arena_core,
                desc_zh,
                desc_en,
                icon_small,
                icon_large
            FROM dim_augments
            WHERE {' AND '.join(clauses)}
            ORDER BY
                CASE rarity
                    WHEN 'kPrismatic' THEN 1
                    WHEN 'kGold' THEN 2
                    WHEN 'kSilver' THEN 3
                    ELSE 4
                END,
                name_zh ASC
            """,
            params,
        )

        q = search.strip().lower()
        items: list[dict[str, Any]] = []
        for r in rows:
            haystack = f"{r['name_zh']} {r['name_en']} {r['desc_zh']} {r['api_name']}".lower()
            if q and q not in haystack:
                continue
            items.append(
                {
                    "augment_id": int(r["augment_id"]),
                    "name_zh": r["name_zh"],
                    "name_en": r["name_en"],
                    "rarity": r["rarity"],
                    "rarity_zh": r["rarity_zh"],
                    "in_arena_core": bool(r["in_arena_core"]),
                    "desc_zh": r["desc_zh"],
                    "icon_url": build_cdragon_asset_url(r["icon_small"] or r["icon_large"]),
                }
            )
        return {"patch": resolved_patch, "items": items}

    def get_codex_items(
        self,
        *,
        patch: str | None = None,
        category: str = "prismatic",
        search: str = "",
    ) -> dict[str, Any]:
        """Pure Encyclopedia endpoint for Arena Items — STRICTLY NO winrate/placement metrics."""
        if "dim_items" not in self._views:
            return {"patch": patch or "", "items": []}

        resolved_patch = self._resolve_static_patch(patch)
        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved_patch)
        clauses = ["patch = ?"]
        params: list[Any] = [resolved_patch]
        if category == "all_arena":
            clauses.append("is_arena_item = TRUE")
        elif category and category != "all":
            clauses.append("item_category = ?")
            params.append(category)

        rows = self._query_dicts(
            f"""
            SELECT
                item_id,
                name_zh,
                name_en,
                item_category,
                is_arena_item,
                price_total,
                description_plain,
                icon_path
            FROM dim_items
            WHERE {' AND '.join(clauses)}
            ORDER BY price_total DESC, item_id ASC
            """,
            params,
        )

        q = search.strip().lower()
        items: list[dict[str, Any]] = []
        for r in rows:
            haystack = f"{r['name_zh']} {r['name_en']} {r['description_plain']}".lower()
            if q and q not in haystack:
                continue
            icon = build_cdragon_asset_url(r["icon_path"])
            if not icon and r["icon_path"]:
                icon = f"{DDRAGON_BASE}/cdn/{dd_ver}/img/item/{r['icon_path']}"
            items.append(
                {
                    "item_id": int(r["item_id"]),
                    "name_zh": r["name_zh"],
                    "name_en": r["name_en"],
                    "item_category": r["item_category"],
                    "price_total": int(r["price_total"] or 0),
                    "description_plain": r["description_plain"],
                    "icon_url": icon,
                }
            )
        return {"patch": resolved_patch, "items": items}

    # --- Personal Match Review (Local Silver + Optional Live Riot API with TTL Cache) ---

    def _enrich_participant(
        self,
        p: dict[str, Any],
        champs: dict[int, dict[str, Any]],
        augs: dict[int, dict[str, Any]],
        items: dict[int, dict[str, Any]],
        dd_ver: str,
    ) -> dict[str, Any]:
        cid = int(p["champion_id"])
        c_info = champs.get(cid, {})

        mate_cids = _parse_int_list_json(p.get("teammate_champion_ids_json"))
        if not mate_cids:
            fallback_pid = int(p.get("partner_champion_id") or 0)
            if fallback_pid > 0:
                mate_cids = [fallback_pid]

        teammates = []
        for mcid in mate_cids:
            m_info = champs.get(mcid, {})
            teammates.append(
                {
                    "champion_id": mcid,
                    "name_zh": m_info.get("name_zh") or str(mcid),
                    "icon_url": m_info.get("icon_url", ""),
                }
            )

        aug_list = []
        for slot in range(1, 7):
            aid = int(p.get(f"augment_{slot}") or 0)
            if aid <= 0:
                continue
            a_info = augs.get(aid)
            aug_list.append(
                a_info
                or {
                    "augment_id": aid,
                    "name_zh": f"强化 #{aid}",
                    "name_en": "",
                    "rarity": "unknown",
                    "rarity_zh": "未知",
                    "desc_zh": "",
                    "icon_url": "",
                }
            )

        item_list = []
        for slot in range(6):
            iid = int(p.get(f"item_{slot}") or 0)
            if iid <= 0:
                continue
            i_info = items.get(iid)
            item_list.append(
                i_info
                or {
                    "item_id": iid,
                    "name_zh": f"装备 #{iid}",
                    "name_en": "",
                    "item_category": "standard",
                    "price_total": 0,
                    "description_plain": "",
                    "icon_url": f"{DDRAGON_BASE}/cdn/{dd_ver}/img/item/{iid}.png",
                }
            )

        team_size = int(p.get("team_size") or (len(teammates) + 1) or 3)
        placement = int(p.get("placement") or 0)
        is_top_half = bool(
            p.get("is_top_half")
            if p.get("is_top_half") is not None
            else (1 <= placement <= (3 if team_size == 3 else 4))
        )

        return {
            "participant_id": int(p["participant_id"]),
            "riot_id": p.get("riot_id") or "Unknown",
            "champion_id": cid,
            "champion_name_zh": c_info.get("name_zh") or p.get("champion_name") or str(cid),
            "champion_icon_url": c_info.get("icon_url")
            or build_champion_icon_url(dd_ver, str(p.get("champion_name", ""))),
            "team_size": team_size,
            "teammates": teammates,
            "partner_name_zh": " + ".join(t["name_zh"] for t in teammates),
            "subteam_id": int(p.get("subteam_id") or 0),
            "placement": placement,
            "is_top1": bool(p.get("is_top1")),
            "is_top_half": is_top_half,
            "is_top4": bool(p.get("is_top4")),
            "kills": int(p.get("kills") or 0),
            "deaths": int(p.get("deaths") or 0),
            "assists": int(p.get("assists") or 0),
            "damage_to_champions": int(p.get("damage_to_champions") or 0),
            "damage_taken": int(p.get("damage_taken") or 0),
            "total_heal": int(p.get("total_heal") or 0),
            "heals_on_teammates": int(p.get("heals_on_teammates") or 0),
            "shielded_on_teammates": int(p.get("shielded_on_teammates") or 0),
            "gold_earned": int(p.get("gold_earned") or 0),
            "time_played_sec": int(p.get("time_played_sec") or 0),
            "augments": aug_list,
            "items": item_list,
        }

    def _summarize_player_matches(
        self,
        riot_id: str,
        platform: str,
        source: str,
        matches: list[dict[str, Any]],
        notice: str = "",
    ) -> dict[str, Any]:
        total = len(matches)
        valid_placements = [m["player"]["placement"] for m in matches if m["player"]["placement"] > 0]
        avg_place = (
            round(sum(valid_placements) / len(valid_placements), 2) if valid_placements else 0.0
        )
        top1 = sum(1 for m in matches if m["player"]["is_top1"])
        wins = sum(1 for m in matches if m["player"]["is_top_half"])

        champ_counts: dict[str, dict[str, Any]] = {}
        for m in matches:
            p = m["player"]
            key = p["champion_name_zh"]
            entry = champ_counts.setdefault(
                key,
                {
                    "champion_name_zh": key,
                    "icon_url": p["champion_icon_url"],
                    "games": 0,
                    "placements": [],
                },
            )
            entry["games"] += 1
            if p["placement"] > 0:
                entry["placements"].append(p["placement"])

        recent_champions = sorted(
            [
                {
                    "champion_name_zh": v["champion_name_zh"],
                    "icon_url": v["icon_url"],
                    "games": v["games"],
                    "avg_placement": round(sum(v["placements"]) / len(v["placements"]), 2)
                    if v["placements"]
                    else 0.0,
                }
                for v in champ_counts.values()
            ],
            key=lambda x: (-x["games"], x["avg_placement"]),
        )[:5]

        return {
            "riot_id": riot_id,
            "platform": platform,
            "source": source,
            "notice": notice,
            "summary": {
                "games": total,
                "avg_placement": avg_place,
                "top1_count": top1,
                "win_count": wins,
                "win_rate": round(wins / total, 4) if total else 0.0,
                "top4_count": wins,
                "top4_rate": round(wins / total, 4) if total else 0.0,
                "recent_champions": recent_champions,
            },
            "matches": matches,
        }

    def _search_player_local(self, riot_id: str, platform: str) -> dict[str, Any] | None:
        if not {"fact_arena_matches", "fact_arena_participants"}.issubset(self._views):
            return None

        rows = self._query_dicts(
            """
            SELECT
                p.*,
                m.game_duration_sec,
                m.game_start_utc,
                m.participant_count,
                m.subteam_count,
                m.top_half_cutoff
            FROM fact_arena_participants p
            INNER JOIN fact_arena_matches m ON p.match_id = m.match_id
            WHERE LOWER(p.riot_id) = LOWER(?)
              AND (? = '' OR LOWER(p.platform) = LOWER(?))
            ORDER BY m.game_creation_ms DESC
            LIMIT 20
            """,
            [riot_id.strip(), platform.strip(), platform.strip()],
        )
        if not rows:
            return None

        lookup_cache: dict[str, tuple[Any, ...]] = {}
        match_cards: list[dict[str, Any]] = []
        actual_riot_id = str(rows[0]["riot_id"])
        actual_platform = str(rows[0]["platform"])

        for r in rows:
            patch = str(r["patch"])
            if patch not in lookup_cache:
                lookup_cache[patch] = self._load_static_lookups(patch)
            dd_ver, champs, augs, items = lookup_cache[patch]
            enriched = self._enrich_participant(r, champs, augs, items, dd_ver)
            qid = int(r["queue_id"] or 1750)
            match_cards.append(
                {
                    "match_id": r["match_id"],
                    "patch": patch,
                    "queue_id": qid,
                    "queue_label": QUEUE_LABELS.get(qid, f"Queue {qid}"),
                    "game_duration_sec": int(r["game_duration_sec"] or 0),
                    "game_start_utc": r["game_start_utc"] or "",
                    "participant_count": int(r["participant_count"] or 18),
                    "subteam_count": int(r.get("subteam_count") or 6),
                    "team_size": enriched["team_size"],
                    "top_half_cutoff": int(r.get("top_half_cutoff") or 3),
                    "player": enriched,
                }
            )

        return self._summarize_player_matches(
            actual_riot_id,
            actual_platform,
            source="local_cache",
            matches=match_cards,
        )

    def _build_match_detail_from_parsed(
        self,
        match_row: dict[str, Any],
        ban_rows: list[dict[str, Any]],
        participant_rows: list[dict[str, Any]],
    ) -> dict[str, Any]:
        patch = str(match_row["patch"])
        dd_ver, champs, augs, items = self._load_static_lookups(patch)

        enriched_players = [
            self._enrich_participant(p, champs, augs, items, dd_ver) for p in participant_rows
        ]
        by_subteam: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for ep in enriched_players:
            by_subteam[ep["subteam_id"]].append(ep)

        subteam_count = int(match_row.get("subteam_count") or len(by_subteam) or 6)
        team_size = int(match_row.get("team_size") or 3)
        top_half_cutoff = int(match_row.get("top_half_cutoff") or max(1, subteam_count // 2))

        subteams = []
        for st_id, members in by_subteam.items():
            place = members[0]["placement"] if members else 99
            subteams.append(
                {
                    "subteam_id": st_id,
                    "team_size": len(members),
                    "placement": place,
                    "is_top1": place == 1,
                    "is_top_half": 1 <= place <= top_half_cutoff,
                    "is_top4": 1 <= place <= 4,
                    "members": members,
                }
            )
        subteams.sort(key=lambda x: (x["placement"] if x["placement"] > 0 else 99, x["subteam_id"]))

        bans = []
        for b in ban_rows:
            cid = int(b["champion_id"])
            c_info = champs.get(cid, {})
            bans.append(
                {
                    "champion_id": cid,
                    "name_zh": c_info.get("name_zh", str(cid)),
                    "icon_url": c_info.get("icon_url", ""),
                }
            )

        qid = int(match_row["queue_id"] or 1750)
        return {
            "match_id": match_row["match_id"],
            "platform": match_row["platform"],
            "patch": patch,
            "queue_id": qid,
            "queue_label": QUEUE_LABELS.get(qid, f"Queue {qid}"),
            "game_duration_sec": int(match_row["game_duration_sec"] or 0),
            "game_start_utc": match_row.get("game_start_utc", ""),
            "participant_count": int(match_row.get("participant_count") or len(enriched_players)),
            "subteam_count": subteam_count,
            "team_size": team_size,
            "top_half_cutoff": top_half_cutoff,
            "bans": bans,
            "subteams": subteams,
        }

    def search_player_review(
        self,
        *,
        riot_id: str,
        platform: str = "kr",
        mode: str = "auto",
    ) -> dict[str, Any]:
        cleaned = riot_id.strip()
        if "#" not in cleaned:
            raise ValueError("请输入完整 Riot ID（格式：玩家名#标签，例如 Faker#KR1）")

        plat = platform.strip().lower()
        platform_to_regional(plat)

        if mode == "local":
            local = self._search_player_local(cleaned, plat)
            if local:
                return local
            return self._summarize_player_matches(
                cleaned,
                plat,
                source="local_cache",
                matches=[],
                notice="本地索引库中暂未收录该玩家的斗魂对局。",
            )

        cache_key = f"{plat}:{cleaned.lower()}"
        cached = self._player_cache.get(cache_key)
        if cached is not None:
            return cached

        api_key = self.settings.try_load_api_key()
        if not api_key and self._riot_client_factory is None:
            local = self._search_player_local(cleaned, plat)
            if local:
                local["notice"] = "未配置 Riot API Key，已展示本地索引库中的历史对局。"
                return local
            return self._summarize_player_matches(
                cleaned,
                plat,
                source="local_cache",
                matches=[],
                notice="当前未配置有效 Riot API Key，且本地库中未收录该玩家。",
            )

        game_name, tag_line = cleaned.split("#", 1)
        try:
            client = (
                self._riot_client_factory()
                if self._riot_client_factory is not None
                else RiotClient.from_settings(self.settings)
            )
            with client:
                acc = client.get_account_by_riot_id(plat, game_name, tag_line)
                puuid = str(acc.get("puuid", ""))
                canonical_rid = f"{acc.get('gameName', game_name)}#{acc.get('tagLine', tag_line)}"
                if not puuid:
                    raise RiotNotFoundError(404, "PUUID missing", "account-v1")

                # Check primary 3x6 Arena queues first, falling back to Bravery 3x6 / legacy 2x8
                candidate_queues = list(
                    dict.fromkeys(
                        [
                            *self.settings.arena.queue_ids,
                            *self.settings.arena.review_fallback_queue_ids,
                        ]
                    )
                )
                mids: list[str] = []
                for qid in candidate_queues:
                    found = client.get_match_ids_by_puuid(
                        plat,
                        puuid,
                        queue=qid,
                        start=0,
                        count=self.settings.web.live_player_match_limit,
                    )
                    if found:
                        mids = found
                        break

                match_cards: list[dict[str, Any]] = []
                lookup_cache: dict[str, tuple[Any, ...]] = {}

                for mid in mids:
                    cached_detail = self._live_match_cache.get(mid)
                    if cached_detail is None:
                        payload = client.get_match(plat, mid)
                        m_row, b_rows, _, _, p_rows, _, _ = parse_arena_match(
                            payload,
                            min_valid_duration=self.settings.arena.min_valid_duration_seconds,
                        )
                        detail = self._build_match_detail_from_parsed(m_row, b_rows, p_rows)
                        self._live_match_cache.set(mid, (detail, p_rows, m_row))
                        cached_detail = (detail, p_rows, m_row)

                    detail, p_rows, m_row = cached_detail
                    patch = str(m_row["patch"])
                    if patch not in lookup_cache:
                        lookup_cache[patch] = self._load_static_lookups(patch)
                    dd_ver, champs, augs, items = lookup_cache[patch]

                    target_p = next((x for x in p_rows if x.get("puuid") == puuid), None)
                    if target_p is None:
                        continue
                    enriched = self._enrich_participant(target_p, champs, augs, items, dd_ver)
                    qid = int(m_row["queue_id"] or 1750)
                    match_cards.append(
                        {
                            "match_id": mid,
                            "patch": patch,
                            "queue_id": qid,
                            "queue_label": QUEUE_LABELS.get(qid, f"Queue {qid}"),
                            "game_duration_sec": int(m_row["game_duration_sec"] or 0),
                            "game_start_utc": m_row.get("game_start_utc", ""),
                            "participant_count": int(m_row.get("participant_count") or 18),
                            "subteam_count": int(m_row.get("subteam_count") or 6),
                            "team_size": enriched["team_size"],
                            "top_half_cutoff": int(m_row.get("top_half_cutoff") or 3),
                            "player": enriched,
                        }
                    )

            result = self._summarize_player_matches(
                canonical_rid,
                plat,
                source="riot_live",
                matches=match_cards,
                notice=""
                if match_cards
                else "该玩家在该大区近期没有斗魂竞技场（3×6 / 2×8）对局记录。",
            )
            self._player_cache.set(cache_key, result)
            return result

        except RiotNotFoundError:
            local = self._search_player_local(cleaned, plat)
            if local:
                return local
            return self._summarize_player_matches(
                cleaned,
                plat,
                source="riot_live",
                matches=[],
                notice=f"未在 {plat.upper()} 所属集群查到 Riot ID「{cleaned}」，请检查名称与标签。",
            )
        except (RiotAuthError, RiotAPIError) as exc:
            logger.warning("Live Riot API lookup failed for %s: %s", cleaned, exc)
            local = self._search_player_local(cleaned, plat)
            if local:
                local["notice"] = "实时 API 暂不可用，已自动回退展示本地索引库记录。"
                return local
            return self._summarize_player_matches(
                cleaned,
                plat,
                source="fallback",
                matches=[],
                notice="实时 Riot API 暂不可用，且本地库无此玩家记录。",
            )

    def get_match_detail(self, match_id: str) -> dict[str, Any] | None:
        cached = self._live_match_cache.get(match_id)
        if cached is not None:
            return cached[0]

        if not {"fact_arena_matches", "fact_arena_participants"}.issubset(self._views):
            return None

        m_rows = self._query_dicts(
            "SELECT * FROM fact_arena_matches WHERE match_id = ? LIMIT 1", [match_id]
        )
        if not m_rows:
            return None

        p_rows = self._query_dicts(
            "SELECT * FROM fact_arena_participants WHERE match_id = ? ORDER BY placement ASC, subteam_id ASC",
            [match_id],
        )
        b_rows = (
            self._query_dicts(
                "SELECT * FROM fact_arena_bans WHERE match_id = ? ORDER BY pick_turn ASC",
                [match_id],
            )
            if "fact_arena_bans" in self._views
            else []
        )
        return self._build_match_detail_from_parsed(m_rows[0], b_rows, p_rows)

    # --- Phase 2B Compliant Research Endpoints (3-Man Squad Advisor & 173-Champ Taxonomy Atlas) ---
    # Strictly Riot-compliant: ZERO augment winrates, ZERO Arena-item winrates, ZERO Stat Anvil winrates.

    def _resolve_research_patch(self, preferred_patch: str | None) -> str:
        research_root = self.settings.gold_dir_path / "research"
        if preferred_patch and (research_root / f"patch={preferred_patch}").exists():
            return preferred_patch
        if research_root.exists():
            dirs = sorted(
                (p.name.split("patch=", 1)[1] for p in research_root.glob("patch=*") if p.is_dir()),
                reverse=True,
            )
            if dirs:
                return dirs[0]
        return preferred_patch or "16.23"

    def _get_advisor(self, patch: str | None = None) -> Any | None:
        resolved = self._resolve_research_patch(patch)
        with self._lock:
            if resolved in self._advisors:
                return self._advisors[resolved]
        model_path = self.settings.gold_dir_path / "research" / f"patch={resolved}" / "advisor_model.json"
        if not model_path.exists():
            return None
        try:
            from lol_analysis.research.advisor import ArenaSquadAdvisor

            payload = json.loads(model_path.read_text(encoding="utf-8"))
            adv = ArenaSquadAdvisor(payload)
            with self._lock:
                self._advisors[resolved] = adv
            return adv
        except Exception as exc:
            logger.warning("Failed loading advisor_model.json for patch %s: %s", resolved, exc)
            return None

    def _read_research_parquet(self, patch: str, filename: str) -> list[dict[str, Any]]:
        path = self.settings.gold_dir_path / "research" / f"patch={patch}" / filename
        if not path.exists():
            return []
        return self._query_dicts(f"SELECT * FROM read_parquet('{path.as_posix()}')")

    def get_advisor_champions(self, *, patch: str | None = None) -> dict[str, Any]:
        """Return lightweight champion catalog & archetype metadata for the interactive Squad Advisor."""
        resolved = self._resolve_research_patch(patch)
        adv = self._get_advisor(resolved)
        if adv is None:
            return {"available": False, "patch": resolved, "champions": [], "archetypes": []}

        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved)
        champs: list[dict[str, Any]] = []
        for cid in adv.all_champ_ids:
            c = adv.champions[cid]
            champs.append(
                {
                    "champion_id": cid,
                    "champion_key": c.get("champion_key", ""),
                    "name_zh": c.get("name_zh", ""),
                    "title_zh": c.get("title_zh", ""),
                    "name_en": c.get("name_en", ""),
                    "icon_url": build_champion_icon_url(dd_ver, str(c.get("champion_key", ""))),
                    "official_class": c.get("official_class", ""),
                    "official_subclass": c.get("official_subclass", ""),
                    "top1_archetype_id": int(c.get("top1_archetype_id", 0)),
                    "top1_archetype": c.get("top1_archetype", ""),
                    "top2_archetype": c.get("top2_archetype", ""),
                    "polymorphism_entropy": float(c.get("polymorphism_entropy", 0.0)),
                    "games": int(c.get("games", 0)),
                    "eb_win_rate": float(c.get("eb_win_rate", 0.5)),
                    "eb_placement": float(c.get("eb_placement", 3.5)),
                    "raw_win_rate": float(c.get("raw_win_rate", 0.5)),
                    "raw_avg_placement": float(c.get("raw_avg_placement", 3.5)),
                }
            )
        champs.sort(key=lambda x: (-x["games"], x["name_zh"]))
        return {
            "available": True,
            "patch": adv.patch,
            "queue_id": adv.queue_id,
            "n_matches": adv.n_matches,
            "n_squads": adv.n_squads,
            "k": adv.k,
            "archetypes": adv.payload.get("archetypes", []),
            "champions": champs,
        }

    def get_advisor_recommendation(
        self,
        *,
        picks: list[str],
        bans: list[str] | None = None,
        role: str = "",
        sort_by: str = "total",
        top: int = 15,
        patch: str | None = None,
    ) -> dict[str, Any]:
        """Run compliant 1-pick, 2-pick, or 3-pick squad advice backed by M3c model."""
        resolved = self._resolve_research_patch(patch)
        adv = self._get_advisor(resolved)
        if adv is None:
            raise ValueError(f"当前版本 {resolved} 尚未生成阵容顾问模型（advisor_model.json）。")

        clean_picks = [p.strip() for p in picks if p and p.strip()]
        if len(clean_picks) not in (1, 2, 3):
            raise ValueError("请提供 1、2 或 3 名已选英雄进行推荐或诊断。")

        picked_ids = [adv.resolve_champion(p) for p in clean_picks]
        if len(set(picked_ids)) != len(picked_ids):
            raise ValueError("已选英雄中存在重复，请选择互不相同的英雄。")

        banned_ids = [adv.resolve_champion(b) for b in (bans or []) if b and b.strip()]
        dd_ver = _read_ddragon_version_for_patch(self.settings, adv.patch)

        def _champ_card(cid: int) -> dict[str, Any]:
            c = adv.champions[cid]
            return {
                "champion_id": cid,
                "name_zh": c["name_zh"],
                "title_zh": c.get("title_zh", ""),
                "name_en": c.get("name_en", ""),
                "icon_url": build_champion_icon_url(dd_ver, str(c.get("champion_key", ""))),
                "top1_archetype": c["top1_archetype"],
                "top2_archetype": c.get("top2_archetype", ""),
                "official_subclass": c.get("official_subclass", ""),
                "polymorphism_entropy": float(c.get("polymorphism_entropy", 0.0)),
                "eb_win_rate": float(c.get("eb_win_rate", 0.5)),
            }

        meta = {
            "patch": adv.patch,
            "queue_id": adv.queue_id,
            "n_matches": adv.n_matches,
            "n_squads": adv.n_squads,
            "picked": [_champ_card(cid) for cid in picked_ids],
            "banned": [_champ_card(cid) for cid in banned_ids],
        }

        if len(picked_ids) == 1:
            sp = adv.recommend_from_one(
                picked_ids[0],
                exclude=banned_ids,
                role_filter=role.strip() or None,
                top_n=max(1, min(top, 30)),
                n_blueprints=6,
            )
            partners = [
                {
                    **pr,
                    "icon_url": build_champion_icon_url(
                        dd_ver, str(adv.champions[int(pr["champion_id"])].get("champion_key", ""))
                    ),
                }
                for pr in sp.best_partners
            ]
            blueprints = [
                {
                    "grade": bp.grade,
                    "predicted_win_rate": bp.predicted_win_rate,
                    "excess_synergy_win": bp.excess_synergy_win,
                    "predicted_placement": bp.predicted_placement,
                    "summary_reasons": bp.summary_reasons,
                    "members": [_champ_card(cid) for cid in bp.champion_ids],
                }
                for bp in sp.blueprints
            ]
            return {
                **meta,
                "mode": "single",
                "anchor": _champ_card(sp.picked_id),
                "best_partners": partners,
                "blueprints": blueprints,
            }

        if len(picked_ids) == 2:
            res = adv.recommend_third(
                picked_ids,
                exclude=banned_ids,
                role_filter=role.strip() or None,
                sort_by="synergy" if sort_by == "synergy" else "total",
                top_n=max(1, min(top, 40)),
                bottom_n=6,
            )

            def _rec_dict(r: Any) -> dict[str, Any]:
                return {
                    "champion_id": r.champion_id,
                    "name_zh": r.name_zh,
                    "title_zh": r.title_zh,
                    "name_en": r.name_en,
                    "icon_url": build_champion_icon_url(
                        dd_ver, str(adv.champions[r.champion_id].get("champion_key", ""))
                    ),
                    "top1_archetype": r.top1_archetype,
                    "official_subclass": r.official_subclass,
                    "solo_win_rate": r.solo_win_rate,
                    "predicted_win_rate": r.predicted_win_rate,
                    "excess_synergy_win": r.excess_synergy_win,
                    "predicted_placement": r.predicted_placement,
                    "excess_synergy_placement": r.excess_synergy_placement,
                    "grade": r.grade,
                    "reasons": r.reasons,
                    "warnings": r.warnings,
                    "pair_evidence": r.pair_evidence,
                }

            return {
                **meta,
                "mode": "two_pick",
                "sort_by": res.sort_by,
                "core_diagnosis": res.core_diagnosis,
                "recommendations": [_rec_dict(r) for r in res.recommendations],
                "avoid_candidates": [_rec_dict(a) for a in res.avoid_candidates],
            }

        # 3-pick full squad evaluation & swap suggestions
        ev = adv.evaluate_squad(picked_ids)
        swaps = adv.suggest_swaps(picked_ids, exclude=banned_ids, top_n=6)
        axis_list = [
            {"axis": ax, "delta_win": val}
            for ax, val in sorted(ev.axis_contributions_win.items(), key=lambda kv: kv[1], reverse=True)
        ]
        swap_list = [
            {
                "replace_out": _champ_card(sw.replace_out_id),
                "replace_in": _champ_card(sw.replace_in_id),
                "new_predicted_win_rate": sw.new_predicted_win_rate,
                "delta_win_rate": sw.delta_win_rate,
                "new_excess_synergy_win": sw.new_excess_synergy_win,
                "delta_excess_synergy_win": sw.delta_excess_synergy_win,
                "reasons": sw.reasons,
            }
            for sw in swaps
        ]
        return {
            **meta,
            "mode": "three_pick",
            "evaluation": {
                "grade": ev.grade,
                "m0_expected_win_rate": ev.m0_expected_win_rate,
                "predicted_win_rate": ev.predicted_win_rate,
                "excess_synergy_win": ev.excess_synergy_win,
                "m0_expected_placement": ev.m0_expected_placement,
                "predicted_placement": ev.predicted_placement,
                "excess_synergy_placement": ev.excess_synergy_placement,
                "mechanic_synergy_win": ev.mechanic_synergy_win,
                "archetype_synergy_win": ev.archetype_synergy_win,
                "axes": axis_list,
                "strengths": ev.strengths,
                "warnings": ev.warnings,
                "pair_evidence": ev.pair_evidence,
            },
            "swaps": swap_list,
        }

    def get_taxonomy_atlas(
        self,
        *,
        patch: str | None = None,
        archetype: str = "",
        mechanic: str = "",
        search: str = "",
        sort_by: str = "entropy",
    ) -> dict[str, Any]:
        """Return Riot-compliant 173-champion Empirical Archetype, Polymorphism & Kit Mechanic Atlas.

        Strictly excludes Stat Anvil rates, role-bending augment rates, and item build winrates.
        """
        resolved = self._resolve_research_patch(patch)
        dd_ver = _read_ddragon_version_for_patch(self.settings, resolved)

        archetypes = self._read_research_parquet(resolved, "archetype_summary.parquet")
        profiles = self._read_research_parquet(resolved, "champion_profiles.parquet")
        mechanics = self._read_research_parquet(resolved, "champion_mechanics.parquet")
        subbuilds = self._read_research_parquet(resolved, "champion_subbuilds.parquet")
        interactions = self._read_research_parquet(resolved, "archetype_interactions.parquet")
        triplets = self._read_research_parquet(resolved, "archetype_triplets.parquet")

        if not profiles and not archetypes:
            return {"available": False, "patch": resolved, "archetypes": [], "champions": []}

        # Key & title lookup from dim_champions / advisor
        adv = self._get_advisor(resolved)
        key_map: dict[int, tuple[str, str, str]] = {}
        if adv is not None:
            for cid, c in adv.champions.items():
                key_map[cid] = (
                    str(c.get("champion_key", "")),
                    str(c.get("title_zh", "")),
                    str(c.get("name_en", "")),
                )
        elif "dim_champions" in self._views:
            for r in self._query_dicts(
                "SELECT champion_id, champion_key, name_en FROM dim_champions WHERE patch = ?",
                [resolved],
            ):
                key_map[int(r["champion_id"])] = (str(r["champion_key"]), "", str(r["name_en"]))

        mech_by_id = {int(m["champion_id"]): m for m in mechanics}
        # Only expose behavioral archetype split shares (strip item_profile to keep zero item stats)
        subs_by_id: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for s in subbuilds:
            subs_by_id[int(s["champion_id"])].append(
                {
                    "rank": int(s["subbuild_rank"]),
                    "archetype_name": str(s["archetype_name"]),
                    "soft_share": float(s["soft_share"]),
                    "hard_games": int(s["hard_games"]),
                }
            )

        mech_badge_defs = [
            ("kit_knockup_displace", "knockup", "击飞/强开"),
            ("kit_ally_heal_shield", "ally_hs", "队友奶盾"),
            ("kit_ally_buff_save", "ally_save", "保命/增速"),
            ("kit_self_sustain", "self_sustain", "自我续航"),
            ("kit_invuln_untargetable", "invuln", "无敌/隐身"),
            ("kit_percent_hp_or_true", "anti_tank", "反坦/真伤"),
            ("kit_execute_reset", "execute", "斩杀/刷新"),
        ]

        q = search.strip().lower()
        arch_f = archetype.strip().lower()
        mech_f = mechanic.strip().lower()

        champions_out: list[dict[str, Any]] = []
        for p in profiles:
            cid = int(p["champion_id"])
            ckey, title_zh, name_en = key_map.get(cid, ("", "", ""))
            m = mech_by_id.get(cid, {})

            badges: list[str] = []
            badge_keys: set[str] = set()
            for col, bkey, blabel in mech_badge_defs:
                if float(m.get(col, 0.0) or 0.0) > 0.5:
                    badges.append(blabel)
                    badge_keys.add(bkey)

            is_poly = bool(p.get("is_polymorphic", False))
            if is_poly:
                badge_keys.add("polymorphic")

            if arch_f and arch_f not in str(p.get("top1_archetype", "")).lower():
                continue
            if mech_f and mech_f not in badge_keys:
                continue
            if (
                q
                and q not in str(p.get("name_zh", "")).lower()
                and q not in title_zh.lower()
                and q not in name_en.lower()
                and q not in str(p.get("official_subclass", "")).lower()
            ):
                continue

            champions_out.append(
                {
                    "champion_id": cid,
                    "name_zh": str(p.get("name_zh", "")),
                    "title_zh": title_zh,
                    "name_en": name_en,
                    "icon_url": build_champion_icon_url(dd_ver, ckey),
                    "official_class": str(p.get("official_class", "")),
                    "official_subclass": str(p.get("official_subclass", "")),
                    "attack_type": str(m.get("attack_type", "")),
                    "damage_type": str(m.get("damage_type", "")),
                    "games": int(p.get("games", 0)),
                    "avg_placement": float(p.get("avg_placement", 3.5)),
                    "win_rate": float(p.get("win_rate", 0.5)),
                    "top1_archetype": str(p.get("top1_archetype", "")),
                    "top1_prob": float(p.get("top1_prob", 0.0)),
                    "top2_archetype": str(p.get("top2_archetype", "")),
                    "top2_prob": float(p.get("top2_prob", 0.0)),
                    "polymorphism_entropy": float(p.get("polymorphism_entropy", 0.0)),
                    "is_polymorphic": is_poly,
                    "cross_region_cosine": (
                        float(p["cross_region_cosine"])
                        if p.get("cross_region_cosine") is not None
                        else None
                    ),
                    "hard_cc_spells": int(round(float(m.get("kit_hard_cc_spells", 0) or 0))),
                    "aoe_spells": int(round(float(m.get("kit_aoe_spell_count", 0) or 0))),
                    "mobility_spells": int(round(float(m.get("kit_mobility_spells", 0) or 0))),
                    "style_spell_ratio": round(float(m.get("style_spell_ratio", 0.5) or 0.5), 2),
                    "mechanic_badges": badges,
                    "subbuilds": sorted(subs_by_id.get(cid, []), key=lambda x: x["rank"]),
                }
            )

        if sort_by == "win_rate":
            champions_out.sort(key=lambda x: (-x["win_rate"], -x["games"]))
        elif sort_by == "avg_placement":
            champions_out.sort(key=lambda x: (x["avg_placement"], -x["games"]))
        elif sort_by == "games":
            champions_out.sort(key=lambda x: (-x["games"], x["avg_placement"]))
        else:
            champions_out.sort(key=lambda x: (-x["polymorphism_entropy"], -x["games"]))

        inter_sorted = sorted(interactions, key=lambda r: float(r.get("eb_excess_win", 0.0)), reverse=True)
        trip_sorted = sorted(triplets, key=lambda r: float(r.get("eb_excess_win", 0.0)), reverse=True)

        return {
            "available": True,
            "patch": resolved,
            "archetypes": archetypes,
            "top_archetype_pairs": inter_sorted[:8],
            "worst_archetype_pairs": list(reversed(inter_sorted[-6:])) if len(inter_sorted) >= 6 else [],
            "top_triplets": trip_sorted[:8],
            "worst_triplets": list(reversed(trip_sorted[-6:])) if len(trip_sorted) >= 6 else [],
            "champions": champions_out,
        }
