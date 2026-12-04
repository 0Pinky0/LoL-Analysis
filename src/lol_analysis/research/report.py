"""Phase 1 research pipeline orchestrator: exports Gold Parquet tables and Markdown report."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from lol_analysis.config import Settings
from lol_analysis.research.benchmark import (
    BenchmarkOutput,
    compute_excess_synergy_pairs,
    run_squad_benchmark,
)
from lol_analysis.research.clustering import ClusteringOutput, run_soft_clustering_study
from lol_analysis.research.features import load_research_dataset, summarize_dataset_coverage
from lol_analysis.research.mechanics import (
    build_champion_mechanic_atlas,
    load_static_champion_mechanics,
    parse_participant_challenge_telemetry,
)
from lol_analysis.research.phase2a import Phase2ABenchmarkOutput, run_phase2a_benchmark


@dataclass
class Phase1Artifacts:
    patch: str
    queue_id: int
    output_dir: Path
    report_path: Path
    parquet_files: dict[str, Path]
    coverage: dict[str, Any]
    clustering: ClusteringOutput
    nmf_comparison: ClusteringOutput | None
    benchmark: BenchmarkOutput
    excess_synergy: pl.DataFrame


def _md_table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "_（当前样本条件下无满足阈值的记录）_\n"
    lines = [
        "| " + " | ".join(str(h) for h in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for r in rows:
        lines.append("| " + " | ".join(str(v) if v is not None else "—" for v in r) + " |")
    return "\n".join(lines) + "\n"


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val * 100:.1f}%"


def _fmt_num(val: float | None, digits: int = 4) -> str:
    if val is None:
        return "—"
    return f"{val:.{digits}f}"


def render_phase1_markdown(
    *,
    patch: str,
    queue_id: int,
    coverage: dict[str, Any],
    clustering: ClusteringOutput,
    nmf_comparison: ClusteringOutput | None,
    benchmark: BenchmarkOutput,
    excess_synergy: pl.DataFrame,
    residualize_placement: bool,
) -> str:
    """Render a structured Chinese scientific research report for Phase 1."""
    now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    matches = int(coverage.get("matches", 0))
    participants = int(coverage.get("participants", 0))
    subteams = int(coverage.get("subteams", 0))
    uniq_champs = int(coverage.get("unique_champions", 0))
    regions = coverage.get("participants_by_region", {})
    build_modes = coverage.get("build_modes", {})

    lines: list[str] = [
        f"# 斗魂竞技场 3×6（Patch {patch} / Queue {queue_id}）Phase 1 英雄定位重分类与阵容基准报告",
        "",
        f"- **生成时间**：{now_str}",
        f"- **主聚类方法**：`{clustering.method.upper()}`（选定原型数 `K = {clustering.k}`）",
        f"- **名次残差化（residualize_placement）**：`{residualize_placement}`",
        "",
    ]

    if matches < 3000:
        lines.extend(
            [
                f"> **样本量诚实提示**：当前已纳入分析的有效 3×6 对局为 **{matches} 局**（{subteams} 支 3 人小队 / {participants} 英雄人次），"
                "尚处于阶段性烟测/中期样本阶段（完整目标为 10,500 局）。在低场次下，部分冷门英雄的多态性熵、高阶对照模型（M2/M2.5）的正则化收益及双人超额协同的 p 值存在较大抽样方差，请待全量采集完成后复跑本命令确认最终结论。",
                "",
            ]
        )

    # Section 0: Coverage
    lines.append("## 0. 样本覆盖与数据健康诊断")
    lines.append("")
    region_str = ", ".join(f"{k.upper()}: {v}" for k, v in sorted(regions.items())) or "—"
    mode_str = ", ".join(f"{k}: {v}" for k, v in sorted(build_modes.items())) or "—"
    cov_rows = [
        ["有效对局数（3×6）", f"{matches:,}"],
        ["3 人小队数", f"{subteams:,}"],
        ["参与者样本人次", f"{participants:,}"],
        ["覆盖英雄数", f"{uniq_champs} / 173"],
        ["分大区样本人次", region_str],
        ["出装模式分布（含锻体双口径）", mode_str],
        ["含极端改定位海克斯比例", _fmt_pct(coverage.get("role_bending_rate"))],
        ["跨局共现疑似开黑比例", _fmt_pct(coverage.get("likely_premade_rate"))],
    ]
    lines.append(_md_table(["指标", "数值"], cov_rows))

    # Section 1: Model selection & GMM vs NMF
    lines.append("## 1. 软聚类模型选择（K 值扫描与 GMM vs NMF 对比）")
    lines.append("")
    sel_df = clustering.model_selection
    if nmf_comparison is not None and not nmf_comparison.model_selection.is_empty():
        sel_df = pl.concat([sel_df, nmf_comparison.model_selection], how="vertical_relaxed")
    sel_rows = [
        [
            str(r["method"]).upper(),
            r["k"],
            r["bic_or_err"],
            _fmt_num(r["silhouette"], 4),
            _fmt_num(r["cross_region_cosine"], 4),
        ]
        for r in sel_df.iter_rows(named=True)
    ]
    lines.append(
        _md_table(
            ["方法", "K", "BIC / 重构误差", "Silhouette 轮廓系数", "KR/EUW1/NA1 跨服余弦一致性"],
            sel_rows,
        )
    )

    # Section 2: Discovered archetypes
    lines.append(f"## 2. 3×6 斗魂实证原型谱系（K = {clustering.k}）")
    lines.append("")
    arch_rows = [
        [
            f"A{r['archetype_id']}",
            r["archetype_name"],
            _fmt_pct(r["soft_weight_share"]),
            r["hard_count"],
            f"{r['avg_placement']:.2f}",
            _fmt_pct(r["win_rate"]),
            r["top_features"],
            r["dominant_subclasses"],
            r["representative_champions"],
        ]
        for r in clustering.archetype_summary.iter_rows(named=True)
    ]
    lines.append(
        _md_table(
            [
                "ID",
                "自动语义标签",
                "软权重占比",
                "主归属人次",
                "均名次",
                "Top 3 胜率",
                "核心特征 Z-score",
                "主导官方子类",
                "代表英雄",
            ],
            arch_rows,
        )
    )

    # Section 3: High-entropy polymorphic champions & sub-builds
    lines.append("## 3. 高多态性英雄（流派分裂地图）Top 15")
    lines.append("")
    cp = clustering.champion_profiles
    if not cp.is_empty():
        poly_top = cp.sort(["polymorphism_entropy", "games"], descending=[True, True]).head(15)
        poly_rows = [
            [
                r["name_zh"],
                r["official_subclass"],
                r["games"],
                f"{r['polymorphism_entropy']:.3f}",
                f"{r['top1_archetype']} ({r['top1_prob'] * 100:.0f}%)",
                f"{r['top2_archetype']} ({r['top2_prob'] * 100:.0f}%)",
                _fmt_pct(r["anvil_total_rate"]),
                _fmt_pct(r["role_bending_rate"]),
                _fmt_num(r["cross_region_cosine"], 3),
            ]
            for r in poly_top.iter_rows(named=True)
        ]
        lines.append(
            _md_table(
                [
                    "英雄",
                    "官方子类",
                    "场次",
                    "多态熵 H",
                    "主原型 (占比)",
                    "次原型 (占比)",
                    "锻体总占比",
                    "质变海克斯率",
                    "跨服一致性",
                ],
                poly_rows,
            )
        )
    else:
        lines.append("_（无满足最小场次阈值的英雄）_\n")

    lines.append("### 高多态英雄子流派拆解示例（按场次 Top 20 子流派）")
    lines.append("")
    sb = clustering.champion_subbuilds
    if not sb.is_empty():
        sb_top = sb.sort("hard_games", descending=True).head(20)
        sb_rows = [
            [
                r["name_zh"],
                f"#{r['subbuild_rank']}",
                r["archetype_name"],
                _fmt_pct(r["soft_share"]),
                r["hard_games"],
                f"{r['avg_placement']:.2f}",
                _fmt_pct(r["win_rate"]),
                r["dominant_item_profile"],
            ]
            for r in sb_top.iter_rows(named=True)
        ]
        lines.append(
            _md_table(
                ["英雄", "流派序", "实证原型", "软占比", "硬归属局数", "均名次", "Top 3 胜率", "主导正交出装画像"],
                sb_rows,
            )
        )
    else:
        lines.append("_（当前阈值下未检出显著多态子流派）_\n")

    # Section 4: Four-way sensitivity audit
    lines.append("## 4. 四路敏感性审计（海克斯 / 锻体 / 开黑偏移检验）")
    lines.append("")
    sa = clustering.sensitivity_audit
    if not sa.is_empty():
        summary_sens: list[list[Any]] = []
        for col, label in [
            ("no_role_bending_cosine", "剔除 8 个质变海克斯后"),
            ("standard_items_only_cosine", "仅保留常规出装（剔除锻体）后"),
            ("non_premade_only_cosine", "仅保留非开黑样本后"),
        ]:
            if col in sa.columns:
                valid = sa.filter(pl.col(col).is_not_null())
                if not valid.is_empty():
                    vals = valid[col]
                    summary_sens.append(
                        [
                            label,
                            valid.height,
                            f"{float(vals.mean() or 0.0):.4f}",
                            f"{float(vals.median() or 0.0):.4f}",
                            f"{float(vals.min() or 0.0):.4f}",
                        ]
                    )
        lines.append(
            _md_table(
                ["对照子集", "可比英雄数", "平均余弦相似度", "中位余弦相似度", "最低余弦相似度"],
                summary_sens,
            )
        )

        # Show top 8 most shifted champions under role-bending augment exclusion
        if "no_role_bending_cosine" in sa.columns:
            shifted = (
                sa.filter(pl.col("no_role_bending_cosine").is_not_null())
                .sort("no_role_bending_cosine", descending=False)
                .head(8)
            )
            if not shifted.is_empty():
                lines.append("受质变海克斯影响最大的英雄（余弦相似度最低 Top 8）：")
                lines.append("")
                sh_rows = [
                    [
                        r["name_zh"],
                        r["all_games"],
                        _fmt_num(r["no_role_bending_cosine"], 4),
                        _fmt_num(r["standard_items_only_cosine"], 4),
                        _fmt_num(r["non_premade_only_cosine"], 4),
                    ]
                    for r in shifted.iter_rows(named=True)
                ]
                lines.append(
                    _md_table(
                        ["英雄", "总场次", "去质变海克斯余弦", "仅常规出装余弦", "去疑似开黑余弦"],
                        sh_rows,
                    )
                )
    else:
        lines.append("_（暂无足够样本运行敏感性审计）_\n")

    # Section 5: M0 - M2.5 Benchmark
    lines.append(
        f"## 5. 严格无泄漏 3 人阵容预测对照基准（Match-Grouped {benchmark.n_splits}-Fold CV）"
    )
    lines.append("")
    lines.append(
        "所有模型均仅使用赛前 3 英雄 ID；单卡强度（M0）与软聚类原型（M2.5）严格在各训练折内部拟合，"
        "并按 `match_id` 分组切分以彻底杜绝同局零和泄漏；p 值为按对局聚类的配对 t 检验（相对 M0）。"
    )
    lines.append("")
    bm_rows = [
        [
            r["slice"],
            r["model"],
            r["n_squads"],
            _fmt_num(r["rmse"], 4),
            f"{r['delta_rmse_vs_m0']:+.4f}" if r["delta_rmse_vs_m0"] is not None else "—",
            _fmt_num(r["r2"], 4),
            _fmt_num(r["roc_auc"], 4),
            f"{r['delta_auc_vs_m0']:+.4f}" if r["delta_auc_vs_m0"] is not None else "—",
            _fmt_num(r["brier_score"], 4),
            _fmt_num(r["p_val_vs_m0_mse"], 4),
            _fmt_num(r["p_val_vs_m0_brier"], 4),
        ]
        for r in benchmark.metrics.iter_rows(named=True)
    ]
    lines.append(
        _md_table(
            [
                "样本切片",
                "模型",
                "小队数",
                "RMSE↓",
                "ΔRMSE vs M0",
                "R²↑",
                "Top3 AUC↑",
                "ΔAUC vs M0",
                "Brier↓",
                "p(MSE)",
                "p(Brier)",
            ],
            bm_rows,
        )
    )

    # Section 6: Empirical Bayes Excess Synergy
    lines.append("## 6. 3 人小队内双人超额协同（Empirical Bayes Δ_synergy）")
    lines.append("")
    lines.append(
        "通过 Log-Odds 可加模型扣除两位英雄各自单卡强度，并对组合样本施加经验贝叶斯收缩（`m_pair = 10`），"
        "以区分「真协同」与「强卡堆叠」。"
    )
    lines.append("")
    if not excess_synergy.is_empty():
        top_pos = excess_synergy.head(15)
        pos_rows = [
            [
                f"{r['champion_1_zh']} + {r['champion_2_zh']}",
                f"{r['champion_1_archetype'] or r['champion_1_subclass']} / {r['champion_2_archetype'] or r['champion_2_subclass']}",
                r["games"],
                _fmt_pct(r["raw_win_rate"]),
                _fmt_pct(r["expected_win_rate"]),
                f"{r['eb_delta_win'] * 100:+.2f}%",
                f"{r['eb_delta_placement']:+.3f}",
                f"{r['z_score_win']:+.2f}",
            ]
            for r in top_pos.iter_rows(named=True)
        ]
        lines.append("### 正向超额协同 Top 15")
        lines.append("")
        lines.append(
            _md_table(
                ["双人组合", "原型/子类搭配", "同队场次", "实际 Top3", "期望 Top3", "EB 超额胜率", "EB 超额名次", "Z 值"],
                pos_rows,
            )
        )

        top_neg = excess_synergy.sort("eb_delta_win", descending=False).head(10)
        neg_rows = [
            [
                f"{r['champion_1_zh']} + {r['champion_2_zh']}",
                f"{r['champion_1_archetype'] or r['champion_1_subclass']} / {r['champion_2_archetype'] or r['champion_2_subclass']}",
                r["games"],
                _fmt_pct(r["raw_win_rate"]),
                _fmt_pct(r["expected_win_rate"]),
                f"{r['eb_delta_win'] * 100:+.2f}%",
                f"{r['eb_delta_placement']:+.3f}",
                f"{r['z_score_win']:+.2f}",
            ]
            for r in top_neg.iter_rows(named=True)
        ]
        lines.append("### 负向冲突组合 Top 10")
        lines.append("")
        lines.append(
            _md_table(
                ["双人组合", "原型/子类搭配", "同队场次", "实际 Top3", "期望 Top3", "EB 超额胜率", "EB 超额名次", "Z 值"],
                neg_rows,
            )
        )
    else:
        lines.append("_（当前样本中尚无满足最小同队场次阈值的双人组合）_\n")

    # Section 7: Honest caveats
    lines.extend(
        [
            "## 7. 方法论边界与后续迭代建议",
            "",
            "1. **行为比例与名次内生性**：核心聚类采用队内占比与对数效率比（兼容锻体流），但仍建议在万局全量样本上对比 `--residualize-placement` 开启与否的原型漂移。",
            "2. **海克斯与对局动态**：M0–M2.5 为纯赛前（选人阶段）基准，不包含局内随机刷出的海克斯强化，因此其理论 AUC 上限天然受局内随机性约束，评估重点是**相对 M0 的增量信息与稳定性**。",
            "3. **公开站合规边界**：本报告仅用于离线科研分析；任何回流至 `z-foundry.com/lol-arena/` 公开站点的洞察均须严格遵守 Riot 政策，不展示海克斯强化或竞技场装备胜率/均名次。",
            "",
        ]
    )

    return "\n".join(lines)


def run_phase1_pipeline(
    settings: Settings,
    *,
    patch: str = "16.23",
    queue_id: int = 1750,
    method: str = "gmm",
    k: int | None = None,
    k_candidates: tuple[int, ...] = (6, 8, 10, 12),
    min_champ_games: int = 5,
    min_pair_games: int = 5,
    n_splits: int = 5,
    residualize_placement: bool = False,
    compare_nmf: bool = True,
    random_state: int = 42,
) -> Phase1Artifacts:
    """Execute end-to-end Phase 1 study and persist Parquet tables + Markdown report."""
    ds = load_research_dataset(
        settings,
        patch=patch,
        queue_id=queue_id,
        residualize_placement=residualize_placement,
    )
    if ds.participants.is_empty():
        raise ValueError(
            f"No Silver participants found for patch={patch}, queue_id={queue_id}. "
            "Run `lol-arena build-silver` first."
        )

    coverage = summarize_dataset_coverage(ds)
    clustering = run_soft_clustering_study(
        ds.participants,
        method=method,
        k=k,
        k_candidates=k_candidates,
        min_champ_games=min_champ_games,
        random_state=random_state,
    )

    nmf_comparison: ClusteringOutput | None = None
    if compare_nmf and method == "gmm":
        nmf_comparison = run_soft_clustering_study(
            ds.participants,
            method="nmf",
            k=clustering.k,
            min_champ_games=min_champ_games,
            random_state=random_state,
        )

    benchmark = run_squad_benchmark(
        ds,
        k=clustering.k,
        method=method,
        n_splits=n_splits,
        random_state=random_state,
    )
    excess_synergy = compute_excess_synergy_pairs(
        ds,
        champion_profiles=clustering.champion_profiles,
        min_pair_games=min_pair_games,
    )

    out_dir = settings.gold_dir_path / "research" / f"patch={patch}"
    out_dir.mkdir(parents=True, exist_ok=True)

    tables: dict[str, pl.DataFrame] = {
        "model_selection": clustering.model_selection,
        "archetype_summary": clustering.archetype_summary,
        "champion_profiles": clustering.champion_profiles,
        "champion_subbuilds": clustering.champion_subbuilds,
        "sensitivity_audit": clustering.sensitivity_audit,
        "benchmark_results": benchmark.metrics,
        "excess_synergy_pairs": excess_synergy,
    }
    parquet_files: dict[str, Path] = {}
    for name, df in tables.items():
        path = out_dir / f"{name}.parquet"
        if not df.is_empty():
            df.write_parquet(path)
            parquet_files[name] = path

    (out_dir / "coverage_summary.json").write_text(
        json.dumps(coverage, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    md_text = render_phase1_markdown(
        patch=patch,
        queue_id=queue_id,
        coverage=coverage,
        clustering=clustering,
        nmf_comparison=nmf_comparison,
        benchmark=benchmark,
        excess_synergy=excess_synergy,
        residualize_placement=residualize_placement,
    )
    report_path = out_dir / "phase1_report.md"
    report_path.write_text(md_text, encoding="utf-8")

    return Phase1Artifacts(
        patch=patch,
        queue_id=queue_id,
        output_dir=out_dir,
        report_path=report_path,
        parquet_files=parquet_files,
        coverage=coverage,
        clustering=clustering,
        nmf_comparison=nmf_comparison,
        benchmark=benchmark,
        excess_synergy=excess_synergy,
    )


@dataclass
class Phase2AArtifacts:
    patch: str
    queue_id: int
    output_dir: Path
    report_path: Path
    parquet_files: dict[str, Path]
    coverage: dict[str, Any]
    champion_mechanics: pl.DataFrame
    benchmark: Phase2ABenchmarkOutput


def render_phase2a_markdown(
    *,
    patch: str,
    queue_id: int,
    coverage: dict[str, Any],
    champion_mechanics: pl.DataFrame,
    benchmark: Phase2ABenchmarkOutput,
) -> str:
    """Render a comprehensive Chinese scientific report for Phase 2A."""
    now_str = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    matches = int(coverage.get("matches", 0))
    subteams = int(coverage.get("subteams", 0))
    participants = int(coverage.get("participants", 0))
    meraki_cnt = (
        int(champion_mechanics["has_meraki_kit"].sum())
        if "has_meraki_kit" in champion_mechanics.columns
        else 0
    )

    lines: list[str] = [
        f"# 斗魂竞技场 3×6（Patch {patch} / Queue {queue_id}）Phase 2A 细粒度机制拆解与非线性交互阵容报告",
        "",
        f"- **生成时间**：{now_str}",
        f"- **数据规模**：{matches:,} 局有效 3×6 对局 / {subteams:,} 支 3 人小队 / {participants:,} 参与者人次",
        f"- **细粒度英雄机制图谱**：{champion_mechanics.height} / 173 英雄（Meraki 技能结构解析 {meraki_cnt} + CDragon/DDragon 补全 {champion_mechanics.height - meraki_cnt}）",
        f"- **实证原型基准维度**：`K = {benchmark.k}`，Match-Grouped `{benchmark.n_splits}`-Fold CV（全链路严格无泄漏）",
        "",
    ]

    # Section 1: 7-model ablation ladder
    lines.append("## 1. 严格无泄漏 7 模型消融对照基准（M0 → M2.5 → M3a/b/c → M4a/b）")
    lines.append("")
    lines.append(
        "所有模型共享同一套按 `match_id` 分组的 5 折切分；单卡强度（M0）、软原型（M2.5/M3a）、实测遥测（M3b）与双人超额协同（M4b）"
        "均严格在各训练折内部拟合（且 M0 与 M4b 采用嵌套内层 5 折 OOF 防止目标编码过拟合）。p 值为按对局聚类的配对 t 检验。"
    )
    lines.append("")

    bm_rows = [
        [
            r["slice"],
            r["model"],
            r["n_squads"],
            _fmt_num(r["rmse"], 4),
            f"{r['delta_rmse_vs_m0']:+.4f}",
            f"{r['delta_rmse_vs_m25']:+.4f}",
            _fmt_num(r["r2"], 4),
            _fmt_num(r["roc_auc"], 4),
            f"{r['delta_auc_vs_m0']:+.4f}" if r["delta_auc_vs_m0"] is not None else "—",
            _fmt_num(r["brier_score"], 4),
            _fmt_num(r["p_val_vs_m0_mse"], 4),
            _fmt_num(r["p_val_vs_m25_mse"], 4),
        ]
        for r in benchmark.metrics.iter_rows(named=True)
    ]
    lines.append(
        _md_table(
            [
                "切片",
                "模型",
                "小队数",
                "RMSE↓",
                "ΔRMSE(M0)",
                "ΔRMSE(M2.5)",
                "R²↑",
                "Top3 AUC↑",
                "ΔAUC(M0)",
                "Brier↓",
                "p_MSE(vs M0)",
                "p_MSE(vs M2.5)",
            ],
            bm_rows,
        )
    )

    # Section 2: K x K Archetype pairwise synergy matrix
    lines.append(f"## 2. 3×6 斗魂 {benchmark.k}×{benchmark.k} 原型两两超额协同矩阵（扣除 M0 单卡强度）")
    lines.append("")
    lines.append(
        "通过软原型期望配对权重 $I_{ab}$ 检验不同原型搭配（含同原型重复 $I_{aa}$）在扣除单卡期望胜率后的真实协同增益。"
    )
    lines.append("")
    ai = benchmark.archetype_interactions
    if not ai.is_empty():
        lines.append("### 最强正向原型搭配 Top 12")
        lines.append("")
        pos_ai = [
            [
                f"{r['archetype_1_name']} + {r['archetype_2_name']}",
                "同型重复" if r["is_same_archetype"] else "跨型互补",
                f"{r['effective_pair_weight']:.0f}",
                _fmt_pct(r["raw_win_rate"]),
                _fmt_pct(r["expected_win_rate_m0"]),
                f"{r['eb_excess_win'] * 100:+.2f}%",
                f"{r['eb_excess_placement']:+.3f}",
                f"{r['ridge_coef_excess_win'] * 100:+.2f}%",
                f"{r['z_score_excess_win']:+.2f}",
            ]
            for r in ai.head(12).iter_rows(named=True)
        ]
        lines.append(
            _md_table(
                [
                    "原型搭配",
                    "类型",
                    "有效配对权重",
                    "实际 Top3",
                    "M0 期望 Top3",
                    "EB 超额胜率",
                    "EB 超额名次",
                    "多变量 Ridge 偏效应",
                    "Z 值",
                ],
                pos_ai,
            )
        )

        lines.append("### 最差/冲突原型搭配 Top 10")
        lines.append("")
        neg_ai = [
            [
                f"{r['archetype_1_name']} + {r['archetype_2_name']}",
                "同型重复" if r["is_same_archetype"] else "跨型互补",
                f"{r['effective_pair_weight']:.0f}",
                _fmt_pct(r["raw_win_rate"]),
                _fmt_pct(r["expected_win_rate_m0"]),
                f"{r['eb_excess_win'] * 100:+.2f}%",
                f"{r['eb_excess_placement']:+.3f}",
                f"{r['ridge_coef_excess_win'] * 100:+.2f}%",
                f"{r['z_score_excess_win']:+.2f}",
            ]
            for r in ai.sort("eb_excess_win", descending=False).head(10).iter_rows(named=True)
        ]
        lines.append(
            _md_table(
                [
                    "原型搭配",
                    "类型",
                    "有效配对权重",
                    "实际 Top3",
                    "M0 期望 Top3",
                    "EB 超额胜率",
                    "EB 超额名次",
                    "多变量 Ridge 偏效应",
                    "Z 值",
                ],
                neg_ai,
            )
        )

    # Section 3: Fine-grained mechanic partial effects & OOF GBDT importance
    lines.append("## 3. 细粒度 3 人阵容机制要素诊断（偏效应 + 折外 GBDT 置换重要度）")
    lines.append("")
    lines.append(
        "下表展示在扣除 `M0` 单卡强度后，最显著影响 3 人小队超额胜率的细粒度机制要素（按单变量偏相关 p 值与多变量标准化 Ridge 系数及折外 GBDT 置换重要度排序）。"
    )
    lines.append("")
    md = benchmark.mechanic_diagnostics
    if not md.is_empty():
        top_sig = md.head(18)
        m_rows = [
            [
                r["feature"],
                r["label_zh"],
                f"{r['mean_val']:.3f}",
                f"{r['corr_excess_win']:+.4f}",
                f"{r['p_val_excess_win']:.4f}",
                f"{r['std_ridge_excess_win'] * 100:+.3f}%",
                f"{r['std_ridge_excess_place']:+.4f}",
                f"{r['gbdt_oof_perm_imp_mse']:+.6f}",
            ]
            for r in top_sig.iter_rows(named=True)
        ]
        lines.append(
            _md_table(
                [
                    "特征名",
                    "中文含义",
                    "小队均值",
                    "超额胜率相关 r",
                    "p 值",
                    "多变量偏效应(1SD胜率)",
                    "多变量偏效应(1SD名次)",
                    "GBDT折外重要度(ΔMSE)",
                ],
                m_rows,
            )
        )

        lines.append("### 折外 HistGBDT 置换重要度 Top 10 机制要素")
        lines.append("")
        gbdt_top = md.sort("gbdt_oof_perm_imp_mse", descending=True).head(10)
        g_rows = [
            [
                r["feature"],
                r["label_zh"],
                f"{r['gbdt_oof_perm_imp_mse']:+.6f}",
                f"{r['corr_excess_win']:+.4f}",
                f"{r['std_ridge_excess_win'] * 100:+.3f}%",
            ]
            for r in gbdt_top.iter_rows(named=True)
        ]
        lines.append(
            _md_table(
                ["特征名", "中文含义", "GBDT折外重要度(ΔMSE)", "超额胜率相关 r", "多变量偏效应(1SD胜率)"],
                g_rows,
            )
        )

    # Section 4: 3-Man Macro Role Triplets
    lines.append("## 4. 3 人宏观原型阵容谱系榜（扣除 M0 单卡期望强度）")
    lines.append("")
    at = benchmark.archetype_triplets
    if not at.is_empty():
        lines.append("### 最强正向宏观 3 人阵容 Top 15")
        lines.append("")
        pos_t = [
            [
                r["triplet_label"],
                r["n_distinct_archetypes"],
                r["squads"],
                _fmt_pct(r["raw_win_rate"]),
                _fmt_pct(r["expected_win_rate_m0"]),
                f"{r['eb_excess_win'] * 100:+.2f}%",
                f"{r['raw_avg_placement']:.2f}",
                f"{r['eb_excess_placement']:+.3f}",
                f"{r['z_score_win']:+.2f}",
                r["example_comps"],
            ]
            for r in at.head(15).iter_rows(named=True)
        ]
        lines.append(
            _md_table(
                [
                    "3 人宏观原型搭配",
                    "不同原型数",
                    "小队数",
                    "实际 Top3",
                    "M0 期望 Top3",
                    "EB 超额胜率",
                    "均名次",
                    "EB 超额名次",
                    "Z 值",
                    "典型英雄组合示例",
                ],
                pos_t,
            )
        )

        lines.append("### 最弱/负协同宏观 3 人阵容 Top 10")
        lines.append("")
        neg_t = [
            [
                r["triplet_label"],
                r["n_distinct_archetypes"],
                r["squads"],
                _fmt_pct(r["raw_win_rate"]),
                _fmt_pct(r["expected_win_rate_m0"]),
                f"{r['eb_excess_win'] * 100:+.2f}%",
                f"{r['raw_avg_placement']:.2f}",
                f"{r['eb_excess_placement']:+.3f}",
                f"{r['z_score_win']:+.2f}",
                r["example_comps"],
            ]
            for r in at.sort("eb_excess_win", descending=False).head(10).iter_rows(named=True)
        ]
        lines.append(
            _md_table(
                [
                    "3 人宏观原型搭配",
                    "不同原型数",
                    "小队数",
                    "实际 Top3",
                    "M0 期望 Top3",
                    "EB 超额胜率",
                    "均名次",
                    "EB 超额名次",
                    "Z 值",
                    "典型英雄组合示例",
                ],
                neg_t,
            )
        )
    else:
        lines.append("_（当前样本下尚无满足最小小队数阈值的宏观 3 人原型组合）_\n")

    # Section 5: Champion Mechanic Atlas coverage summary
    lines.append("## 5. 173 英雄细粒度机制图谱覆盖统计")
    lines.append("")
    if not champion_mechanics.is_empty():
        flag_cols = [
            ("kit_knockup_displace", "具备击飞/位移强开机制"),
            ("kit_ally_heal_shield", "技能含队友奶盾"),
            ("kit_ally_buff_save", "技能含队友保命/增速/无敌"),
            ("kit_self_sustain", "技能含自我续航/吸血/自盾"),
            ("kit_invuln_untargetable", "具备无敌/不可选中/复活/隐身"),
            ("kit_percent_hp_or_true", "具备百分比/真伤/双抗削减（反坦）"),
            ("kit_execute_reset", "具备斩杀/击杀刷新机制"),
        ]
        f_rows = []
        for col, label in flag_cols:
            if col in champion_mechanics.columns:
                cnt = int((champion_mechanics[col] > 0.5).sum())
                sample_names = ", ".join(
                    champion_mechanics.filter(pl.col(col) > 0.5)["name_zh"].head(6).to_list()
                )
                f_rows.append([label, f"{cnt} / {champion_mechanics.height}", sample_names])
        lines.append(_md_table(["细分机制要素", "命中英雄数", "代表英雄示例"], f_rows))

    lines.extend(
        [
            "## 6. 方法论审慎声明",
            "",
            "1. **全链路防泄漏**：`M0` 单卡强度与 `M4b` 双人超额协同均采用嵌套内层 5 折 OOF 编码，`M2.5 / M3a / M3b / M3c / M4a` 的聚类与遥测均在各外层训练折内独立拟合，严防目标编码虚高。",
            "2. **公开站合规边界**：所有 8×8 原型协同矩阵、细粒度机制诊断与 3 人宏观阵容榜均严格不包含海克斯强化或竞技场装备胜率，可安全回流至 `z-foundry.com/lol-arena/` 作为阵容指导洞察。",
            "",
        ]
    )
    return "\n".join(lines)


def run_phase2a_pipeline(
    settings: Settings,
    *,
    patch: str = "16.23",
    queue_id: int = 1750,
    method: str = "gmm",
    k: int = 8,
    min_champ_games: int = 30,
    min_triplet_squads: int = 30,
    n_splits: int = 5,
    residualize_placement: bool = False,
    random_state: int = 42,
) -> Phase2AArtifacts:
    """Execute end-to-end Phase 2A fine-grained mechanic & non-linear interaction pipeline."""
    ds = load_research_dataset(
        settings,
        patch=patch,
        queue_id=queue_id,
        residualize_placement=residualize_placement,
    )
    if ds.participants.is_empty():
        raise ValueError(
            f"No Silver participants found for patch={patch}, queue_id={queue_id}. "
            "Run `lol-arena build-silver` first."
        )

    coverage = summarize_dataset_coverage(ds)
    static_mechanics = load_static_champion_mechanics(settings, ds.taxonomy, patch=patch)
    clustering = run_soft_clustering_study(
        ds.participants,
        method=method,
        k=k,
        min_champ_games=min_champ_games,
        random_state=random_state,
    )

    parts_tel = parse_participant_challenge_telemetry(ds.participants)
    atlas = build_champion_mechanic_atlas(
        static_mechanics,
        parts_tel,
        champion_profiles=clustering.champion_profiles,
    )

    benchmark = run_phase2a_benchmark(
        ds,
        static_mechanics,
        clustering,
        method=method,
        n_splits=n_splits,
        min_triplet_squads=min_triplet_squads,
        random_state=random_state,
    )

    out_dir = settings.gold_dir_path / "research" / f"patch={patch}"
    out_dir.mkdir(parents=True, exist_ok=True)

    tables: dict[str, pl.DataFrame] = {
        "champion_mechanics": atlas,
        "phase2a_benchmark": benchmark.metrics,
        "archetype_interactions": benchmark.archetype_interactions,
        "mechanic_diagnostics": benchmark.mechanic_diagnostics,
        "archetype_triplets": benchmark.archetype_triplets,
    }
    parquet_files: dict[str, Path] = {}
    for name, df in tables.items():
        path = out_dir / f"{name}.parquet"
        if not df.is_empty():
            df.write_parquet(path)
            parquet_files[name] = path

    md_text = render_phase2a_markdown(
        patch=patch,
        queue_id=queue_id,
        coverage=coverage,
        champion_mechanics=atlas,
        benchmark=benchmark,
    )
    report_path = out_dir / "phase2a_report.md"
    report_path.write_text(md_text, encoding="utf-8")

    return Phase2AArtifacts(
        patch=patch,
        queue_id=queue_id,
        output_dir=out_dir,
        report_path=report_path,
        parquet_files=parquet_files,
        coverage=coverage,
        champion_mechanics=atlas,
        benchmark=benchmark,
    )
