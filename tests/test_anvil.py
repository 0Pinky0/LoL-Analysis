"""Unit tests for Phase 2B Part 2: Stat Anvil ITT differential & X∈{1,2,3} anchored recommender."""

from __future__ import annotations

import json
import re

import numpy as np
import polars as pl

from lol_analysis.research.advisor import ArenaSquadAdvisor, train_advisor_payload
from lol_analysis.research.anvil import (
    StatAnvilAdvisor,
    compute_champion_anvil_profiles,
    render_anvil_markdown,
    train_anvil_payload,
)
from lol_analysis.research.clustering import run_soft_clustering_study
from lol_analysis.research.mechanics import build_static_champion_mechanics
from tests.test_research_phase1 import _make_synthetic_dataset


def _make_anvil_rich_dataset(n_matches: int = 48):
    """Augment synthetic 3x6 dataset with rich X=0,1,2,3 Stat Anvil squads & clear carrier/escort differences."""
    ds = _make_synthetic_dataset(n_matches=n_matches, seed=77)
    titles = {
        1: ("Ornn", "奥恩"),
        2: ("Alistar", "阿利斯塔"),
        3: ("Jinx", "爆爆"),
        4: ("Caitlyn", "凯特琳"),
        5: ("Syndra", "辛德拉"),
        6: ("Ahri", "阿狸"),
        7: ("Lulu", "璐璐"),
        8: ("Nami", "娜美"),
        9: ("Chogath", "科加斯"),
    }
    ds.taxonomy = ds.taxonomy.with_columns(
        [
            pl.col("champion_id").replace_strict({k: v[0] for k, v in titles.items()}).alias("champion_key"),
            pl.col("champion_id").replace_strict({k: v[1] for k, v in titles.items()}).alias("title_zh"),
        ]
    )

    # Create deterministic build_mode patterns across all 6 subteams so X=0, 1, 2, 3 all have >= 20 squads
    rng = np.random.default_rng(99)
    bmodes: list[str] = []
    has_sbs: list[bool] = []
    for row in ds.participants.select(["subteam_id", "participant_id", "placement"]).iter_rows():
        st_id, pid, place = int(row[0]), int(row[1]), int(row[2])
        slot_in_sq = (pid - 1) % 3  # 0, 1, 2
        if st_id in (1, 2):
            is_anv = False  # X=0
        elif st_id in (3, 4):
            is_anv = slot_in_sq == 0  # X=1
        elif st_id == 5:
            is_anv = slot_in_sq in (0, 1)  # X=2
        else:
            is_anv = True  # X=3

        if not is_anv:
            bmodes.append("standard")
            has_sbs.append(False)
        else:
            # Higher placement -> higher shardblade completion (realistic survivorship pattern)
            sb_prob = 0.90 if place <= 3 else 0.45
            if rng.random() < sb_prob:
                bmodes.append("shardblade_confirmed")
                has_sbs.append(True)
            else:
                bmodes.append("anvil_attempt")
                has_sbs.append(False)

    ds.participants = ds.participants.with_columns(
        [
            pl.Series("build_mode", bmodes),
            pl.Series("has_shardblade", has_sbs, dtype=pl.Boolean),
        ]
    )
    return ds


def test_itt_anvil_profiles_and_regime_shifts() -> None:
    ds = _make_anvil_rich_dataset(n_matches=48)
    cl = run_soft_clustering_study(ds.participants, method="gmm", k=4, min_champ_games=1)
    champ_df, reg_sum, reg_shifts = compute_champion_anvil_profiles(
        ds.participants, ds.taxonomy, cl.champion_profiles
    )
    assert champ_df.height == 9
    assert set(reg_sum["sq_anvil_cnt"].to_list()) == {0, 1, 2, 3}
    assert set(reg_shifts["regime_role"].to_list()) >= {
        "X0_standard",
        "X1_escort",
        "X1_carrier",
        "X2_escort",
        "X3_all_anvil",
    }
    # ITT completion rates must be bounded in (0, 1)
    rates = champ_df["eb_sb_completion_rate"].to_numpy()
    assert np.all((rates > 0.0) & (rates < 1.0))


