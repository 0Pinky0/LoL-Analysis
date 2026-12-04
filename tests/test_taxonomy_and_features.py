"""Unit tests for 3-source champion taxonomy, Stat Anvil build_mode, and squad-relative ratios."""

from __future__ import annotations

from pathlib import Path

from lol_analysis.etl.arena_etl import parse_arena_match
from lol_analysis.storage.state_db import StateDB
from lol_analysis.taxonomy.sync import build_taxonomy_rows, extract_modern_subclasses
from tests.test_storage_and_crawler import _make_fake_arena_match


def test_extract_modern_subclasses_strips_legacy_roles() -> None:
    assert extract_modern_subclasses(["FIGHTER", "JUGGERNAUT", "TANK"]) == ["JUGGERNAUT"]
    assert extract_modern_subclasses(["ASSASSIN", "FIGHTER", "SKIRMISHER"]) == ["SKIRMISHER"]
    assert extract_modern_subclasses(["ARTILLERY", "BURST", "MAGE", "SUPPORT"]) == [
        "ARTILLERY",
        "BURST",
    ]
    assert extract_modern_subclasses(["MAGE", "MARKSMAN", "SPECIALIST"]) == ["SPECIALIST"]
    assert extract_modern_subclasses(["ASSASSIN"]) == ["ASSASSIN"]
    assert extract_modern_subclasses(["MARKSMAN"]) == ["MARKSMAN"]


def test_build_taxonomy_rows_merges_three_sources_and_overrides() -> None:
    dd_zh = {
        "data": {
            "Aatrox": {
                "key": "266",
                "id": "Aatrox",
                "name": "暗裔剑魔",
                "title": "亚托克斯",
                "tags": ["Fighter"],
                "partype": "鲜血魔井",
                "stats": {"attackrange": 175},
            },
            "Zaahen": {
                "key": "904",
                "id": "Zaahen",
                "name": "不落魔锋",
                "title": "亚恒",
                "tags": ["Fighter"],
                "partype": "法力",
                "stats": {"attackrange": 175},
            },
        }
    }
    cd_zh = {
        266: {
            "roles": ["fighter"],
            "championTagInfo": {"championTagPrimary": "持续伤害", "championTagSecondary": "自我治疗"},
            "tacticalInfo": {"style": 3, "difficulty": 3, "damageType": "kPhysical", "attackType": "melee"},
            "playstyleInfo": {"damage": 3, "durability": 3, "crowdControl": 2, "mobility": 2, "utility": 2},
        },
        904: {
            "roles": ["fighter"],
            "championTagInfo": {"championTagPrimary": "", "championTagSecondary": ""},
            "tacticalInfo": {"style": 4, "difficulty": 1, "damageType": "kPhysical", "attackType": "melee"},
            "playstyleInfo": {"damage": 2, "durability": 2, "crowdControl": 2, "mobility": 2, "utility": 1},
        },
    }
    meraki_by_id = {
        266: {
            "id": 266,
            "roles": ["FIGHTER", "JUGGERNAUT", "TANK"],
            "adaptiveType": "PHYSICAL_DAMAGE",
            "resource": "BLOOD_WELL",
            "positions": ["TOP"],
        }
    }
    overrides = {
        904: {
            "subclass_primary": "DIVER",
            "subclass_secondary": "JUGGERNAUT",
            "tag_primary_zh": "陷阵",
            "override_reason": "Backfill new 16.23 champ",
        }
    }

    rows, counts = build_taxonomy_rows(
        patch="16.23",
        dd_champs_zh=dd_zh,
        dd_champs_en=None,
        cd_champs_zh=cd_zh,
        cd_champs_en={},
        meraki_by_id=meraki_by_id,
        overrides=overrides,
    )
    by_id = {r["champion_id"]: r for r in rows}
    assert counts["meraki_matched"] == 1
    assert counts["overridden"] == 1
    assert counts["fallback"] == 0

    assert by_id[266]["new_class_primary"] == "FIGHTER"
    assert by_id[266]["subclass_primary"] == "JUGGERNAUT"
    assert by_id[266]["tag_primary_zh"] == "持续伤害"

    assert by_id[904]["new_class_primary"] == "FIGHTER"
    assert by_id[904]["subclass_primary"] == "DIVER"
    assert by_id[904]["new_class_source"] == "override"
    assert by_id[904]["tag_primary_zh"] == "陷阵"
    assert by_id[904]["is_overridden"] is True


def test_parse_arena_match_stat_anvil_build_modes_and_squad_shares() -> None:
    payload = _make_fake_arena_match("KR_77777", [f"P_{i}" for i in range(18)], team_size=3)
    parts = payload["info"]["participants"]

    # Participant 0: Confirmed Shardblade (220012) Stat Anvil build + ADAPt (205) role-bending augment
    parts[0]["item0"] = 220012
    parts[0]["item1"] = 0
    parts[0]["item2"] = 0
    parts[0]["goldSpent"] = 12000
    parts[0]["playerAugment1"] = 205

    # Participant 1: Unconfirmed Stat Anvil attempt (0 regular items, high goldSpent)
    parts[1]["item0"] = 0
    parts[1]["item1"] = 0
    parts[1]["item2"] = 0
    parts[1]["goldSpent"] = 7500
    parts[1]["playerAugment1"] = 93

    # Participant 2: Standard build (3 regular items)
    parts[2]["goldSpent"] = 11000
    parts[2]["playerAugment1"] = 93

    _, _, _, _, p_rows, _, _ = parse_arena_match(payload)
    assert p_rows[0]["has_shardblade"] is True
    assert p_rows[0]["build_mode"] == "shardblade_confirmed"
    assert p_rows[0]["regular_item_count"] == 0
    assert p_rows[0]["has_role_bending_augment"] is True

    assert p_rows[1]["has_shardblade"] is False
    assert p_rows[1]["build_mode"] == "anvil_attempt"
    assert p_rows[1]["has_role_bending_augment"] is False

    assert p_rows[2]["build_mode"] == "standard"
    assert p_rows[2]["regular_item_count"] == 3

    # Subteam 1 damage shares must sum to ~1.0
    st1_shares = sum(r["team_dmg_share"] for r in p_rows[:3])
    assert abs(st1_shares - 1.0) < 0.01


def test_state_db_pending_matches_queue_filter(tmp_path: Path) -> None:
    with StateDB(tmp_path / "state.sqlite") as db:
        db.enqueue_match_ids(["KR_OLD_1700"], platform="kr", regional="asia", queue_id=1700)
        db.enqueue_match_ids(["KR_NEW_1750"], platform="kr", regional="asia", queue_id=1750)
        only_1750 = db.get_pending_matches("kr", limit=10, queue_ids=[1750])
        assert [t.match_id for t in only_1750] == ["KR_NEW_1750"]
