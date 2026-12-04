"""Quick Arena analytics examples using DuckDB + Polars over Silver/Gold tables.

Usage:
    uv run python scripts/explore_arena.py
"""

from __future__ import annotations

from rich.console import Console
from rich.table import Table

from lol_analysis.config import load_settings
from lol_analysis.storage.analytics_db import ArenaAnalyticsDB

console = Console()


def _show(df, title: str) -> None:
    table = Table(title=title)
    for col in df.columns:
        table.add_column(col)
    for row in df.iter_rows():
        table.add_row(
            *[
                f"{v:.2%}" if isinstance(v, float) and "rate" in col else str(v)
                for col, v in zip(df.columns, row, strict=False)
            ]
        )
    console.print(table)


def main() -> None:
    settings = load_settings()
    with ArenaAnalyticsDB(settings) as adb:
        views = set(adb.refresh_views())
        if "fact_arena_matches" not in views:
            console.print("[yellow]尚无对局数据，请先运行 `uv run lol-arena crawl`[/yellow]")
            return

        overview = adb.query_pl(
            """
            SELECT
                patch,
                platform,
                COUNT(*) AS total_matches,
                SUM(CASE WHEN is_valid_match THEN 1 ELSE 0 END) AS valid_matches,
                ROUND(AVG(game_duration_sec) / 60.0, 1) AS avg_duration_min
            FROM fact_arena_matches
            GROUP BY patch, platform
            ORDER BY patch DESC, platform
            """
        )
        _show(overview, "已入库斗魂竞技场对局概览")

        if "v_arena_champion_stats" in views:
            champs = adb.query_pl(
                """
                SELECT patch, champion_name_zh, games, avg_placement, top1_rate, top4_rate, avg_damage
                FROM v_arena_champion_stats
                WHERE games >= 2
                ORDER BY avg_placement ASC, games DESC
                LIMIT 15
                """
            )
            _show(champs, "英雄平均名次 Top 15 (场次 >= 2)")

        if "v_arena_augment_stats" in views:
            augs = adb.query_pl(
                """
                SELECT patch, augment_name_zh, rarity_zh, picks, avg_placement, top1_rate, top4_rate
                FROM v_arena_augment_stats
                WHERE picks >= 2
                ORDER BY avg_placement ASC, picks DESC
                LIMIT 15
                """
            )
            _show(augs, "海克斯强化平均名次 Top 15 (选取 >= 2)")

        if "v_arena_item_stats" in views:
            prismatic = adb.query_pl(
                """
                SELECT patch, item_name_zh, item_category, picks, avg_placement, top1_rate, top4_rate
                FROM v_arena_item_stats
                WHERE item_category = 'prismatic' AND picks >= 2
                ORDER BY avg_placement ASC, picks DESC
                LIMIT 15
                """
            )
            _show(prismatic, "棱彩装备平均名次 Top 15 (选取 >= 2)")

        if "v_arena_ban_stats" in views:
            bans = adb.query_pl(
                """
                SELECT patch, champion_name_zh, ban_votes, matches_banned, total_matches, match_ban_rate
                FROM v_arena_ban_stats
                ORDER BY matches_banned DESC, ban_votes DESC
                LIMIT 10
                """
            )
            _show(bans, "英雄 Ban 率 Top 10")


if __name__ == "__main__":
    main()
