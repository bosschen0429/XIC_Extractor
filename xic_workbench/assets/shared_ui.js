(() => {
  const svgNS = 'http://www.w3.org/2000/svg';
  const node = (tag, text, cls) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (cls) element.className = cls;
    return element;
  };
  const svgNode = (tag, attributes = {}, text) => {
    const element = document.createElementNS(svgNS, tag);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
    if (text !== undefined) element.textContent = text;
    return element;
  };

  function placeTooltip(tip, host, near, keep = null, below = false) {
    const width = tip.offsetWidth, height = tip.offsetHeight;
    const box = host?.getBoundingClientRect() ?? {left:0,top:0,right:innerWidth,bottom:innerHeight};
    const area = {left: Math.max(box.left, 0) + 8, right: Math.min(box.right, innerWidth) - 8, top: Math.max(box.top, 0) + 8, bottom: Math.min(box.bottom, innerHeight) - 8};
    const clamp = (value, low, high) => Math.max(low, Math.min(value, high));
    const both = keep ? joinRects(near, keep) : near;
    const beside = (rect, right) => ({left: right ? rect.right + 12 : rect.left - 12 - width, top: clamp(near.top, area.top, area.bottom - height)});
    const stacked = (rect, under) => ({left: clamp(near.left, area.left, area.right - width), top: under ? rect.bottom + 6 : rect.top - 6 - height});
    const sides = [beside(near, true), beside(near, false), beside(both, true), beside(both, false)];
    const stacks = [stacked(both, true), stacked(both, false)];
    const places = below ? [...stacks, ...sides] : [...sides, ...stacks];
    const covers = (at, rect) => at.left < rect.right && at.left + width > rect.left && at.top < rect.bottom && at.top + height > rect.top;
    const best = places.find(at => at.left >= area.left && at.left + width <= area.right && at.top >= area.top && at.top + height <= area.bottom
      && !covers(at, near) && !(keep && covers(at, keep))) ?? places[0];
    tip.style.left = `${clamp(best.left, area.left, area.right - width) - box.left + (host ? host.scrollLeft - host.clientLeft : 0)}px`;
    tip.style.top = `${clamp(best.top, area.top, area.bottom - height) - box.top + (host ? host.scrollTop - host.clientTop : 0)}px`;
  }
  const joinRects = (a, b) => ({left: Math.min(a.left, b.left), right: Math.max(a.right, b.right), top: Math.min(a.top, b.top), bottom: Math.max(a.bottom, b.bottom)});
  function wrapLabel(node, text) {
    node.replaceChildren(...text.split(/(?<=[_\\\/-])/).flatMap(part => [part, document.createElement('wbr')]));
  }
  function distinctLabels(values, limit = 24) {
    const names = [...new Set(values)];
    const parts = names.map(name => name.split(/(?<=[_ .-])/));
    let start = 0, tail = 0;
    if (parts.length > 1) {
      while (parts.every(p => p.length > start + 1 && p[start] === parts[0][start])) start++;
      while (parts.every(p => p.length > start + tail + 1 && p.at(-tail - 1) === parts[0].at(-tail - 1))) tail++;
    }
    const labels = names.map((name, i) => {
      if (name.length <= limit) return name;
      const p = parts[i];
      let text = (start ? '…' : '') + p.slice(start).join('');
      if (tail)
        text = (start ? '…' : '') + p.slice(start, -tail).join('').replace(/[_ .-]$/, '') + '…';
      const chars = [...text];
      return chars.length > limit ? chars.slice(0, 5).join('') + '…' + chars.slice(6 - limit).join('') : text;
    });
    const unique = new Set(labels).size === names.length;
    return new Map(names.map((name, i) => [name, unique ? labels[i] : name]));
  }

  window.XicUI = Object.freeze({node, svgNode, distinctLabels, wrapLabel, placeTooltip, joinRects});
})();
