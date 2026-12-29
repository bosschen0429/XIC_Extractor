"""Discovery method settings, independent of candidates and peak evaluation."""

from dataclasses import asdict, dataclass, replace
from functools import cached_property
from typing import Any, Literal

from xic_extractor.configuration.ion_group import IonGroupSettings, Quantification
from xic_extractor.configuration.mass_recalibration import MassRecalibration
from xic_extractor.configuration.ms2 import SHARED_MS2_FIELDS
from xic_extractor.configuration.neutral_loss_profile import (
    DEFAULT_NL_MASS_POLICY,
)
from xic_extractor.configuration.specificity import (
    EVIDENCE_METHODS,
    Criterion,
    CriterionTolerances,
    EvidenceProfile,
    IonGroupDefinition,
    MemberEvidence,
    MemberRule,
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
    ion_group: "IonGroupMethod | None" = None
    quantification: Quantification = Quantification()

    @property
    def evidence_rule(
        self,
    ) -> Specificity[Criterion | PatternCriterion] | Specificity[Criterion]:
        return self.ion_group.specificity if self.ion_group else self.specificity

    @property
    def members(self) -> IonGroupDefinition:
        return self.ion_group.members if self.ion_group else IonGroupDefinition()

    @cached_property
    def by_strategy(self) -> dict[str, tuple[EvidenceProfile, ...]]:
        groups: dict[str, list[EvidenceProfile]] = {}
        for profile in self.profiles:
            groups.setdefault(profile.strategy, []).append(profile)
        return {key: tuple(group) for key, group in groups.items()}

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
    strategy: str
    settings: IonGroupSettings
    ms2: DiscoverySettings | None = None
    mass_recalibration: MassRecalibration = MassRecalibration.NONE

    quantification: Quantification = Quantification()
    rt_min: float | None = None
    rt_max: float | None = None

    @cached_property
    def members(self) -> IonGroupDefinition:
        declaration = EVIDENCE_METHODS[self.strategy]
        if declaration.members is not None:
            return declaration.members
        positions = self.settings.positions
        if not positions:
            raise ValueError(f"{self.kind} must declare its ion roles")
        return IonGroupDefinition(
            tuple(p.label for p in positions),
            positions[0].label,
            tuple((p.label, p.ratio_min, p.ratio_max) for p in positions),
        )

    @property
    def revisit_rule(self) -> MemberRule | None:
        return EVIDENCE_METHODS[self.strategy].member_rule

    def supporting_roles(
        self, evidence: tuple[MemberEvidence, ...], *, discovered: bool
    ) -> tuple[str, ...]:
        """Only an explicit evidence rule can confirm a bounded revisit."""
        rule = self.revisit_rule
        if rule is not None:
            supported = rule(evidence)
            if not set(supported) <= {item.label for item in evidence}:
                raise ValueError("Cannot attribute evidence to an unmeasured member")
            return supported
        if not discovered:
            return ()
        return tuple(
            item.label
            for item in evidence
            if self.ms2 is None or self.ms2.specificity.accepts(item.criteria)
        )

    @property
    def discovery_settings(self) -> DiscoverySettings:
        return replace(
            self.ms2 or DiscoverySettings(),
            ion_group=self,
            quantification=self.quantification,
            mass_recalibration=self.mass_recalibration,
            precursor_mz_tolerance_ppm=self.settings.mz_tolerance_ppm,
            rt_min=self.rt_min,
            rt_max=self.rt_max,
        )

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


def describe_specificity(method: DiscoverySettings | IonGroupMethod) -> dict[str, Any]:
    """Freeze the executed tree with effective sources, targets and parameters."""
    if isinstance(method, DiscoverySettings) and method.ion_group:
        method = method.ion_group
    settings = method.ms2 if isinstance(method, IonGroupMethod) else method
    observations = []
    parameters: list[str] = []
    options: dict[str, object] = {}
    if isinstance(method, IonGroupMethod):
        options.update(method.settings.option_values())
        if not method.settings.positions:
            parameters.append("成員 " + ", ".join(method.members.labels))
        for param in EVIDENCE_METHODS[method.strategy].parameters:
            value = method.settings.parameter(param.key)
            parameters.append(f"{method.kind} · {param.label} {value * param.scale:g}")
        parameters.append(
            f"電荷 {', '.join(map(str, method.settings.charges))}"
            f" · m/z 容差 {method.settings.mz_tolerance_ppm:g} ppm"
            f" · 最低共洗脫 {method.settings.min_coelution:g}"
        )
        parameters.extend(
            f"{pos.label} · Δ {pos.delta_da:g} Da"
            f" · 高度比 {pos.ratio_min:g}–{pos.ratio_max:g}"
            for pos in method.settings.positions
        )
        observations.append(
            dict(
                strategy=method.strategy,
                kind=method.kind,
                source="MS1",
                unit=EVIDENCE_METHODS[method.strategy].unit,
                targets=[
                    dict(
                        name=method.settings.pattern_id,
                        value=method.settings.pattern_id,
                    )
                ],
            )
        )
    if settings:
        options.update({key: getattr(settings, key) for key in SHARED_MS2_FIELDS})
        options.update(settings.active_options)
        for strategy, profiles in settings.by_strategy.items():
            definition = profiles[0].method
            for param in definition.parameters:
                label = param.label.removeprefix(definition.kind + " ")
                value = settings.parameter(param.key) * param.scale
                parameters.append(f"{definition.kind} · {label} {value:g}")
            observations.append(
                dict(
                    strategy=strategy,
                    kind=definition.kind,
                    unit=definition.unit,
                    source=settings.source(profiles[0]),
                    targets=[dict(name=p.tag, value=p.target) for p in profiles],
                )
            )

    def expression(rule: Specificity[Criterion | PatternCriterion]) -> str:
        children = [f"{kind} {tag}" for tag, (kind, _) in rule.terms]
        children.extend(expression(group) for group in rule.groups)
        if len(children) == 1:
            return children[0]
        joiner = " AND " if rule.mode == "all" else " OR "
        return "(" + joiner.join(children) + ")"

    rule = method.specificity
    return dict(
        parameters=parameters,
        rule=asdict(rule),
        **(
            {
                "quantification": asdict(method.quantification),
                "members": list(method.members.labels),
            }
            if isinstance(method, IonGroupMethod)
            or method.quantification.member != "reference"
            else {}
        ),
        expression=expression(rule),
        observations=observations,
        options=options,
    )
