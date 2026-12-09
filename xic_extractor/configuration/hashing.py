from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from xic_extractor.configuration.csv_io import encode_target_rows

if TYPE_CHECKING:
    from xic_extractor.configuration.target_list_files import TargetList


def compute_target_config_hash(target_list: TargetList) -> str:
    """Identify the target rows and any resolved Delta Mass definitions."""
    digest = hashlib.sha256(encode_target_rows(target_list.target_rows))
    if target_list.delta_mass:
        details = json.dumps(
            target_list.delta_mass, sort_keys=True, separators=(",", ":")
        )
        digest.update(b"\0" + details.encode("utf-8"))
    return digest.hexdigest()[:8]
