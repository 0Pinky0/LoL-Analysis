"""Phase 2A: Non-linear & pairwise interaction 3-man squad modeling (M0 / M2.5 / M3a-c / M4a-b).

Tests four core hypotheses under identical leak-free Match-Grouped 5-Fold CV splits:
1. M3a (Archetype Pairwise Interactions): Do the K*(K+1)/2 pairwise role co-occurrence terms
   I_ab = sum_{u<v} (p_{u,a} p_{v,b} + p_{u,b} p_{v,a}) beat Phase 1 linear M2.5?
2. M3b (Fine-Grained Mechanics): Do 48 decomposed static kit + OOF telemetry squad mechanics
   beat coarse soft archetypes?
3. M3c (Combined Linear): Are realized archetypes and fine-grained mechanics complementary?
4. M4a (Non-Linear HistGBDT) & M4b (M3c + Nested-OOF Champion Pair Excess Synergy):
   Do shallow tree thresholds or champion-specific pair chemistry unlock additional OOF gain?

Also computes interpretable, Riot-compliant macro insights controlling for M0 solo strength:
- K x K Archetype Pairwise Excess Synergy Matrix
- Fine-Grained Squad Mechanic Partial Effects & Held-Out GBDT Permutation Importance
- 3-Man Macro Archetype Triplet Leaderboard (C(K+2, 3) macro comps with high statistical power)
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from typing import Any

import numpy as np
import polars as pl
from scipy import stats
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.linear_model import RidgeCV
from sklearn.metrics import (
    brier_score_loss,
    log_loss,
    mean_absolute_error,
    mean_squared_error,
    r2_score,
    roc_auc_score,
)
from sklearn.model_selection import GroupKFold
from sklearn.preprocessing import StandardScaler

from lol_analysis.research.benchmark import (
    _compute_eb_champ_strength,
    _extract_squad_champs,
    _fit_and_predict_models,
    _fit_fold_archetype_lookup,
    _logit,
    _m0_features,
    _m0_nested_oof_train_features,
    _m25_extra_features,
    _match_clustered_pvalue,
    _sigmoid,
)
from lol_analysis.research.clustering import ClusteringOutput
from lol_analysis.research.features import ResearchDataset
from lol_analysis.research.mechanics import (
    SQUAD_MECHANIC_FEATURE_NAMES,
    SQUAD_MECHANIC_LABELS_ZH,
    aggregate_champion_telemetry_lookup,
    build_squad_mechanic_features,
    build_static_mechanic_lookup,
    parse_participant_challenge_telemetry,
)


@dataclass
class Phase2ABenchmarkOutput:
    metrics: pl.DataFrame
    oof_predictions: pl.DataFrame
    mechanic_diagnostics: pl.DataFrame
    archetype_interactions: pl.DataFrame
    archetype_triplets: pl.DataFrame
    n_squads: int
    n_matches: int
    n_splits: int
    k: int


def _archetype_pairwise_interactions(
    squad_champs: list[list[int]],
    arch_lookup: dict[int, tuple[np.ndarray, float]],
    global_vec: np.ndarray,
) -> np.ndarray:
    """Compute symmetric K*(K+1)/2 expected role-pair counts I_ab inside each 3-man squad.

    For a 3-man squad {1,2,3}, sum_{a<=b} I_ab == C(3, 2) == 3.0 identically.
    Diagonal I_aa = sum_{u<v} p_{u,a} * p_{v,a} measures same-archetype duplication (e.g. double enchanter);
    off-diagonal I_ab = sum_{u<v} (p_{u,a} * p_{v,b} + p_{u,b} * p_{v,a}) measures cross-archetype pairing.
    """
    k = len(global_vec)
    pairs = [(a, b) for a in range(k) for b in range(a, k)]
    out = np.zeros((len(squad_champs), len(pairs)), dtype=np.float64)

    for row_i, cids in enumerate(squad_champs):
        vecs = [arch_lookup.get(c, (global_vec, 0.0))[0] for c in cids]
        if len(vecs) < 2:
            continue
        # Outer sum over unordered teammate pairs (u < v)
        mat = np.zeros((k, k), dtype=np.float64)
        for u in range(len(vecs)):
            for v in range(u + 1, len(vecs)):
                mat += np.outer(vecs[u], vecs[v])
        for col_i, (a, b) in enumerate(pairs):
            if a == b:
                out[row_i, col_i] = mat[a, a]
            else:
                out[row_i, col_i] = mat[a, b] + mat[b, a]
    return out


def _compute_pair_synergy_lookup(
    train_squad_champs: list[list[int]],
    y_place_tr: np.ndarray,
    y_win_tr: np.ndarray,
    eb_lookup: dict[int, tuple[float, float]],
    global_place: float,
    global_win: float,
    *,
    prior_weight_pair: float = 25.0,
) -> dict[tuple[int, int], tuple[float, float, int]]:
    """Build Empirical-Bayes-shrunk champion-pair excess (delta_place, delta_win, n) from training squads only."""
    g_logit = _logit(global_win)
    sum_dp: dict[tuple[int, int], float] = {}
    sum_dw: dict[tuple[int, int], float] = {}
    cnt_map: dict[tuple[int, int], int] = {}

    for cids, yp, yw in zip(train_squad_champs, y_place_tr, y_win_tr, strict=False):
        if len(cids) < 2:
            continue
        sorted_c = sorted(cids)
        for c1, c2 in combinations(sorted_c, 2):
            p1, w1 = eb_lookup.get(c1, (global_place, global_win))
            p2, w2 = eb_lookup.get(c2, (global_place, global_win))
            exp_p = float(np.clip(p1 + p2 - global_place, 1.0, 6.0))
            exp_w = _sigmoid(_logit(w1) + _logit(w2) - g_logit)
            key = (c1, c2)
            sum_dp[key] = sum_dp.get(key, 0.0) + (float(yp) - exp_p)
            sum_dw[key] = sum_dw.get(key, 0.0) + (float(yw) - exp_w)
            cnt_map[key] = cnt_map.get(key, 0) + 1

    out: dict[tuple[int, int], tuple[float, float, int]] = {}
    for key, n in cnt_map.items():
        denom = float(n) + prior_weight_pair
        out[key] = (sum_dp[key] / denom, sum_dw[key] / denom, n)
    return out


def _pair_synergy_features(
    squad_champs: list[list[int]],
    pair_lookup: dict[tuple[int, int], tuple[float, float, int]],
) -> np.ndarray:
    """Aggregate the 3 unordered pairs' EB excess synergy into 7 permutation-invariant squad features."""
    out = np.zeros((len(squad_champs), 7), dtype=np.float64)
    for row_i, cids in enumerate(squad_champs):
        if len(cids) < 2:
            continue
        dps: list[float] = []
        dws: list[float] = []
        ns: list[int] = []
        for c1, c2 in combinations(sorted(cids), 2):
            dp, dw, n = pair_lookup.get((c1, c2), (0.0, 0.0, 0))
            dps.append(dp)
            dws.append(dw)
            ns.append(n)
        out[row_i] = [
            float(np.sum(dps)),
            float(np.min(dps)),
            float(np.max(dps)),
            float(np.sum(dws)),
            float(np.min(dws)),
            float(np.max(dws)),
            float(np.log1p(min(ns))),
        ]
    return out


