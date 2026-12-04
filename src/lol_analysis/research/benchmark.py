"""Leak-free out-of-fold 3-man squad prediction benchmark (M0 / M1 / M2 / M2.5) & EB excess synergy.

Scientific rigor guarantees:
1. Strict `GroupKFold` split by `match_id` so the 6 zero-sum squads from the same Arena lobby
   never appear across train and test folds.
2. Zero post-game feature leakage: every feature fed into M0, M1, M2, and M2.5 for a test squad
   is derived purely from pre-game champion IDs (`champion_id_1..3`) using statistics / GMM models
   fitted strictly inside the corresponding training fold.
3. Empirical Bayes shrinkage inside every fold (`m=15` for champion strength, `m=5` for champion
   archetype vectors) prevents overfitting to low-pick champions.
4. Match-clustered paired t-tests compare each model's out-of-fold MSE and Brier score against M0,
   and a premade sensitivity slice evaluates `all`, `non_premade_only`, and `likely_premade_only`.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any

import numpy as np
import polars as pl
from scipy import stats
from sklearn.linear_model import LogisticRegression, LogisticRegressionCV, RidgeCV
from sklearn.metrics import (
    brier_score_loss,
    log_loss,
    mean_absolute_error,
    mean_squared_error,
    r2_score,
    roc_auc_score,
)
from sklearn.model_selection import GroupKFold
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from lol_analysis.research.clustering import (
    _cosine_sim,
    _normalized_entropy,
    fit_soft_probabilities,
)
from lol_analysis.research.features import ResearchDataset, extract_feature_matrix

LEGACY_CLASSES: tuple[str, ...] = (
    "FIGHTER",
    "TANK",
    "MAGE",
    "ASSASSIN",
    "MARKSMAN",
    "SUPPORT",
)

MODERN_SUBCLASSES: tuple[str, ...] = (
    "ASSASSIN",
    "SKIRMISHER",
    "JUGGERNAUT",
    "DIVER",
    "BURST",
    "BATTLEMAGE",
    "ARTILLERY",
    "MARKSMAN",
    "VANGUARD",
    "WARDEN",
    "ENCHANTER",
    "CATCHER",
    "SPECIALIST",
)

DAMAGE_TYPES: tuple[str, ...] = ("PHYSICAL", "MAGIC", "MIXED")


@dataclass
class BenchmarkOutput:
    metrics: pl.DataFrame
    oof_predictions: pl.DataFrame
    n_squads: int
    n_matches: int
    n_splits: int
    method: str
    k: int


def _logit(p: float) -> float:
    p_clip = min(max(float(p), 1e-4), 1.0 - 1e-4)
    return float(np.log(p_clip / (1.0 - p_clip)))


def _sigmoid(x: float) -> float:
    return float(1.0 / (1.0 + np.exp(-np.clip(x, -20.0, 20.0))))


def _build_taxonomy_lookup(taxonomy_df: pl.DataFrame) -> dict[int, dict[str, Any]]:
    lookup: dict[int, dict[str, Any]] = {}
    if taxonomy_df.is_empty():
        return lookup
    for row in taxonomy_df.iter_rows(named=True):
        cid = int(row["champion_id"])
        lookup[cid] = {
            "legacy": str(row.get("legacy_class_primary") or "").upper(),
            "subclass": str(row.get("subclass_primary") or "").upper(),
            "damage_type": str(row.get("damage_type") or "MIXED").upper(),
            "is_melee": 1.0 if str(row.get("attack_type") or "").lower() == "melee" else 0.0,
            "attack_range": float(row.get("attack_range") or 175.0) / 650.0,
            "name_zh": str(row.get("name_zh") or row.get("name_en") or cid),
        }
    return lookup


def _compute_eb_champ_strength(
    train_parts: pl.DataFrame,
    prior_weight: float = 15.0,
) -> tuple[dict[int, tuple[float, float]], float, float]:
    """Empirical-Bayes-shrunk (avg_placement, win_rate) per champion from training fold only."""
    if train_parts.is_empty():
        return {}, 3.5, 0.5
    global_place = float(train_parts["placement"].mean() or 3.5)
    global_win = float(train_parts["is_top_half"].cast(pl.Float64).mean() or 0.5)

    agg = train_parts.group_by("champion_id").agg(
        [
            pl.len().alias("n"),
            pl.col("placement").sum().alias("sum_place"),
            pl.col("is_top_half").cast(pl.Float64).sum().alias("sum_win"),
        ]
    )
    out: dict[int, tuple[float, float]] = {}
    for cid, n, sp, sw in agg.iter_rows():
        denom = float(n) + prior_weight
        eb_place = (float(sp) + prior_weight * global_place) / denom
        eb_win = (float(sw) + prior_weight * global_win) / denom
        out[int(cid)] = (eb_place, eb_win)
    return out, global_place, global_win


def _fit_fold_archetype_lookup(
    train_parts: pl.DataFrame,
    *,
    k: int,
    method: str = "gmm",
    prior_weight: float = 5.0,
    random_state: int = 42,
) -> tuple[dict[int, tuple[np.ndarray, float]], np.ndarray, float]:
    """Fit behavioral soft clustering on training-fold participants and shrink per-champion vectors."""
    x_train = extract_feature_matrix(train_parts)
    probs, _ = fit_soft_probabilities(x_train, k=k, method=method, random_state=random_state)
    global_vec = probs.mean(axis=0)
    global_ent = _normalized_entropy(global_vec)

    cids = train_parts["champion_id"].to_numpy()
    idxs_by_champ: dict[int, list[int]] = {}
    for idx, cid in enumerate(cids):
        idxs_by_champ.setdefault(int(cid), []).append(idx)

    lookup: dict[int, tuple[np.ndarray, float]] = {}
    for cid, idxs in idxs_by_champ.items():
        n = float(len(idxs))
        vec = (probs[idxs].sum(axis=0) + prior_weight * global_vec) / (n + prior_weight)
        vec = vec / max(float(vec.sum()), 1e-12)
        lookup[cid] = (vec, _normalized_entropy(vec))

    return lookup, global_vec, global_ent


def _extract_squad_champs(subteams_df: pl.DataFrame) -> list[list[int]]:
    has_c3 = "champion_id_3" in subteams_df.columns
    cols = ["champion_id_1", "champion_id_2"] + (["champion_id_3"] if has_c3 else [])
    squads: list[list[int]] = []
    for row in subteams_df.select(cols).iter_rows():
        cids = [int(c) for c in row if c is not None and int(c) > 0]
        squads.append(cids)
    return squads


def _m0_features(
    squad_champs: list[list[int]],
    eb_lookup: dict[int, tuple[float, float]],
    global_place: float,
    global_win: float,
) -> np.ndarray:
    rows: list[list[float]] = []
    for cids in squad_champs:
        vals = [eb_lookup.get(c, (global_place, global_win)) for c in cids] or [
            (global_place, global_win)
        ]
        places = np.array([v[0] for v in vals], dtype=np.float64)
        wins = np.array([v[1] for v in vals], dtype=np.float64)
        rows.append(
            [
                float(places.mean()),
                float(places.min()),
                float(places.max()),
                float(places.std()),
                float(wins.mean()),
                float(wins.min()),
                float(wins.max()),
                float(wins.std()),
            ]
        )
    return np.asarray(rows, dtype=np.float64)


def _m1_extra_features(
    squad_champs: list[list[int]],
    tax_lookup: dict[int, dict[str, Any]],
) -> np.ndarray:
    idx_map = {cls: i for i, cls in enumerate(LEGACY_CLASSES)}
    rows: list[list[float]] = []
    for cids in squad_champs:
        counts = np.zeros(len(LEGACY_CLASSES), dtype=np.float64)
        for c in cids:
            cls = tax_lookup.get(c, {}).get("legacy", "")
            if cls in idx_map:
                counts[idx_map[cls]] += 1.0
        n_distinct = float(np.sum(counts > 0))
        max_cnt = float(counts.max()) if counts.size else 0.0
        ent = _normalized_entropy(counts) if counts.sum() > 0 else 0.0
        rows.append(
            counts.tolist()
            + [
                n_distinct,
                ent,
                1.0 if max_cnt >= 2.0 else 0.0,
                1.0 if max_cnt >= 3.0 else 0.0,
            ]
        )
    return np.asarray(rows, dtype=np.float64)


def _m2_extra_features(
    squad_champs: list[list[int]],
    tax_lookup: dict[int, dict[str, Any]],
) -> np.ndarray:
    sub_idx = {s: i for i, s in enumerate(MODERN_SUBCLASSES)}
    dmg_idx = {d: i for i, d in enumerate(DAMAGE_TYPES)}
    rows: list[list[float]] = []
    for cids in squad_champs:
        sub_counts = np.zeros(len(MODERN_SUBCLASSES), dtype=np.float64)
        dmg_counts = np.zeros(len(DAMAGE_TYPES), dtype=np.float64)
        melee_cnt = 0.0
        ranges: list[float] = []
        for c in cids:
            info = tax_lookup.get(c, {})
            sc = info.get("subclass", "")
            if sc in sub_idx:
                sub_counts[sub_idx[sc]] += 1.0
            dt = info.get("damage_type", "MIXED")
            if dt in dmg_idx:
                dmg_counts[dmg_idx[dt]] += 1.0
            melee_cnt += float(info.get("is_melee", 0.0))
            ranges.append(float(info.get("attack_range", 175.0 / 650.0)))

        sub_distinct = float(np.sum(sub_counts > 0))
        sub_ent = _normalized_entropy(sub_counts) if sub_counts.sum() > 0 else 0.0
        dmg_ent = _normalized_entropy(dmg_counts) if dmg_counts.sum() > 0 else 0.0
        mean_range = float(np.mean(ranges)) if ranges else 0.3
        rows.append(
            sub_counts.tolist()
            + dmg_counts.tolist()
            + [sub_distinct, sub_ent, dmg_ent, melee_cnt, mean_range]
        )
    return np.asarray(rows, dtype=np.float64)


def _m25_extra_features(
    squad_champs: list[list[int]],
    arch_lookup: dict[int, tuple[np.ndarray, float]],
    global_vec: np.ndarray,
    global_ent: float,
) -> np.ndarray:
    rows: list[list[float]] = []
    for cids in squad_champs:
        items = [arch_lookup.get(c, (global_vec, global_ent)) for c in cids] or [
            (global_vec, global_ent)
        ]
        vecs = np.vstack([it[0] for it in items])
        ents = np.array([it[1] for it in items], dtype=np.float64)
        role_sum = vecs.sum(axis=0)
        role_max = vecs.max(axis=0)
        l2_red = float(np.linalg.norm(role_sum))
        squad_ent = _normalized_entropy(role_sum)

        pair_sims: list[float] = []
        for i in range(vecs.shape[0]):
            for j in range(i + 1, vecs.shape[0]):
                s = _cosine_sim(vecs[i], vecs[j])
                if not np.isnan(s):
                    pair_sims.append(s)
        mean_pair_cos = float(np.mean(pair_sims)) if pair_sims else 0.0

        rows.append(
            role_sum.tolist()
            + role_max.tolist()
            + [
                l2_red,
                mean_pair_cos,
                squad_ent,
                float(ents.mean()),
                float(ents.max()),
            ]
        )
    return np.asarray(rows, dtype=np.float64)


def _m0_nested_oof_train_features(
    tr_idx: np.ndarray,
    match_ids: np.ndarray,
    squad_champs: list[list[int]],
    train_parts: pl.DataFrame,
    *,
    prior_weight: float = 15.0,
    inner_splits: int = 5,
) -> np.ndarray:
    """Compute leak-free nested inner-OOF M0 features inside an outer training fold.

    Prevents target-encoding inflation where a squad's own outcome leaks into its
    training-fold champion average and causes Ridge/LogReg to overshoot on test folds.
    """
    tr_mids = match_ids[tr_idx]
    unique_mids = int(len(set(tr_mids.tolist())))
    k_inner = max(2, min(inner_splits, unique_mids))

    x0_tr = np.zeros((len(tr_idx), 8), dtype=np.float64)
    inner_gkf = GroupKFold(n_splits=k_inner)
    dummy_y = np.zeros(len(tr_idx), dtype=np.int32)
    for in_tr, in_va in inner_gkf.split(dummy_y, dummy_y, groups=tr_mids):
        in_tr_mids = set(tr_mids[in_tr].tolist())
        in_parts = train_parts.filter(pl.col("match_id").is_in(list(in_tr_mids)))
        eb_in, g_p, g_w = _compute_eb_champ_strength(in_parts, prior_weight=prior_weight)
        va_champs = [squad_champs[int(tr_idx[j])] for j in in_va]
        x0_tr[in_va] = _m0_features(va_champs, eb_in, g_p, g_w)
    return x0_tr


def _fit_and_predict_models(
    x_tr: np.ndarray,
    y_place_tr: np.ndarray,
    y_win_tr: np.ndarray,
    x_te: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Fit regularized linear regression & logistic models strictly on training fold."""
    reg = Pipeline(
        [
            ("scaler", StandardScaler()),
            ("ridge", RidgeCV(alphas=(10.0, 50.0, 200.0, 1000.0, 5000.0, 20000.0))),
        ]
    )
    reg.fit(x_tr, y_place_tr)
    pred_place = np.clip(reg.predict(x_te), 1.0, 6.0)

    unique_y, counts = np.unique(y_win_tr, return_counts=True)
    if len(unique_y) < 2:
        pred_win = np.full(x_te.shape[0], float(y_win_tr.mean()), dtype=np.float64)
        return pred_place, pred_win

    min_cls = int(counts.min())
    if len(y_win_tr) >= 40 and min_cls >= 6:
        lr_params = inspect.signature(LogisticRegressionCV.__init__).parameters
        extra_kwargs: dict[str, Any] = {}
        if "l1_ratios" in lr_params:
            extra_kwargs["l1_ratios"] = (0.0,)
        if "use_legacy_attributes" in lr_params:
            extra_kwargs["use_legacy_attributes"] = False
        clf_model: Any = LogisticRegressionCV(
            Cs=[0.005, 0.02, 0.1, 0.5, 1.0],
            cv=3,
            max_iter=400,
            scoring="neg_brier_score",
            **extra_kwargs,
        )
    else:
        clf_model = LogisticRegression(C=0.1, max_iter=400)

    clf = Pipeline([("scaler", StandardScaler()), ("logreg", clf_model)])
    clf.fit(x_tr, y_win_tr)
    pred_win = np.clip(clf.predict_proba(x_te)[:, 1], 1e-4, 1.0 - 1e-4)
    return pred_place, pred_win


