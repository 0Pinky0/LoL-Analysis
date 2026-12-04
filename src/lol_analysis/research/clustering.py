"""Soft archetype clustering (GMM / NMF), polymorphism entropy, sub-builds, and sensitivity audits.

Key outputs:
1. `archetype_summary`: K discovered realized 3x6 Arena archetypes with z-score signatures,
   auto-generated Chinese/English names, and dominant Riot official subclasses.
2. `champion_profiles`: Dual-layer champion table with soft probability distribution across K
   archetypes, normalized Shannon polymorphism entropy H_norm in [0, 1], top-1/top-2 archetypes,
   Stat Anvil rates, and KR/EUW1/NA1 cross-region cosine consistency.
3. `champion_subbuilds`: For high-entropy polymorphic champions (H_norm >= threshold or top2 >= 0.22),
   explicit decomposition into their top 2-3 realized sub-archetypes (share, avg placement, Top 3
   win rate, dominant orthogonal item_profile / build_mode).
4. `sensitivity_audit`: Cosine shift per champion across 4 clean control subsets:
   `all_games` vs `no_role_bending_augs` vs `standard_items_only` vs `non_premade_only`.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

import numpy as np
import polars as pl
from sklearn.decomposition import NMF
from sklearn.metrics import silhouette_score
from sklearn.mixture import GaussianMixture
from sklearn.preprocessing import MinMaxScaler, StandardScaler

from lol_analysis.research.features import (
    CORE_BEHAVIOR_FEATURES,
    FEATURE_LABELS_ZH,
    extract_feature_matrix,
)


@dataclass
class ModelSelectionRow:
    k: int
    method: str
    bic: float
    silhouette: float
    cross_region_cosine: float


@dataclass
class ClusteringOutput:
    method: str
    k: int
    model_selection: pl.DataFrame
    archetype_summary: pl.DataFrame
    champion_profiles: pl.DataFrame
    champion_subbuilds: pl.DataFrame
    sensitivity_audit: pl.DataFrame
    participant_probs: np.ndarray


def _cosine_sim(a: np.ndarray, b: np.ndarray) -> float:
    na = float(np.linalg.norm(a))
    nb = float(np.linalg.norm(b))
    if na <= 1e-12 or nb <= 1e-12:
        return float("nan")
    return float(np.dot(a, b) / (na * nb))


def _normalized_entropy(probs: np.ndarray) -> float:
    k = len(probs)
    if k <= 1:
        return 0.0
    p = np.clip(probs, 1e-12, 1.0)
    p = p / p.sum()
    return float(-np.sum(p * np.log(p)) / np.log(k))


def fit_soft_probabilities(
    x_raw: np.ndarray,
    *,
    k: int,
    method: str = "gmm",
    random_state: int = 42,
) -> tuple[np.ndarray, float]:
    """Fit GMM or NMF on feature matrix and return (N x K probability matrix, BIC-or-reconstruction)."""
    n_samples = x_raw.shape[0]
    k_eff = max(2, min(k, n_samples - 1))

    if method == "nmf":
        scaler = MinMaxScaler()
        x_scaled = np.clip(scaler.fit_transform(x_raw), 0.0, None)
        nmf = NMF(
            n_components=k_eff,
            init="nndsvda",
            max_iter=400,
            random_state=random_state,
        )
        w = nmf.fit_transform(x_scaled)
        row_sums = w.sum(axis=1, keepdims=True)
        probs = np.divide(
            w,
            np.where(row_sums > 1e-12, row_sums, 1.0),
        )
        # Fallback uniform for degenerate zero rows
        zero_mask = (row_sums[:, 0] <= 1e-12)
        if np.any(zero_mask):
            probs[zero_mask] = 1.0 / k_eff
        return probs, float(nmf.reconstruction_err_)

    scaler = StandardScaler()
    x_scaled = scaler.fit_transform(x_raw)
    gmm = GaussianMixture(
        n_components=k_eff,
        covariance_type="full",
        reg_covar=1e-3,
        n_init=3,
        max_iter=250,
        random_state=random_state,
    )
    gmm.fit(x_scaled)
    probs = gmm.predict_proba(x_scaled)
    return probs, float(gmm.bic(x_scaled))


def _compute_cross_region_consistency(
    participants_df: pl.DataFrame,
    probs: np.ndarray,
    min_games_per_region: int = 5,
) -> tuple[float, dict[int, dict[str, float]]]:
    """Measure cosine similarity of each champion's archetype vector across KR / EUW1 / NA1."""
    if "platform" not in participants_df.columns:
        return float("nan"), {}

    champ_ids = participants_df["champion_id"].to_numpy()
    platforms = participants_df["platform"].to_numpy()
    unique_plats = sorted(set(str(p) for p in platforms))
    if len(unique_plats) < 2:
        return float("nan"), {}

    # Aggregate mean prob vector per (champion_id, platform)
    by_cp: dict[tuple[int, str], list[int]] = {}
    for idx, (cid, plat) in enumerate(zip(champ_ids, platforms, strict=False)):
        by_cp.setdefault((int(cid), str(plat)), []).append(idx)

    champ_region_vecs: dict[int, dict[str, np.ndarray]] = {}
    for (cid, plat), idxs in by_cp.items():
        if len(idxs) >= min_games_per_region:
            champ_region_vecs.setdefault(cid, {})[plat] = probs[idxs].mean(axis=0)

    per_champ_scores: dict[int, dict[str, float]] = {}
    all_sims: list[float] = []
    for cid, plat_map in champ_region_vecs.items():
        if len(plat_map) < 2:
            continue
        sims: list[float] = []
        detail: dict[str, float] = {}
        plats = sorted(plat_map.keys())
        for i in range(len(plats)):
            for j in range(i + 1, len(plats)):
                p1, p2 = plats[i], plats[j]
                sim = _cosine_sim(plat_map[p1], plat_map[p2])
                if not np.isnan(sim):
                    sims.append(sim)
                    detail[f"{p1}_{p2}_cosine"] = round(sim, 4)
        if sims:
            mean_sim = float(np.mean(sims))
            detail["mean_cross_region_cosine"] = round(mean_sim, 4)
            per_champ_scores[cid] = detail
            all_sims.append(mean_sim)

    overall = float(np.mean(all_sims)) if all_sims else float("nan")
    return overall, per_champ_scores


