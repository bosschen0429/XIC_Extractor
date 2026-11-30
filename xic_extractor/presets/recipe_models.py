from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.discovery.settings import DiscoverySettings


@dataclass(frozen=True, slots=True)
class BoundCidNlRecipe:
    """Immutable preset-owned method composition."""

    discovery_settings: DiscoverySettings
    alignment_config: AlignmentConfig