def _pair_synergy_nested_oof_train_features(
    tr_idx: np.ndarray,
    match_ids: np.ndarray,
    squad_champs: list[list[int]],
    y_place: np.ndarray,
    y_win: np.ndarray,
    train_parts: pl.DataFrame,
    *,
    prior_weight_champ: float = 15.0,
    prior_weight_pair: float = 25.0,
    inner_splits: int = 5,
) -> np.ndarray:
    """Leak-free nested inner-OOF pairwise champion excess synergy features for an outer training fold."""
    tr_mids = match_ids[tr_idx]
    unique_mids = int(len(set(tr_mids.tolist())))
    k_inner = max(2, min(inner_splits, unique_mids))

    out = np.zeros((len(tr_idx), 7), dtype=np.float64)
    inner_gkf = GroupKFold(n_splits=k_inner)
    dummy = np.zeros(len(tr_idx), dtype=np.int32)
    for in_tr, in_va in inner_gkf.split(dummy, dummy, groups=tr_mids):
        in_tr_mids = set(tr_mids[in_tr].tolist())
        in_parts = train_parts.filter(pl.col("match_id").is_in(list(in_tr_mids)))
        eb_in, g_p, g_w = _compute_eb_champ_strength(in_parts, prior_weight=prior_weight_champ)
        in_tr_champs = [squad_champs[int(tr_idx[j])] for j in in_tr]
        in_va_champs = [squad_champs[int(tr_idx[j])] for j in in_va]
        pair_lkp = _compute_pair_synergy_lookup(
            in_tr_champs,
            y_place[tr_idx[in_tr]],
            y_win[tr_idx[in_tr]],
            eb_in,
            g_p,
            g_w,
            prior_weight_pair=prior_weight_pair,
        )
        out[in_va] = _pair_synergy_features(in_va_champs, pair_lkp)
    return out


