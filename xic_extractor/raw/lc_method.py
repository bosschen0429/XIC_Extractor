"""Nominal analytical pump schedules recorded in the RAW instrument method."""

import math
import re
from dataclasses import dataclass

Schedule = tuple[tuple[float, float], ...]
_PUMPS = ("PumpModule.Pump.", "PumpModule.NC_Pump.")
_FLOW_UNITS = {"ml": 1000, "µl": 1, "μl": 1, "ul": 1, "nl": 0.001}


@dataclass(frozen=True)
class LCMethod:
    duration_min: float
    gradient: Schedule
    flow_ul_min: Schedule

    @property
    def missing(self) -> str:
        if not self.gradient:
            return "讀不到完整的 %B 梯度"
        if not self.flow_ul_min:
            return "讀不到完整的流速設定"
        if not self.duration_min:
            return "讀不到採集時長"
        return ""


def _schedule(points: list[tuple[float, float]], *, flow: bool) -> Schedule:
    if (
        not points
        or points[0][0] != 0
        or any(
            not math.isfinite(t)
            or not math.isfinite(v)
            or (i and t <= points[i - 1][0])
            for i, (t, v) in enumerate(points)
        )
    ):
        return ()
    if flow and all(v == points[0][1] for _, v in points):
        return (points[0],)
    return tuple(points)


def read_lc_method(lines: list[str], bounds: tuple[float, float]) -> LCMethod:
    """Keep the time of each programmed change, ignoring the nano loading pump."""
    duration = round(bounds[1] - bounds[0], 1)
    gradient: list[tuple[float, float]] = []
    flow: list[tuple[float, float]] = []
    pump = None
    minute = None
    for raw in lines:
        line = raw.strip()
        if match := re.fullmatch(r"(\d+(?:\.\d+)?) \[min\](?: .*)?", line):
            minute = float(match[1])
        elif line.startswith(_PUMPS):
            prefix, key = line.split(".", 2)[1:]
            if pump and pump != prefix:
                return LCMethod(duration, (), ())
            pump = prefix
            if key.startswith("Curve:") and key.split(":")[1].strip() != "5":
                return LCMethod(duration, (), ())
            if minute is None:
                continue
            if key.startswith("%B.Value:"):
                match = re.fullmatch(r"%B\.Value:\s*(\d+(?:\.\d+)?) \[%\]", key)
                if not match or float(match[1]) > 100:
                    return LCMethod(duration, (), ())
                gradient.append((minute, float(match[1])))
            elif key.startswith("Flow.Nominal:"):
                match = re.fullmatch(
                    r"Flow\.Nominal:\s*(\d+(?:\.\d+)?) \[(.+)/min\]", key
                )
                unit = _FLOW_UNITS.get(match[2].lower()) if match else None
                value = round(float(match[1]) * unit, 9) if match and unit else math.nan
                flow.append((minute, value))
    return LCMethod(
        duration, _schedule(gradient, flow=False), _schedule(flow, flow=True)
    )
