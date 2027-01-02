from __future__ import annotations

from importlib.resources import files

_ASSETS = files("xic_inspector.rendering").joinpath("assets")
_SHARED = files("xic_workbench").joinpath("assets")
INSPECTOR_CSS = "\n".join(
    path.read_text(encoding="utf-8")
    for path in (_SHARED.joinpath("tokens.css"), _ASSETS.joinpath("inspector.css"))
)
INSPECTOR_JS = (
    _SHARED.joinpath("shared_ui.js").read_text(encoding="utf-8")
    + "\n"
    + "\n".join(
        _ASSETS.joinpath(name).read_text(encoding="utf-8")
        for name in (
            "number_format.js",
            "ion_group.js",
            "inspector_targeted.js",
            "inspector.js",
        )
    )
)


def build_peak_comparison_payload() -> dict:
    """Measured peaks with unequal heights, tails and RT grids."""
    curves = []
    for sid, raw, intensity in (
        (
            "A",
            [4, 4.5, 4.8, 5, 5.2, 5.7, 6],
            [10, 15, 60, 100, 65, 20, 10],
        ),
        (
            "B",
            [6, 6.5, 6.8, 7, 7.4, 8, 8.4],
            [30, 35, 95, 200, 110, 50, 30],
        ),
    ):
        curves.append(
            {
                "sample_id": sid,
                "raw_rts": raw,
                "raw_intensities": intensity,
                "processed_curves": [
                    {
                        "kind": "smoothed",
                        "rts": raw,
                        "intensities": intensity,
                    }
                ],
                "apex_rt": raw[3],
                "bound_left_rt": raw[1],
                "bound_right_rt": raw[5],
            }
        )
    return {
        "summary": {"sample_rt_calibration": {"schema": "sample_rt_calibration"}},
        "samples": [{"id": sid, "label": sid} for sid in ("A", "B")],
        "items": [
            {
                "id": "feature",
                "kind": "group",
                "title": "Peak comparison",
                "samples": [
                    {"sample_id": "A", "quantitative_value": 123},
                    {"sample_id": "B", "quantitative_value": 456},
                ],
                "curves": curves,
                "review_rt_window": [4, 8.4],
            }
        ],
    }


def build_origin_curve_payload() -> dict:
    kinds = ["detected", "backfilled", "unavailable"]
    samples = [{"id": f"S{i}", "label": f"Sample {i}"} for i in range(3)]
    rows = [
        {
            "sample_id": f"S{i}",
            "quantitative_value": 100 + i if i < 2 else None,
            "support_origin": {"kind": kind, "capture_refs": [f"curve-{i}"]},
        }
        for i, kind in enumerate(kinds)
    ]
    curves = [
        {
            "sample_id": f"S{i}",
            "evidence_ref": f"curve-{i}",
            "raw_rts": [1.0, 1.1, 1.2],
            "raw_intensities": [0.0, 10.0 + i, 0.0],
            "apex_rt": 1.1,
            "processed_curves": [
                {"kind": "smoothed", "intensities": [0.0, 8.0 + i, 0.0]}
            ],
        }
        for i in range(3)
    ]
    return {
        "samples": samples,
        "items": [{"id": "group", "kind": "group", "samples": rows, "curves": curves}],
    }
