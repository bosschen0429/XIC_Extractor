(() => {
  let nextInstance = 0;
  const mounted = new WeakMap();
  const display = {signal: 'smoothed'};
  const displayViews = new Set();
  const blankReasons = Object.freeze({not_searched: '未搜尋', searched_no_observation: '無可用 MS1 峰', unresolved: '跨列競用', held_by_other_row: '與鄰列共峰', not_quantifiable: '不足以定量', unavailable: '無法評估'});
  const signalSwitchMarkup = `<div class="signal-switch" role="group" aria-label="曲線訊號（套用所有項目）" title="套用到所有項目與檢視" hidden><div class="axis-switch"><button type="button" data-signal="raw">原始</button><button type="button" data-signal="smoothed">平滑</button></div></div>`;
  const detailMarkup = `
<main class="panel detail-panel" id="detail-panel"><div id="workspace-content"></div></main>
`;
  const dialogMarkup = `
<dialog id="zoom-dialog"><div class="dialog-header"><h3 id="zoom-title">放大檢視</h3><button type="button" id="zoom-close" aria-label="關閉放大圖">×</button></div><div class="svg-container zoom-container" id="zoom-container"></div></dialog>
`;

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
  const pointRect = (x, y, reach = 0) => ({left: x - reach, right: x + reach, top: y - reach, bottom: y + reach});
  function chartRect(svg, x, y, reach = 0) {
    const at = new DOMPoint(x, y).matrixTransform(svg.getScreenCTM());
    return pointRect(at.x, at.y, reach);
  }
  function listenEscape(root, dismiss) {
    const listener = event => {
      if (event.key !== 'Escape' || event.defaultPrevented || !root.checkVisibility() || document.querySelector(':popover-open')) return;
      const dialog = document.querySelector('dialog[open]');
      if (dialog && !dialog.contains(root)) return;
      if (event.target.type === 'search' && event.target.value) return;
      if (dismiss()) event.preventDefault();
    };
    document.addEventListener('keydown', listener);
    return () => document.removeEventListener('keydown', listener);
  }
  const reading = Object.freeze({placeTooltip, joinRects, pointRect, chartRect, listenEscape});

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

  function mount(container, data, options = {}) {
  const mode = options.mode;
  if (!['result', 'curves'].includes(mode)) throw new TypeError('Unknown Inspector mode');
  mounted.get(container)?.destroy();
  const root = document.createElement('div');
  root.className = 'xic-inspector';
  root.dataset.mode = mode;
  const instanceId = `xic-inspector-${++nextInstance}-`;
  const onRequestCurves = typeof options.onRequestCurves === 'function' ? options.onRequestCurves : null;
  const requestableSamples = new Set(onRequestCurves ? options.requestableSampleIds || [] : []);
  const missingCurveLabels = options.missingCurveLabels || {};
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const $ = id => root.querySelector(`[data-inspector-id="${id}"]`);
  let destroyed = false;
  const cleanups = [];
  let groupView = null;
  cleanups.push(() => groupView?.destroy());
  const instance = {element: root, destroy() {
    if (destroyed) return;
    destroyed = true;
    cleanups.forEach(cleanup => cleanup());
    root.querySelectorAll('dialog[open]').forEach(dialog => dialog.close());
    root.remove();
    if (mounted.get(container) === instance) mounted.delete(container);
  }};
  function setHTML(element, content) {
    element.innerHTML = String(content)
      .replace(/(^|\s)id="([^"]+)"/g, (_, space, id) => `${space}data-inspector-id="${id}" id="${instanceId}${id}"`)
      .replace(/(^|\s)(for|aria-labelledby)="([^"]+)"/g, (_, space, name, id) => `${space}${name}="${instanceId}${id}"`)
      .replace(/url\(#([^)]+)\)/g, (_, id) => `url(#${instanceId}${id})`);
  }
  container.append(root);
  mounted.set(container, instance);

  setHTML(root, detailMarkup + dialogMarkup);
  const items=Array.isArray(data.items)?data.items:[], samples=Array.isArray(data.samples)?data.samples:[];
  const matrixReview=options.sampleDetails&&items.some(item=>item.group_counts);
  const originLabels=matrixReview
    ? {detected:'直接偵測',backfilled:'MS1 回填',unavailable:'來源未記錄'}
    : {detected:'符合方法',backfilled:'只量到峰',unavailable:'來源未記錄'};
  const catalog=Array.isArray(options.samples)?options.samples:samples;
  const sampleById=new Map([...samples,...catalog].map(s=>[s.id,s]));
  const rowNames=distinctLabels(catalog.map(s=>s.label||s.id));
  const sampleColors=new Map(catalog.map((s,index)=>[s.id,index]));
  const colors=Array.from({length:8},(_,index)=>`var(--curve-${index+1})`);
  const has=(o,k)=>Object.prototype.hasOwnProperty.call(o||{},k);
  const finite=v=>typeof v==='number'&&Number.isFinite(v), fixed=(v,d)=>finite(v)?v.toFixed(d):'未提供';
  const mz=v=>fixed(v,4), rt=v=>fixed(v,2), drt=v=>fixed(v,3);
  const rtMin=v=>finite(v)?`${rt(v)} min`:'未提供', drtMin=v=>finite(v)?`${drt(v)} min`:'未提供';
  const num=v=>finite(v)?v.toLocaleString('en-US',{maximumFractionDigits:3}):'未提供';
  const sample=id=>sampleById.get(id), sampleName=id=>sample(id)?.label||id||'未記錄樣本名稱';
  const byGroup=catalog.some(s=>String(s.group_color||'').startsWith('var(--curve-'));
  const oneColor=!byGroup&&catalog.length>colors.length;
  const color=id=>(byGroup&&sample(id)?.group_color)||colors[oneColor?0:(sampleColors.get(id)??0)%colors.length];
  const groupDot=group=>{const fill=byGroup&&sample(group.rows[0]?.id)?.group_color;return fill?`<span class="sample-dot" style="background:${esc(fill)}" aria-hidden="true"></span>`:'';};
  const itemRows=item=>Array.isArray(item.samples)?item.samples:[];
  const witnesses=item=>Array.isArray(item.witnesses)?item.witnesses:(Array.isArray(item.candidates)?item.candidates:[]);
  const candidateId=w=>w?.candidate_id||w?.id||'', witnessSample=w=>w?.sample_key||w?.sample_id||'';
  const itemTitle=item=>item.title||'已記錄的結果';
  function zoomSubject(item){
    const title=itemTitle(item),mz=/m\/z/.test(title)||!finite(item.precursor_mz)?[]:[`m/z ${item.precursor_mz.toFixed(4)}`];
    const named=item.kind==='target'||!mz.length;
    return [...(named?[title]:[]),...mz,...(finite(item.rt_apex_min)?[`RT ${item.rt_apex_min.toFixed(2)} min`]:[])].join(' · ');
  }
  const state={id:items[0]?.id,plotted:new Set(samples.map(s=>s.id))};
  const curveUi={model:null,query:'',pinned:null,hidden:new Set(),groupOf:new Map(),hover:null,reading:null,observer:null};
  const shown=id=>state.plotted.has(id)&&!curveUi.hidden.has(curveUi.groupOf.get(id));
  cleanups.push(()=>curveUi.observer?.disconnect());
  let dialogOpener=null;

  const ruleTerms=rule=>[...rule.terms,...rule.groups.flatMap(ruleTerms)];
  const conditions=[...new Map((data.summary?.specificity||[]).flatMap(method=>ruleTerms(method.rule))
    .map(([name,[kind,value]])=>[`${kind} ${value}`,{name:`${kind} ${name.replaceAll('_',' ')}`,kind,value}])).values()];
  const matchesOf=(row,condition)=>(row.ms2_matches||[]).filter(m=>m.kind===condition.kind&&Math.abs(m.target-condition.value)<1e-6);
  const strongest=matches=>[...Map.groupBy(matches,m=>m.activation||'未標記')].sort(([a],[b])=>a.localeCompare(b))
    .map(([source,hits])=>`${source} #${hits.reduce((best,hit)=>(hit.relative_intensity??0)>(best.relative_intensity??0)?hit:best).scan}`);
  const sourceText=({mz:ion,loss,isotope})=>`m/z ${mz(ion)}${isotope?'（¹³C 同位素）':' '}失去 ${loss}`;
  const ms2Lines=row=>conditions.flatMap(condition=>{
    const matches=matchesOf(row,condition),own=matches.filter(m=>!m.source),foreign=matches.filter(m=>m.source);
    return [
      ...(own.length?[[condition.name,...strongest(own)].join(' · ')]:[]),
      ...[...Map.groupBy(foreign,m=>`${m.source.loss} ${m.source.mz.toFixed(2)}`).values()]
        .map(hits=>`${[condition.name,...strongest(hits)].join(' · ')}，碎片來自 ${sourceText(hits[0].source)}`),
    ];
  });
  function foreignFragments(item){
    const products=itemRows(item).flatMap(row=>row.ms2_matches||[]).filter(m=>m.kind==='PI'),foreign=products.filter(m=>m.source);
    if(!foreign.length)return null;
    const sources=[...Map.groupBy(foreign,m=>`${m.source.loss} ${m.source.mz.toFixed(2)}`).values()].sort((a,b)=>b.length-a.length);
    const [main]=sources;
    return `${foreign.length}/${products.length} 個 PI 碎片來自 ${sourceText(main[0].source)}${sources.length>1?' 等離子':''}`;
  }
  const evidenceLanes=item=>conditions.length<2?[]:conditions.filter(condition=>itemRows(item).some(row=>matchesOf(row,condition).length));
  function originLabel(origin){
    return originLabels[originClass(origin)];
  }
  function originClass(origin){return ['detected','backfilled'].includes(origin?.kind)?origin.kind:'unavailable';}
  function curveOrigin(item,sampleId){return itemRows(item).find(row=>row.sample_id===sampleId)?.support_origin||{kind:'unavailable'};}
  function originDash(origin){return {detected:'',backfilled:'6 4',unavailable:'1 5'}[originClass(origin)];}
  const competitionMark='<svg class="competition-mark" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 11.5V1.2"/><path d="M2.5 1.2h7L7.7 3.8l1.8 2.6h-7z"/></svg>';
  const competition=row=>Array.isArray(row?.competition)?row.competition:[];
  const originsRecorded=item=>itemRows(item).some(r=>originClass(r.support_origin)!=='unavailable');
  function curveDash(item,origin){return originsRecorded(item)||itemRows(item).some(r=>has(r,'quantitative_value'))?originDash(origin):'';}
  function channelRoles(item,sid){const ws=witnesses(item).filter(w=>witnessSample(w)===sid),roles=ws.map(w=>w.role);return ws.length>1&&roles.every(Boolean)&&new Set(roles).size===roles.length?roles:null;}
  const channelDashes=['','7 4','2 3','10 3 2 3','1 4'];
  function channelStyles(item){
    const roles=[];itemRows(item).forEach(r=>(channelRoles(item,r.sample_id)||[]).forEach(role=>{if(!roles.includes(role))roles.push(role);}));
    return new Map(roles.map((role,i)=>[role,channelDashes[i%channelDashes.length]]));
  }
  function lineDash(item){
    const styles=originsRecorded(item)?new Map():channelStyles(item),roleOf=new Map(witnesses(item).map(w=>[candidateId(w),w.role]));
    return (curve,origin)=>emptySample(item,curve.sample_id)?'':styles.get(roleOf.get(curve.candidate_id))??curveDash(item,origin);
  }
  const emptySample=(item,sid)=>itemRows(item).some(r=>r.sample_id===sid&&has(r,'quantitative_value')&&r.quantitative_value===null);
  const curveColor=(item,sid)=>emptySample(item,sid)?'var(--curve-empty)':color(sid);
  function curveLegend(item){
    const m=item.trajectory,c=item.group_counts,track=hasTrajectory(item);
    const kinds=new Set(trajectoryPoints(item).map(p=>originClass(curveOrigin(item,p.sample_key))));
    const key=(text,{point='',dash=null,width=2,stroke='currentColor',tone='',title=''}={})=>`<span${tone?` class="${tone}"`:''}${title?` title="${title}"`:''}>${point||dash!==null?`<svg class="legend-key" viewBox="0 0 ${dash===null?12:36} 10" style="width:${dash===null?12:36}px" aria-hidden="true">${point}${dash===null?'':`<line x1="${point?13:0}" x2="36" y1="5" y2="5" stroke="${stroke}" stroke-width="${width}" stroke-dasharray="${dash}"/>`}</svg>`:''}${esc(text)}</span>`;
    const dot=kind=>track&&kinds.has(kind)?`<circle cx="5" cy="5" r="3.6" ${trajectoryMark(kind,'var(--muted)')}/>`:'';
    const label=(count,text)=>!c?text:matrixReview?`${text} ${count}`:`${count} 針${text}`;
    const parts=[];
    if(c?c.detect:kinds.has('detected'))parts.push(key(label(c?.detect,originLabels.detected),{point:dot('detected'),dash:''}));
    if(c?c.backfill:kinds.has('backfilled'))parts.push(key(label(c?.backfill,originLabels.backfilled),{point:dot('backfilled'),dash:'6 4',title:'這一針沒有自己的方法證據，面積取自同一位置的 MS1 峰'}));
    const measured=quantified(item);
    if((item.curves||[]).some(curve=>isCompanion(curve,measured)))parts.push(key('伴隨離子',{dash:'',width:1,stroke:'var(--subtle)'}));
    if(c?.empty)parts.push(key(label(c.empty,'空值'),{dash:'',width:1,stroke:'var(--curve-empty)'}));
    if(kinds.has('unavailable'))parts.push(key(originLabels.unavailable,{point:dot('unavailable'),dash:'1 5'}));
    if(c?.missing)parts.push(key(label(c.missing,'無單一結果')));
    if(track&&m.far.length)parts.push(key(`離前後針 > ${num(m.threshold_min)} min`,{point:'<circle cx="5" cy="5" r="4.4" fill="none" stroke="var(--warn)" stroke-width="1.3"/>'}));
    const contested=(item.samples||[]).filter(row=>competition(row).length).length;
    if(contested)parts.push(`<span class="legend-warn">${competitionMark}${contested} 針配對有其他可能</span>`);
    const foreign=foreignFragments(item);
    if(foreign)parts.push(key(foreign,track&&evidenceLanes(item).length?{point:evidenceMark(5,5,8,true),tone:'legend-warn'}:{tone:'legend-warn'}));
    return parts.length?`<p class="summary-line curve-legend">${parts.join('')}</p>`:'';
  }
  const areaText=row=>!has(row,'quantitative_value')?'<span class="area-missing">—</span>':row.quantitative_value===null?`<span class="area-empty">${esc(blankReasons[row.blank_reason]||'空值')}</span>`:row.quantitative_value===0?'0':finite(row.quantitative_value)?scientific(row.quantitative_value):esc(row.quantitative_value);
  const injectionOrders=data.summary?.injection_order||{};
  function centerSource(curve){
    if(finite(curve.quality_flags?.group_apex_rt))return 'group';
    if(finite(curve.apex_rt))return 'apex';
    if(finite(curve.bound_left_rt)&&finite(curve.bound_right_rt)&&curve.bound_right_rt>curve.bound_left_rt)return 'bounds';
    const read=curve.quality_flags?.acquired_at_group_position?curve.provenance?.rt_window:null;
    return Array.isArray(read)&&finite(read[0])&&finite(read[1])?'read':null;
  }
  function curveCenter(curve){
    if(finite(curve.quality_flags?.group_apex_rt))return curve.quality_flags.group_apex_rt;
    const source=centerSource(curve),read=curve.provenance?.rt_window;
    return source==='apex'?curve.apex_rt:source==='bounds'?(curve.bound_left_rt+curve.bound_right_rt)/2:source==='read'?(read[0]+read[1])/2:null;
  }
  function centerNote(curve){
    const source=centerSource(curve);
    return source==='bounds'?'峰界中點置中':source==='read'?`以讀取位置 ${drt(curveCenter(curve))} min 置中`:'';
  }
  function curveTime(curve,axis,name){
    const value=curve[name];
    if(axis!=='centered')return value;
    const center=curveCenter(curve);
    return finite(value)&&finite(center)?(value-center)*60:null;
  }
  function seriesList(curve,axis,signal=display.signal){
    const center=axis==='centered'?curveCenter(curve):null;
    if(axis==='centered'&&!finite(center))return [];
    const project=values=>axis==='centered'?values?.map(v=>finite(v)?(v-center)*60:null):values;
    const rts=project(curve.raw_rts);
    const raw=rts?.length&&curve.raw_intensities?.length?{kind:'raw',rts,intensities:curve.raw_intensities}:null;
    if(signal==='raw')return raw?[raw]:[];
    const found=(curve.processed_curves||[]).find(s=>s.kind===signal);
    if(!found)return [];
    const processedRts=project(found.rts||curve.raw_rts);
    const processed=processedRts?.length&&found.intensities?.length?{...found,rts:processedRts}:null;
    return processed?[processed]:[];
  }
  function curvesForPlot(item){
    return (item.curves||[]).filter(c=>shown(c.sample_id));
  }
  const drawnSeries=(item,axis,signal)=>curvesForPlot(item).flatMap(curve=>seriesList(curve,axis,signal).map(series=>({curve,series})));
  const acquiredPoints=({rts,intensities})=>rts.map((rt,i)=>({rt,intensity:intensities[i]})).filter(({rt,intensity})=>finite(rt)&&finite(intensity));

  const cellExplain=(notes,risks)=>notes.length||risks.length?`<div class="cell-explain" title="${esc([...notes,...risks].join('；'))}">${notes.length?`<span class="cell-note">${esc(notes.join('；'))}</span>`:''}${risks.length?`<span class="cell-risk">${esc(risks.join('；'))}</span>`:''}</div>`:'';
  function curveAcquisitionLabel(curve){
    const member=curve.quality_flags;
    if(member?.ion_member)return [member.ion_member,"m/z "+member.ion_mz.toFixed(5),member.quantifier?"定量":"",member.direct_support?"直接證據":""].filter(Boolean).join(" · ");
    if(curve.quality_flags?.acquired_at_group_position)return '空值樣本的檢閱曲線';
    if(curve.quality_flags?.new_diagnostic_extraction)return '依樣本峰頂擷取';
    return curve.stage_label||'來源保存曲線';
  }
  function curveSampleModel(item){
    if(curveUi.model?.item===item)return curveUi.model;
    const bySample=new Map(), scope=options.sampleIds?new Set(options.sampleIds):null;
    for(const curve of item.curves||[]){
      if(!seriesList(curve,'raw','raw').length&&!seriesList(curve,'raw','smoothed').length)continue;
      if(!bySample.has(curve.sample_id))bySample.set(curve.sample_id,[]);
      bySample.get(curve.sample_id).push(curve);
    }
    const dash=lineDash(item),groups=new Map(),results=new Map(itemRows(item).map(r=>[r.sample_id,r]));
    const pointed=new Set(trajectoryPoints(item).map(p=>p.sample_key));
    const rows=catalog.filter(s=>!scope||scope.has(s.id)).map(s=>{
      const curves=bySample.get(s.id)||[], first=curves[0];
      return {id:s.id,name:sampleName(s.id),order:injectionOrders[sampleName(s.id)]??trajectoryPoints(item).find(p=>p.sample_key===s.id)?.injection_order,group:s.group||'樣本',curves,result:results.get(s.id)||{},
        dash:first?dash(first,curveOrigin(item,s.id)):'',available:curves.length>0,plotted:curves.length>0||pointed.has(s.id),requestable:!curves.length&&requestableSamples.has(s.id)};
    }).filter(row=>row.available||row.requestable||results.has(row.id));
    for(const row of rows){
      if(!groups.has(row.group))groups.set(row.group,[]);
      groups.get(row.group).push(row);
    }
    state.plotted=new Set(rows.filter(row=>row.plotted).map(row=>row.id));
    curveUi.model={item,rows,groups:[...groups].map(([name,rows])=>({name,rows:[...rows.filter(row=>row.available),...rows.filter(row=>!row.available)],plotted:rows.filter(row=>row.plotted)}))};
    curveUi.groupOf=new Map(rows.map(row=>[row.id,row.group]));
    curveUi.pinned=null;curveUi.hover=null;
    return curveUi.model;
  }
  function curveNote(row){
    if(row.requestable)return '讀 RAW';
    if(!row.available)return missingCurveLabels[row.id]||'無曲線';
    const members=row.curves.map(c=>c.quality_flags).filter(m=>m?.ion_member);
    if(members.length){
      const selected=members.find(m=>m.quantifier);
      const note=selected?'定量 '+selected.ion_member:members.map(m=>m.ion_member).join(' / ');
      const missing=members[0].missing_members;
      return missing?.length?note+' · 缺少 '+missing.join(' / '):note;
    }
    return [...new Set(row.curves.filter(c=>c.quality_flags?.acquired_at_group_position||c.quality_flags?.new_diagnostic_extraction).map(curveAcquisitionLabel))].join(' / ');
  }
  function sharedNote(model){
    const notes=new Set(model.rows.map(curveNote));
    return model.rows.length>1&&notes.size===1&&model.rows.every(row=>row.available)?[...notes][0]:'';
  }
  function textWidth(size="--caption-size"){
    const context=document.createElement('canvas').getContext('2d');
    const style=getComputedStyle(root);
    const pixels=parseFloat(style.getPropertyValue(size))*16;
    context.font=`${pixels}px ${style.fontFamily}`;
    return text=>text?context.measureText(text).width:0;
  }
  function sampleColumnWidth(model){
    const detailed=options.sampleDetails;
    const width=textWidth(detailed?'--body-size':'--caption-size'),shared=sharedNote(model);
    const row=entry=>{
      const name=width(rowNames.get(entry.name)||entry.name),flag=competition(entry.result).length?22:0;
      if(detailed)return name+flag;
      const note=shared?'':curveNote(entry),risks=(entry.result.risk_labels||[]).join('；');
      return Math.min(name,340)+flag+(risks?10+Math.min(width(risks),160):0)+(note?10+width(note):0);
    };
    return Math.max(0,...model.rows.map(row))/16+(detailed?3:8);
  }
  function curveSampleTable(model){
    const query=curveUi.query.trim().toLocaleLowerCase(),item=model.item,grouped=model.groups.length>1,shared=sharedNote(model);
    const shown=model.groups.map(group=>({group,rows:group.name.toLocaleLowerCase().includes(query)
      ? group.rows : group.rows.filter(row=>row.name.toLocaleLowerCase().includes(query))})).filter(entry=>entry.rows.length);
    if(!shown.length)return '<p class="curve-list-empty">沒有符合的樣本</p>';
    const detailed=options.sampleDetails;
    const peaks=new Map(item.trajectory?.points?.map(p=>[p.sample_key,p.apex_rt_min]));
    const columns=detailed?1:Math.min(6,Math.max(1,Math.ceil(shown.reduce((count,entry)=>count+entry.rows.length,0)/4)));
    const labels=first=>`<tr${first?'':' aria-hidden="true"'}><th>樣本</th>${detailed?'<th class="num">峰頂 RT (min)</th>':''}<th class="num">${shared?`${esc(shared)} `:''}面積</th></tr>`;
    const ordered=rows=>[...rows].sort((a,b)=>(finite(a.order)?a.order:Infinity)-(finite(b.order)?b.order:Infinity));
    const body=shown.map(({group,rows})=>{
      const heading=grouped?`<tr class="curve-group-row"><th scope="rowgroup" colspan="${detailed?3:2}"><label class="curve-group-toggle"><input type="checkbox" data-curve-group="${esc(group.name)}" aria-label="顯示 ${esc(group.name)} 整組" ${curveUi.hidden.has(group.name)?'':'checked'} ${group.plotted.length?'':'disabled'}>${groupDot(group)}<span class="curve-group-name">${esc(group.name)}</span></label></th></tr>`:'';
      return `<tbody class="curve-sample-group">${heading}${[...ordered(rows.filter(row=>row.available)),...ordered(rows.filter(row=>!row.available))].map(row=>{
        const result=row.result,valued=has(result,'quantitative_value')&&result.quantitative_value!==null,contested=competition(result);
        const risks=result.risk_labels||[];
        const apex=peaks.get(row.id);
        const kind=valued?originClass(result.support_origin):result.blank_reason;
        const status=valued?esc(originLabels[kind])
          :matrixReview&&!has(result,'quantitative_value')?'無單一結果':areaText(result);
        const implicit=matrixReview&&valued&&kind==='detected'&&row.available&&!row.dash;
        const rt=detailed?`<td class="curve-rt">${finite(apex)?apex.toFixed(2):'—'}</td>`:'';
        const source=detailed?`<span class="curve-status" data-status="${esc(kind)}">${implicit?`<span class="sr-only">${status}</span>`:status}</span>`
          :valued?`<span class="sr-only">${status}</span>`:'';
        const curve=row.requestable?`<button type="button" class="row-action" data-request-curve="${esc(row.id)}" aria-label="讀 ${esc(row.name)} 的 RAW">讀 RAW</button>`:shared?'':esc(curveNote(row));
        const notes=`${source}${cellExplain([],risks)}${curve?`<span class="cell-curve">${curve}</span>`:''}`;
        const annotations=detailed&&(!implicit||risks.length||curve)?`<div class="sample-notes">${notes}</div>`:notes;
        return `<tr class="curve-sample-row${row.plotted?'':' curve-unavailable'}" data-sample-id="${esc(row.id)}"><td class="cell-sample"><button type="button" class="curve-sample-focus" data-curve-focus="${esc(row.id)}" aria-label="聚焦 ${esc(row.name)}" aria-pressed="false" ${row.plotted?'':'disabled'}><svg class="curve-swatch" aria-hidden="true" viewBox="0 0 28 8">${row.available?`<line x1="1" y1="4" x2="27" y2="4" stroke="${curveColor(item,row.id)}" stroke-width="${emptySample(item,row.id)?1:2.2}" stroke-dasharray="${row.dash}"/>`:''}</svg><span class="curve-sample-name" aria-hidden="true">${esc(rowNames.get(row.name) || row.name)}</span>${contested.length?competitionMark:''}</button>${annotations}</td>${rt}<td class="num">${detailed&&!valued?'—':areaText(result)}</td></tr>`;
      }).join('')}</tbody>`;
    }).join('');
    return `<table class="curve-sample-table" style="--cell-width:${sampleColumnWidth(model)}rem;--cell-max:${columns}"><thead>${labels(true)}${labels(false).repeat(columns-1)}</thead>${body}</table>`;
  }
  function curveLineOpacity(id,companion){
    const focused=curveUi.hover||curveUi.pinned;
    return (focused?(id===focused?1:oneColor?.14:.38):oneColor?.55:.92)*(companion?.4:1);
  }
  const quantified=item=>new Set((item.curves||[]).filter(c=>c.quality_flags?.quantifier).map(c=>c.sample_id));
  const isCompanion=(curve,measured)=>Boolean(curve.quality_flags?.ion_member&&!curve.quality_flags.quantifier&&measured.has(curve.sample_id));
  function applyCurveEmphasis(){
    const focused=curveUi.hover||curveUi.pinned;
    for(const line of root.querySelectorAll('svg[data-curve-chart] polyline[data-sample-id]')){
      line.style.opacity=String(curveLineOpacity(line.dataset.sampleId,'companion' in line.dataset));
    }
    for(const point of root.querySelectorAll('[data-trajectory-sample]')){
      point.style.opacity=String(!focused||point.dataset.trajectorySample===focused?1:.38);
      point.classList.toggle('is-pinned',point.dataset.trajectorySample===curveUi.pinned);
    }
    for(const bounds of root.querySelectorAll('[data-curve-bounds]')){
      bounds.style.display=bounds.dataset.sampleId===(curveUi.hover||curveUi.pinned)?'':'none';
    }
    for(const row of root.querySelectorAll('.curve-sample-row')){
      row.classList.toggle('is-hovered',row.dataset.sampleId===curveUi.hover);
      row.classList.toggle('is-pinned',row.dataset.sampleId===curveUi.pinned);
      const button=row.querySelector('[data-curve-focus]');
      const pressed=String(row.dataset.sampleId===curveUi.pinned);
      if(button.ariaPressed!==pressed)button.ariaPressed=pressed;
      row.classList.toggle('is-off',state.plotted.has(row.dataset.sampleId)&&!shown(row.dataset.sampleId));
    }
    if($('curve-clear-focus'))$('curve-clear-focus').hidden=!curveUi.pinned;
    markCompetitionPeers(focused);
  }
  function peerPoints(item,result){
    return competition(result).flatMap(entry=>entry.peers).map(peer=>({...peer,order:injectionOrders[peer.sample_label]??trajectoryPoints(item).find(p=>p.sample_key===peer.sample_id)?.injection_order})).filter(peer=>finite(peer.order)&&finite(peer.rt_min));
  }
  function markCompetitionPeers(sid){
    const svg=root.querySelector('svg[data-trajectory]');if(!svg)return;
    svg.querySelector('[data-competition-peers]')?.remove();
    const row=curveUi.model?.rows.find(r=>r.id===sid),range=trajectoryRange(curveUi.model.item),peers=row?peerPoints(curveUi.model.item,row.result).filter(peer=>range?.inside({injection_order:peer.order,apex_rt_min:peer.rt_min})):[];
    if(!peers.length)return;
    const d=svg.dataset,x=v=>+d.chartLeft+(v-d.orderLow)/(d.orderHigh-d.orderLow)*d.chartWidth,y=v=>+d.chartTop+ +d.chartHeight-(v-d.rtLow)/(d.rtHigh-d.rtLow)*d.chartHeight;
    const layer=document.createElementNS('http://www.w3.org/2000/svg','g');layer.dataset.competitionPeers='';
    setHTML(layer,peers.map(peer=>{const cx=x(peer.order),cy=y(peer.rt_min);return `<path class="competition-peer" data-competition-peer="${esc(peer.sample_id)}" d="M${cx},${cy-7}L${cx+7},${cy}L${cx},${cy+7}L${cx-7},${cy}Z"/>`;}).join(''));
    svg.append(layer);
  }
  function hideCurveTooltip(){
    if($('curve-tooltip'))$('curve-tooltip').hidden=true;
    curveUi.describedElement?.removeAttribute('aria-describedby');
    curveUi.describedElement=null;curveUi.reading=null;
    root.querySelectorAll('.chart-cursor').forEach(cursor=>cursor.remove());
    curveUi.hover=null;applyCurveEmphasis();
  }
  function showCurveTooltip(id,element,{detail='',origin='',fromRow=false,near=element.getBoundingClientRect(),keep=null}={}){
    const row=curveUi.model.rows.find(row=>row.id===id),tip=$('curve-tooltip');
    if(!row||!tip)return;
    const host=element.closest('dialog[open]')||$('curve-workspace');
    if(tip.parentElement!==host)host.append(tip);
    const hover=row.plotted?id:null;
    if(hover!==curveUi.hover){curveUi.hover=hover;applyCurveEmphasis();}
    const line=(text,className='')=>{const span=document.createElement('span');span.textContent=text;if(className)span.className=className;return span;};
    const lines=[];
    const label=fromRow&&element.querySelector('.curve-sample-name');
    if(!fromRow || rowNames.get(row.name)!==row.name || (label&&label.scrollWidth>label.clientWidth)){
      const name=document.createElement('strong');wrapLabel(name,row.name);
      lines.push(name);
    }
    if(matrixReview&&row.result.quantitative_value!=null)
      lines.push(line(`定量來源：${originLabel(row.result.support_origin)}`));
    if(!fromRow)lines.push(line(origin||(row.available?[...new Set(row.curves.map(curveAcquisitionLabel))].join(' / '):'無曲線')));
    if(fromRow)for(const curve of row.curves)if(curve.quality_flags?.ion_member)lines.push(line(curveAcquisitionLabel(curve)));
    const apex=curveUi.model.item.trajectory?.points.find(p=>p.sample_key===id)?.apex_rt_min;
    if(!row.available&&finite(apex))lines.push(line(`原始 RT ${timeValue(apex,'raw')}`));
    if(row.available){
      const rts=[...new Set(row.curves.filter(c=>!fromRow||finite(c.apex_rt)).map(c=>`原始 RT ${finite(c.apex_rt)?timeValue(c.apex_rt,'raw'):'未記錄'}`))];
      if(fromRow)rts.forEach(text=>lines.push(line(text)));
      else{const evidence=document.createElement('span'),published=itemRows(curveUi.model.item).find(r=>r.sample_id===id)||{};setHTML(evidence,[...rts,`正式面積：${areaText(published)}`].join(' · '));lines.push(evidence);}
      for(const text of new Set(row.curves.map(centerNote).filter(Boolean)))lines.push(line(text));
    }
    if(detail)lines.push(line(detail));
    lines.push(...ms2Lines(row.result).map(text=>line(text)));
    if(row.result.blank_reason==='unresolved')lines.push(line('訊號涉及別列，未單獨定量'));
    if(row.result.blank_reason==='held_by_other_row')lines.push(line(`峰已由 ${(row.result.held_by||[]).join('、')||'鄰列'} 持有，本列未單獨定量`));
    for(const entry of competition(row.result))lines.push(line(`${entry.peers.length?'◇ ':''}${entry.label}`,'curve-tooltip-risk'));
    tip.replaceChildren(...lines);
    curveUi.describedElement?.removeAttribute('aria-describedby');
    curveUi.describedElement=null;
    tip.hidden=!lines.length;
    if(!lines.length)return;
    curveUi.describedElement=element;element.setAttribute('aria-describedby',tip.id);
    placeTooltip(tip,host,near,keep,fromRow);
  }
  function showRowTooltip(row,element){
    showCurveTooltip(row.dataset.sampleId,element,{fromRow:true,near:row.getBoundingClientRect()});
  }
  function showPointTooltip(id){
    const point=root.querySelector(`[data-trajectory-sample="${CSS.escape(id)}"][data-support-origin]`);
    if(!point)return;
    const order=curveUi.model.item.trajectory.points.find(p=>p.sample_key===id).injection_order;
    showCurveTooltip(id,point,{detail:`進樣順序 ${order}`});
  }
  function showReading(svg,{line,points,apex},index,pointer=null){
    const previous=curveUi.reading;
    if(pointer&&previous?.line===line&&previous.index===index&&!previous.keyed)return;
    const chart=svg.dataset,{x,y,rt,intensity}=points[index];
    const marker=chartRect(svg,x,y,5),name=line.dataset.kind==='raw'?'原始訊號':'平滑訊號';
    showCurveTooltip(line.dataset.sampleId,svg,{detail:`距中心 ${timeValue(rt,'centered')} · ${name} ${scientific(intensity)}`,origin:line.dataset.curveOrigin,
      near:pointer?joinRects(marker,pointRect(pointer.clientX,pointer.clientY)):marker,keep:chartRect(svg,points[apex].x,points[apex].y,8)});
    svg.querySelector('.chart-cursor')?.remove();
    const cursor=document.createElementNS('http://www.w3.org/2000/svg','g');cursor.classList.add('chart-cursor');
    setHTML(cursor,`<line x1="${x}" x2="${x}" y1="${chart.chartTop}" y2="${+chart.chartTop+ +chart.chartHeight}"/><circle cx="${x}" cy="${y}" r="4" style="stroke:${line.getAttribute('stroke')}"/>`);
    svg.append(cursor);
    curveUi.reading={svg,line,index,keyed:!pointer};
  }
  function stepReading(svg,step){
    const lines=curveGeometry(svg);if(!lines.length)return;
    const current=curveUi.reading?.svg===svg?curveUi.reading:null;
    const highest=()=>lines.reduce((best,entry)=>entry.points[entry.apex].y<best.points[best.apex].y?entry:best);
    const entry=lines.find(({line})=>current?line===current.line:line.dataset.sampleId===curveUi.pinned)??highest();
    showReading(svg,entry,current?Math.max(0,Math.min(entry.points.length-1,current.index+step)):entry.apex);
  }
  function stepTrajectory(step){
    const ids=trajectoryPoints(curveUi.model.item).filter(p=>shown(p.sample_key)).sort((a,b)=>a.injection_order-b.injection_order).map(p=>p.sample_key);
    const at=ids.indexOf(curveUi.hover??curveUi.pinned);
    if(!ids.length)return;
    showPointTooltip(ids[at<0?0:Math.max(0,Math.min(ids.length-1,at+step))]);
    curveUi.reading={keyed:true};
  }
  function drawCurveWorkspacePlot(){
    if(destroyed)return;
    const item=curveUi.model.item,track=$('trajectory-plot'),element=$('svg-raw');
    const focused=[track,element].find(host=>host?.contains(document.activeElement));
    if(track)setHTML(track,trajectoryPlot(item,Math.max(240,track.clientWidth),track.clientHeight));
    if(element){
      setHTML(element,plot(item,'centered',true,Math.max(280,element.clientWidth),display.signal,{height:parseFloat(getComputedStyle(element).minHeight)})+curveWindowNotes(item));
      curveUi.geometry=new WeakMap();
    }
    focused?.querySelector('svg')?.focus({preventScroll:true});
    applyCurveEmphasis();
  }
  function timeAxisTitle(axis){return axis==='centered'?'峰頂置中':'原始時間';}
  function windowValue(value,axis){return axis==='centered'?fixed(value,1):drt(value);}
  function timeValue(value,axis){return `${windowValue(value,axis)} ${axis==='centered'?'秒':'min'}`;}
  function curvePeakWindow(curve,axis){
    const span=Array.isArray(curve.view_rt_span)?curve.view_rt_span.map(v=>axis==='centered'&&finite(curveCenter(curve))?(v-curveCenter(curve))*60:v):null;
    const [left,right]=span||[curveTime(curve,axis,'bound_left_rt'),curveTime(curve,axis,'bound_right_rt')];
    if(!finite(left)||!finite(right)||right<=left)return null;
    const margin=Math.max((right-left)*.15,axis==='centered'?3:.05);
    return [left-margin,right+margin];
  }
  function curveViewWindow(item,axis){
    const drawn=curvesForPlot(item).filter(curve=>seriesList(curve,axis).length),peaks=drawn.map(curve=>curvePeakWindow(curve,axis)).filter(Boolean);
    let lo=Infinity,hi=-Infinity;
    if(peaks.length)peaks.forEach(peak=>{lo=Math.min(lo,peak[0]);hi=Math.max(hi,peak[1]);});
    else drawn.forEach(curve=>seriesList(curve,axis).forEach(s=>s.rts.forEach((v,i)=>{if(finite(v)&&finite(s.intensities[i])){lo=Math.min(lo,v);hi=Math.max(hi,v);}})));
    if(!finite(lo)||!finite(hi))return null;
    if(axis==='centered'){const radius=Math.max(Math.abs(lo),Math.abs(hi),3);return [-radius,radius];}
    return lo===hi?[lo-.05,hi+.05]:[lo,hi];
  }
  function curveWindowNotes(item){
    const notes=new Map(),axis='centered';
    const add=(message,curve)=>{if(!notes.has(message))notes.set(message,new Set());notes.get(message).add(sampleName(curve.sample_id));};
    for(const curve of curvesForPlot(item)){
      const source=centerSource(curve);
      if(!source){add('未記錄峰頂或完整峰界，無法置中',curve);continue;}
      if(source==='bounds')add('峰界中點置中',curve);
      const series=seriesList(curve,axis);
      if(!series.length)continue;
      const left=curveTime(curve,axis,'bound_left_rt'),right=curveTime(curve,axis,'bound_right_rt');
      if(!finite(left)||!finite(right)||right<=left)continue;
      for(const s of series){
        let lo=Infinity,hi=-Infinity;
        s.rts.forEach((v,i)=>{if(finite(v)&&finite(s.intensities[i])){lo=Math.min(lo,v);hi=Math.max(hi,v);}});
        if(lo>left+1e-9||hi<right-1e-9)add('曲線未涵蓋整個峰',curve);
      }
    }
    return [...notes].map(([message,names])=>{
      const list=[...names],many=list.length>3;
      return `<p class="alignment-summary partial"${many?` title="${esc(list.join('、'))}"`:''}>${message}：${many?`${list.length} 個樣本`:list.map(esc).join('、')}</p>`;
    }).join('');
  }
  const SEARCHABLE_ROWS=12;
  function renderCurveWorkspace(item){
    const model=curveSampleModel(item),plotted=model.rows.some(row=>row.available),unread=model.rows.filter(row=>row.requestable).length;
    const searchable=model.rows.length>SEARCHABLE_ROWS;
    hideCurveTooltip();$('curve-tooltip')?.remove();
    curveUi.observer?.disconnect();
    const tools=plotted?`<div class="curve-plot-tools"><button type="button" class="row-action" id="curve-clear-focus" data-curve-clear hidden>解除聚焦</button>${signalSwitchMarkup}<button type="button" class="zoom-btn" data-zoom="centered" aria-label="放大層析圖" title="放大"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7"/></svg></button></div>`:'';
    const chart=plotted?`<section class="curve-main" aria-label="層析圖（峰頂置中）"><div class="svg-container" id="svg-raw"></div></section>`:'';
    const track=hasTrajectory(item)?`<section class="trajectory" aria-label="峰頂 RT 軌跡"><div class="svg-container" id="trajectory-plot" style="--lanes-height:${evidenceLanes(item).length*LANE}px"></div></section>`:'';
    setHTML($('workspace-content'),`<section class="curve-section" id="curve-workspace"><div class="curve-head">${curveLegend(item)}${tools}</div><div class="curve-views">${track}${chart}</div><section class="curve-samples" aria-label="樣本">${searchable||unread>1?`<div class="curve-list-tools">${searchable?`<input type="search" id="curve-search" aria-label="搜尋樣本或組別" placeholder="搜尋樣本或組別" value="${esc(curveUi.query)}">`:''}<span class="curve-list-actions">${unread>1?`<button type="button" class="row-action" data-request-curve-all>讀其餘 ${unread} 個 RAW</button>`:''}</span></div>`:''}<div class="curve-sample-list" id="curve-sample-list">${curveSampleTable(model)}</div></section><div class="curve-tooltip" id="curve-tooltip" role="tooltip" hidden></div></section>`);
    syncSignalSwitch();applyCurveEmphasis();
    const sized=$('svg-raw')||$('trajectory-plot');
    if(!sized)return;
    drawCurveWorkspacePlot();
    const extent=()=>`${sized.clientWidth} ${getComputedStyle(sized).minHeight}`;
    let drawn=extent();
    curveUi.observer=new ResizeObserver(()=>{
      if(extent()!==drawn){drawn=extent();drawCurveWorkspacePlot();}
    });
    curveUi.observer.observe($('curve-workspace'));
  }
  function curveWorkspaceClick(event){
    const request=event.target.closest('[data-request-curve],[data-request-curve-all]');
    if(request){
      const model=curveUi.model;
      onRequestCurves({item_id:model.item.id,sample_ids:request.dataset.requestCurve?[request.dataset.requestCurve]:model.rows.filter(row=>row.requestable).map(row=>row.id)});
      return true;
    }
    if(event.target.closest('[data-curve-clear]')){
      curveUi.pinned=null;hideCurveTooltip();applyCurveEmphasis();return true;
    }
    const focus=event.target.closest('.curve-sample-row')?.querySelector('[data-curve-focus]');
    if(focus&&!focus.disabled){
      pinSample(focus.dataset.curveFocus);return true;
    }
    const point=event.target.closest('[data-trajectory-sample]')&&nearestTrajectoryPoint(event);
    if(point){
      if(curveUi.model.rows.find(row=>row.id===point.dataset.trajectorySample)?.plotted)pinSample(point.dataset.trajectorySample);
      return true;
    }
    const svg=event.target.closest('svg[data-curve-chart]');
    if(svg){
      const nearest=nearestCurve(svg,event);
      if(nearest)pinSample(nearest.entry.line.dataset.sampleId);
      return true;
    }
    return false;
  }
  function pinSample(id){
    curveUi.pinned=curveUi.pinned===id?null:id;
    if(curveUi.pinned&&!shown(id))showGroup(curveUi.groupOf.get(id),true);
    applyCurveEmphasis();
  }
  function showGroup(name,on){
    if(on)curveUi.hidden.delete(name);else curveUi.hidden.add(name);
    const input=root.querySelector(`[data-curve-group="${CSS.escape(name)}"]`);
    if(input)input.checked=on;
    if(curveUi.pinned&&!shown(curveUi.pinned))curveUi.pinned=null;
    drawCurveWorkspacePlot();hideCurveTooltip();
  }
  function nearestTrajectoryPoint(event){
    const evidence=event.target.closest('[data-evidence]');if(evidence)return evidence;
    let nearest=null,distance=Infinity;
    for(const mark of root.querySelectorAll('svg[data-trajectory] [data-trajectory-sample] .trajectory-mark')){
      const box=mark.getBoundingClientRect(),gap=Math.hypot(box.x+box.width/2-event.clientX,box.y+box.height/2-event.clientY);
      if(gap<distance){distance=gap;nearest=mark.closest('[data-trajectory-sample]');}
    }
    return nearest;
  }
  function curveGeometry(svg){
    curveUi.geometry??=new WeakMap();
    if(!curveUi.geometry.has(svg)){
      const left=+svg.dataset.chartLeft,right=left+ +svg.dataset.chartWidth;
      const drawn=drawnSeries(curveUi.model.item,'centered');
      curveUi.geometry.set(svg,[...svg.querySelectorAll('polyline[data-sample-id]')].map((line,i)=>{
        const path=acquiredPoints(drawn[i].series).map((point,at)=>({...point,x:line.points[at].x,y:line.points[at].y})),points=path.filter(({x})=>x>=left-.01&&x<=right+.01);
        return {line,path,points,apex:points.reduce((best,{y},i)=>y<points[best].y?i:best,0)};
      }).filter(({points})=>points.length));
    }
    return curveUi.geometry.get(svg);
  }
  function nearestCurve(svg,event){
    const point=svg.createSVGPoint();point.x=event.clientX;point.y=event.clientY;
    const position=point.matrixTransform(svg.getScreenCTM().inverse()),chart=svg.dataset;
    const left=+chart.chartLeft,top=+chart.chartTop,width=+chart.chartWidth,height=+chart.chartHeight;
    if(position.x<left||position.x>left+width||position.y<top||position.y>top+height)return null;
    let nearest=null,distance=Infinity;
    for(const entry of curveGeometry(svg)){
      const {path}=entry;
      if(position.x<path[0].x||position.x>path[path.length-1].x)continue;
      let start=0,end=path.length-1;
      while(end-start>1){const middle=(start+end)>>1;if(path[middle].x<=position.x)start=middle;else end=middle;}
      const a=path[start],b=path[end],y=a.y+(b.y-a.y)*(b.x===a.x?0:(position.x-a.x)/(b.x-a.x));
      const gap=Math.abs(position.y-y);
      if(gap<distance){distance=gap;nearest=entry;}
    }
    if(!nearest)return null;
    const away=({x})=>Math.abs(x-position.x);
    return {entry:nearest,index:nearest.points.reduce((best,point,i)=>away(point)<away(nearest.points[best])?i:best,0)};
  }
  if(mode==='curves'){
    cleanups.push(listenEscape(root,()=>{
      if(!curveUi.pinned&&!curveUi.hover)return false;
      if(!curveUi.reading?.keyed)curveUi.pinned=null;
      hideCurveTooltip();return true;
    }));
    root.addEventListener('keydown',event=>{
      const svg=event.target;
      if(svg===$('curve-search')&&event.key==='Enter'&&!event.isComposing){
        event.preventDefault();
        $('curve-sample-list').querySelector('[data-curve-focus]:enabled')?.focus();
        return;
      }
      if(!svg.matches('svg[data-curve-chart],svg[data-trajectory]'))return;
      const step={ArrowLeft:-1,ArrowRight:1}[event.key];
      if(step){if(svg.dataset.trajectory)stepTrajectory(step);else stepReading(svg,step);}
      else if(['Enter',' '].includes(event.key)&&curveUi.hover)pinSample(curveUi.hover);
      else return;
      event.preventDefault();event.stopPropagation();
    });
    root.addEventListener('click',event=>{
      if(curveWorkspaceClick(event))event.stopPropagation();
    },true);
    root.addEventListener('change',event=>{
      const name=event.target.dataset.curveGroup;
      if(name===undefined||!curveUi.model)return;
      event.stopPropagation();showGroup(name,event.target.checked);
    },true);
    root.addEventListener('input',event=>{
      if(event.target.dataset.inspectorId!=='curve-search')return;
      curveUi.query=event.target.value;hideCurveTooltip();
      setHTML($('curve-sample-list'),curveSampleTable(curveUi.model));applyCurveEmphasis();
    });
    root.addEventListener('pointerover',event=>{
      const row=event.target.closest('.curve-sample-row');
      if(row&&!row.contains(event.relatedTarget))showRowTooltip(row,row.querySelector('[data-curve-focus]'));
      const point=event.target.closest('[data-trajectory-sample]');
      if(point)showPointTooltip(point.dataset.trajectorySample);
    });
    root.addEventListener('pointermove',event=>{
      const svg=event.target.closest('svg[data-curve-chart]');if(!svg)return;
      const nearest=nearestCurve(svg,event);
      if(nearest)showReading(svg,nearest.entry,nearest.index,event);
      else hideCurveTooltip();
    });
    root.addEventListener('pointerout',event=>{
      const region=event.target.closest('.curve-sample-row,svg[data-curve-chart],[data-trajectory-sample]');
      if(region&&!region.contains(event.relatedTarget))hideCurveTooltip();
    });
    root.addEventListener('focusin',event=>{
      const row=event.target.closest('.curve-sample-row');
      if(row)showRowTooltip(row,event.target);else if(!event.target.matches('svg'))hideCurveTooltip();
    });
    root.addEventListener('focusout',event=>{
      const region=event.target.closest('.curve-sample-row,svg');
      if(region&&!region.contains(event.relatedTarget))hideCurveTooltip();
    });
  }
  function niceTicks(lo,hi,count,whole=false){
    const least=Math.max((hi-lo)/count,whole?1:0),power=10**Math.floor(Math.log10(least));
    const factor=[1,2,2.5,5,10].find(f=>f*power>=least*(1-1e-9)&&(!whole||Number.isInteger(f*power))),step=factor*power;
    const first=Math.ceil(lo/step-1e-9),last=Math.floor(hi/step+1e-9);
    return {digits:Math.max(0,-Math.floor(Math.log10(step)+1e-9)+(factor===2.5?1:0)),values:Array.from({length:last-first+1},(_,i)=>(first+i)*step+0)};
  }
  function plot(item,axis,wide=false,width=0,signal=display.signal,presentation={}){
    const shown=curvesForPlot(item),drawable=drawnSeries(item,axis,signal);
    if(!drawable.length&&presentation.emptyMessage)return `<div class="empty-state">${esc(presentation.emptyMessage)}</div>`;
    if(!drawable.length){const chosen=signal==='raw'?'原始訊號':'平滑訊號',noCenter=axis==='centered'&&shown.some(c=>!finite(curveCenter(c)));return `<div class="empty-state"><strong>${noCenter?'未記錄峰頂或完整峰界，無法置中':shown.length?`所選來源未保存${chosen}`:'目前沒有可顯示的曲線'}</strong>${noCenter||!shown.length?'':'<p>可在上方切換訊號。</p>'}</div>`;}
    const savedWindow=axis==='raw'&&Array.isArray(item.review_rt_window)?item.review_rt_window:null;
    const reviewWindow=presentation.window??(mode==='curves'?curveViewWindow(item,axis):savedWindow);
    let lo=reviewWindow?.[0]??Infinity,hi=reviewWindow?.[1]??-Infinity,lowY=0,highY=0;
    drawable.forEach(({series:s})=>s.rts.forEach((v,i)=>{const y=s.intensities[i];if(finite(v)&&finite(y)&&(!reviewWindow||v>=lo&&v<=hi)){if(!reviewWindow){lo=Math.min(lo,v);hi=Math.max(hi,v);}lowY=Math.min(lowY,y);highY=Math.max(highY,y);}}));
    if(!finite(lo)||!finite(hi))return '<div class="empty-state">未提供成對的時間與訊號數值。</div>';if(lo===hi){lo-=.5;hi+=.5;}if(lowY===highY)highY=lowY+1;highY+=(highY-lowY)*.04;
    const W=width||(wide?1060:760),H=presentation.height??(width?420:330),L=62,T=24,IW=W-88,IH=H-82,x=v=>L+(v-lo)/(hi-lo)*IW,y=v=>T+IH-(v-lowY)/(highY-lowY)*IH;
    const clipId=`curve-window-${axis}${mode==='curves'?(width?'-main':'-zoom'):''}`;
    let svg=`<defs><clipPath id="${clipId}"><rect x="${L}" y="${T}" width="${IW}" height="${IH}"/></clipPath></defs><text x="8" y="14" class="plot-label">訊號強度</text>`;
    const levels=niceTicks(lowY,highY,5).values,short=levels.every(v=>Math.abs(Number(v.toExponential(1))-v)<=Math.abs(v)*1e-9);
    for(const v of levels)svg+=`<line x1="${L}" y1="${y(v)}" x2="${L+IW}" y2="${y(v)}" class="plot-grid"/><text x="${L-8}" y="${y(v)+4}" text-anchor="end" class="plot-label">${scientific(v,short?1:2)}</text>`;
    svg+=`<path d="M${L},${T}V${T+IH}H${L+IW}" class="plot-axis"/>`;
    const times=niceTicks(lo,hi,Math.max(3,Math.min(8,Math.floor(IW/55))));
    for(const v of times.values)svg+=`<text x="${x(v)}" y="${H-32}" text-anchor="middle" class="plot-label">${fixed(v,times.digits)}</text>`;
    if(axis==='centered'&&lo<=0&&hi>=0)svg+=`<line data-marker="peak-center" x1="${x(0)}" x2="${x(0)}" y1="${T}" y2="${T+IH}" stroke="var(--muted)" stroke-dasharray="4 4"><title>置中參考 · 0 秒</title></line>`;
    const dash=lineDash(item),measured=quantified(item);
    drawable.forEach(({curve,series:s})=>{
      const companion=isCompanion(curve,measured),opacity=mode==='curves'?curveLineOpacity(curve.sample_id,companion):.92;
      const points=acquiredPoints(s).map(({rt,intensity})=>`${x(rt)},${y(intensity)}`).join(' ');
      const signalName={raw:'原始訊號',smoothed:'平滑訊號'}[s.kind]||'處理訊號',origin=curveOrigin(item,curve.sample_id);
      const title=mode==='curves'?'':`<title>${esc(sampleName(curve.sample_id))} · ${signalName} · ${esc(originLabel(origin))} · ${esc(curve.stage_label||curve.kind||'保留曲線')}</title>`;
      const style=presentation.curveStyle?.(curve)||{},stroke=style.stroke??curveColor(item,curve.sample_id);
      svg+=`<polyline data-kind="${esc(s.kind)}" ${companion?'data-companion ':''}data-sample-id="${esc(curve.sample_id)}" data-position-label="${esc(curve.position_label||curve.quality_flags?.ion_member||'')}" data-curve-origin="${esc(curveAcquisitionLabel(curve))}" data-curve-ref="${esc(curve.evidence_ref||'')}" data-support-origin="${originClass(origin)}" clip-path="url(#${clipId})" fill="none" stroke="${stroke}" stroke-width="${style.width??(companion||emptySample(item,curve.sample_id)?1:s.kind==='raw'?1.7:2.2)}" stroke-dasharray="${style.dash??dash(curve,origin)}" opacity="${opacity}" points="${points}">${title}</polyline>`;
      if(presentation.pointLimit>0 && s.rts.filter(v=>v>=lo&&v<=hi).length<=presentation.pointLimit){
        s.rts.forEach((v,i)=>{if(v>=lo&&v<=hi)svg+=`<circle data-position-label="${esc(curve.position_label||curve.quality_flags?.ion_member||'')}" cx="${x(v)}" cy="${y(s.intensities[i])}" r="4" fill="${stroke}" stroke="var(--surface)" stroke-width="2"/>`;});
      }
      if(mode==='curves'){
        const left=curveTime(curve,axis,'bound_left_rt'),right=curveTime(curve,axis,'bound_right_rt');
        if(finite(left)&&finite(right))svg+=`<g data-curve-bounds data-sample-id="${esc(curve.sample_id)}" style="display:none" clip-path="url(#${clipId})"><rect x="${x(left)}" y="${T}" width="${Math.max(0,x(right)-x(left))}" height="${IH}" fill="${stroke}" opacity=".07"/>${[[left,'左峰界'],[right,'右峰界']].map(([v,label])=>`<line x1="${x(v)}" x2="${x(v)}" y1="${T}" y2="${T+IH}" stroke="${stroke}" stroke-dasharray="5 4"><title>${label} ${timeValue(v,axis)}</title></line>`).join('')}</g>`;
      }
    });
    const coordinates=mode==='curves'||presentation.coordinateData,sampleChart=mode==='curves'&&!presentation.coordinateData;
    const hoverData=coordinates?`${sampleChart?'data-curve-chart="true" ':''}data-domain-start="${lo}" data-domain-end="${hi}" data-signal-low="${lowY}" data-signal-high="${highY}" data-chart-left="${L}" data-chart-width="${IW}" data-chart-top="${T}" data-chart-height="${IH}"`:'';
    return `<svg role="img" ${hoverData} ${sampleChart?'tabindex="0" ':''}aria-label="${timeAxisTitle(axis)}層析圖${sampleChart?'；左右鍵讀取採集點':''}" viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${svg}<text x="${L+IW/2}" y="${H-6}" text-anchor="middle" class="plot-label">${axis==='centered'?'距峰頂時間（秒）':`原始 RT（min）`}</text></svg>`;
  }
  const farShift=deviation=>`${deviation>0?'+':'−'}${fixed(Math.abs(deviation),1)} min`;
  const trajectoryPoints=item=>(item.trajectory?.points||[]).filter(p=>finite(p.injection_order)&&finite(p.apex_rt_min));
  const hasTrajectory=item=>trajectoryPoints(item).length>0;
  const LANE=16;
  const evidenceMark=(cx,cy,size,foreign)=>`<rect x="${cx-size/2}" y="${cy-4}" width="${size}" height="8" ${foreign?`class="evidence-foreign"${size<5?' data-solid':''}`:'class="evidence-own"'}/>`;
  const trajectoryMark=(kind,stroke)=>kind==='detected'?`fill="${stroke}" stroke="${stroke}"`:`fill="var(--surface)" stroke="${stroke}" stroke-width="1.8"${kind==='backfilled'?'':' stroke-dasharray="2 2"'}`;
  function trajectoryRange(item){
    const m=item.trajectory,pts=trajectoryPoints(item);
    if(!pts.length)return null;
    let x0=Math.min(...pts.map(p=>p.injection_order)),x1=Math.max(...pts.map(p=>p.injection_order)),y0=Math.min(...pts.map(p=>p.apex_rt_min)),y1=Math.max(...pts.map(p=>p.apex_rt_min));
    const xPad=Math.max(1,(x1-x0)*.02),yPad=Math.max(.3,(y1-y0)*.05,(m.threshold_min-(y1-y0))/2);x0-=xPad;x1+=xPad;y0-=yPad;y1+=yPad;
    return {x0,x1,y0,y1,inside:p=>p.injection_order>=x0&&p.injection_order<=x1&&p.apex_rt_min>=y0&&p.apex_rt_min<=y1};
  }
  function trajectoryPlot(item,W,H){
    const m=item.trajectory,range=trajectoryRange(item);
    if(!range)return '';
    const far=new Set(m.far.map(f=>f.sample_id)),width=textWidth();
    const labelScale=parseFloat(getComputedStyle(document.documentElement).fontSize)/16;
    const lanes=evidenceLanes(item),L=conditions.length<2?56:Math.max(56,Math.min(120,16+Math.max(...conditions.map(({name})=>width(name)))));
    const T=24,IW=W-L-16,IH=H-T-58-lanes.length*LANE;
    const {x0,x1,y0,y1}=trajectoryRange(item);
    const x=v=>L+(v-x0)/(x1-x0)*IW,y=v=>T+IH-(v-y0)/(y1-y0)*IH;
    let svg=`<text x="8" y="14" class="plot-label">峰頂 RT（min）</text>`;
    const rtTicks=niceTicks(y0,y1,5),orders=trajectoryPoints(item).map(p=>p.injection_order);
    rtTicks.values.forEach(v=>{svg+=`<line x1="${L}" x2="${L+IW}" y1="${y(v)}" y2="${y(v)}" class="plot-grid"/><text x="${L-6}" y="${y(v)+4}" text-anchor="end" class="plot-label">${fixed(v,rtTicks.digits)}</text>`;});
    niceTicks(Math.min(...orders),Math.max(...orders),Math.max(3,Math.min(10,Math.floor(IW/36))),true).values.forEach(v=>{svg+=`<text x="${x(v)}" y="${H-32}" text-anchor="middle" class="plot-label">${v}</text>`;});
    svg+=`<path d="M${L},${T}V${T+IH}H${L+IW}" class="plot-axis"/><text x="${L+IW/2}" y="${H-6}" text-anchor="middle" class="plot-label">進樣順序</text>`;
    let hits='',marks='',labels='';
    const spacing=IW/(x1-x0),radius=spacing<6?3:4;
    const deviation=new Map(m.far.map(f=>[f.sample_id,f.deviation_min]));
    trajectoryPoints(item).forEach(p=>{
      const sid=p.sample_key;
      if(!shown(sid))return;
      const cx=x(p.injection_order),cy=y(p.apex_rt_min),circled=far.has(sid),kind=originClass(curveOrigin(item,sid));
      const mark=`<circle class="trajectory-mark" cx="${cx}" cy="${cy}" r="${radius}" ${trajectoryMark(kind,curveColor(item,sid))}/>`;
      const ring=circled?`<circle cx="${cx}" cy="${cy}" r="8" fill="none" stroke="var(--warn)" stroke-width="1.3"/>`:'';
      const target=`data-trajectory-sample="${esc(sid)}" style="cursor:pointer" `;
      hits+=`<g class="trajectory-hit" ${target}><circle cx="${cx}" cy="${cy}" r="8" fill="transparent"/></g>`;
      marks+=`<g ${target}data-support-origin="${kind}" data-trajectory-far="${circled}">${ring}${mark}</g>`;
      if(circled){
        const end=cx>L+IW/2, room=(end?cx-L:L+IW-cx)-12;
        const name=sampleById.has(sid)?sampleName(sid):p.sample_stem;
        const shift=farShift(deviation.get(sid));
        const label=[`${rowNames.get(name)||name} ${shift}`,`第 ${p.injection_order} 針 ${shift}`]
          .find(text=>width(text)*labelScale<=room)||shift;
        labels+=`<text class="far-label" data-far-label="${esc(sid)}" x="${cx+(end?-12:12)}" y="${cy+4}" text-anchor="${end?'end':'start'}">${esc(label)}</text>`;
      }
    });
    lanes.forEach((condition,index)=>{
      const cy=T+IH+(index+.5)*LANE+4;
      svg+=`<text data-evidence-lane x="${L-8}" y="${cy+4}" text-anchor="end" class="plot-label">${esc(condition.name)}</text><line x1="${L}" x2="${L+IW}" y1="${cy}" y2="${cy}" class="plot-grid"/>`;
      for(const row of curveUi.model.rows){
        const matches=matchesOf(row.result,condition);
        if(!shown(row.id)||!finite(row.order)||!matches.length)continue;
        const foreign=matches.every(m=>m.source);
        marks+=`<g data-trajectory-sample="${esc(row.id)}" data-evidence="${esc(condition.name)}" data-foreign="${foreign}" style="cursor:pointer"><rect x="${x(row.order)-5}" y="${cy-LANE/2}" width="10" height="${LANE}" fill="transparent"/>${evidenceMark(x(row.order),cy,Math.max(2,Math.min(8,spacing*.75)),foreign)}</g>`;
      }
    });
    svg+=hits+marks+labels;
    return `<svg role="img" data-trajectory="true" data-rt-low="${y0}" data-rt-high="${y1}" data-order-low="${x0}" data-order-high="${x1}" data-chart-left="${L}" data-chart-top="${T}" data-chart-width="${IW}" data-chart-height="${IH}" tabindex="0" aria-label="進樣順序對峰頂 RT；左右鍵切換樣本" viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${svg}</svg>`;
  }
  function detail(){
    groupView?.destroy();groupView=null;
    const item=items.find(i=>i.id===state.id);if(!item){setHTML($('workspace-content'),'<p class="empty-state">沒有可檢閱的項目。</p>');return;}
    if(item.ion_group){
      groupView=window.XicInspectorIonGroup.mount($('workspace-content'),item,{
        reading,
        onRequestXic:item.ion_group.can_read_xic && requestableSamples.has(item.title)
          ? () => onRequestCurves({item_id:item.id, sample_ids:[item.title]})
          : null,
        renderXic(target,window,width,presentation){
          setHTML(target,plot(item,'raw',true,width,'raw',{...presentation,window}));
        },
      });
      return;
    }
    if(mode==='curves'){
      renderCurveWorkspace(item);
      return;
    }
  }
  $('detail-panel').addEventListener('click',event=>{
    const item=items.find(i=>i.id===state.id);if(!item)return;
    const zoom=event.target.closest('[data-zoom]');
    if(!zoom)return;
    dialogOpener=zoom;
    $('zoom-title').textContent=zoomSubject(item);
    setHTML($('zoom-container'),plot(item,zoom.dataset.zoom)+(mode==='curves'?curveWindowNotes(item):''));
    $('zoom-dialog').showModal();
    if(mode==='curves')applyCurveEmphasis();
  });
  $('zoom-close').addEventListener('click',()=>$('zoom-dialog').close());
  $('zoom-dialog').addEventListener('close',event=>{
    event.stopPropagation();
    if(destroyed)return;
    if(mode==='curves'){
      hideCurveTooltip();$('curve-workspace')?.append($('curve-tooltip'));
    }
    dialogOpener?.focus();
  });
  root.addEventListener('keydown',event=>{
    const dialog=root.querySelector('dialog[open]');
    if(dialog&&event.key==='Escape'){
      event.preventDefault();event.stopPropagation();
      if(curveUi.reading?.keyed)hideCurveTooltip();else dialog.close();
    }
  });
  function syncSignalSwitch(){
    const curves=items.some(item=>item.curves?.length&&!item.ion_group);
    root.querySelectorAll('.signal-switch').forEach(el=>el.hidden=!curves);
    root.querySelectorAll('[data-signal]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.signal===display.signal)));
  }
  function refreshViews(){displayViews.forEach(view=>view());}
  const showDisplay=()=>{syncSignalSwitch();if(!items.some(item=>item.ion_group))detail();};
  displayViews.add(showDisplay);cleanups.push(()=>displayViews.delete(showDisplay));
  root.addEventListener('click',event=>{
    const button=event.target.closest('[data-signal]');
    if(!button||button.dataset.signal===display.signal)return;
    const hadFocus=document.activeElement===button;
    display.signal=button.dataset.signal;refreshViews();
    if(mode==='curves'&&hadFocus)root.querySelector(`[data-signal="${display.signal}"]`)?.focus({preventScroll:true});
  });
  syncSignalSwitch();
  detail();
  return instance;
  }
  window.XicInspector = Object.freeze({mount, distinctLabels, placeTooltip, wrapLabel});
})();
