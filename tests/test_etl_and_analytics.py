"""End-to-end tests for Bronze -> Silver ETL and DuckDB Gold analytical views."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from lol_analysis.config import Settings
from lol_analysis.etl.arena_etl import ArenaETL
from lol_analysis.static_data.sync import (
    AUGMENTS_SCHEMA,
    CHAMPIONS_SCHEMA,
    ITEMS_SCHEMA,
)
from lol_analysis.storage.analytics_db import ArenaAnalyticsDB
from lol_analysis.storage.raw_store import RawShardWriter
from lol_analysis.storage.state_db import StateDB
from tests.test_storage_and_crawler import _make_fake_arena_match


def _seed_minimal_dims(settings: Settings, patch: str = "16.23") -> None:
    champs = [
        {
            "patch": patch,
            "champion_id": 100 + i,
            "champion_key": f"Champ{i}",
            "name_zh": f"英雄{i}",
            "title_zh": "",
            "name_en": f"Champ{i}",
            "tags_json": "[]",
            "partype": "Mana",
            "hp": 600.0,
            "hp_per_level": 100.0,
            "armor": 30.0,
            "spellblock": 30.0,
            "attack_damage": 60.0,
            "attack_range": 150.0,
            "move_speed": 335.0,
        }
        for i in range(1, 19)
    ]
    champs.append(
        {
            "patch": patch,
            "champion_id": 157,
            "champion_key": "Yasuo",
            "name_zh": "亚索",
            "title_zh": "",
            "name_en": "Yasuo",
            "tags_json": "[]",
            "partype": "Flow",
            "hp": 590.0,
            "hp_per_level": 110.0,
            "armor": 32.0,
            "spellblock": 32.0,
            "attack_damage": 60.0,
            "attack_range": 175.0,
            "move_speed": 345.0,
        }
    )

    augs = [
        {
            "patch": patch,
            "augment_id": 93,
            "api_name": "WarmupRoutine",
            "name_zh": "热身动作",
            "name_en": "Warmup Routine",
            "rarity": "kSilver",
            "rarity_zh": "白银",
            "in_arena_core": True,
            "display_tags_json": "[]",
            "desc_zh": "提升伤害",
            "tooltip_zh": "",
            "desc_en": "",
            "data_values_json": "{}",
            "icon_small": "",
            "icon_large": "",
        },
        {
            "patch": patch,
            "augment_id": 1205,
            "api_name": "ADAPt",
            "name_zh": "物理转魔法",
            "name_en": "ADAPt",
            "rarity": "kPrismatic",
            "rarity_zh": "棱彩",
            "in_arena_core": True,
            "display_tags_json": "[]",
            "desc_zh": "属性转化",
            "tooltip_zh": "",
            "desc_en": "",
            "data_values_json": "{}",
            "icon_small": "",
            "icon_large": "",
        },
    ]

    items = [
        {
            "patch": patch,
            "item_id": 447101,
            "name_zh": "暗夜棱彩刃",
            "name_en": "Prismatic Blade",
            "item_category": "prismatic",
            "is_arena_item": True,
            "price_total": 4000,
            "price_base": 4000,
            "in_store": True,
            "categories_json": "[]",
            "from_items_json": "[]",
            "to_items_json": "[]",
            "stats_json": "{}",
            "description_plain": "",
            "icon_path": "",
            "source": "cdragon",
        }
    ]

    for tbl, schema, rows in [
        ("dim_champions", CHAMPIONS_SCHEMA, champs),
        ("dim_augments", AUGMENTS_SCHEMA, augs),
        ("dim_items", ITEMS_SCHEMA, items),
    ]:
        out_dir = settings.silver_dir_path / tbl / f"patch={patch}"
        out_dir.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.Table.from_pylist(rows, schema=schema), out_dir / "data.parquet")


def test_arena_etl_and_duckdb_gold_views(tmp_path: Path) -> None:
    settings = Settings(project_root=tmp_path)
    settings.ensure_data_dirs()
    _seed_minimal_dims(settings, patch="16.23")

    db = StateDB(settings.state_db_path)
    writer = RawShardWriter(settings.raw_dir_path, db)
    m1 = _make_fake_arena_match("KR_20001", [f"P_{i}" for i in range(16)], patch="16.23.634.1")
    # Write duplicate deliberately to verify idempotent deduplication
    writer.append_batch("kr", "16.23", [m1, m1])
    db.close()

    etl = ArenaETL(settings)
    res = etl.build_silver()
    assert res.matches_written == 1
    assert res.duplicates_skipped == 1
    assert res.bans_written == 2
    assert res.subteams_written == 8
    assert res.participants_written == 16
    assert res.augments_rows_written == 32

    with ArenaAnalyticsDB(settings) as adb:
        views = set(adb.refresh_views())
        assert "v_arena_champion_stats" in views
        assert "v_arena_augment_stats" in views
        assert "v_arena_duo_stats" in views
        assert "v_arena_item_stats" in views
        assert "v_arena_ban_stats" in views

        champ_df = adb.query_pl(
            "SELECT * FROM v_arena_champion_stats ORDER BY avg_placement ASC LIMIT 3"
        )
        assert champ_df.height == 3
        assert champ_df["avg_placement"][0] == 1.0
        assert champ_df["champion_name_zh"][0] in ("英雄1", "英雄2")

        aug_df = adb.query_pl("SELECT * FROM v_arena_augment_stats ORDER BY augment_id")
        assert aug_df.height == 2
        assert aug_df["augment_name_zh"].to_list() == ["热身动作", "物理转魔法"]

        ban_df = adb.query_pl("SELECT * FROM v_arena_ban_stats WHERE champion_id = 157")
        assert ban_df.height == 1
        assert ban_df["champion_name_zh"][0] == "亚索"
        assert ban_df["match_ban_rate"][0] == 1.0

        exported = adb.export_gold_parquets()
        assert len(exported) == 7


def test_arena_3x6_trio_etl_and_views(tmp_path: Path) -> None:
    """Verify 3v3v3v3v3v3 (18 players, 6 teams of 3, Top 3 wins) ETL & DuckDB views."""
    settings = Settings(project_root=tmp_path)
    settings.ensure_data_dirs()
    _seed_minimal_dims(settings, patch="16.23")

    db = StateDB(settings.state_db_path)
    writer = RawShardWriter(settings.raw_dir_path, db)
    m3x6 = _make_fake_arena_match(
        "KR_90001",
        [f"P3_{i}" for i in range(18)],
        patch="16.23.1",
        team_size=3,
        queue_id=1750,
    )
    writer.append_batch("kr", "16.23", [m3x6])
    db.close()

    res = ArenaETL(settings).build_silver()
    assert res.matches_written == 1
    assert res.subteams_written == 6
    assert res.synergy_pairs_written == 18  # 6 squads * C(3, 2) = 18 pairs
    assert res.participants_written == 18

    with ArenaAnalyticsDB(settings) as adb:
        views = set(adb.refresh_views())
        assert "v_arena_comp_stats" in views

        comp_df = adb.query_pl("SELECT * FROM v_arena_comp_stats ORDER BY avg_placement ASC")
        assert comp_df.height == 6
        assert comp_df["team_size"][0] == 3
        assert comp_df["champion_3_zh"][0] == "英雄3"
        # Top 3 teams win (win_rate=1.0), 4th-6th lose (win_rate=0.0)
        assert comp_df["win_rate"].to_list() == [1.0, 1.0, 1.0, 0.0, 0.0, 0.0]

        pair_df = adb.query_pl("SELECT * FROM v_arena_duo_stats")
        assert pair_df.height == 18