def _auto_label_archetype(z_scores: dict[str, float]) -> str:
    """Derive a concise, human-readable Chinese semantic label from top feature z-scores."""
    ranged = z_scores.get("attack_range_norm", 0.0) > 0.35
    melee = z_scores.get("attack_range_norm", 0.0) < -0.35
    high_hs = z_scores.get("mate_hs_ratio_log", 0.0) > 0.90
    high_tank = (
        z_scores.get("team_tank_share", 0.0) > 0.40 or z_scores.get("mitigated_ratio_log", 0.0) > 0.45
    )
    high_self_heal = z_scores.get("self_heal_ratio_log", 0.0) > 0.55
    high_cc = z_scores.get("cc_per_min_log", 0.0) > 0.45
    high_dmg = z_scores.get("team_dmg_share", 0.0) > 0.35
    magic = z_scores.get("magic_dmg_ratio", 0.0) > 0.40
    phys = z_scores.get("phys_dmg_ratio", 0.0) > 0.40
    true_dmg = z_scores.get("true_dmg_ratio", 0.0) > 0.65

    if high_hs and ranged:
        return "团队奶盾软辅"
    if high_hs and high_tank:
        return "保排护卫坦克"
    if high_hs:
        return "功能增益辅助"
    if high_tank and high_cc and not high_dmg:
        return "强控开团主坦"
    if high_tank and high_self_heal:
        return "续航吸血重装"
    if high_tank and magic:
        return "法坦/抗性前排"
    if high_tank:
        return "抗性承伤前排"
    if ranged and phys and high_dmg:
        return "远程物理核心"
    if ranged and phys:
        return "远程物理射手"
    if ranged and magic and high_dmg:
        return "远程法系炮台/爆发"
    if ranged and magic:
        return "远程法系/功能控场"
    if melee and true_dmg:
        return "近战真伤单挑手"
    if melee and magic:
        return "近战法系刺客/战士"
    if melee and phys and high_dmg:
        return "近战物理收割核心"
    if melee and phys:
        return "近战物理冲阵战士"

    # Fallback: top 2 z-score descriptors
    top2 = sorted(z_scores.items(), key=lambda kv: kv[1], reverse=True)[:2]
    return " · ".join(FEATURE_LABELS_ZH.get(k, k) for k, _ in top2)