def test_anvil_advisor_anchored_recommendations_and_assignments() -> None:
    ds = _make_anvil_rich_dataset(n_matches=48)
    static_mech = build_static_champion_mechanics(ds.taxonomy)
    base_payload = train_advisor_payload(ds, static_mech, k=4, n_splits=4, min_pair_evidence_games=3)
    base_adv = ArenaSquadAdvisor(base_payload)

    anv_payload, champ_df, reg_sum, reg_shifts, cv_df = train_anvil_payload(
        ds, static_mech, k=4, n_splits=4
    )
    # Round-trip JSON cleanly
    reloaded = json.loads(json.dumps(anv_payload, ensure_ascii=False))
    adv = StatAnvilAdvisor(reloaded, base_advisor=base_adv)

    assert cv_df.height == 3
    assert set(cv_df["anvil_slots"].to_list()) == {1, 2, 3}

    # Test 3-champ assignment comparison for X=1 and X=2
    assigns_1 = adv.evaluate_anvil_assignments([1, 3, 7], anvil_slots=1, goal="top3")
    assert len(assigns_1) == 3
    assert all(len(a.anvil_ids) == 1 and len(a.escort_ids) == 2 for a in assigns_1)

    assigns_2 = adv.evaluate_anvil_assignments([1, 3, 7], anvil_slots=2, goal="top1")
    assert len(assigns_2) == 3
    assert all(len(a.anvil_ids) == 2 and len(a.escort_ids) == 1 for a in assigns_2)

    # Test anchored 2-pick -> 3rd recommendation (Slot #3 = Escort in X=1, with X=0 rank shift!)
    rec_esc = adv.recommend_third_anchored(
        fixed_anvil_ids=[5], fixed_escort_ids=[1], anvil_slots=1, goal="top3", top_n=5, bottom_n=2
    )
    assert rec_esc.target_slot_role == "escort"
    assert len(rec_esc.recommendations) == 5
    assert all(r.rank_x0 is not None and r.rank_shift_vs_x0 is not None for r in rec_esc.recommendations)
    assert len(rec_esc.biggest_risers_vs_x0) >= 1

    # Test anchored 2-pick -> 3rd recommendation (Slot #3 = Anvil Carrier in X=1)
    rec_anv = adv.recommend_third_anchored(
        fixed_anvil_ids=[], fixed_escort_ids=[1, 3], anvil_slots=1, goal="top1", top_n=5
    )
    assert rec_anv.target_slot_role == "anvil"
    assert len(rec_anv.recommendations) == 5

    # Test X=2 (Slot #3 = Solo Escort) and X=3 (Slot #3 = 3rd Anvil Carrier)
    rec_x2 = adv.recommend_third_anchored(
        fixed_anvil_ids=[5, 6], fixed_escort_ids=[], anvil_slots=2, goal="top3", top_n=5
    )
    assert rec_x2.target_slot_role == "escort"

    rec_x3 = adv.recommend_third_anchored(
        fixed_anvil_ids=[5, 6], fixed_escort_ids=[], anvil_slots=3, goal="top1", top_n=5
    )
    assert rec_x3.target_slot_role == "anvil"

    md = render_anvil_markdown(
        patch="16.23",
        queue_id=1750,
        champ_anvil_df=champ_df,
        regime_summary_df=reg_sum,
        regime_shifts_df=reg_shifts,
        cv_metrics_df=cv_df,
        min_anvil_games=5,
    )
    assert "## 1. 不同锻体人数（X = 0 / 1 / 2 / 3）" in md
    assert "## 3. 锚定 X ∈ {1, 2, 3} 锻体后" in md
    assert "## 4. 分模式锻体阵容模型 Match-Grouped 5-Fold CV 无泄漏检验" in md

    # Multilingual check for StatAnvilAdvisor (en / ko / zh)
    adv.enrich_champion_i18n(
        {
            1: {"name_en": "Ornn", "name_ko": "오른"},
            2: {"name_en": "Alistar", "name_ko": "알리스타"},
            3: {"name_en": "Jinx", "name_ko": "징크스"},
            4: {"name_en": "Caitlyn", "name_ko": "케이틀린"},
            5: {"name_en": "Syndra", "name_ko": "신드라"},
            6: {"name_en": "Ahri", "name_ko": "아리"},
            7: {"name_en": "Lulu", "name_ko": "룰루"},
            8: {"name_en": "Nami", "name_ko": "나미"},
            9: {"name_en": "Chogath", "name_ko": "초가스"},
        }
    )
    cjk_re = re.compile(r"[\u4e00-\u9fff]")
    hangul_re = re.compile(r"[\uac00-\ud7a3]")

    assigns_en = adv.evaluate_anvil_assignments([1, 3, 7], anvil_slots=1, goal="top3", lang="en")
    rec_en = adv.recommend_third_anchored(
        fixed_anvil_ids=[], fixed_escort_ids=[1, 3], anvil_slots=1, goal="top1", top_n=5, lang="en"
    )
    en_texts = (
        [n for a in assigns_en for n in a.notes]
        + rec_en.shift_insights
        + [r for c in rec_en.recommendations for r in c.reasons]
    )
    assert en_texts
    for txt in en_texts:
        assert not cjk_re.search(txt), f"Unexpected Chinese in EN anvil text: {txt}"
        assert not hangul_re.search(txt), f"Unexpected Hangul in EN anvil text: {txt}"

    assigns_ko = adv.evaluate_anvil_assignments([1, 3, 7], anvil_slots=1, goal="top3", lang="ko")
    rec_ko = adv.recommend_third_anchored(
        fixed_anvil_ids=[5], fixed_escort_ids=[1], anvil_slots=1, goal="top3", top_n=5, lang="ko"
    )
    ko_texts = (
        [n for a in assigns_ko for n in a.notes]
        + rec_ko.shift_insights
        + [r for c in rec_ko.recommendations for r in c.reasons]
    )
    assert ko_texts
    assert any(hangul_re.search(txt) for txt in ko_texts)
    for txt in ko_texts:
        assert not cjk_re.search(txt), f"Unexpected Chinese in KO anvil text: {txt}"
