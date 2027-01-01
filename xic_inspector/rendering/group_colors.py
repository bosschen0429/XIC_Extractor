"""Fixed sample-group colours shared by every view that shows groups."""

from __future__ import annotations

from collections.abc import Iterable

from xic_extractor.samples.groups import ROLE_GROUPS, sample_group_key

PALETTE_SIZE = 8
GROUP_PALETTE = tuple(f"var(--curve-{slot})" for slot in (1, 4, 3, 2, 8, 7, 5, 6))
"""Palette slots in the order that keeps the first groups of a batch furthest
apart: blue, orange, purple, green, red, teal, rose, slate."""
NEUTRAL_COLORS = {
    **{sample_group_key(role): "var(--group-other)" for role in ROLE_GROUPS.values()},
    "": "var(--group-other)",
    "qc": "var(--group-qc)",
}
"""Role groups mean "no group given": neutral, so palette slots go only to
the groups a user names, the same set on every screen."""


def group_colors(groups: Iterable[str]) -> dict[str, str]:
    """Colour each group of one batch by its place among the batch's groups.

    Groups take palette slots in name order, so the same group set colours the
    same way on every screen whatever the input order, and the first groups of
    a batch never share a hue family.
    """
    displays = list(dict.fromkeys(" ".join(group.split()) for group in groups))
    keys = sorted({sample_group_key(group) for group in displays} - set(NEUTRAL_COLORS))
    palette = {
        key: GROUP_PALETTE[index % PALETTE_SIZE] for index, key in enumerate(keys)
    }
    colors = {}
    for group in displays:
        key = sample_group_key(group)
        colors[group] = NEUTRAL_COLORS.get(key) or palette[key]
    return colors
