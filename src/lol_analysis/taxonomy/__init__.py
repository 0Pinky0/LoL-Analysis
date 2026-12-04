"""Three-source champion taxonomy sync (DDragon + CDragon + Meraki + overrides)."""

from lol_analysis.taxonomy.sync import (
    MODERN_SUBCLASSES,
    SUBCLASS_TO_CLASS,
    TAXONOMY_SCHEMA,
    ChampionTaxonomySyncer,
    TaxonomySyncResult,
)

__all__ = [
    "MODERN_SUBCLASSES",
    "SUBCLASS_TO_CLASS",
    "TAXONOMY_SCHEMA",
    "ChampionTaxonomySyncer",
    "TaxonomySyncResult",
]
