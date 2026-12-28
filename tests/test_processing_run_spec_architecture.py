from __future__ import annotations

import subprocess
import sys
import textwrap


def test_cold_import_and_settings_validation_stay_lightweight() -> None:
    code = textwrap.dedent(
        """
        import sys

        import xic_extractor.processing_identity
        import xic_extractor.configuration.signal_processing_profile
        import xic_extractor.configuration.mass_recalibration
        baseline = {
            name for name in sys.modules if name.startswith("xic_extractor")
        }

        import xic_extractor.processing_run_spec
        delta = {
            name for name in sys.modules
            if name.startswith("xic_extractor") and name not in baseline
        }
        assert delta == {"xic_extractor.processing_run_spec"}, sorted(delta)

        from xic_extractor.discovery.settings import DiscoverySettings
        from xic_extractor.configuration.neutral_loss_profile import NeutralLossProfile

        settings = DiscoverySettings(
            neutral_loss_profiles=(NeutralLossProfile("DNA_dR", 116.0474),)
        )
        xic_extractor.processing_run_spec.validate_ms2_discovery_settings(settings)
        assert "xic_extractor.raw.reader" not in sys.modules
        """
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=30)
