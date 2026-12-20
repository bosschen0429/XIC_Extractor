"""Painted contrast and element position, as the person at the screen meets them."""

from __future__ import annotations

CONTRAST = """node => {
    const context = document.createElement('canvas').getContext('2d',
        {willReadFrequently: true});
    const rgba = color => {
        context.clearRect(0, 0, 1, 1);
        context.fillStyle = color;
        context.fillRect(0, 0, 1, 1);
        const [r, g, b, a] = context.getImageData(0, 0, 1, 1).data;
        return [r, g, b, a / 255];
    };
    const over = (top, under) => top.slice(0, 3)
        .map((value, i) => value * top[3] + under[i] * (1 - top[3]));
    const layers = [];
    for (let at = node; at; at = at.parentElement) {
        const layer = rgba(getComputedStyle(at).backgroundColor);
        if (layer[3]) layers.push(layer);
        if (layer[3] === 1) break;
    }
    const ground = layers.reverse().reduce((under, top) => over(top, under),
        [255, 255, 255]);
    const style = getComputedStyle(node);
    const ink = over(rgba(node instanceof SVGElement ? style.fill : style.color),
        ground);
    const light = color => color.map(value => value / 255)
        .map(v => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
        .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
    const [high, low] = [light(ink), light(ground)].sort((a, b) => b - a);
    return (high + 0.05) / (low + 0.05);
}"""


def contrast(locator) -> float:
    """WCAG ratio of the text against every background painted beneath it."""
    return locator.evaluate(CONTRAST)


def settle(page) -> None:
    """Wait for transitions and the next painted frame."""
    page.evaluate("""async () => {
        await Promise.all(document.getAnimations()
            .filter(a => a.effect.getTiming().iterations !== Infinity)
            .map(a => a.finished.catch(() => {})));
        await new Promise(resolve =>
            requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }""")


def watch_position(page, selector: str) -> None:
    """Record each distinct top the element paints at from now on."""
    page.evaluate(
        """selector => {
            const tops = window.watchedTops = [];
            const token = window.watchedToken = {};
            const sample = () => {
                if (window.watchedToken !== token) return;
                const node = document.querySelector(selector);
                const top = node?.checkVisibility()
                    ? Math.round(node.getBoundingClientRect().top + scrollY) : null;
                if (tops.at(-1) !== top) tops.push(top);
                requestAnimationFrame(sample);
            };
            sample();
        }""",
        selector,
    )


def watched_positions(page) -> list[int | None]:
    """Every distinct top since ``watch_position``; None while it was not shown."""
    settle(page)
    return page.evaluate("window.watchedTops")


def overlap(first, second) -> float:
    """Area in px² that two painted boxes share."""
    a, b = first.bounding_box(), second.bounding_box()
    width = min(a["x"] + a["width"], b["x"] + b["width"]) - max(a["x"], b["x"])
    height = min(a["y"] + a["height"], b["y"] + b["height"]) - max(a["y"], b["y"])
    return max(0.0, width) * max(0.0, height)


def drag_across(page, chart, start: float, end: float) -> None:
    """Drag over part of a chart's width, as the reader selects a range."""
    chart.scroll_into_view_if_needed()
    box = chart.bounding_box()
    middle = box["y"] + box["height"] / 2
    page.mouse.move(box["x"] + box["width"] * start, middle)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * end, middle, steps=4)
    page.mouse.up()
