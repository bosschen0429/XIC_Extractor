"""Inspector rendering helpers draw saved evidence without inventing claims."""

from __future__ import annotations

import xml.etree.ElementTree as ET

import pytest

from tests.xic_inspector_html_fixtures import (
    _evaluate_report_functions,
    build_origin_curve_payload,
)


@pytest.fixture
def origin_curve_payload() -> dict:
    return build_origin_curve_payload()


def test_support_origin_styles_fixture_curves_in_both_views(
    origin_curve_payload: dict,
) -> None:
    rendered = _evaluate_report_functions(
        origin_curve_payload,
        "return JSON.stringify({plot:plot(items[0],'raw'),"
        "table:cellTable(items[0]),lanes:relationshipLanes(items[0],relationshipModel(items[0]))});",
    )

    chart = ET.fromstring(rendered["plot"])
    plotted = {
        line.attrib["data-curve-ref"]: line
        for line in chart.findall("{http://www.w3.org/2000/svg}polyline")
    }
    assert len(plotted) == 3
    assert plotted["curve-2"].attrib["stroke"] == "var(--curve-empty)"
    assert plotted["curve-2"].attrib["stroke-width"] == "1"
    for i, (origin, dash) in enumerate(
        zip(
            ("detected", "backfilled", "unavailable"),
            ("", "6 4", ""),
            strict=True,
        )
    ):
        line = plotted[f"curve-{i}"]
        assert line.attrib["data-support-origin"] == origin
        assert line.attrib["stroke-dasharray"] == dash
        assert len(line.attrib["points"].split()) == 3
        assert f">Sample {i}<" in rendered["table"]
        assert f'stroke-dasharray="{dash}"' in rendered["table"]
        assert f'data-support-origin="{origin}"' in rendered["lanes"]
        assert f'stroke-dasharray="{dash}"' in rendered["lanes"]


def test_sample_relationships_show_saved_curves_without_pair_claims(
    origin_curve_payload,
):
    rendered = _evaluate_report_functions(
        origin_curve_payload,
        "const panel=sampleRelationshipPanel(items[0]);"
        "const plotted=plot(items[0],'raw');items[0].curves=[];"
        "return JSON.stringify({panel,plot:plotted,"
        "empty:sampleRelationshipPanel(items[0])});",
    )
    assert rendered["panel"].count("data-lane-member=") == 3
    assert rendered["panel"].count('class="lane-raw"') == 3
    assert "配對" not in rendered["panel"]
    assert "此樣本沒有支持曲線" not in rendered["panel"]
    assert rendered["plot"].count("data-curve-ref=") == 3
    assert rendered["empty"] == ""


def test_unrecorded_origins_and_missing_alignment_keep_curves_readable(
    origin_curve_payload,
):
    for row in origin_curve_payload["items"][0]["samples"]:
        row["support_origin"] = {"kind": "unavailable"}
    rendered = _evaluate_report_functions(
        origin_curve_payload,
        "return JSON.stringify({plot:plot(items[0],'raw'),"
        "card:plotCard(items[0]),"
        'field:fieldValue(\'{"gate":"accepted","ratio":0.5}\')});',
    )
    chart = ET.fromstring(rendered["plot"])
    dashes = [
        line.attrib["stroke-dasharray"]
        for line in chart.findall("{http://www.w3.org/2000/svg}polyline")
    ]
    assert dashes == ["1 5", "1 5", ""]
    assert 'id="plot-raw"' in rendered["card"]
    assert "原始 RT · 無對齊座標" in rendered["card"]
    assert "data-time-axis" not in rendered["card"]
    assert "<dt>gate</dt><dd>accepted</dd>" in rendered["field"]
    assert "{" not in rendered["field"]


def test_member_lanes_keep_exact_capture_scope(origin_curve_payload):
    item = origin_curve_payload["items"][0]
    item["relationship_members"] = [
        {
            "subject_id": f"M{i}",
            "sample_id": f"S{i}",
            "sample_label": f"Sample {i}",
        }
        for i in range(3)
    ]
    item["curves"].append({**item["curves"][0], "evidence_ref": "unbound-curve"})
    rendered = _evaluate_report_functions(
        origin_curve_payload,
        "const model=relationshipModel(items[0]);"
        "return JSON.stringify({lanes:relationshipLanes(items[0],model),"
        "refs:model.nodes.find(n=>n.id==='M0').curves.map(c=>c.evidence_ref)});",
    )
    for member in ("M0", "M1", "M2"):
        assert f'data-lane-member="{member}"' in rendered["lanes"]
    assert rendered["refs"] == ["curve-0"]