def _fit_and_predict_gbdt(
    x_tr: np.ndarray,
    y_place_tr: np.ndarray,
    y_win_tr: np.ndarray,
    x_te: np.ndarray,
    *,
    random_state: int = 42,
) -> tuple[np.ndarray, np.ndarray, HistGradientBoostingRegressor]:
    """Fit heavily regularized shallow HistGBDT to capture 3-way thresholds without overfitting noise."""
    n_tr = x_tr.shape[0]
    min_leaf = max(5, min(180, n_tr // 40))
    max_iter = 110 if n_tr >= 500 else 45

    reg = HistGradientBoostingRegressor(
        max_iter=max_iter,
        learning_rate=0.03,
        max_depth=3,
        max_leaf_nodes=10,
        min_samples_leaf=min_leaf,
        l2_regularization=40.0,
        early_stopping=False,
        random_state=random_state,
    )
    reg.fit(x_tr, y_place_tr)
    pred_place = np.clip(reg.predict(x_te), 1.0, 6.0)

    if len(np.unique(y_win_tr)) < 2:
        pred_win = np.full(x_te.shape[0], float(y_win_tr.mean()), dtype=np.float64)
        return pred_place, pred_win, reg

    clf = HistGradientBoostingClassifier(
        max_iter=max_iter,
        learning_rate=0.03,
        max_depth=3,
        max_leaf_nodes=10,
        min_samples_leaf=min_leaf,
        l2_regularization=40.0,
        early_stopping=False,
        random_state=random_state,
    )
    clf.fit(x_tr, y_win_tr)
    pred_win = np.clip(clf.predict_proba(x_te)[:, 1], 1e-4, 1.0 - 1e-4)
    return pred_place, pred_win, reg


def _evaluate_phase2a_slice(
    slice_name: str,
    mask: np.ndarray,
    match_ids: np.ndarray,
    y_place: np.ndarray,
    y_win: np.ndarray,
    preds_place: dict[str, np.ndarray],
    preds_win: dict[str, np.ndarray],
    model_names: list[str],
) -> list[dict[str, Any]]:
    n_sub = int(mask.sum())
    if n_sub < 10:
        return []

    yp = y_place[mask]
    yw = y_win[mask]
    mids = match_ids[mask]
    has_both = len(np.unique(yw)) >= 2

    m0_se = (preds_place["M0_additive_champ"][mask] - yp) ** 2
    m0_br = (preds_win["M0_additive_champ"][mask] - yw) ** 2
    m0_rmse = float(np.sqrt(mean_squared_error(yp, preds_place["M0_additive_champ"][mask])))
    m0_auc = float(roc_auc_score(yw, preds_win["M0_additive_champ"][mask])) if has_both else float("nan")

    m25_se = (preds_place["M2.5_arch_linear"][mask] - yp) ** 2
    m25_br = (preds_win["M2.5_arch_linear"][mask] - yw) ** 2
    m25_rmse = float(np.sqrt(mean_squared_error(yp, preds_place["M2.5_arch_linear"][mask])))
    m25_auc = float(roc_auc_score(yw, preds_win["M2.5_arch_linear"][mask])) if has_both else float("nan")

    rows: list[dict[str, Any]] = []
    for name in model_names:
        pp = preds_place[name][mask]
        pw = preds_win[name][mask]
        rmse = float(np.sqrt(mean_squared_error(yp, pp)))
        mae = float(mean_absolute_error(yp, pp))
        r2 = float(r2_score(yp, pp))
        auc = float(roc_auc_score(yw, pw)) if has_both else float("nan")
        brier = float(brier_score_loss(yw, pw))
        ll = float(log_loss(yw, pw, labels=[0, 1])) if has_both else float("nan")

        se = (pp - yp) ** 2
        br = (pw - yw) ** 2

        rows.append(
            {
                "slice": slice_name,
                "model": name,
                "n_squads": n_sub,
                "n_matches": int(len(set(mids.tolist()))),
                "rmse": round(rmse, 4),
                "delta_rmse_vs_m0": round(rmse - m0_rmse, 4),
                "delta_rmse_vs_m25": round(rmse - m25_rmse, 4),
                "mae": round(mae, 4),
                "r2": round(r2, 4),
                "roc_auc": round(auc, 4) if not np.isnan(auc) else None,
                "delta_auc_vs_m0": round(auc - m0_auc, 4)
                if not (np.isnan(auc) or np.isnan(m0_auc))
                else None,
                "delta_auc_vs_m25": round(auc - m25_auc, 4)
                if not (np.isnan(auc) or np.isnan(m25_auc))
                else None,
                "brier_score": round(brier, 4),
                "log_loss": round(ll, 4) if not np.isnan(ll) else None,
                "p_val_vs_m0_mse": None if name == "M0_additive_champ" else _match_clustered_pvalue(mids, se, m0_se),
                "p_val_vs_m0_brier": None if name == "M0_additive_champ" else _match_clustered_pvalue(mids, br, m0_br),
                "p_val_vs_m25_mse": None if name == "M2.5_arch_linear" else _match_clustered_pvalue(mids, se, m25_se),
                "p_val_vs_m25_brier": None if name == "M2.5_arch_linear" else _match_clustered_pvalue(mids, br, m25_br),
            }
        )
    return rows


def compute_archetype_interaction_matrix(
    subteams_df: pl.DataFrame,
    clustering: ClusteringOutput,
    oof_place_m0: np.ndarray,
    oof_win_m0: np.ndarray,
    *,
    prior_weight: float = 50.0,
) -> pl.DataFrame:
    """Estimate excess Top-3 win rate & placement for all K*(K+1)/2 archetype pairs controlling for M0."""
    k = clustering.k
    cp = clustering.champion_profiles
    if cp.is_empty() or subteams_df.is_empty():
        return pl.DataFrame()

    arch_names: dict[int, str] = {}
    for aid, aname in clustering.archetype_summary.select(["archetype_id", "archetype_name"]).iter_rows():
        arch_names[int(aid)] = str(aname)

    p_cols = [f"prob_a{i}" for i in range(k)]
    global_vec = np.full(k, 1.0 / k, dtype=np.float64)
    arch_lookup: dict[int, tuple[np.ndarray, float]] = {}
    for row in cp.select(["champion_id", *p_cols]).iter_rows():
        cid = int(row[0])
        vec = np.array([float(x or 0.0) for x in row[1:]], dtype=np.float64)
        s = float(vec.sum())
        if s > 1e-12:
            vec = vec / s
        arch_lookup[cid] = (vec, 0.0)

    squad_champs = _extract_squad_champs(subteams_df)
    i_mat = _archetype_pairwise_interactions(squad_champs, arch_lookup, global_vec)

    y_place = subteams_df["placement"].cast(pl.Float64).to_numpy()
    y_win = subteams_df["is_top_half"].cast(pl.Float64).to_numpy()
    excess_place = y_place - oof_place_m0
    excess_win = y_win - oof_win_m0

    # Multivariate Ridge coefficients controlling for all other archetype pairs simultaneously
    reg_w = RidgeCV(alphas=(10.0, 50.0, 200.0, 1000.0, 5000.0))
    reg_w.fit(i_mat, excess_win)
    reg_p = RidgeCV(alphas=(10.0, 50.0, 200.0, 1000.0, 5000.0))
    reg_p.fit(i_mat, excess_place)

    pairs = [(a, b) for a in range(k) for b in range(a, k)]
    rows: list[dict[str, Any]] = []
    for col_i, (a, b) in enumerate(pairs):
        w = i_mat[:, col_i]
        eff_n = float(w.sum())
        if eff_n < 1.0:
            continue
        mean_ew = float(np.dot(w, excess_win) / eff_n)
        eb_ew = float(np.dot(w, excess_win) / (eff_n + prior_weight))
        eb_ep = float(np.dot(w, excess_place) / (eff_n + prior_weight))
        raw_win = float(np.dot(w, y_win) / eff_n)
        exp_win = float(np.dot(w, oof_win_m0) / eff_n)

        # Effective sample size for weighted variance (Kish's n_eff)
        w2_sum = float(np.sum(w ** 2))
        n_kish = (eff_n ** 2) / max(w2_sum, 1e-9)
        var_ew = float(np.dot(w, (excess_win - mean_ew) ** 2) / eff_n)
        se_ew = float(np.sqrt(max(var_ew, 1e-6) / max(n_kish, 1.0)))
        z_ew = mean_ew / se_ew

        rows.append(
            {
                "archetype_1_id": a,
                "archetype_1_name": arch_names.get(a, f"A{a}"),
                "archetype_2_id": b,
                "archetype_2_name": arch_names.get(b, f"A{b}"),
                "is_same_archetype": a == b,
                "effective_pair_weight": round(eff_n, 1),
                "raw_win_rate": round(raw_win, 4),
                "expected_win_rate_m0": round(exp_win, 4),
                "eb_excess_win": round(eb_ew, 4),
                "eb_excess_placement": round(eb_ep, 4),
                "ridge_coef_excess_win": round(float(reg_w.coef_[col_i]), 4),
                "ridge_coef_excess_place": round(float(reg_p.coef_[col_i]), 4),
                "z_score_excess_win": round(z_ew, 2),
            }
        )

    return pl.DataFrame(rows).sort("eb_excess_win", descending=True)


def compute_archetype_triplets(
    subteams_df: pl.DataFrame,
    clustering: ClusteringOutput,
    taxonomy_df: pl.DataFrame,
    oof_place_m0: np.ndarray,
    oof_win_m0: np.ndarray,
    *,
    min_squads: int = 30,
    prior_weight: float = 30.0,
) -> pl.DataFrame:
    """Summarize 3-man macro role compositions (sorted top-1 archetype triplets) controlling for M0."""
    cp = clustering.champion_profiles
    if cp.is_empty() or subteams_df.is_empty():
        return pl.DataFrame()

    top1_by_champ: dict[int, tuple[int, str]] = {}
    for cid, aid, aname in cp.select(["champion_id", "top1_archetype_id", "top1_archetype"]).iter_rows():
        top1_by_champ[int(cid)] = (int(aid), str(aname))

    name_zh_by_champ: dict[int, str] = {}
    if not taxonomy_df.is_empty():
        for cid, nzh in taxonomy_df.select(["champion_id", "name_zh"]).iter_rows():
            name_zh_by_champ[int(cid)] = str(nzh)

    squad_champs = _extract_squad_champs(subteams_df)
    y_place = subteams_df["placement"].cast(pl.Float64).to_numpy()
    y_win = subteams_df["is_top_half"].cast(pl.Float64).to_numpy()
    y_top1 = (
        subteams_df["is_top1"].cast(pl.Float64).to_numpy()
        if "is_top1" in subteams_df.columns
        else (y_place == 1.0).astype(np.float64)
    )

    by_triplet: dict[tuple[int, int, int], list[int]] = {}
    label_by_triplet: dict[tuple[int, int, int], str] = {}
    champ_trio_counter: dict[tuple[int, int, int], Counter[str]] = {}

    for idx, cids in enumerate(squad_champs):
        if len(cids) != 3:
            continue
        mapped = [top1_by_champ.get(c) for c in cids]
        if any(m is None for m in mapped):
            continue
        ordered = sorted(mapped, key=lambda x: x[0])  # type: ignore[index]
        key = (ordered[0][0], ordered[1][0], ordered[2][0])  # type: ignore[index]
        by_triplet.setdefault(key, []).append(idx)
        if key not in label_by_triplet:
            label_by_triplet[key] = " + ".join(x[1] for x in ordered)  # type: ignore[index]
        trio_label = "/".join(name_zh_by_champ.get(c, str(c)) for c in sorted(cids))
        champ_trio_counter.setdefault(key, Counter())[trio_label] += 1

    rows: list[dict[str, Any]] = []
    for key, idxs in by_triplet.items():
        n = len(idxs)
        if n < min_squads:
            continue
        idx_arr = np.array(idxs, dtype=np.int64)
        raw_win = float(y_win[idx_arr].mean())
        exp_win = float(oof_win_m0[idx_arr].mean())
        raw_place = float(y_place[idx_arr].mean())
        exp_place = float(oof_place_m0[idx_arr].mean())
        raw_top1 = float(y_top1[idx_arr].mean())

        shrink = n / (n + prior_weight)
        eb_dw = shrink * (raw_win - exp_win)
        eb_dp = shrink * (raw_place - exp_place)
        se_w = float(np.sqrt(max(exp_win * (1.0 - exp_win), 1e-4) / n))
        z_w = (raw_win - exp_win) / se_w

        top_examples = ", ".join(t for t, _ in champ_trio_counter[key].most_common(2))
        rows.append(
            {
                "triplet_key": f"A{key[0]}-A{key[1]}-A{key[2]}",
                "triplet_label": label_by_triplet[key],
                "n_distinct_archetypes": len(set(key)),
                "squads": n,
                "raw_win_rate": round(raw_win, 4),
                "expected_win_rate_m0": round(exp_win, 4),
                "eb_excess_win": round(eb_dw, 4),
                "raw_avg_placement": round(raw_place, 2),
                "expected_placement_m0": round(exp_place, 2),
                "eb_excess_placement": round(eb_dp, 3),
                "raw_top1_rate": round(raw_top1, 4),
                "z_score_win": round(z_w, 2),
                "example_comps": top_examples,
            }
        )

    return pl.DataFrame(rows).sort("eb_excess_win", descending=True) if rows else pl.DataFrame()


def compute_mechanic_diagnostics(
    x_mech_full: np.ndarray,
    y_place: np.ndarray,
    y_win: np.ndarray,
    oof_place_m0: np.ndarray,
    oof_win_m0: np.ndarray,
    gbdt_perm_means: np.ndarray,
) -> pl.DataFrame:
    """Rank fine-grained squad mechanics by excess-win partial correlation, multivariate Ridge beta, and OOF GBDT importance."""
    excess_place = y_place - oof_place_m0
    excess_win = y_win - oof_win_m0

    scaler = StandardScaler()
    x_std = scaler.fit_transform(x_mech_full)

    reg_w = RidgeCV(alphas=(50.0, 200.0, 1000.0, 5000.0, 20000.0))
    reg_w.fit(x_std, excess_win)
    reg_p = RidgeCV(alphas=(50.0, 200.0, 1000.0, 5000.0, 20000.0))
    reg_p.fit(x_std, excess_place)

    rows: list[dict[str, Any]] = []
    for i, feat in enumerate(SQUAD_MECHANIC_FEATURE_NAMES):
        col = x_mech_full[:, i]
        if float(np.std(col)) <= 1e-12:
            r_w, p_w, r_p = 0.0, 1.0, 0.0
        else:
            r_w_val, p_w_val = stats.pearsonr(col, excess_win)
            r_p_val, _ = stats.pearsonr(col, excess_place)
            r_w = float(r_w_val) if not np.isnan(r_w_val) else 0.0
            p_w = float(p_w_val) if not np.isnan(p_w_val) else 1.0
            r_p = float(r_p_val) if not np.isnan(r_p_val) else 0.0

        rows.append(
            {
                "feature": feat,
                "label_zh": SQUAD_MECHANIC_LABELS_ZH.get(feat, feat),
                "mean_val": round(float(np.mean(col)), 4),
                "std_val": round(float(np.std(col)), 4),
                "corr_excess_win": round(r_w, 4),
                "p_val_excess_win": round(p_w, 5),
                "corr_excess_place": round(r_p, 4),
                "std_ridge_excess_win": round(float(reg_w.coef_[i]), 5),
                "std_ridge_excess_place": round(float(reg_p.coef_[i]), 5),
                "gbdt_oof_perm_imp_mse": round(float(gbdt_perm_means[i]), 6),
            }
        )

    return pl.DataFrame(rows).sort("p_val_excess_win", descending=False)


def run_phase2a_benchmark(
    ds: ResearchDataset,
    static_mechanics_df: pl.DataFrame,
    clustering: ClusteringOutput,
    *,
    method: str = "gmm",
    n_splits: int = 5,
    prior_weight_champ: float = 15.0,
    prior_weight_arch: float = 5.0,
    prior_weight_tel: float = 10.0,
    prior_weight_pair: float = 25.0,
    min_triplet_squads: int = 30,
    random_state: int = 42,
) -> Phase2ABenchmarkOutput:
    """Run leak-free Match-Grouped CV comparing M0, M2.5, M3a-c, M4a (GBDT), and M4b (+Pair Synergy)."""
    subteams = ds.subteams.filter(pl.col("placement") > 0)
    if subteams.is_empty():
        raise ValueError("No valid subteam rows available for Phase 2A benchmark.")

    unique_matches = int(subteams["match_id"].n_unique())
    if unique_matches < 3:
        raise ValueError(f"Need at least 3 matches for grouped CV (got {unique_matches}).")

    splits_eff = max(2, min(n_splits, unique_matches))
    k = clustering.k

    # Parse participant challenge telemetry ONCE row-wise (zero cross-row leakage)
    parts_tel = parse_participant_challenge_telemetry(ds.participants)

    # Attach squad premade flag
    if "is_likely_premade" in parts_tel.columns and not parts_tel.is_empty():
        squad_premade = parts_tel.group_by(["match_id", "subteam_id"]).agg(
            pl.col("is_likely_premade").any().alias("squad_is_premade")
        )
        subteams = subteams.join(squad_premade, on=["match_id", "subteam_id"], how="left").with_columns(
            pl.col("squad_is_premade").fill_null(False)
        )
    else:
        subteams = subteams.with_columns(pl.lit(False).alias("squad_is_premade"))

    static_lookup, static_fallback = build_static_mechanic_lookup(static_mechanics_df)
    squad_champs = _extract_squad_champs(subteams)
    match_ids = subteams["match_id"].to_numpy()
    y_place = subteams["placement"].cast(pl.Float64).to_numpy()
    y_win = subteams["is_top_half"].cast(pl.Int32).to_numpy()
    is_premade = subteams["squad_is_premade"].to_numpy().astype(bool)

    model_names = [
        "M0_additive_champ",
        "M2.5_arch_linear",
        "M3a_arch_interactions",
        "M3b_mechanics_linear",
        "M3c_combined_linear",
        "M4a_gbdt_nonlinear",
        "M4b_combined_plus_pair_synergy",
    ]
    n_squads = subteams.height
    oof_place: dict[str, np.ndarray] = {m: np.zeros(n_squads, dtype=np.float64) for m in model_names}
    oof_win: dict[str, np.ndarray] = {m: np.zeros(n_squads, dtype=np.float64) for m in model_names}
    oof_mech_matrix = np.zeros((n_squads, len(SQUAD_MECHANIC_FEATURE_NAMES)), dtype=np.float64)
    perm_imp_accum = np.zeros(len(SQUAD_MECHANIC_FEATURE_NAMES), dtype=np.float64)

    gkf = GroupKFold(n_splits=splits_eff)
    for fold_idx, (tr_idx, te_idx) in enumerate(gkf.split(np.zeros(n_squads), y_win, groups=match_ids)):
        train_mids = set(match_ids[tr_idx].tolist())
        train_parts = parts_tel.filter(pl.col("match_id").is_in(list(train_mids)))

        eb_lookup, g_place, g_win = _compute_eb_champ_strength(
            train_parts, prior_weight=prior_weight_champ
        )
        arch_lookup, g_vec, g_ent = _fit_fold_archetype_lookup(
            train_parts,
            k=k,
            method=method,
            prior_weight=prior_weight_arch,
            random_state=random_state + fold_idx,
        )
        tel_lookup, tel_fallback = aggregate_champion_telemetry_lookup(
            train_parts, prior_weight=prior_weight_tel
        )

        tr_champs = [squad_champs[i] for i in tr_idx]
        te_champs = [squad_champs[i] for i in te_idx]

        # M0 nested inner-OOF on train, full train lookup on test
        x0_tr = _m0_nested_oof_train_features(
            tr_idx, match_ids, squad_champs, train_parts, prior_weight=prior_weight_champ
        )
        x0_te = _m0_features(te_champs, eb_lookup, g_place, g_win)

        # M2.5 linear archetype summary
        x25_tr = _m25_extra_features(tr_champs, arch_lookup, g_vec, g_ent)
        x25_te = _m25_extra_features(te_champs, arch_lookup, g_vec, g_ent)

        # M3a archetype pairwise co-occurrence interactions
        x3a_tr = _archetype_pairwise_interactions(tr_champs, arch_lookup, g_vec)
        x3a_te = _archetype_pairwise_interactions(te_champs, arch_lookup, g_vec)

        # M3b fine-grained squad mechanics (static + training-fold telemetry)
        x3b_tr = build_squad_mechanic_features(
            tr_champs, static_lookup, static_fallback, tel_lookup, tel_fallback
        )
        x3b_te = build_squad_mechanic_features(
            te_champs, static_lookup, static_fallback, tel_lookup, tel_fallback
        )
        oof_mech_matrix[te_idx] = x3b_te

        # M4b nested inner-OOF champion pair excess synergy
        pair_lkp_full = _compute_pair_synergy_lookup(
            tr_champs,
            y_place[tr_idx],
            y_win[tr_idx],
            eb_lookup,
            g_place,
            g_win,
            prior_weight_pair=prior_weight_pair,
        )
        xpair_tr = _pair_synergy_nested_oof_train_features(
            tr_idx,
            match_ids,
            squad_champs,
            y_place,
            y_win,
            train_parts,
            prior_weight_champ=prior_weight_champ,
            prior_weight_pair=prior_weight_pair,
        )
        xpair_te = _pair_synergy_features(te_champs, pair_lkp_full)

        x_m3c_tr = np.hstack([x0_tr, x25_tr, x3a_tr, x3b_tr])
        x_m3c_te = np.hstack([x0_te, x25_te, x3a_te, x3b_te])

        linear_sets = {
            "M0_additive_champ": (x0_tr, x0_te),
            "M2.5_arch_linear": (np.hstack([x0_tr, x25_tr]), np.hstack([x0_te, x25_te])),
            "M3a_arch_interactions": (
                np.hstack([x0_tr, x25_tr, x3a_tr]),
                np.hstack([x0_te, x25_te, x3a_te]),
            ),
            "M3b_mechanics_linear": (np.hstack([x0_tr, x3b_tr]), np.hstack([x0_te, x3b_te])),
            "M3c_combined_linear": (x_m3c_tr, x_m3c_te),
            "M4b_combined_plus_pair_synergy": (
                np.hstack([x_m3c_tr, xpair_tr]),
                np.hstack([x_m3c_te, xpair_te]),
            ),
        }

        for m_name, (fx_tr, fx_te) in linear_sets.items():
            pp, pw = _fit_and_predict_models(fx_tr, y_place[tr_idx], y_win[tr_idx], fx_te)
            oof_place[m_name][te_idx] = pp
            oof_win[m_name][te_idx] = pw

        # M4a non-linear HistGBDT on M3c features (M0 + archetypes + pairwise interactions + mechanics)
        pp_g, pw_g, reg_g = _fit_and_predict_gbdt(
            x_m3c_tr, y_place[tr_idx], y_win[tr_idx], x_m3c_te, random_state=random_state + fold_idx
        )
        oof_place["M4a_gbdt_nonlinear"][te_idx] = pp_g
        oof_win["M4a_gbdt_nonlinear"][te_idx] = pw_g

        # Permutation importance on held-out fold for the 48 mechanic columns (subsample test fold if huge)
        mech_offset = x0_tr.shape[1] + x25_tr.shape[1] + x3a_tr.shape[1]
        n_te = x_m3c_te.shape[0]
        if n_te > 4000:
            rng = np.random.default_rng(random_state + fold_idx)
            sub_i = rng.choice(n_te, size=4000, replace=False)
            x_perm, y_perm = x_m3c_te[sub_i], y_place[te_idx[sub_i]]
        else:
            x_perm, y_perm = x_m3c_te, y_place[te_idx]
        # Compute fast manual permutation MSE delta only for the 48 mechanic columns
        base_mse = float(mean_squared_error(y_perm, np.clip(reg_g.predict(x_perm), 1.0, 6.0)))
        rng_p = np.random.default_rng(random_state + 100 + fold_idx)
        x_work = x_perm.copy()
        for m_col in range(len(SQUAD_MECHANIC_FEATURE_NAMES)):
            col_idx = mech_offset + m_col
            orig_col = x_work[:, col_idx].copy()
            deltas: list[float] = []
            for _ in range(3):
                x_work[:, col_idx] = rng_p.permutation(orig_col)
                mse_p = float(mean_squared_error(y_perm, np.clip(reg_g.predict(x_work), 1.0, 6.0)))
                deltas.append(mse_p - base_mse)
            x_work[:, col_idx] = orig_col
            perm_imp_accum[m_col] += float(np.mean(deltas)) / splits_eff

    metric_rows: list[dict[str, Any]] = []
    for s_name, s_mask in [
        ("all", np.ones(n_squads, dtype=bool)),
        ("non_premade_only", ~is_premade),
        ("likely_premade_only", is_premade),
    ]:
        metric_rows.extend(
            _evaluate_phase2a_slice(
                s_name,
                s_mask,
                match_ids,
                y_place,
                y_win,
                oof_place,
                oof_win,
                model_names,
            )
        )

    oof_df = subteams.select(
        ["match_id", "subteam_id", "placement", "is_top_half", "squad_is_premade"]
    ).with_columns(
        [pl.Series(f"pred_place_{m}", oof_place[m]) for m in model_names]
        + [pl.Series(f"pred_win_{m}", oof_win[m]) for m in model_names]
    )

    mech_diag = compute_mechanic_diagnostics(
        oof_mech_matrix,
        y_place,
        y_win.astype(np.float64),
        oof_place["M0_additive_champ"],
        oof_win["M0_additive_champ"],
        perm_imp_accum,
    )
    arch_inter = compute_archetype_interaction_matrix(
        subteams,
        clustering,
        oof_place["M0_additive_champ"],
        oof_win["M0_additive_champ"],
    )
    arch_triplets = compute_archetype_triplets(
        subteams,
        clustering,
        ds.taxonomy,
        oof_place["M0_additive_champ"],
        oof_win["M0_additive_champ"],
        min_squads=min_triplet_squads,
    )

    return Phase2ABenchmarkOutput(
        metrics=pl.DataFrame(metric_rows),
        oof_predictions=oof_df,
        mechanic_diagnostics=mech_diag,
        archetype_interactions=arch_inter,
        archetype_triplets=arch_triplets,
        n_squads=n_squads,
        n_matches=unique_matches,
        n_splits=splits_eff,
        k=k,
    )
