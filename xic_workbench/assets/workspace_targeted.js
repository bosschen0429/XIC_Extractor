import { $, api } from "./workspace_ui.js";

export function createTargetedReview(onPosition) {
  let shown = null;
  function clear() {
    shown?.handle.destroy();
    shown = null;
  }
  async function loadTarget(resultId, label) {
    const page = await api("/api/query", {result_id: resultId, target_id: label, offset: 0, limit: 1});
    const detail = await api("/api/detail", {page_id: page.page_id, item_id: page.items[0].id});
    return (await api(`/api/views/${detail.view_id}`)).items[0];
  }
  function show(page, route) {
    const position = shown?.resultId === page.result_id ? shown.position
      : route.get("result") === page.result_id ? {target: route.get("target"), sample: route.get("sample")} : {};
    clear();
    const current = shown = {resultId: page.result_id, position, handle: null};
    current.handle = window.XicInspectorTargeted.mountReview($("targeted-overview"), {
      targets: page.overview.targets,
      istd_pairs: page.overview.istd_pairs,
      samples: page.all_samples,
      left_out_groups: Object.keys(page.overview.other_samples || {}),
    }, {
      position,
      loadTarget: label => loadTarget(page.result_id, label),
      onPosition(next) {
        current.position = next;
        if (shown === current) onPosition();
      },
    });
  }
  return {
    show, clear,
    position: () => shown?.position || {},
    select({target, sample} = {}) {
      if (target) shown?.handle.select(target, sample || null);
    },
  };
}
