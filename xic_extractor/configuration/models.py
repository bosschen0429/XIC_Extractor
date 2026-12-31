from dataclasses import dataclass
from pathlib import Path

from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.configuration.mass_recalibration import MassRecalibration
from xic_extractor.configuration.signal_processing_profile import (
    DEFAULT_SIGNAL_PROCESSING_PROFILE,
)
from xic_extractor.configuration.specificity import Criterion
from xic_extractor.configuration.targeted_identification import TargetIdentification


@dataclass(frozen=True)
class ExtractionConfig:
    data_dir: Path
    dll_dir: Path
    output_dir: Path
    ms2_precursor_tol_da: float
    nl_min_intensity_ratio: float
    execution: ExecutionProfile
    ms1_morphology_smoothing_window_points: int = 15
    count_no_ms2_as_detected: bool = False
    injection_order_source: Path | None = None
    baseline_integration_method: str = "asls"
    target_config_hash: str = ""
    signal_processing_method: str = DEFAULT_SIGNAL_PROCESSING_PROFILE.method
    signal_processing_window_points: int = (
        DEFAULT_SIGNAL_PROCESSING_PROFILE.window_points
    )
    mass_recalibration: MassRecalibration = MassRecalibration.EASY_IC_RESTORE


@dataclass(frozen=True)
class Target:
    label: str
    mz: float
    rt_min: float
    rt_max: float
    ppm_tol: float
    neutral_loss_da: float | None
    nl_ppm_warn: float | None
    nl_ppm_max: float | None
    is_istd: bool
    istd_pair: str
    expected_rt_min: float | None = None
    identification: TargetIdentification | None = None

    @property
    def ms2_criteria(self) -> tuple[Criterion, ...]:
        if self.identification is not None:
            return self.identification.ms2_criteria
        return (self.ms2_criterion,) if self.ms2_criterion is not None else ()

    @property
    def ms2_criterion(self) -> Criterion | None:
        """Standalone NL used for peak ranking."""
        if self.neutral_loss_da is None:
            return None
        return "NL", self.neutral_loss_da

    @property
    def istd_criteria(self) -> tuple[Criterion, ...]:
        """Discovery cannot verify a Delta Mass reference from MS2 tags alone."""
        if self.identification and self.identification.delta_mass:
            return ()
        return self.ms2_criteria

    @property
    def configured_rt_min(self) -> float:
        """The method's RT for this Target, before any sample's drift."""
        if self.expected_rt_min is not None:
            return self.expected_rt_min
        return (self.rt_min + self.rt_max) / 2.0


class ConfigError(Exception):
    """Raised when a configuration document or input value is invalid."""
