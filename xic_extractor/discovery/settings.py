"""Discovery method settings, independent of candidates and peak evaluation."""

from dataclasses import dataclass
from functools import cached_property
from typing import Literal

from xic_extractor.configuration.delta_mass import DeltaMassPatternSettings
from xic_extractor.configuration.mass_recalibration import MassRecalibration
from xic_extractor.configuration.neutral_loss_profile import (
    DEFAULT_NL_MASS_POLICY,
    NeutralLossProfile,
)
from xic_extractor.configuration.specificity import (
    EVIDENCE_METHODS,
    Criterion,
    CriterionTolerances,
    EvidenceProfile,
    PatternCriterion,
    Specificity,
)


@dataclass(frozen=True)
class DiscoverySettings:
    profiles: tuple[EvidenceProfile, ...] = ()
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

    method_options: tuple[tuple[str, float | str], ...] = ()
    nl_activation: str = "any"
    pi_activation: str = "HCD"
    pi_tolerance_ppm: float = 5.0
    pi_min_intensity_ratio: float = 0.05
    nl_combine_mode: str = "union"

    @cached_property
    def by_strategy(self) -> dict[str, tuple[EvidenceProfile, ...]]:
        groups: dict[str, list[EvidenceProfile]] = {}
        for profile in self.profiles:
            groups.setdefault(profile.strategy, []).append(profile)
        return {key: tuple(group) for key, group in groups.items()}

    @property
    def neutral_loss_profiles(self) -> tuple[NeutralLossProfile, ...]:
        """Project only losses for ISTD workbooks and historical export fields."""
        return tuple(
            NeutralLossProfile(p.tag, p.target)
            for p in self.by_strategy.get("neutral_loss", ())
        )

    def option(self, key: str) -> float | str:
        if key in self.__dataclass_fields__:
            return getattr(self, key)
        return dict(self.method_options)[key]

    def parameter(self, key: str) -> float:
        return float(self.option(key))

    @property
    def active_options(self) -> dict[str, float | str]:
        return {
            key: self.option(key)
            for strategy in self.by_strategy
            for key in EVIDENCE_METHODS[strategy].option_keys
        }

    def source(self, profile: EvidenceProfile) -> str:
        option = profile.method.activation_option
        return profile.activation or (
            str(self.option(option)) if option else profile.method.default_source
        )

    @cached_property
    def criterion_tolerances(self) -> CriterionTolerances:
        return tuple(
            (definition.kind, self.parameter(definition.tolerance_option))
            for key in self.by_strategy
            if (definition := EVIDENCE_METHODS[key]).tolerance_option
        )

    @cached_property
    def specificity(self) -> Specificity[Criterion]:
        mode: Literal["all", "any"] = (
            "all" if self.tag_combine_mode == "intersection" else "any"
        )
        groups = []
        for profiles in self.by_strategy.values():
            definition = profiles[0].method
            inner = mode
            if definition.alternatives:
                inner = "any"
            elif definition.combine_option and len(self.by_strategy) > 1:
                inner = (
                    "all"
                    if self.option(definition.combine_option) == "intersection"
                    else "any"
                )
            groups.append(
                Specificity[Criterion](
                    inner, tuple((p.tag, p.criterion) for p in profiles)
                )
            )
        if len(groups) == 1:
            return groups[0]
        return Specificity(mode, groups=tuple(groups))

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


@dataclass(frozen=True)
class IonGroupMethod:
    label: str
    settings: DeltaMassPatternSettings
    ms2: DiscoverySettings | None = None
    mass_recalibration: MassRecalibration = MassRecalibration.NONE
    strategy: str = "delta_mass"

    @property
    def kind(self) -> str:
        return EVIDENCE_METHODS[self.strategy].kind

    @cached_property
    def specificity(self) -> Specificity[Criterion | PatternCriterion]:
        pattern = self.settings.pattern_id
        return Specificity[Criterion | PatternCriterion](
            "all",
            ((pattern, (self.kind, pattern)),),
            (self.ms2.specificity,) if self.ms2 else (),
        )
