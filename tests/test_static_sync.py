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


def test_tooltip_parser_resolves_formulas_scaling_and_items() -> None:
    from lol_analysis.static_data.tooltip_parser import (
        render_augment_tooltip,
        render_item_tooltip,
    )

    # 1. Augment with GameCalculation (ByCharLevel + Bonus AD + AP) & tracker lines (@f1@/@f2@)
    plain_en, rich_en = render_augment_tooltip(
        desc="Deals damage.",
        tooltip=(
            "Deals <physicalDamage>@TotalDamage@</physicalDamage> and applies {{ Item_Keyword_OnHit }}."
            "<br><br>Damage this round: @f1@<br>Total: @f2@"
        ),
        data_values={"BaseDamage": [-25.0, 75.0, 175.0], "ADRatio": [0.5, 0.5]},
        calculations={
            "TotalDamage": {
                "__type": "GameCalculation",
                "mFormulaParts": [
                    {"__type": "NamedDataValueCalculationPart", "mDataValue": "BaseDamage"},
                    {"__type": "StatByNamedDataValueCalculationPart", "mDataValue": "ADRatio", "mStat": 2, "mStatFormula": 2},
                    {"__type": "StatByCoefficientCalculationPart", "mCoefficient": 0.8},
                ],
            }
        },
        lang="en",
    )
    assert "@f1@" not in plain_en and "@" not in plain_en and "{{" not in plain_en
    assert "75" in plain_en and "50% Bonus AD" in plain_en and "80% AP" in plain_en
    assert 'class="tt-scaleAD"' in rich_en and 'class="tt-scaleAP"' in rich_en and 'class="tt-OnHit"' in rich_en

    # 2. Cross-spell prefix & keybind tokens + XSS escape safety
    plain_kb, rich_kb = render_augment_tooltip(
        desc="Your @spell1KeyBind@ gains <speed>@spell.Augment_ShadowRunner:MSAmount@ Move Speed</speed> <script>alert(1)</script>.",
        tooltip="",
        data_values={"MSAmount": [300.0, 300.0]},
        calculations={},
        lang="en",
    )
    assert "Your Q gains 300 Move Speed" in plain_kb
    assert "<script>" not in rich_kb

    # 3. Item bin formula resolution (replaces broken v1 '0 magic damage')
    bin_item = {
        "mDataValues": [
            {"mName": "BaseCooldown", "mValue": 16.0},
            {"mName": "APRatio", "mValue": 0.5},
        ],
        "mItemCalculations": {
            "CalculatedDamage": {
                "__type": "GameCalculation",
                "mFormulaParts": [
                    {"__type": "ByCharLevelInterpolationCalculationPart", "mStartValue": 135.0, "mEndValue": 230.0},
                    {"__type": "StatByNamedDataValueCalculationPart", "mDataValue": "APRatio", "mStat": 0},
                ],
            }
        },
        "mItemDataClient": {"mTooltipData": {"mLocKeys": {"keyTooltip": "Item_447119_Tooltip"}}},
    }
    st_en = {
        "item_447119_tooltip": "<passive>Call Lightning</passive><br>Every @BaseCooldown@s deal <magicDamage>@CalculatedDamage@ magic damage</magicDamage>."
    }
    p_item, r_item = render_item_tooltip(
        item_id=447119,
        raw_v1_desc="<mainText><stats><attention>500</attention> Health</stats><br><br>0 magic damage</mainText>",
        bin_item=bin_item,
        stringtable=st_en,
        lang="en",
    )
    assert "500 Health" in p_item
    assert "135–230" in p_item and "50% AP" in p_item and "0 magic damage" not in p_item
    assert 'class="tt-stats"' in r_item and 'class="tt-magicDamage"' in r_item
