from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.discovery.settings import DiscoverySettings


@dataclass(frozen=True, slots=True)
class BoundUntargetedMethod:
    """Immutable preset-owned method composition."""

    discovery_settings: DiscoverySettings
    alignment_config: AlignmentConfig

    @property
    def uses_istd(self) -> bool:
        from xic_extractor.configuration.models import WORKBOOK_MS2_KIND

        settings = self.discovery_settings
        return settings.ion_group is None and any(
            kind == WORKBOOK_MS2_KIND for kind, _ in settings.criteria.values()
        )
