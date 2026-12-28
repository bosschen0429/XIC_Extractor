"""Discovery method settings, independent of candidates and peak evaluation."""

from dataclasses import dataclass
from functools import cached_property
from typing import Literal

from xic_extractor.configuration.delta_mass import DeltaMassPatternSettings
from xic_extractor.configuration.mass_recalibration import MassRecalibration
from xic_extractor.configuration.ms2 import (
    Criterion,
    ProductIonProfile,
)
from xic_extractor.configuration.neutral_loss_profile import (
    DEFAULT_NL_MASS_POLICY,
    NeutralLossProfile,
)
from xic_extractor.configuration.specificity import Specificity


@dataclass(frozen=True)
class DiscoverySettings:
    neutral_loss_profiles: tuple[NeutralLossProfile, ...] = ()
    selected_tag_names: tuple[str, ...] = ()
    tag_combine_mode: Literal["single", "union", "intersection"] = "single"
    nl_tolerance_ppm: float = DEFAULT_NL_MASS_POLICY.nl_tolerance_ppm
    precursor_mz_tolerance_ppm: float = (
        DEFAULT_NL_MASS_POLICY.precursor_mz_tolerance_ppm
    )
    product_mz_tolerance_ppm: float = DEFAULT_NL_MASS_POLICY.product_mz_tolerance_ppm
    product_search_ppm: float = DEFAULT_NL_MASS_POLICY.product_search_ppm
    ms2_precursor_tol_da: float = DEFAULT_NL_MASS_POLICY.ms2_precursor_tol_da
    nl_min_intensity_ratio: float = DEFAULT_NL_MASS_POLICY.nl_min_intensity_ratio
    ms1_search_padding_min: float = 0.35
    rt_min: float | None = None
    rt_max: float | None = None
    enable_blank_qualification: bool = False
    blank_library_path: str | None = None
    blank_ppm_tol: float = 10.0
    blank_fold_change_threshold: float = 3.0
    mass_recalibration: MassRecalibration = MassRecalibration.EASY_IC_RESTORE

    product_ion_profiles: tuple[ProductIonProfile, ...] = ()
    nl_activation: str = "any"
    pi_activation: str = "HCD"
    pi_tolerance_ppm: float = 5.0
    pi_min_intensity_ratio: float = 0.05
    nl_combine_mode: str = "union"

    @cached_property
    def specificity(self) -> Specificity[Criterion]:
        """Translate preset conventions once. A PI list is a set of alternatives."""
        mode = "all" if self.tag_combine_mode == "intersection" else "any"
        nl_mode = (
            ("all" if self.nl_combine_mode == "intersection" else "any")
            if self.product_ion_profiles
            else mode
        )
        losses = Specificity[Criterion](
            nl_mode,
            tuple(
                (p.tag, ("NL", float(p.neutral_loss_da)))
                for p in self.neutral_loss_profiles
            ),
        )
        products = Specificity[Criterion](
            "any",
            tuple(
                (p.tag, ("PI", float(p.product_mz))) for p in self.product_ion_profiles
            ),
        )
        if not products.terms:
            return losses
        if not losses.terms:
            return products
        return Specificity(mode, groups=(losses, products))

    @property
    def criteria(self) -> dict[str, Criterion]:
        return dict(self.specificity.leaves)

    def __post_init__(self) -> None:
        if not self.selected_tag_names:
            object.__setattr__(
                self,
                "selected_tag_names",
                tuple(self.criteria),
            )

    @property
    def neutral_loss_by_tag(self) -> dict[str, float]:
        """Each configured tag's loss; event tables store only the tag."""
        return {
            profile.tag: profile.neutral_loss_da
            for profile in self.neutral_loss_profiles
        }


@dataclass(frozen=True)
class DeltaMassDiscoveryStrategy:
    label: str
    settings: DeltaMassPatternSettings
    ms2: DiscoverySettings | None = None
    mass_recalibration: MassRecalibration = MassRecalibration.NONE

    @cached_property
    def specificity(self) -> Specificity[Criterion | tuple[str, str]]:
        pattern = self.settings.pattern_id
        return Specificity[Criterion | tuple[str, str]](
            "all",
            ((pattern, ("Delta Mass", pattern)),),
            (self.ms2.specificity,) if self.ms2 else (),
        )