def _match_clustered_pvalue(
    match_ids: np.ndarray,
    loss_model: np.ndarray,
    loss_base: np.ndarray,
) -> float | None:
    """Paired two-sided t-test on match-level mean loss differences (correcting lobby correlation)."""
    by_match: dict[str, list[float]] = {}
    diffs = loss_model - loss_base
    for mid, d in zip(match_ids, diffs, strict=False):
        by_match.setdefault(str(mid), []).append(float(d))
    m_diffs = np.array([float(np.mean(v)) for v in by_match.values()], dtype=np.float64)
    if len(m_diffs) < 5 or float(np.std(m_diffs)) <= 1e-12:
        return None
    _t, pval = stats.ttest_1samp(m_diffs, popmean=0.0)
    return round(float(pval), 5) if not np.isnan(pval) else None


def _evaluate_slice(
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
    m0_brier_vec = (preds_win["M0_additive_champ"][mask] - yw) ** 2
    m0_rmse = float(np.sqrt(mean_squared_error(yp, preds_place["M0_additive_champ"][mask])))
    m0_auc = (
        float(roc_auc_score(yw, preds_win["M0_additive_champ"][mask])) if has_both else float("nan")
    )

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

        if name == "M0_additive_champ":
            p_mse = None
            p_brier = None
        else:
            p_mse = _match_clustered_pvalue(mids, (pp - yp) ** 2, m0_se)
            p_brier = _match_clustered_pvalue(mids, (pw - yw) ** 2, m0_brier_vec)

        rows.append(
            {
                "slice": slice_name,
                "model": name,
                "n_squads": n_sub,
                "n_matches": int(len(set(mids.tolist()))),
                "rmse": round(rmse, 4),
                "delta_rmse_vs_m0": round(rmse - m0_rmse, 4),
                "mae": round(mae, 4),
                "r2": round(r2, 4),
                "roc_auc": round(auc, 4) if not np.isnan(auc) else None,
                "delta_auc_vs_m0": round(auc - m0_auc, 4)
                if not (np.isnan(auc) or np.isnan(m0_auc))
                else None,
                "brier_score": round(brier, 4),
                "log_loss": round(ll, 4) if not np.isnan(ll) else None,
                "p_val_vs_m0_mse": p_mse,
                "p_val_vs_m0_brier": p_brier,
            }
        )
    return rows


def run_squad_benchmark(
    ds: ResearchDataset,
    *,
    k: int = 8,
    method: str = "gmm",
    n_splits: int = 5,
    prior_weight_champ: float = 15.0,
    prior_weight_arch: float = 5.0,
    random_state: int = 42,
) -> BenchmarkOutput:
    """Run leak-free match-grouped CV comparing M0, M1, M2, and M2.5 on 3-man Arena squads."""
    subteams = ds.subteams.filter(pl.col("placement") > 0)
    if subteams.is_empty():
        raise ValueError("No valid subteam rows available for benchmark.")

    unique_matches = int(subteams["match_id"].n_unique())
    if unique_matches < 3:
        raise ValueError(f"Need at least 3 matches for grouped CV (got {unique_matches}).")

    splits_eff = max(2, min(n_splits, unique_matches))

    # Attach squad-level premade flag from participants
    if "is_likely_premade" in ds.participants.columns and not ds.participants.is_empty():
        squad_premade = ds.participants.group_by(["match_id", "subteam_id"]).agg(
            pl.col("is_likely_premade").any().alias("squad_is_premade")
        )
        subteams = subteams.join(squad_premade, on=["match_id", "subteam_id"], how="left").with_columns(
            pl.col("squad_is_premade").fill_null(False)
        )
    else:
        subteams = subteams.with_columns(pl.lit(False).alias("squad_is_premade"))

    tax_lookup = _build_taxonomy_lookup(ds.taxonomy)
    squad_champs = _extract_squad_champs(subteams)
    match_ids = subteams["match_id"].to_numpy()
    y_place = subteams["placement"].cast(pl.Float64).to_numpy()
    y_win = subteams["is_top_half"].cast(pl.Int32).to_numpy()
    is_premade = subteams["squad_is_premade"].to_numpy().astype(bool)

    x_m1_extra = _m1_extra_features(squad_champs, tax_lookup)
    x_m2_extra = _m2_extra_features(squad_champs, tax_lookup)

    model_names = [
        "M0_additive_champ",
        "M1_legacy_6class",
        "M2_modern_13subclass",
        "M2.5_soft_archetypes_oof",
    ]
    n_squads = subteams.height
    oof_place: dict[str, np.ndarray] = {m: np.zeros(n_squads, dtype=np.float64) for m in model_names}
    oof_win: dict[str, np.ndarray] = {m: np.zeros(n_squads, dtype=np.float64) for m in model_names}

    gkf = GroupKFold(n_splits=splits_eff)
    for fold_idx, (tr_idx, te_idx) in enumerate(gkf.split(np.zeros(n_squads), y_win, groups=match_ids)):
        train_mids = set(match_ids[tr_idx].tolist())
        train_parts = ds.participants.filter(pl.col("match_id").is_in(list(train_mids)))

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

        tr_champs = [squad_champs[i] for i in tr_idx]
        te_champs = [squad_champs[i] for i in te_idx]

        # Nested inner-OOF M0 features for training fold prevent target-encoding overfitting
        x0_tr = _m0_nested_oof_train_features(
            tr_idx,
            match_ids,
            squad_champs,
            train_parts,
            prior_weight=prior_weight_champ,
        )
        x0_te = _m0_features(te_champs, eb_lookup, g_place, g_win)

        x25_tr = _m25_extra_features(tr_champs, arch_lookup, g_vec, g_ent)
        x25_te = _m25_extra_features(te_champs, arch_lookup, g_vec, g_ent)

        feature_sets = {
            "M0_additive_champ": (x0_tr, x0_te),
            "M1_legacy_6class": (
                np.hstack([x0_tr, x_m1_extra[tr_idx]]),
                np.hstack([x0_te, x_m1_extra[te_idx]]),
            ),
            "M2_modern_13subclass": (
                np.hstack([x0_tr, x_m2_extra[tr_idx]]),
                np.hstack([x0_te, x_m2_extra[te_idx]]),
            ),
            "M2.5_soft_archetypes_oof": (
                np.hstack([x0_tr, x25_tr]),
                np.hstack([x0_te, x25_te]),
            ),
        }

        for m_name, (fx_tr, fx_te) in feature_sets.items():
            pp, pw = _fit_and_predict_models(fx_tr, y_place[tr_idx], y_win[tr_idx], fx_te)
            oof_place[m_name][te_idx] = pp
            oof_win[m_name][te_idx] = pw

    metric_rows: list[dict[str, Any]] = []
    metric_rows.extend(
        _evaluate_slice(
            "all",
            np.ones(n_squads, dtype=bool),
            match_ids,
            y_place,
            y_win,
            oof_place,
            oof_win,
            model_names,
        )
    )
    metric_rows.extend(
        _evaluate_slice(
            "non_premade_only",
            ~is_premade,
            match_ids,
            y_place,
            y_win,
            oof_place,
            oof_win,
            model_names,
        )
    )
    metric_rows.extend(
        _evaluate_slice(
            "likely_premade_only",
            is_premade,
            match_ids,
            y_place,
            y_win,
            oof_place,
            oof_win,
            model_names,
        )
    )

    oof_df = subteams.select(["match_id", "subteam_id", "placement", "is_top_half", "squad_is_premade"]).with_columns(
        [
            pl.Series(f"pred_place_{m}", oof_place[m]) for m in model_names
        ]
        + [
            pl.Series(f"pred_win_{m}", oof_win[m]) for m in model_names
        ]
    )

    return BenchmarkOutput(
        metrics=pl.DataFrame(metric_rows),
        oof_predictions=oof_df,
        n_squads=n_squads,
        n_matches=unique_matches,
        n_splits=splits_eff,
        method=method,
        k=k,
    )


def compute_excess_synergy_pairs(
    ds: ResearchDataset,
    *,
    champion_profiles: pl.DataFrame | None = None,
    min_pair_games: int = 5,
    prior_weight_champ: float = 15.0,
    prior_weight_pair: float = 10.0,
) -> pl.DataFrame:
    """Compute Empirical-Bayes-shrunk excess synergy (Delta_win & Delta_place) for 2-champ pairs inside 3-man squads."""
    if ds.synergy_pairs.is_empty() or ds.participants.is_empty():
        return pl.DataFrame()

    eb_lookup, global_place, global_win = _compute_eb_champ_strength(
        ds.participants, prior_weight=prior_weight_champ
    )
    tax_lookup = _build_taxonomy_lookup(ds.taxonomy)

    arch_by_champ: dict[int, str] = {}
    if champion_profiles is not None and not champion_profiles.is_empty():
        for cid, aname in champion_profiles.select(["champion_id", "top1_archetype"]).iter_rows():
            arch_by_champ[int(cid)] = str(aname)

    agg = (
        ds.synergy_pairs.group_by(["champion_id_1", "champion_id_2", "pair_key"])
        .agg(
            [
                pl.len().alias("games"),
                pl.col("placement").mean().alias("raw_avg_placement"),
                pl.col("is_top_half").cast(pl.Float64).mean().alias("raw_win_rate"),
                pl.col("is_top1").cast(pl.Float64).mean().alias("raw_top1_rate"),
            ]
        )
        .filter(pl.col("games") >= min_pair_games)
    )
    if agg.is_empty():
        return pl.DataFrame()

    g_logit = _logit(global_win)
    rows: list[dict[str, Any]] = []
    for c1, c2, pkey, games, raw_place, raw_win, raw_top1 in agg.iter_rows():
        c1_i, c2_i, n = int(c1), int(c2), int(games)
        p1, w1 = eb_lookup.get(c1_i, (global_place, global_win))
        p2, w2 = eb_lookup.get(c2_i, (global_place, global_win))

        exp_win = _sigmoid(_logit(w1) + _logit(w2) - g_logit)
        exp_place = float(np.clip(p1 + p2 - global_place, 1.0, 6.0))

        shrink = n / (n + prior_weight_pair)
        eb_delta_win = shrink * (float(raw_win) - exp_win)
        eb_delta_place = shrink * (float(raw_place) - exp_place)

        se_win = float(np.sqrt(max(exp_win * (1.0 - exp_win), 1e-4) / n))
        z_win = (float(raw_win) - exp_win) / se_win

        t1 = tax_lookup.get(c1_i, {})
        t2 = tax_lookup.get(c2_i, {})
        rows.append(
            {
                "pair_key": str(pkey),
                "champion_id_1": c1_i,
                "champion_1_zh": t1.get("name_zh", str(c1_i)),
                "champion_1_subclass": t1.get("subclass", ""),
                "champion_1_archetype": arch_by_champ.get(c1_i, ""),
                "champion_id_2": c2_i,
                "champion_2_zh": t2.get("name_zh", str(c2_i)),
                "champion_2_subclass": t2.get("subclass", ""),
                "champion_2_archetype": arch_by_champ.get(c2_i, ""),
                "games": n,
                "raw_win_rate": round(float(raw_win), 4),
                "expected_win_rate": round(exp_win, 4),
                "eb_delta_win": round(eb_delta_win, 4),
                "z_score_win": round(z_win, 2),
                "raw_avg_placement": round(float(raw_place), 2),
                "expected_placement": round(exp_place, 2),
                "eb_delta_placement": round(eb_delta_place, 3),
                "raw_top1_rate": round(float(raw_top1), 4),
            }
        )

    return pl.DataFrame(rows).sort("eb_delta_win", descending=True)