def run_soft_clustering_study(
    participants_df: pl.DataFrame,
    *,
    method: str = "gmm",
    k: int | None = None,
    k_candidates: tuple[int, ...] = (6, 8, 10, 12),
    min_champ_games: int = 5,
    high_entropy_threshold: float = 0.45,
    secondary_share_threshold: float = 0.22,
    random_state: int = 42,
) -> ClusteringOutput:
    """Run full Phase 1 soft-clustering, entropy, sub-build & sensitivity pipeline."""
    if participants_df.height < 20:
        raise ValueError(
            f"Need at least 20 participant rows to run clustering (got {participants_df.height})."
        )

    x_raw = extract_feature_matrix(participants_df)
    scaler = StandardScaler()
    x_std = scaler.fit_transform(x_raw)
    n_rows = x_raw.shape[0]

    # 1. Model selection across K candidates (or single fixed K)
    candidate_list = [k] if k is not None else [c for c in k_candidates if c < n_rows // 3]
    if not candidate_list:
        candidate_list = [max(2, min(6, n_rows // 4))]

    rng = np.random.default_rng(random_state)
    sil_idx = rng.choice(n_rows, size=min(n_rows, 8000), replace=False)

    sel_rows: list[dict[str, Any]] = []
    fitted_by_k: dict[int, np.ndarray] = {}

    for cand_k in candidate_list:
        probs, score = fit_soft_probabilities(x_raw, k=cand_k, method=method, random_state=random_state)
        hard = probs.argmax(axis=1)
        n_active = len(set(hard[sil_idx].tolist()))
        sil = (
            float(silhouette_score(x_std[sil_idx], hard[sil_idx]))
            if n_active >= 2
            else float("nan")
        )
        cross_cos, _ = _compute_cross_region_consistency(
            participants_df,
            probs,
            min_games_per_region=max(2, min(5, n_rows // 200)),
        )
        sel_rows.append(
            {
                "method": method,
                "k": cand_k,
                "bic_or_err": round(score, 2),
                "silhouette": round(sil, 4) if not np.isnan(sil) else None,
                "cross_region_cosine": round(cross_cos, 4) if not np.isnan(cross_cos) else None,
            }
        )
        fitted_by_k[cand_k] = probs

    # Pick K: if explicit k passed use it; otherwise balance silhouette, BIC, and cross-region stability
    # (filtering to K with strong cross-region cosine >= 0.95 when available so we avoid under-splitting
    # into giant blobs or over-splitting into unstable clusters).
    if k is not None:
        chosen_k = candidate_list[0]
    else:
        valid_sels = [r for r in sel_rows if r["silhouette"] is not None]
        if not valid_sels:
            chosen_k = candidate_list[0]
        else:
            stable = [
                r
                for r in valid_sels
                if r["cross_region_cosine"] is not None and float(r["cross_region_cosine"]) >= 0.95
            ]
            pool = stable if stable else valid_sels
            # Normalized rank score combining silhouette (higher better) and BIC/err (lower better)
            sil_sorted = sorted(pool, key=lambda r: float(r["silhouette"]), reverse=True)
            bic_sorted = sorted(pool, key=lambda r: float(r["bic_or_err"]))
            sil_rank = {r["k"]: i for i, r in enumerate(sil_sorted)}
            bic_rank = {r["k"]: i for i, r in enumerate(bic_sorted)}
            chosen_k = min(
                pool,
                key=lambda r: (
                    sil_rank[r["k"]] + bic_rank[r["k"]],
                    -float(r["silhouette"]),
                ),
            )["k"]

    probs = fitted_by_k[chosen_k]
    hard_labels = probs.argmax(axis=1)
    model_selection_df = pl.DataFrame(sel_rows)

    # 2. Build Archetype Summary (weighted feature z-scores + dominant Riot subclasses)
    arch_rows: list[dict[str, Any]] = []
    arch_names: dict[int, str] = {}
    used_names: Counter[str] = Counter()

    subclasses_arr = (
        participants_df["subclass_primary"].fill_null("UNKNOWN").to_list()
        if "subclass_primary" in participants_df.columns
        else ["UNKNOWN"] * n_rows
    )
    champ_names_arr = (
        participants_df["name_zh"].fill_null(participants_df["champion_name"]).to_list()
        if "name_zh" in participants_df.columns
        else participants_df["champion_name"].to_list()
    )
    placements_arr = participants_df["placement"].to_numpy()
    win_arr = participants_df["is_top_half"].cast(pl.Float64).to_numpy()

    for cluster_id in range(chosen_k):
        weights = probs[:, cluster_id]
        w_sum = float(weights.sum())
        if w_sum <= 1e-9:
            continue
        z_means = (x_std.T @ weights) / w_sum
        z_dict = {feat: float(z_means[i]) for i, feat in enumerate(CORE_BEHAVIOR_FEATURES)}

        base_name = _auto_label_archetype(z_dict)
        used_names[base_name] += 1
        final_name = (
            f"{base_name}" if used_names[base_name] == 1 else f"{base_name} #{used_names[base_name]}"
        )
        arch_names[cluster_id] = final_name

        mask = hard_labels == cluster_id
        top_subclasses = Counter(
            subclasses_arr[i] for i in range(n_rows) if mask[i]
        ).most_common(3)
        top_champs = Counter(champ_names_arr[i] for i in range(n_rows) if mask[i]).most_common(5)
        top_feats = sorted(z_dict.items(), key=lambda kv: kv[1], reverse=True)[:3]

        arch_rows.append(
            {
                "archetype_id": cluster_id,
                "archetype_name": final_name,
                "soft_weight_share": round(w_sum / n_rows, 4),
                "hard_count": int(mask.sum()),
                "avg_placement": round(float(np.dot(placements_arr, weights) / w_sum), 2),
                "win_rate": round(float(np.dot(win_arr, weights) / w_sum), 4),
                "top_features": ", ".join(
                    f"{FEATURE_LABELS_ZH.get(f, f)}({v:+.2f})" for f, v in top_feats
                ),
                "dominant_subclasses": ", ".join(f"{s}({c})" for s, c in top_subclasses),
                "representative_champions": ", ".join(c for c, _ in top_champs),
            }
        )
    archetype_summary_df = pl.DataFrame(arch_rows).sort("soft_weight_share", descending=True)

    # 3. Dual-layer Champion Profiles + Cross-region consistency + High-entropy Sub-builds
    _, per_champ_cross = _compute_cross_region_consistency(
        participants_df,
        probs,
        min_games_per_region=max(2, min(5, n_rows // 200)),
    )

    champ_ids_arr = participants_df["champion_id"].to_numpy()
    build_modes_arr = (
        participants_df["build_mode"].to_list()
        if "build_mode" in participants_df.columns
        else ["standard"] * n_rows
    )
    item_profiles_arr = (
        participants_df["item_profile"].to_list()
        if "item_profile" in participants_df.columns
        else build_modes_arr
    )
    role_bend_arr = (
        participants_df["has_role_bending_augment"].cast(pl.Float64).to_numpy()
        if "has_role_bending_augment" in participants_df.columns
        else np.zeros(n_rows)
    )

    idxs_by_champ: dict[int, list[int]] = {}
    for idx, cid in enumerate(champ_ids_arr):
        idxs_by_champ.setdefault(int(cid), []).append(idx)

    # Grab static metadata per champion
    champ_meta: dict[int, dict[str, Any]] = {}
    meta_cols = [
        c
        for c in (
            "champion_id",
            "name_zh",
            "champion_name",
            "new_class_primary",
            "subclass_primary",
            "tag_primary_zh",
        )
        if c in participants_df.columns
    ]
    for row in participants_df.select(meta_cols).unique(subset=["champion_id"]).iter_rows(named=True):
        champ_meta[int(row["champion_id"])] = row

    profile_rows: list[dict[str, Any]] = []
    subbuild_rows: list[dict[str, Any]] = []

    for cid, idxs in sorted(idxs_by_champ.items()):
        games = len(idxs)
        if games < min_champ_games:
            continue
        p_vec = probs[idxs].mean(axis=0)
        order = np.argsort(p_vec)[::-1]
        top1_id, top1_p = int(order[0]), float(p_vec[order[0]])
        top2_id = int(order[1]) if len(order) > 1 else top1_id
        top2_p = float(p_vec[order[1]]) if len(order) > 1 else 0.0
        h_norm = _normalized_entropy(p_vec)

        sb_rate = sum(1 for i in idxs if build_modes_arr[i] == "shardblade_confirmed") / games
        anvil_rate = (
            sum(
                1
                for i in idxs
                if build_modes_arr[i] in ("shardblade_confirmed", "anvil_attempt")
            )
            / games
        )
        rb_rate = float(role_bend_arr[idxs].mean())

        meta = champ_meta.get(cid, {})
        name_zh = str(meta.get("name_zh") or meta.get("champion_name") or cid)
        cross_info = per_champ_cross.get(cid, {})
        is_poly = (h_norm >= high_entropy_threshold) or (top2_p >= secondary_share_threshold)

        row_dict: dict[str, Any] = {
            "champion_id": cid,
            "name_zh": name_zh,
            "official_class": str(meta.get("new_class_primary") or ""),
            "official_subclass": str(meta.get("subclass_primary") or ""),
            "official_tag_zh": str(meta.get("tag_primary_zh") or ""),
            "games": games,
            "avg_placement": round(float(placements_arr[idxs].mean()), 2),
            "win_rate": round(float(win_arr[idxs].mean()), 4),
            "top1_archetype_id": top1_id,
            "top1_archetype": arch_names.get(top1_id, f"A{top1_id}"),
            "top1_prob": round(top1_p, 4),
            "top2_archetype_id": top2_id,
            "top2_archetype": arch_names.get(top2_id, f"A{top2_id}"),
            "top2_prob": round(top2_p, 4),
            "polymorphism_entropy": round(h_norm, 4),
            "is_polymorphic": is_poly,
            "shardblade_rate": round(sb_rate, 4),
            "anvil_total_rate": round(anvil_rate, 4),
            "role_bending_rate": round(rb_rate, 4),
            "cross_region_cosine": cross_info.get("mean_cross_region_cosine"),
        }
        for k_i in range(chosen_k):
            row_dict[f"prob_a{k_i}"] = round(float(p_vec[k_i]), 4)
        profile_rows.append(row_dict)

        # Decompose high-entropy polymorphic champions into their top 2-3 realized sub-builds
        if is_poly:
            for rank_idx, aid in enumerate(order[:3], start=1):
                aid_int = int(aid)
                share = float(p_vec[aid_int])
                if share < 0.15:
                    continue
                sub_idxs = [i for i in idxs if hard_labels[i] == aid_int]
                if not sub_idxs:
                    continue
                dom_item = Counter(item_profiles_arr[i] for i in sub_idxs).most_common(1)[0][0]
                subbuild_rows.append(
                    {
                        "champion_id": cid,
                        "name_zh": name_zh,
                        "subbuild_rank": rank_idx,
                        "archetype_id": aid_int,
                        "archetype_name": arch_names.get(aid_int, f"A{aid_int}"),
                        "soft_share": round(share, 4),
                        "hard_games": len(sub_idxs),
                        "avg_placement": round(float(placements_arr[sub_idxs].mean()), 2),
                        "win_rate": round(float(win_arr[sub_idxs].mean()), 4),
                        "dominant_item_profile": dom_item,
                    }
                )

    champion_profiles_df = (
        pl.DataFrame(profile_rows).sort("polymorphism_entropy", descending=True)
        if profile_rows
        else pl.DataFrame()
    )
    champion_subbuilds_df = (
        pl.DataFrame(subbuild_rows).sort(["champion_id", "subbuild_rank"])
        if subbuild_rows
        else pl.DataFrame()
    )

    # 4. Four-Way Sensitivity Audit (no_role_bending, standard_items_only, non_premade_only)
    sensitivity_rows: list[dict[str, Any]] = []
    has_rb_col = "has_role_bending_augment" in participants_df.columns
    has_premade_col = "is_likely_premade" in participants_df.columns
    rb_bool = (
        participants_df["has_role_bending_augment"].to_numpy()
        if has_rb_col
        else np.zeros(n_rows, dtype=bool)
    )
    premade_bool = (
        participants_df["is_likely_premade"].to_numpy()
        if has_premade_col
        else np.zeros(n_rows, dtype=bool)
    )

    for cid, idxs in sorted(idxs_by_champ.items()):
        if len(idxs) < min_champ_games:
            continue
        base_vec = probs[idxs].mean(axis=0)
        meta = champ_meta.get(cid, {})
        name_zh = str(meta.get("name_zh") or meta.get("champion_name") or cid)

        subsets = {
            "no_role_bending": [i for i in idxs if not rb_bool[i]],
            "standard_items_only": [i for i in idxs if build_modes_arr[i] == "standard"],
            "non_premade_only": [i for i in idxs if not premade_bool[i]],
        }
        rec: dict[str, Any] = {
            "champion_id": cid,
            "name_zh": name_zh,
            "all_games": len(idxs),
        }
        for label, s_idxs in subsets.items():
            rec[f"{label}_n"] = len(s_idxs)
            if len(s_idxs) >= max(2, min_champ_games // 2):
                sim = _cosine_sim(base_vec, probs[s_idxs].mean(axis=0))
                rec[f"{label}_cosine"] = round(sim, 4) if not np.isnan(sim) else None
            else:
                rec[f"{label}_cosine"] = None
        sensitivity_rows.append(rec)

    sensitivity_df = (
        pl.DataFrame(sensitivity_rows).sort("champion_id") if sensitivity_rows else pl.DataFrame()
    )

    return ClusteringOutput(
        method=method,
        k=chosen_k,
        model_selection=model_selection_df,
        archetype_summary=archetype_summary_df,
        champion_profiles=champion_profiles_df,
        champion_subbuilds=champion_subbuilds_df,
        sensitivity_audit=sensitivity_df,
        participant_probs=probs,
    )
