"""Phase 1–2B Arena champion taxonomy, fine-grained mechanics, non-linear modeling & squad advisor.

Uses PEP 562 lazy attribute loading so lightweight inference callers (such as FastAPI serving
`ArenaSquadAdvisor` on memory-constrained servers) do not eagerly import `scipy` / `scikit-learn`.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "ArenaSquadAdvisor": ("lol_analysis.research.advisor", "ArenaSquadAdvisor"),
    "BlueprintSuggestion": ("lol_analysis.research.advisor", "BlueprintSuggestion"),
    "CandidateRecommendation": ("lol_analysis.research.advisor", "CandidateRecommendation"),
    "RecommendationResult": ("lol_analysis.research.advisor", "RecommendationResult"),
    "SinglePickRecommendation": ("lol_analysis.research.advisor", "SinglePickRecommendation"),
    "SquadEvaluation": ("lol_analysis.research.advisor", "SquadEvaluation"),
    "SwapSuggestion": ("lol_analysis.research.advisor", "SwapSuggestion"),
    "train_advisor_payload": ("lol_analysis.research.advisor", "train_advisor_payload"),
    "AnvilCandidateRec": ("lol_analysis.research.anvil", "AnvilCandidateRec"),
    "AnvilRecommendationResult": ("lol_analysis.research.anvil", "AnvilRecommendationResult"),
    "AnvilSquadAssignment": ("lol_analysis.research.anvil", "AnvilSquadAssignment"),
    "AnvilStudyArtifacts": ("lol_analysis.research.anvil", "AnvilStudyArtifacts"),
    "StatAnvilAdvisor": ("lol_analysis.research.anvil", "StatAnvilAdvisor"),
    "compute_champion_anvil_profiles": ("lol_analysis.research.anvil", "compute_champion_anvil_profiles"),
    "render_anvil_markdown": ("lol_analysis.research.anvil", "render_anvil_markdown"),
    "run_anvil_study_pipeline": ("lol_analysis.research.anvil", "run_anvil_study_pipeline"),
    "train_anvil_payload": ("lol_analysis.research.anvil", "train_anvil_payload"),
    "BenchmarkOutput": ("lol_analysis.research.benchmark", "BenchmarkOutput"),
    "compute_excess_synergy_pairs": ("lol_analysis.research.benchmark", "compute_excess_synergy_pairs"),
    "run_squad_benchmark": ("lol_analysis.research.benchmark", "run_squad_benchmark"),
    "ClusteringOutput": ("lol_analysis.research.clustering", "ClusteringOutput"),
    "fit_soft_probabilities": ("lol_analysis.research.clustering", "fit_soft_probabilities"),
    "run_soft_clustering_study": ("lol_analysis.research.clustering", "run_soft_clustering_study"),
    "CORE_BEHAVIOR_FEATURES": ("lol_analysis.research.features", "CORE_BEHAVIOR_FEATURES"),
    "FEATURE_LABELS_ZH": ("lol_analysis.research.features", "FEATURE_LABELS_ZH"),
    "ResearchDataset": ("lol_analysis.research.features", "ResearchDataset"),
    "compute_orthogonal_item_profiles": ("lol_analysis.research.features", "compute_orthogonal_item_profiles"),
    "detect_premade_flags": ("lol_analysis.research.features", "detect_premade_flags"),
    "enrich_behavioral_features": ("lol_analysis.research.features", "enrich_behavioral_features"),
    "extract_feature_matrix": ("lol_analysis.research.features", "extract_feature_matrix"),
    "load_research_dataset": ("lol_analysis.research.features", "load_research_dataset"),
    "summarize_dataset_coverage": ("lol_analysis.research.features", "summarize_dataset_coverage"),
    "SQUAD_MECHANIC_FEATURE_NAMES": ("lol_analysis.research.mechanics", "SQUAD_MECHANIC_FEATURE_NAMES"),
    "SQUAD_MECHANIC_LABELS_ZH": ("lol_analysis.research.mechanics", "SQUAD_MECHANIC_LABELS_ZH"),
    "STATIC_MECHANIC_FEATURES": ("lol_analysis.research.mechanics", "STATIC_MECHANIC_FEATURES"),
    "TELEMETRY_MECHANIC_FEATURES": ("lol_analysis.research.mechanics", "TELEMETRY_MECHANIC_FEATURES"),
    "aggregate_champion_telemetry_lookup": ("lol_analysis.research.mechanics", "aggregate_champion_telemetry_lookup"),
    "build_champion_mechanic_atlas": ("lol_analysis.research.mechanics", "build_champion_mechanic_atlas"),
    "build_squad_mechanic_features": ("lol_analysis.research.mechanics", "build_squad_mechanic_features"),
    "build_static_champion_mechanics": ("lol_analysis.research.mechanics", "build_static_champion_mechanics"),
    "load_static_champion_mechanics": ("lol_analysis.research.mechanics", "load_static_champion_mechanics"),
    "parse_participant_challenge_telemetry": ("lol_analysis.research.mechanics", "parse_participant_challenge_telemetry"),
    "Phase2ABenchmarkOutput": ("lol_analysis.research.phase2a", "Phase2ABenchmarkOutput"),
    "compute_archetype_interaction_matrix": ("lol_analysis.research.phase2a", "compute_archetype_interaction_matrix"),
    "compute_archetype_triplets": ("lol_analysis.research.phase2a", "compute_archetype_triplets"),
    "compute_mechanic_diagnostics": ("lol_analysis.research.phase2a", "compute_mechanic_diagnostics"),
    "run_phase2a_benchmark": ("lol_analysis.research.phase2a", "run_phase2a_benchmark"),
    "Phase1Artifacts": ("lol_analysis.research.report", "Phase1Artifacts"),
    "Phase2AArtifacts": ("lol_analysis.research.report", "Phase2AArtifacts"),
    "render_phase1_markdown": ("lol_analysis.research.report", "render_phase1_markdown"),
    "render_phase2a_markdown": ("lol_analysis.research.report", "render_phase2a_markdown"),
    "run_phase1_pipeline": ("lol_analysis.research.report", "run_phase1_pipeline"),
    "run_phase2a_pipeline": ("lol_analysis.research.report", "run_phase2a_pipeline"),
}

__all__ = sorted(_EXPORTS.keys())


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = _EXPORTS[name]
    mod = importlib.import_module(mod_name)
    return getattr(mod, attr_name)
