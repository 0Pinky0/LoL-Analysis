"""Phase 1–2A Arena champion taxonomy, fine-grained mechanics & non-linear 3x6 squad modeling."""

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
from lol_analysis.research.mechanics import (
    SQUAD_MECHANIC_FEATURE_NAMES,
    SQUAD_MECHANIC_LABELS_ZH,
    STATIC_MECHANIC_FEATURES,
    TELEMETRY_MECHANIC_FEATURES,
    aggregate_champion_telemetry_lookup,
    build_champion_mechanic_atlas,
    build_squad_mechanic_features,
    build_static_champion_mechanics,
    load_static_champion_mechanics,
    parse_participant_challenge_telemetry,
)
from lol_analysis.research.phase2a import (
    Phase2ABenchmarkOutput,
    compute_archetype_interaction_matrix,
    compute_archetype_triplets,
    compute_mechanic_diagnostics,
    run_phase2a_benchmark,
)
from lol_analysis.research.report import (
    Phase1Artifacts,
    Phase2AArtifacts,
    render_phase1_markdown,
    render_phase2a_markdown,
    run_phase1_pipeline,
    run_phase2a_pipeline,
)

__all__ = [
    "BenchmarkOutput",
    "CORE_BEHAVIOR_FEATURES",
    "ClusteringOutput",
    "FEATURE_LABELS_ZH",
    "Phase1Artifacts",
    "Phase2AArtifacts",
    "Phase2ABenchmarkOutput",
    "ResearchDataset",
    "SQUAD_MECHANIC_FEATURE_NAMES",
    "SQUAD_MECHANIC_LABELS_ZH",
    "STATIC_MECHANIC_FEATURES",
    "TELEMETRY_MECHANIC_FEATURES",
    "aggregate_champion_telemetry_lookup",
    "build_champion_mechanic_atlas",
    "build_squad_mechanic_features",
    "build_static_champion_mechanics",
    "compute_archetype_interaction_matrix",
    "compute_archetype_triplets",
    "compute_excess_synergy_pairs",
    "compute_mechanic_diagnostics",
    "compute_orthogonal_item_profiles",
    "detect_premade_flags",
    "enrich_behavioral_features",
    "extract_feature_matrix",
    "fit_soft_probabilities",
    "load_research_dataset",
    "load_static_champion_mechanics",
    "parse_participant_challenge_telemetry",
    "render_phase1_markdown",
    "render_phase2a_markdown",
    "run_phase1_pipeline",
    "run_phase2a_benchmark",
    "run_phase2a_pipeline",
    "run_soft_clustering_study",
    "run_squad_benchmark",
    "summarize_dataset_coverage",
]
