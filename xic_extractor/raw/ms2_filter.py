"""Read activation and the acquired mass interval from the vendor scan filter."""

from typing import Any

_ACTIVATION = {
    "CollisionInducedDissociation": "CID",
    "HigherEnergyCollisionalDissociation": "HCD",
}


def ms2_filter_fields(scan_filter: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if hasattr(scan_filter, "GetActivation"):
        name = str(scan_filter.GetActivation(0))
        fields["activation"] = _ACTIVATION.get(name, name)
    if getattr(scan_filter, "MassRangeCount", 0) == 1:
        interval = scan_filter.GetMassRange(0)
        fields.update(low_mass=float(interval.Low), high_mass=float(interval.High))
    return fields
