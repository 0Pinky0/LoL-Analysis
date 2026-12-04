"""Gold analytical layer powered by DuckDB over Hive-partitioned Silver Parquets."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import duckdb
import polars as pl

from lol_analysis.config import Settings

SILVER_TABLES = [
    "dim_champions",
    "dim_champion_taxonomy",
    "dim_items",
    "dim_augments",
    "dim_queues",
    "dim_summoner_spells",
    "fact_arena_matches",
    "fact_arena_bans",
    "fact_arena_subteams",
    "fact_arena_synergy_pairs",
    "fact_arena_participants",
    "fact_arena_participant_augments",
    "fact_arena_participant_items",
]


class ArenaAnalyticsDB:
    """Manages DuckDB catalog views over Silver Parquet tables and Gold Arena metrics."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.settings.ensure_data_dirs()
        self.db_path = settings.analytics_db_path
        self._conn = duckdb.connect(str(self.db_path))

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> ArenaAnalyticsDB:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def _parquet_glob(self, table_name: str) -> str | None:
        table_dir = self.settings.silver_dir_path / table_name
        if not table_dir.exists() or not any(table_dir.rglob("*.parquet")):
            return None
        return (table_dir / "**" / "*.parquet").as_posix()

    def refresh_views(self) -> list[str]:
        """Create or replace DuckDB views pointing at all populated Silver Parquet tables."""
        registered: list[str] = []
        for table_name in SILVER_TABLES:
            glob_expr = self._parquet_glob(table_name)
            if glob_expr is None:
                continue
            self._conn.execute(
                f"""
                CREATE OR REPLACE VIEW {table_name} AS
                SELECT * FROM read_parquet('{glob_expr}', hive_partitioning = true, union_by_name = true)
                """
            )
            registered.append(table_name)

        has = set(registered)

        if {"fact_arena_matches", "fact_arena_participants"}.issubset(has):
            champ_join = (
                "LEFT JOIN dim_champions dc ON p.patch = dc.patch AND p.champion_id = dc.champion_id"
                if "dim_champions" in has
                else ""
            )
            champ_name_expr = (
                "COALESCE(dc.name_zh, p.champion_name)"
                if "dim_champions" in has
                else "p.champion_name"
            )
            self._conn.execute(
                f"""
                CREATE OR REPLACE VIEW v_arena_champion_stats AS
                SELECT
                    p.patch,
                    p.queue_id,
                    p.team_size,
                    p.champion_id,
                    ANY_VALUE({champ_name_expr}) AS champion_name_zh,
                    COUNT(*) AS games,
                    ROUND(AVG(p.placement), 2) AS avg_placement,
                    ROUND(AVG(CASE WHEN p.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                    ROUND(AVG(CASE WHEN p.is_top2 THEN 1.0 ELSE 0.0 END), 4) AS top2_rate,
                    ROUND(AVG(CASE WHEN p.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                    ROUND(AVG(CASE WHEN p.is_top4 THEN 1.0 ELSE 0.0 END), 4) AS top4_rate,
                    ROUND(AVG(p.kills), 2) AS avg_kills,
                    ROUND(AVG(p.deaths), 2) AS avg_deaths,
                    ROUND(AVG(p.assists), 2) AS avg_assists,
                    ROUND(AVG(p.damage_to_champions), 0) AS avg_damage,
                    ROUND(AVG(p.damage_to_champions * 60.0 / NULLIF(p.time_played_sec, 0)), 0) AS avg_dpm,
                    ROUND(AVG(p.damage_taken), 0) AS avg_damage_taken
                FROM fact_arena_participants p
                INNER JOIN fact_arena_matches m ON p.match_id = m.match_id
                {champ_join}
                WHERE m.is_valid_match = TRUE AND p.placement > 0
                GROUP BY p.patch, p.queue_id, p.team_size, p.champion_id
                """
            )
            registered.append("v_arena_champion_stats")

        if {"fact_arena_matches", "fact_arena_synergy_pairs"}.issubset(has):
            pair_join = (
                """
                LEFT JOIN dim_champions dc1 ON s.patch = dc1.patch AND s.champion_id_1 = dc1.champion_id
                LEFT JOIN dim_champions dc2 ON s.patch = dc2.patch AND s.champion_id_2 = dc2.champion_id
                """
                if "dim_champions" in has
                else ""
            )
            c1_expr = (
                "COALESCE(dc1.name_zh, CAST(s.champion_id_1 AS VARCHAR))"
                if "dim_champions" in has
                else "CAST(s.champion_id_1 AS VARCHAR)"
            )
            c2_expr = (
                "COALESCE(dc2.name_zh, CAST(s.champion_id_2 AS VARCHAR))"
                if "dim_champions" in has
                else "CAST(s.champion_id_2 AS VARCHAR)"
            )
            self._conn.execute(
                f"""
                CREATE OR REPLACE VIEW v_arena_duo_stats AS
                SELECT
                    s.patch,
                    s.queue_id,
                    s.team_size,
                    s.pair_key AS duo_key,
                    s.champion_id_1,
                    s.champion_id_2,
                    ANY_VALUE({c1_expr}) AS champion_1_zh,
                    ANY_VALUE({c2_expr}) AS champion_2_zh,
                    COUNT(*) AS games,
                    ROUND(AVG(s.placement), 2) AS avg_placement,
                    ROUND(AVG(CASE WHEN s.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                    ROUND(AVG(CASE WHEN s.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                    ROUND(AVG(CASE WHEN s.is_top4 THEN 1.0 ELSE 0.0 END), 4) AS top4_rate,
                    ROUND(AVG(s.pair_damage_to_champions), 0) AS avg_pair_damage,
                    ROUND(AVG(s.team_damage_to_champions), 0) AS avg_team_damage
                FROM fact_arena_synergy_pairs s
                INNER JOIN fact_arena_matches m ON s.match_id = m.match_id
                {pair_join}
                WHERE m.is_valid_match = TRUE AND s.placement > 0
                GROUP BY s.patch, s.queue_id, s.team_size, s.pair_key, s.champion_id_1, s.champion_id_2
                """
            )
            registered.append("v_arena_duo_stats")

        if {"fact_arena_matches", "fact_arena_subteams"}.issubset(has):
            comp_join = (
                """
                LEFT JOIN dim_champions dc1 ON s.patch = dc1.patch AND s.champion_id_1 = dc1.champion_id
                LEFT JOIN dim_champions dc2 ON s.patch = dc2.patch AND s.champion_id_2 = dc2.champion_id
                LEFT JOIN dim_champions dc3 ON s.patch = dc3.patch AND s.champion_id_3 = dc3.champion_id
                """
                if "dim_champions" in has
                else ""
            )
            c1_expr = (
                "COALESCE(dc1.name_zh, CAST(s.champion_id_1 AS VARCHAR))"
                if "dim_champions" in has
                else "CAST(s.champion_id_1 AS VARCHAR)"
            )
            c2_expr = (
                "COALESCE(dc2.name_zh, CAST(s.champion_id_2 AS VARCHAR))"
                if "dim_champions" in has
                else "CAST(s.champion_id_2 AS VARCHAR)"
            )
            c3_expr = (
                "CASE WHEN s.champion_id_3 > 0 THEN COALESCE(dc3.name_zh, CAST(s.champion_id_3 AS VARCHAR)) ELSE '' END"
                if "dim_champions" in has
                else "CASE WHEN s.champion_id_3 > 0 THEN CAST(s.champion_id_3 AS VARCHAR) ELSE '' END"
            )
            self._conn.execute(
                f"""
                CREATE OR REPLACE VIEW v_arena_comp_stats AS
                SELECT
                    s.patch,
                    s.queue_id,
                    s.team_size,
                    s.comp_key,
                    s.champion_id_1,
                    s.champion_id_2,
                    s.champion_id_3,
                    ANY_VALUE({c1_expr}) AS champion_1_zh,
                    ANY_VALUE({c2_expr}) AS champion_2_zh,
                    ANY_VALUE({c3_expr}) AS champion_3_zh,
                    COUNT(*) AS games,
                    ROUND(AVG(s.placement), 2) AS avg_placement,
                    ROUND(AVG(CASE WHEN s.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                    ROUND(AVG(CASE WHEN s.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                    ROUND(AVG(s.team_damage_to_champions), 0) AS avg_team_damage
                FROM fact_arena_subteams s
                INNER JOIN fact_arena_matches m ON s.match_id = m.match_id
                {comp_join}
                WHERE m.is_valid_match = TRUE AND s.placement > 0
                GROUP BY s.patch, s.queue_id, s.team_size, s.comp_key, s.champion_id_1, s.champion_id_2, s.champion_id_3
                """
            )
            registered.append("v_arena_comp_stats")

        if {"fact_arena_matches", "fact_arena_participant_augments"}.issubset(has):
            aug_join = (
                "LEFT JOIN dim_augments da ON a.patch = da.patch AND a.augment_id = da.augment_id"
                if "dim_augments" in has
                else ""
            )
            aug_name = (
                "COALESCE(da.name_zh, CAST(a.augment_id AS VARCHAR))"
                if "dim_augments" in has
                else "CAST(a.augment_id AS VARCHAR)"
            )
            aug_rarity = "COALESCE(da.rarity_zh, '未知')" if "dim_augments" in has else "'未知'"
            self._conn.execute(
                f"""
                CREATE OR REPLACE VIEW v_arena_augment_stats AS
                SELECT
                    a.patch,
                    a.queue_id,
                    a.augment_id,
                    ANY_VALUE({aug_name}) AS augment_name_zh,
                    ANY_VALUE({aug_rarity}) AS rarity_zh,
                    COUNT(*) AS picks,
                    ROUND(AVG(a.placement), 2) AS avg_placement,
                    ROUND(AVG(CASE WHEN a.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                    ROUND(AVG(CASE WHEN a.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate,
                    ROUND(AVG(CASE WHEN a.is_top4 THEN 1.0 ELSE 0.0 END), 4) AS top4_rate
                FROM fact_arena_participant_augments a
                INNER JOIN fact_arena_matches m ON a.match_id = m.match_id
                {aug_join}
                WHERE m.is_valid_match = TRUE AND a.placement > 0
                GROUP BY a.patch, a.queue_id, a.augment_id
                """
            )
            registered.append("v_arena_augment_stats")

            champ_join_synergy = (
                "LEFT JOIN dim_champions dc ON a.patch = dc.patch AND a.champion_id = dc.champion_id"
                if "dim_champions" in has
                else ""
            )
            champ_syn_expr = (
                "COALESCE(dc.name_zh, CAST(a.champion_id AS VARCHAR))"
                if "dim_champions" in has
                else "CAST(a.champion_id AS VARCHAR)"
            )
            self._conn.execute(
                f"""
                CREATE OR REPLACE VIEW v_arena_champion_augment_synergy AS
                SELECT
                    a.patch,
                    a.queue_id,
                    a.champion_id,
                    ANY_VALUE({champ_syn_expr}) AS champion_name_zh,
                    a.augment_id,
                    ANY_VALUE({aug_name}) AS augment_name_zh,
                    ANY_VALUE({aug_rarity}) AS rarity_zh,
                    COUNT(*) AS picks,
                    ROUND(AVG(a.placement), 2) AS avg_placement,
                    ROUND(AVG(CASE WHEN a.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                    ROUND(AVG(CASE WHEN a.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate
                FROM fact_arena_participant_augments a
                INNER JOIN fact_arena_matches m ON a.match_id = m.match_id
                {aug_join}
                {champ_join_synergy}
                WHERE m.is_valid_match = TRUE AND a.placement > 0
                GROUP BY a.patch, a.queue_id, a.champion_id, a.augment_id
                """
            )
            registered.append("v_arena_champion_augment_synergy")

        if {"fact_arena_matches", "fact_arena_participant_items"}.issubset(has):
            item_join = (
                "LEFT JOIN dim_items di ON i.patch = di.patch AND i.item_id = di.item_id"
                if "dim_items" in has
                else ""
            )
            item_name = (
                "COALESCE(di.name_zh, CAST(i.item_id AS VARCHAR))"
                if "dim_items" in has
                else "CAST(i.item_id AS VARCHAR)"
            )
            item_cat = (
                "COALESCE(di.item_category, 'unknown')" if "dim_items" in has else "'unknown'"
            )
            self._conn.execute(
                f"""
                CREATE OR REPLACE VIEW v_arena_item_stats AS
                SELECT
                    i.patch,
                    i.queue_id,
                    i.item_id,
                    ANY_VALUE({item_name}) AS item_name_zh,
                    ANY_VALUE({item_cat}) AS item_category,
                    COUNT(*) AS picks,
                    ROUND(AVG(i.placement), 2) AS avg_placement,
                    ROUND(AVG(CASE WHEN i.is_top1 THEN 1.0 ELSE 0.0 END), 4) AS top1_rate,
                    ROUND(AVG(CASE WHEN i.is_top_half THEN 1.0 ELSE 0.0 END), 4) AS win_rate
                FROM fact_arena_participant_items i
                INNER JOIN fact_arena_matches m ON i.match_id = m.match_id
                {item_join}
                WHERE m.is_valid_match = TRUE AND i.placement > 0 AND i.item_slot < 6
                GROUP BY i.patch, i.queue_id, i.item_id
                """
            )
            registered.append("v_arena_item_stats")

        if {"fact_arena_matches", "fact_arena_bans"}.issubset(has):
            ban_join = (
                "LEFT JOIN dim_champions dc ON b.patch = dc.patch AND b.champion_id = dc.champion_id"
                if "dim_champions" in has
                else ""
            )
            ban_name = (
                "COALESCE(dc.name_zh, CAST(b.champion_id AS VARCHAR))"
                if "dim_champions" in has
                else "CAST(b.champion_id AS VARCHAR)"
            )
            self._conn.execute(
                f"""
                CREATE OR REPLACE VIEW v_arena_ban_stats AS
                WITH patch_totals AS (
                    SELECT patch, queue_id, COUNT(*) AS total_matches
                    FROM fact_arena_matches
                    WHERE is_valid_match = TRUE
                    GROUP BY patch, queue_id
                )
                SELECT
                    b.patch,
                    b.queue_id,
                    b.champion_id,
                    ANY_VALUE({ban_name}) AS champion_name_zh,
                    COUNT(*) AS ban_votes,
                    COUNT(DISTINCT b.match_id) AS matches_banned,
                    MAX(pt.total_matches) AS total_matches,
                    ROUND(COUNT(DISTINCT b.match_id) * 1.0 / NULLIF(MAX(pt.total_matches), 0), 4) AS match_ban_rate
                FROM fact_arena_bans b
                INNER JOIN fact_arena_matches m ON b.match_id = m.match_id
                INNER JOIN patch_totals pt ON b.patch = pt.patch AND b.queue_id = pt.queue_id
                {ban_join}
                WHERE m.is_valid_match = TRUE
                GROUP BY b.patch, b.queue_id, b.champion_id
                """
            )
            registered.append("v_arena_ban_stats")

        return registered

    def query_pl(self, sql: str, params: list[Any] | None = None) -> pl.DataFrame:
        rel = self._conn.sql(sql, params=params) if params else self._conn.sql(sql)
        arrow_table = rel.to_arrow_table() if hasattr(rel, "to_arrow_table") else rel.arrow()
        return pl.from_arrow(arrow_table)

    def export_gold_parquets(self) -> list[Path]:
        """Materialize Gold views into Parquet files under data/gold/ for external tools."""
        exported: list[Path] = []
        gold_views = [
            "v_arena_champion_stats",
            "v_arena_duo_stats",
            "v_arena_comp_stats",
            "v_arena_augment_stats",
            "v_arena_champion_augment_synergy",
            "v_arena_item_stats",
            "v_arena_ban_stats",
        ]
        existing = {
            r[0]
            for r in self._conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_type = 'VIEW'"
            ).fetchall()
        }
        for vname in gold_views:
            if vname not in existing:
                continue
            out_path = self.settings.gold_dir_path / f"{vname}.parquet"
            self._conn.execute(
                f"COPY (SELECT * FROM {vname}) TO '{out_path.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)"
            )
            exported.append(out_path)
        return exported
