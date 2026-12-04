"""Phase 1–2 Arena champion taxonomy & 3x6 squad synergy research engine."""

from lol_analysis.research.benchmark import (
    BenchmarkOutput,
    compute_excess_synergy_pairs,
    run_squad_benchmark,
)
from lol_analysis.research.clustering import (
    ClusteringOutput,
    fit_soft_probabilities,
    run_soft_clustering_study,
)
from lol_analysis.research.features import (
    CORE_BEHAVIOR_FEATURES,
    FEATURE_LABELS_ZH,
    ResearchDataset,
    compute_orthogonal_item_profiles,
    detect_premade_flags,
    enrich_behavioral_features,
    extract_feature_matrix,
    load_research_dataset,
    summarize_dataset_coverage,
)
from lol_analysis.research.report import (
    Phase1Artifacts,
    render_phase1_markdown,
    run_phase1_pipeline,
)

__all__ = [
    "BenchmarkOutput",
    "CORE_BEHAVIOR_FEATURES",
    "ClusteringOutput",
    "FEATURE_LABELS_ZH",
    "Phase1Artifacts",
    "ResearchDataset",
    "compute_excess_synergy_pairs",
    "compute_orthogonal_item_profiles",
    "detect_premade_flags",
    "enrich_behavioral_features",
    "extract_feature_matrix",
    "fit_soft_probabilities",
    "load_research_dataset",
    "render_phase1_markdown",
    "run_phase1_pipeline",
    "run_soft_clustering_study",
    "run_squad_benchmark",
    "summarize_dataset_coverage",
]
