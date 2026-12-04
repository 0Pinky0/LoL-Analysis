"""Unit tests for static data normalization & merging."""

from __future__ import annotations

from lol_analysis.static_data.sync import (
    build_augment_rows,
    build_item_rows,
    normalize_patch,
)


def test_normalize_patch() -> None:
    assert normalize_patch("16.23.634.1234") == "16.23"
    assert normalize_patch("16.23.1") == "16.23"
    assert normalize_patch("16.23") == "16.23"


def test_merge_arena_items_includes_prismatic_and_anvils() -> None:
    dd_zh = {
        "data": {
            "3153": {
                "name": "破败王者之刃",
                "gold": {"total": 3200, "base": 700, "purchasable": True},
                "tags": ["Damage"],
                "stats": {"FlatPhysicalDamageMod": 40},
                "description": "<stats>+40 攻击力</stats>",
            }
        }
    }
    cd_zh = [
        {
            "id": 220000,
            "name": "属性加成",
            "description": "<active>获得永久属性</active>",
            "inStore": True,
            "price": 750,
            "priceTotal": 750,
            "categories": ["Consumable"],
        },
        {
            "id": 447101,
            "name": "暗爪棱彩测试",
            "description": "棱彩装备",
            "inStore": True,
            "price": 4000,
            "priceTotal": 4000,
            "categories": ["Damage"],
        },
    ]

    rows = build_item_rows("16.23", dd_zh, None, cd_zh, None)
    by_id = {r["item_id"]: r for r in rows}
    assert set(by_id) == {3153, 220000, 447101}
    assert by_id[3153]["item_category"] == "standard"
    assert by_id[220000]["item_category"] == "anvil"
    assert by_id[220000]["is_arena_item"] is True
    assert by_id[447101]["item_category"] == "prismatic"
    assert by_id[447101]["is_arena_item"] is True


def test_merge_augments_combines_cherry_and_arena() -> None:
    cherry_zh = [
        {
            "id": 93,
            "augmentNameId": "WarmupRoutine",
            "nameTRA": "热身动作",
            "rarity": "kSilver",
            "augmentDisplayTags": ["kGeneral"],
            "augmentSmallIconPath": "/icon_s.png",
        },
        {
            "id": 1205,
            "augmentNameId": "ARAM_ADAPt",
            "nameTRA": "物理转魔法",
            "rarity": "kPrismatic",
            "augmentDisplayTags": ["kGeneral"],
        },
    ]
    arena_zh = {
        "augments": [
            {
                "id": 93,
                "apiName": "WarmupRoutine",
                "name": "热身动作",
                "rarity": 0,
                "desc": "引导你的内在之舞",
                "tooltip": "每秒提升伤害",
                "dataValues": {"MaxStacks": [20.0]},
            }
        ]
    }
    rows = build_augment_rows("16.23", cherry_zh, None, arena_zh, None)
    by_id = {r["augment_id"]: r for r in rows}
    assert len(by_id) == 2
    assert by_id[93]["in_arena_core"] is True
    assert by_id[93]["rarity_zh"] == "白银"
    assert "引导你的内在之舞" in by_id[93]["desc_zh"]
    assert by_id[1205]["in_arena_core"] is False
    assert by_id[1205]["rarity_zh"] == "棱彩"
