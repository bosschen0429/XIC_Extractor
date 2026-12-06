(() => {
  let nextInstance = 0;
  const mounted = new WeakMap();
  const display = {signal: 'smoothed'};
  const displayViews = new Set();
  const badges = Object.freeze({attention: '需先看', check_first: '需先看', excluded: '已排除', recorded: '已記錄', diagnostic: '診斷曲線'});
  const originLabels = Object.freeze({detected: 'detected', backfilled: 'MS1-only', unavailable: '來源未記錄'});
  const blankReasons = Object.freeze({not_searched: '未搜尋', searched_no_observation: '無可用 MS1 峰', unresolved: '跨列競用', not_quantifiable: '不足以定量', unavailable: '無法評估'});
  const signalSwitchMarkup = `<div class="signal-switch" role="group" aria-label="曲線訊號（套用所有項目）" title="套用到所有項目與檢視" hidden><div class="axis-switch"><button type="button" data-signal="raw">原始</button><button type="button" data-signal="smoothed">平滑</button></div></div>`;
  const detailMarkup = `
<main class="panel detail-panel" id="detail-panel"><div id="workspace-content"></div></main>
`;
  const dialogMarkup = `
<dialog id="zoom-dialog"><div class="dialog-header"><h3 id="zoom-title">放大檢視</h3><button type="button" id="zoom-close" aria-label="關閉放大圖">×</button></div><div class="svg-container zoom-container" id="zoom-container"></div></dialog>
`;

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
  let deltaView = null;
  cleanups.push(() => deltaView?.destroy());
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

  if (data.summary?.source_kind === 'targeted_workbook') {
    window.XicInspectorTargeted.renderTargetedWorkbook(data, {root, onRequestCurves, badges});
    return instance;
  }
  if (data.items?.length && data.items.every(item => item.curves?.some(curve => curve.quality_flags?.target_label))) {
    window.XicInspectorTargeted.renderTargetedCurves(data, {root, setHTML, cleanups});
    return instance;
  }

  setHTML(root, detailMarkup + dialogMarkup);
  const items=Array.isArray(data.items)?data.items:[], samples=Array.isArray(data.samples)?data.samples:[];
  const catalog=Array.isArray(options.samples)?options.samples:samples;
  const sampleById=new Map([...samples,...catalog].map(s=>[s.id,s]));
  const sampleColors=new Map(catalog.map((s,index)=>[s.id,index]));
  const colors=Array.from({length:8},(_,index)=>`var(--curve-${index+1})`);
  const has=(o,k)=>Object.prototype.hasOwnProperty.call(o||{},k);
  const finite=v=>typeof v==='number'&&Number.isFinite(v), fixed=(v,d)=>finite(v)?v.toFixed(d):'未提供';
  const mz=v=>fixed(v,4), rt=v=>fixed(v,2), drt=v=>fixed(v,3);
  const rtMin=v=>finite(v)?`${rt(v)} min`:'未提供', drtMin=v=>finite(v)?`${drt(v)} min`:'未提供';
  const tickNum=v=>v===0?'0':Math.abs(v)>=1e6?v.toExponential(1):Math.abs(v)>=100?Math.round(v).toLocaleString('en-US'):num(v);
  const num=v=>finite(v)?v.toLocaleString('en-US',{maximumFractionDigits:3}):'未提供';
  const sample=id=>sampleById.get(id), sampleName=id=>sample(id)?.label||id||'未記錄樣本名稱';
  const byGroup=catalog.some(s=>String(s.group_color||'').startsWith('var(--curve-'));
  const color=id=>(byGroup&&sample(id)?.group_color)||colors[(sampleColors.get(id)??0)%colors.length];
  const groupDot=group=>{const fill=byGroup&&sample(group.rows[0]?.id)?.group_color;return fill?`<span class="sample-dot" style="background:${esc(fill)}" aria-hidden="true"></span>`:'';};
  const itemRows=item=>Array.isArray(item.samples)?item.samples:[];
  const witnesses=item=>Array.isArray(item.witnesses)?item.witnesses:(Array.isArray(item.candidates)?item.candidates:[]);
  const candidateId=w=>w?.candidate_id||w?.id||'', witnessSample=w=>w?.sample_key||w?.sample_id||'';
  const itemTitle=item=>item.title||'已記錄的結果';
  const state={id:items[0]?.id,visible:new Set(samples.map(s=>s.id))};
  const curveUi={model:null,query:'',sort:'order',collapsed:new Set(),pinned:null,hover:null,observer:null};
  cleanups.push(()=>curveUi.observer?.disconnect());
  let dialogOpener=null;

  function originLabel(origin){
    return originLabels[originClass(origin)];
  }
  function originClass(origin){return ['detected','backfilled'].includes(origin?.kind)?origin.kind:'unavailable';}
  function curveOrigin(item,sampleId){return itemRows(item).find(row=>row.sample_id===sampleId)?.support_origin||{kind:'unavailable'};}
  function originDash(origin){return {detected:'',backfilled:'6 4',unavailable:'1 5'}[originClass(origin)];}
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
    const key=(text,{point='',dash=null,width=2,stroke='currentColor'}={})=>`<span>${point||dash!==null?`<svg class="legend-key" viewBox="0 0 ${dash===null?12:36} 10" style="width:${dash===null?12:36}px" aria-hidden="true">${point}${dash===null?'':`<line x1="${point?13:0}" x2="36" y1="5" y2="5" stroke="${stroke}" stroke-width="${width}" stroke-dasharray="${dash}"/>`}</svg>`:''}${esc(text)}</span>`;
    const dot=kind=>track&&kinds.has(kind)?`<circle cx="5" cy="5" r="3.6" ${trajectoryMark(kind,'var(--muted)')}/>`:'';
    const label=(count,text)=>c?`${count} ${text}`:text;
    const parts=[];
    if(c)parts.push(key(`${itemRows(item).length} 個樣本`));
    if(c||kinds.has('detected'))parts.push(key(label(c?.detect,originLabels.detected),{point:dot('detected'),dash:''}));
    if(c||kinds.has('backfilled'))parts.push(key(label(c?.backfill,originLabels.backfilled),{point:dot('backfilled'),dash:'6 4'}));
    if(c)parts.push(key(`${c.empty} 空值`,{dash:'',width:1,stroke:'var(--curve-empty)'}));
    if(kinds.has('unavailable'))parts.push(key(originLabels.unavailable,{point:dot('unavailable'),dash:'1 5'}));
    if(c?.missing)parts.push(key(`${c.missing} 無單一結果`));
    if(track&&m.far.length)parts.push(key(`離前後針 > ${num(m.threshold_min)} min`,{point:'<circle cx="5" cy="5" r="4.4" fill="none" stroke="var(--warn)" stroke-width="1.3"/>'}));
    return parts.length?`<p class="summary-line curve-legend">${parts.join('')}</p>`:'';
  }
  const areaText=row=>!has(row,'quantitative_value')?'<span class="area-missing">—</span>':row.quantitative_value===null?`<span class="area-empty">${esc(blankReasons[row.blank_reason]||'空值')}</span>`:row.quantitative_value===0?'0':finite(row.quantitative_value)?row.quantitative_value.toExponential(3):esc(row.quantitative_value);
  const injectionOrders=data.summary?.injection_order||{};
  function centerSource(curve){
    if(finite(curve.apex_rt))return 'apex';
    if(finite(curve.bound_left_rt)&&finite(curve.bound_right_rt)&&curve.bound_right_rt>curve.bound_left_rt)return 'bounds';
    const read=curve.quality_flags?.acquired_at_group_position?curve.provenance?.rt_window:null;
    return Array.isArray(read)&&finite(read[0])&&finite(read[1])?'read':null;
  }
  function curveCenter(curve){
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
    return (item.curves||[]).filter(c=>state.visible.has(c.sample_id));
  }

  const cellExplain=(notes,risks)=>notes.length||risks.length?`<div class="cell-explain" title="${esc([...notes,...risks].join('；'))}">${notes.length?`<span class="cell-note">${esc(notes.join('；'))}</span>`:''}${risks.length?`<span class="cell-risk">${esc(risks.join('；'))}</span>`:''}</div>`:'';
  function curveAcquisitionLabel(curve){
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
    state.visible=new Set(rows.filter(row=>row.plotted).map(row=>row.id));
    curveUi.model={item,rows,groups:[...groups].map(([name,rows])=>({name,rows:[...rows.filter(row=>row.available),...rows.filter(row=>!row.available)],plotted:rows.filter(row=>row.plotted)}))};
    curveUi.pinned=null;curveUi.hover=null;
    curveUi.lifted=null;
    return curveUi.model;
  }
  function curveNote(row){
    if(row.requestable)return '讀 RAW';
    if(!row.available)return missingCurveLabels[row.id]||'無曲線';
    return [...new Set(row.curves.filter(c=>c.quality_flags?.acquired_at_group_position||c.quality_flags?.new_diagnostic_extraction).map(curveAcquisitionLabel))].join(' / ');
  }
  function sampleColumnWidth(model){
    const context=document.createElement('canvas').getContext('2d');
    context.font=`12px ${getComputedStyle(root).fontFamily||'sans-serif'}`;
    const width=text=>text?context.measureText(text).width:0;
    const row=entry=>{
      const note=curveNote(entry);
      return Math.min(width(entry.name),340)+(competition(entry.result).length?22:0)+(note?10+width(note):0);
    };
    return Math.ceil(Math.max(0,...model.rows.map(row))+155);
  }
  function curveSampleTable(model){
    const query=curveUi.query.trim().toLocaleLowerCase(),item=model.item,grouped=model.groups.length>1;
    const shown=model.groups.map(group=>({group,rows:group.rows.filter(row=>row.name.toLocaleLowerCase().includes(query))})).filter(entry=>entry.rows.length);
    if(!shown.length)return '<p class="curve-list-empty">沒有符合的樣本</p>';
    const columns=Math.min(6,Math.max(1,Math.ceil(shown.reduce((count,entry)=>count+entry.rows.length,0)/4)));
    const sortButton=(key,text)=>`<button type="button" class="curve-sort" data-curve-sort="${key}" aria-pressed="${curveUi.sort===key}">${text}</button>`;
    const labels=first=>`<tr${first?'':' aria-hidden="true"'}><th>${first?'<input type="checkbox" data-curve-all aria-label="在圖中顯示全部樣本">':''}</th><th>${first?sortButton('order','樣本'):'樣本'}</th><th class="num">${first?sortButton('area','Area'):'Area'}</th></tr>`;
    const area=row=>finite(row.result.quantitative_value)?row.result.quantitative_value:-Infinity;
    const lifted=curveUi.lifted&&curveUi.lifted===curveUi.pinned?curveUi.lifted:null;
    const sorted=rows=>curveUi.sort==='area'?[...rows].sort((a,b)=>area(b)-area(a)):[...rows].sort((a,b)=>(finite(a.order)?a.order:Infinity)-(finite(b.order)?b.order:Infinity));
    const ordered=rows=>sorted(rows).sort((a,b)=>(b.id===lifted)-(a.id===lifted));
    const body=shown.map(({group,rows})=>{
      const open=!curveUi.collapsed.has(group.name);
      const heading=grouped?`<tr class="curve-group-row"><th colspan="3"><button type="button" class="curve-collapse" data-curve-collapse="${esc(group.name)}" aria-expanded="${open}" aria-label="${open?'收合':'展開'} ${esc(group.name)} 組別"><span class="curve-chevron" aria-hidden="true">›</span>${groupDot(group)}<span class="curve-group-name">${esc(group.name)}</span><span class="curve-group-count" data-curve-count="${esc(group.name)}"></span></button></th></tr>`:'';
      return `<tbody class="curve-sample-group"${open?'':' data-collapsed'}>${heading}${[...ordered(rows.filter(row=>row.available)),...ordered(rows.filter(row=>!row.available))].map(row=>{
        const result=row.result,valued=has(result,'quantitative_value')&&result.quantitative_value!==null,contested=competition(result);
        const risks=result.risk_labels||[];
        const curve=row.requestable?`<button type="button" class="row-action" data-request-curve="${esc(row.id)}" aria-label="讀 ${esc(row.name)} 的 RAW">讀 RAW</button>`:esc(curveNote(row));
        return `<tr class="curve-sample-row${row.plotted?'':' curve-unavailable'}" data-sample-id="${esc(row.id)}"><td><input type="checkbox" data-sample-visible="${esc(row.id)}" aria-label="在圖中顯示 ${esc(row.name)}" ${state.visible.has(row.id)?'checked':''} ${row.plotted?'':'disabled'}></td><td class="cell-sample"><button type="button" class="curve-sample-focus" data-curve-focus="${esc(row.id)}" aria-label="聚焦 ${esc(row.name)}" aria-pressed="false" ${row.plotted?'':'disabled'}><svg class="curve-swatch" aria-hidden="true" viewBox="0 0 28 8">${row.available?`<line x1="1" y1="4" x2="27" y2="4" stroke="${curveColor(item,row.id)}" stroke-width="${emptySample(item,row.id)?1:2.2}" stroke-dasharray="${row.dash}"/>`:''}</svg><span class="curve-sample-name" aria-hidden="true">${esc(row.name)}</span>${contested.length?'<svg class="competition-mark" viewBox="0 0 12 12" aria-hidden="true"><path d="M2.5 11.5V1.2"/><path d="M2.5 1.2h7L7.7 3.8l1.8 2.6h-7z"/></svg>':''}</button>${valued?`<span class="sr-only">${esc(originLabel(result.support_origin))}</span>`:''}${cellExplain([],risks)}${curve?`<span class="cell-curve">${curve}</span>`:''}</td><td class="num">${areaText(result)}</td></tr>`;
      }).join('')}</tbody>`;
    }).join('');
    return `<table class="curve-sample-table" style="--cell-width:${sampleColumnWidth(model)}px;--cell-max:${columns}"><thead>${labels(true)}${labels(false).repeat(columns-1)}</thead>${body}</table>`;
  }
  function syncCurveSelection(){
    const model=curveUi.model;
    const inputs=[...root.querySelectorAll('[data-curve-group]')],counts=[...root.querySelectorAll('[data-curve-count]')];
    for(const group of model.groups){
      const selected=group.plotted.filter(row=>state.visible.has(row.id)).length;
      for(const input of inputs){
        if(input.dataset.curveGroup!==group.name)continue;
        input.checked=selected>0&&selected===group.plotted.length;
        input.indeterminate=selected>0&&selected<group.plotted.length;
        input.disabled=!group.plotted.length;
        input.setAttribute('aria-checked',input.indeterminate?'mixed':String(input.checked));
      }
      for(const count of counts){
        if(count.dataset.curveCount===group.name)count.textContent=`${selected}/${group.plotted.length}`;
      }
    }
    for(const input of root.querySelectorAll('[data-sample-visible]'))input.checked=state.visible.has(input.dataset.sampleVisible);
    const plotted=model.rows.filter(row=>row.plotted),selected=plotted.filter(row=>state.visible.has(row.id)).length,all=root.querySelector('[data-curve-all]');
    if(all){all.checked=selected>0&&selected===plotted.length;all.indeterminate=selected>0&&selected<plotted.length;all.disabled=!plotted.length;}
    if(curveUi.pinned&&!state.visible.has(curveUi.pinned))curveUi.pinned=null;
    applyCurveEmphasis();
  }
  function curveLineOpacity(id){
    const focused=curveUi.hover||curveUi.pinned;
    return focused?(id===focused?1:.15):.92;
  }
  function applyCurveEmphasis(){
    for(const line of root.querySelectorAll('svg[data-curve-chart] polyline[data-sample-id]')){
      line.style.opacity=String(curveLineOpacity(line.dataset.sampleId));
    }
    const focused=curveUi.hover||curveUi.pinned;
    for(const point of root.querySelectorAll('[data-trajectory-sample]')){
      point.style.opacity=String(!focused||point.dataset.trajectorySample===focused?1:.2);
      point.classList.toggle('is-pinned',point.dataset.trajectorySample===curveUi.pinned);
    }
    for(const bounds of root.querySelectorAll('[data-curve-bounds]')){
      bounds.style.display=bounds.dataset.sampleId===(curveUi.hover||curveUi.pinned)?'':'none';
    }
    for(const row of root.querySelectorAll('.curve-sample-row')){
      row.classList.toggle('is-hovered',row.dataset.sampleId===curveUi.hover);
      row.classList.toggle('is-pinned',row.dataset.sampleId===curveUi.pinned);
      row.querySelector('[data-curve-focus]').setAttribute('aria-pressed',String(row.dataset.sampleId===curveUi.pinned));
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
    curveUi.describedElement=null;
    curveUi.hover=null;applyCurveEmphasis();
  }
  function showCurveTooltip(id,event,element,detail='',origin='',fromRow=false){
    const row=curveUi.model.rows.find(row=>row.id===id),tip=$('curve-tooltip');
    if(!row||!tip)return;
    const host=element.closest('dialog[open]')||$('curve-workspace');
    if(tip.parentElement!==host)host.append(tip);
    curveUi.hover=row.plotted?id:null;applyCurveEmphasis();
    const line=(text,className='')=>{const span=document.createElement('span');span.textContent=text;if(className)span.className=className;return span;};
    const lines=[];
    if(!fromRow){
      const name=document.createElement('strong');name.textContent=row.name;
      lines.push(name,line(origin||(row.available?[...new Set(row.curves.map(curveAcquisitionLabel))].join(' / '):'無曲線')));
    }
    const apex=curveUi.model.item.trajectory?.points.find(p=>p.sample_key===id)?.apex_rt_min;
    if(!row.available&&finite(apex))lines.push(line(`原始 RT ${timeValue(apex,'raw')}`));
    if(row.available){
      const rts=[...new Set(row.curves.filter(c=>!fromRow||finite(c.apex_rt)).map(c=>`原始 RT ${finite(c.apex_rt)?timeValue(c.apex_rt,'raw'):'未記錄'}`))];
      if(fromRow)rts.forEach(text=>lines.push(line(text)));
      else{const evidence=document.createElement('span'),published=itemRows(curveUi.model.item).find(r=>r.sample_id===id)||{};setHTML(evidence,[...rts,`正式面積：${areaText(published)}`].join(' · '));lines.push(evidence);}
      for(const text of new Set(row.curves.map(centerNote).filter(Boolean)))lines.push(line(text));
    }
    if(detail)lines.push(line(detail));
    if(row.result.blank_reason==='unresolved')lines.push(line('訊號涉及別列，未單獨定量'));
    for(const entry of competition(row.result))lines.push(line(`${entry.peers.length?'◇ ':''}${entry.label}`,'curve-tooltip-risk'));
    tip.replaceChildren(...lines);
    curveUi.describedElement?.removeAttribute('aria-describedby');
    curveUi.describedElement=null;
    tip.hidden=!lines.length;
    if(!lines.length)return;
    curveUi.describedElement=element;element.setAttribute('aria-describedby',tip.id);
    const bounds=host.getBoundingClientRect(),anchor=element.getBoundingClientRect();
    const left=(event?.clientX??anchor.right)-bounds.left+12,top=(event?.clientY??anchor.top)-bounds.top+16;
    tip.style.left=`${host.scrollLeft+Math.max(8,Math.min(left,bounds.width-tip.offsetWidth-8))}px`;
    tip.style.top=`${host.scrollTop+Math.max(8,Math.min(top,bounds.height-tip.offsetHeight-8))}px`;
  }
  function drawCurveWorkspacePlot(){
    if(destroyed)return;
    const item=curveUi.model.item,track=$('trajectory-plot'),element=$('svg-raw');
    if(track)setHTML(track,trajectoryPlot(item,Math.max(240,track.clientWidth),track.clientHeight));
    if(element){
      setHTML(element,plot(item,'centered',true,Math.max(280,element.clientWidth))+curveWindowNotes(item));
      curveUi.geometry=new WeakMap();
    }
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
  function renderCurveWorkspace(item){
    const model=curveSampleModel(item),plotted=model.rows.some(row=>row.available),unread=model.rows.filter(row=>row.requestable).length;
    hideCurveTooltip();$('curve-tooltip')?.remove();
    curveUi.observer?.disconnect();
    const groups=model.groups.length>1?`<div class="curve-group-options" role="group" aria-label="顯示組別">${model.groups.map(group=>`<label class="curve-group-option"><input type="checkbox" data-curve-group="${esc(group.name)}" aria-label="顯示 ${esc(group.name)} 整組">${groupDot(group)}<span>${esc(group.name)}</span></label>`).join('')}</div>`:'';
    const tools=plotted?`<div class="curve-plot-tools">${signalSwitchMarkup}<button type="button" class="zoom-btn" data-zoom="centered" aria-label="放大層析圖">放大 ↗</button></div>`:'';
    const chart=plotted?`<section class="curve-main" aria-labelledby="curve-main-title"><h3 class="curve-view-title" id="curve-main-title">層析圖（峰頂置中）</h3><div class="svg-container" id="svg-raw"></div></section>`:'';
    const track=hasTrajectory(item)?`<section class="trajectory" aria-labelledby="trajectory-title"><h3 class="curve-view-title" id="trajectory-title">峰頂 RT 軌跡</h3><div class="svg-container" id="trajectory-plot"></div></section>`:'';
    setHTML($('workspace-content'),`<section class="curve-section" id="curve-workspace"><div class="curve-head">${curveLegend(item)}${tools}</div><div class="curve-views">${track}${chart}</div><section class="curve-samples" aria-label="樣本"><div class="curve-list-tools"><input type="search" id="curve-search" aria-label="搜尋樣本名稱" placeholder="搜尋樣本" value="${esc(curveUi.query)}">${groups}<span class="curve-list-actions">${unread>1?`<button type="button" class="row-action" data-request-curve-all>讀其餘 ${unread} 個 RAW</button>`:''}<button type="button" id="curve-clear-focus" data-curve-clear aria-label="解除聚焦" title="解除聚焦" hidden>×</button></span></div><div class="curve-sample-list" id="curve-sample-list">${curveSampleTable(model)}</div></section><div class="curve-tooltip" id="curve-tooltip" role="tooltip" hidden></div></section>`);
    syncSignalSwitch();syncCurveSelection();
    const sized=$('svg-raw')||$('trajectory-plot');
    if(!sized)return;
    drawCurveWorkspacePlot();
    let width=sized.clientWidth;
    curveUi.observer=new ResizeObserver(()=>{
      if(sized.clientWidth!==width){width=sized.clientWidth;drawCurveWorkspacePlot();}
    });
    curveUi.observer.observe(sized);
  }
  function changeCurveVisibility(update){
    hideCurveTooltip();update();syncCurveSelection();drawCurveWorkspacePlot();
  }
  function curveWorkspaceClick(event){
    const request=event.target.closest('[data-request-curve],[data-request-curve-all]');
    if(request){
      const model=curveUi.model;
      onRequestCurves({item_id:model.item.id,sample_ids:request.dataset.requestCurve?[request.dataset.requestCurve]:model.rows.filter(row=>row.requestable).map(row=>row.id)});
      return true;
    }
    const sort=event.target.closest('[data-curve-sort]');
    if(sort){
      curveUi.sort=sort.dataset.curveSort;setHTML($('curve-sample-list'),curveSampleTable(curveUi.model));syncCurveSelection();return true;
    }
    const collapse=event.target.closest('[data-curve-collapse]');
    if(collapse){
      const group=collapse.dataset.curveCollapse,open=curveUi.collapsed.has(group);
      if(open)curveUi.collapsed.delete(group);else curveUi.collapsed.add(group);
      collapse.setAttribute('aria-expanded',String(open));
      collapse.setAttribute('aria-label',`${open?'收合':'展開'} ${group} 組別`);
      collapse.closest('.curve-sample-group').toggleAttribute('data-collapsed',!open);return true;
    }
    if(event.target.closest('[data-curve-clear]')){
      curveUi.pinned=null;hideCurveTooltip();revealPinnedRow();return true;
    }
    const focus=event.target.closest('[data-curve-focus]');
    if(focus){
      const id=focus.dataset.curveFocus;
      curveUi.pinned=curveUi.pinned===id?null:id;
      if(!state.visible.has(id))changeCurveVisibility(()=>state.visible.add(id));
      else applyCurveEmphasis();
      return true;
    }
    const point=event.target.closest('[data-trajectory-sample]')&&nearestTrajectoryPoint(event);
    if(point){
      const id=point.dataset.trajectorySample;
      if(curveUi.model.rows.find(row=>row.id===id)?.plotted){curveUi.pinned=curveUi.pinned===id?null:id;applyCurveEmphasis();revealPinnedRow();}
      return true;
    }
    const svg=event.target.closest('svg[data-curve-chart]');
    if(svg){
      const nearest=nearestCurve(svg,event);
      if(nearest){curveUi.pinned=curveUi.pinned===nearest.line.dataset.sampleId?null:nearest.line.dataset.sampleId;applyCurveEmphasis();revealPinnedRow();}
      return true;
    }
    return false;
  }
  function revealPinnedRow(){
    if(!curveUi.pinned&&!curveUi.lifted)return;
    curveUi.lifted=curveUi.pinned;
    setHTML($('curve-sample-list'),curveSampleTable(curveUi.model));syncCurveSelection();
    if(curveUi.lifted)root.querySelector(`.curve-sample-row[data-sample-id="${CSS.escape(curveUi.lifted)}"]`)?.scrollIntoView({block:'nearest'});
  }
  function nearestTrajectoryPoint(event){
    let nearest=null,distance=Infinity;
    for(const mark of root.querySelectorAll('svg[data-trajectory] [data-trajectory-sample] .trajectory-mark')){
      const box=mark.getBoundingClientRect(),gap=Math.hypot(box.x+box.width/2-event.clientX,box.y+box.height/2-event.clientY);
      if(gap<distance){distance=gap;nearest=mark.closest('[data-trajectory-sample]');}
    }
    return nearest;
  }
  function nearestCurve(svg,event){
    const point=svg.createSVGPoint();point.x=event.clientX;point.y=event.clientY;
    const position=point.matrixTransform(svg.getScreenCTM().inverse()),chart=svg.dataset;
    const left=+chart.chartLeft,top=+chart.chartTop,width=+chart.chartWidth,height=+chart.chartHeight;
    if(position.x<left||position.x>left+width||position.y<top||position.y>top+height)return null;
    let lines=curveUi.geometry?.get(svg);
    if(!lines){
      lines=[...svg.querySelectorAll('polyline[data-sample-id]')].map(line=>({line,points:Array.from(line.points,point=>({x:point.x,y:point.y}))}));
      curveUi.geometry??=new WeakMap();curveUi.geometry.set(svg,lines);
    }
    let nearest=null,distance=Infinity;
    for(const {line,points} of lines){
      if(!points.length||position.x<points[0].x||position.x>points[points.length-1].x)continue;
      let start=0,end=points.length-1;
      while(end-start>1){const middle=(start+end)>>1;if(points[middle].x<=position.x)start=middle;else end=middle;}
      const a=points[start],b=points[end],y=a.y+(b.y-a.y)*(b.x===a.x?0:(position.x-a.x)/(b.x-a.x));
      const gap=Math.abs(position.y-y);
      if(gap<distance){distance=gap;nearest={line,y,rt:+chart.domainStart+(+chart.domainEnd-(+chart.domainStart))*(position.x-left)/width};}
    }
    if(nearest)nearest.signal=+chart.signalLow+(+chart.signalHigh-(+chart.signalLow))*(top+height-nearest.y)/height;
    return nearest;
  }
  if(mode==='curves'){
    root.addEventListener('keydown',event=>{
      if(event.key==='Escape'&&!root.querySelector('dialog[open]')&&(curveUi.pinned||curveUi.hover)){
        event.preventDefault();event.stopPropagation();curveUi.pinned=null;hideCurveTooltip();
      }
    });
    root.addEventListener('click',event=>{
      if(curveWorkspaceClick(event))event.stopPropagation();
    },true);
    $('detail-panel').addEventListener('change',event=>{
      const input=event.target;
      if(input.dataset.curveGroup!==undefined){
        const group=curveUi.model.groups.find(group=>group.name===input.dataset.curveGroup);
        changeCurveVisibility(()=>group.plotted.forEach(row=>{
          if(input.checked)state.visible.add(row.id);else state.visible.delete(row.id);
        }));
      }else if(input.dataset.curveAll!==undefined){
        changeCurveVisibility(()=>{
          state.visible=new Set(input.checked?curveUi.model.rows.filter(row=>row.plotted).map(row=>row.id):[]);
        });
      }else if(input.dataset.sampleVisible&&curveUi.model){
        changeCurveVisibility(()=>{
          if(input.checked)state.visible.add(input.dataset.sampleVisible);else state.visible.delete(input.dataset.sampleVisible);
        });
      }else return;
      event.stopPropagation();
    },true);
    root.addEventListener('input',event=>{
      if(event.target.dataset.inspectorId!=='curve-search')return;
      curveUi.query=event.target.value;hideCurveTooltip();
      setHTML($('curve-sample-list'),curveSampleTable(curveUi.model));syncCurveSelection();
    });
    root.addEventListener('pointerover',event=>{
      const row=event.target.closest('.curve-sample-row');
      if(row)showCurveTooltip(row.dataset.sampleId,event,row.querySelector('[data-curve-focus]'),'','',true);
      const point=event.target.closest('[data-trajectory-sample]');
      if(!point)return;
      const id=point.dataset.trajectorySample,p=curveUi.model.item.trajectory.points.find(p=>p.sample_key===id);
      showCurveTooltip(id,event,point,`進樣順序 ${p.injection_order}`);
    });
    root.addEventListener('pointermove',event=>{
      const svg=event.target.closest('svg[data-curve-chart]');if(!svg)return;
      const nearest=nearestCurve(svg,event);
      if(nearest)showCurveTooltip(nearest.line.dataset.sampleId,event,svg,`距中心 ${timeValue(nearest.rt,'centered')} · 訊號 ≈ ${num(nearest.signal)}`,nearest.line.dataset.curveOrigin);
      else hideCurveTooltip();
    });
    root.addEventListener('pointerout',event=>{
      const region=event.target.closest('.curve-sample-row,svg[data-curve-chart],[data-trajectory-sample]');
      if(region&&!region.contains(event.relatedTarget))hideCurveTooltip();
    });
    root.addEventListener('focusin',event=>{
      const row=event.target.closest('.curve-sample-row');
      if(row)showCurveTooltip(row.dataset.sampleId,null,event.target,'','',true);else hideCurveTooltip();
    });
    root.addEventListener('focusout',event=>{
      const row=event.target.closest('.curve-sample-row');
      if(row&&!row.contains(event.relatedTarget))hideCurveTooltip();
    });
  }
  function plot(item,axis,wide=false,width=0,signal=display.signal,presentation={}){
    const shown=curvesForPlot(item),drawable=shown.flatMap(curve=>seriesList(curve,axis,signal).map(series=>({curve,series})));
    if(!drawable.length&&presentation.emptyMessage)return `<div class="empty-state">${esc(presentation.emptyMessage)}</div>`;
    if(!drawable.length){const chosen=signal==='raw'?'原始訊號':'平滑訊號',noCenter=axis==='centered'&&shown.some(c=>!finite(curveCenter(c)));return `<div class="empty-state"><strong>${noCenter?'未記錄峰頂或完整峰界，無法置中':shown.length?`所選來源未保存${chosen}`:'目前沒有可顯示的曲線'}</strong>${noCenter?'':`<p>${shown.length?'可在上方切換訊號。':'請勾選樣本，或確認來源有保存曲線。'}</p>`}</div>`;}
    const savedWindow=axis==='raw'&&Array.isArray(item.review_rt_window)?item.review_rt_window:null;
    const reviewWindow=mode==='curves'?curveViewWindow(item,axis):axis==='raw'?(state.plotWindow||savedWindow):null;
    let lo=reviewWindow?.[0]??Infinity,hi=reviewWindow?.[1]??-Infinity,lowY=0,highY=0;
    drawable.forEach(({series:s})=>s.rts.forEach((v,i)=>{const y=s.intensities[i];if(finite(v)&&finite(y)&&(!reviewWindow||v>=lo&&v<=hi)){if(!reviewWindow){lo=Math.min(lo,v);hi=Math.max(hi,v);}lowY=Math.min(lowY,y);highY=Math.max(highY,y);}}));
    if(!finite(lo)||!finite(hi))return '<div class="empty-state">未提供成對的時間與訊號數值。</div>';if(lo===hi){lo-=.5;hi+=.5;}if(lowY===highY)highY=lowY+1;
    const W=width||(wide?1060:760),H=presentation.height??(width?420:330),L=62,T=24,IW=W-88,IH=H-82,x=v=>L+(v-lo)/(hi-lo)*IW,y=v=>T+IH-(v-lowY)/(highY-lowY)*IH;
    const clipId=`curve-window-${axis}${mode==='curves'?(width?'-main':'-zoom'):''}`;
    let svg=`<defs><clipPath id="${clipId}"><rect x="${L}" y="${T}" width="${IW}" height="${IH}"/></clipPath></defs><text x="8" y="14" class="plot-label">訊號強度</text>`;
    for(let i=0;i<=4;i++){const v=lowY+(highY-lowY)*i/4;svg+=`<line x1="${L}" y1="${y(v)}" x2="${L+IW}" y2="${y(v)}" class="plot-grid"/><text x="${L-8}" y="${y(v)+4}" text-anchor="end" class="plot-label">${tickNum(v)}</text>`;}
    svg+=`<path d="M${L},${T}V${T+IH}H${L+IW}" class="plot-axis"/>`;
    const ticks=[0,1,2,3,4].map(i=>lo+(hi-lo)*i/4),wholeSeconds=ticks.every(v=>Math.abs(v-Math.round(v))<1e-6);
    ticks.forEach((v,i)=>{svg+=`<text x="${x(v)}" y="${H-32}" text-anchor="${width&&i===0?'start':width&&i===4?'end':'middle'}" class="plot-label">${axis==='centered'?fixed(Math.abs(v)<1e-9?0:v,wholeSeconds?0:1):rt(v)}</text>`;});
    if(axis==='centered'&&lo<=0&&hi>=0)svg+=`<line data-marker="peak-center" x1="${x(0)}" x2="${x(0)}" y1="${T}" y2="${T+IH}" stroke="var(--muted)" stroke-dasharray="4 4"><title>置中參考 · 0 秒</title></line>`;
    const dash=lineDash(item);
    drawable.forEach(({curve,series:s})=>{
      const opacity=mode==='curves'?curveLineOpacity(curve.sample_id):.92;
      const points=s.rts.map((v,i)=>finite(v)&&finite(s.intensities[i])?`${x(v)},${y(s.intensities[i])}`:'').filter(Boolean).join(' ');
      const signalName={raw:'原始訊號',smoothed:'平滑訊號'}[s.kind]||'處理訊號',origin=curveOrigin(item,curve.sample_id);
      const title=mode==='curves'?'':`<title>${esc(sampleName(curve.sample_id))} · ${signalName} · ${esc(originLabel(origin))} · ${esc(curve.stage_label||curve.kind||'保留曲線')}</title>`;
      const style=presentation.curveStyle?.(curve)||{},stroke=style.stroke??curveColor(item,curve.sample_id);
      svg+=`<polyline data-kind="${esc(s.kind)}" data-sample-id="${esc(curve.sample_id)}" data-position-label="${esc(curve.position_label||'')}" data-curve-origin="${esc(curveAcquisitionLabel(curve))}" data-curve-ref="${esc(curve.evidence_ref||'')}" data-support-origin="${originClass(origin)}" clip-path="url(#${clipId})" fill="none" stroke="${stroke}" stroke-width="${style.width??(emptySample(item,curve.sample_id)?1:s.kind==='raw'?1.7:2.2)}" stroke-dasharray="${style.dash??dash(curve,origin)}" opacity="${opacity}" points="${points}">${title}</polyline>`;
      if(presentation.pointLimit>0 && s.rts.filter(v=>v>=lo&&v<=hi).length<=presentation.pointLimit){
        s.rts.forEach((v,i)=>{if(v>=lo&&v<=hi)svg+=`<circle cx="${x(v)}" cy="${y(s.intensities[i])}" r="4" fill="${stroke}" stroke="var(--surface)" stroke-width="2"/>`;});
      }
      if(mode==='curves'){
        const left=curveTime(curve,axis,'bound_left_rt'),right=curveTime(curve,axis,'bound_right_rt');
        if(finite(left)&&finite(right))svg+=`<g data-curve-bounds data-sample-id="${esc(curve.sample_id)}" style="display:none" clip-path="url(#${clipId})"><rect x="${x(left)}" y="${T}" width="${Math.max(0,x(right)-x(left))}" height="${IH}" fill="${stroke}" opacity=".07"/>${[[left,'左峰界'],[right,'右峰界']].map(([v,label])=>`<line x1="${x(v)}" x2="${x(v)}" y1="${T}" y2="${T+IH}" stroke="${stroke}" stroke-dasharray="5 4"><title>${label} ${timeValue(v,axis)}</title></line>`).join('')}</g>`;
      }
    });
    const hoverData=mode==='curves'||presentation.coordinateData?`data-curve-chart="true" data-domain-start="${lo}" data-domain-end="${hi}" data-signal-low="${lowY}" data-signal-high="${highY}" data-chart-left="${L}" data-chart-width="${IW}" data-chart-top="${T}" data-chart-height="${IH}"`:'';
    return `<svg role="img" ${hoverData} aria-label="${timeAxisTitle(axis)}層析圖" viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${svg}<text x="${L+IW/2}" y="${H-6}" text-anchor="middle" class="plot-label">${axis==='centered'?'距中心時間（秒）':`原始 RT（min）`}</text></svg>`;
  }
  const farShift=deviation=>`${deviation>0?'+':'−'}${fixed(Math.abs(deviation),1)} min`;
  const trajectoryPoints=item=>(item.trajectory?.points||[]).filter(p=>finite(p.injection_order)&&finite(p.apex_rt_min));
  const hasTrajectory=item=>trajectoryPoints(item).length>0;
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
    const far=new Set(m.far.map(f=>f.sample_id));
    const L=56,T=24,IW=W-L-16,IH=H-T-58;
    const {x0,x1,y0,y1}=trajectoryRange(item);
    const x=v=>L+(v-x0)/(x1-x0)*IW,y=v=>T+IH-(v-y0)/(y1-y0)*IH;
    let svg=`<text x="8" y="14" class="plot-label">峰頂 RT（min）</text>`;
    const ticks=(lo,hi,count,least=0)=>{const step=[.1,.2,.25,.5,1,2,5,10,20,25,50,100,200,500].find(s=>s>=least&&(hi-lo)/s<=count)||1000;return {step,values:Array.from({length:Math.floor(hi/step)-Math.ceil(lo/step)+1},(_,i)=>(Math.ceil(lo/step)+i)*step)};};
    const rtTicks=ticks(y0,y1,5);
    rtTicks.values.forEach(v=>{svg+=`<line x1="${L}" x2="${L+IW}" y1="${y(v)}" y2="${y(v)}" class="plot-grid"/><text x="${L-6}" y="${y(v)+4}" text-anchor="end" class="plot-label">${fixed(v,String(rtTicks.step).split('.')[1]?.length||0)}</text>`;});
    ticks(x0,x1,6,1).values.forEach(v=>{svg+=`<text x="${x(v)}" y="${H-32}" text-anchor="middle" class="plot-label">${v}</text>`;});
    svg+=`<path d="M${L},${T}V${T+IH}H${L+IW}" class="plot-axis"/><text x="${L+IW/2}" y="${H-6}" text-anchor="middle" class="plot-label">進樣順序</text>`;
    let hits='',marks='',labels='';
    const deviation=new Map(m.far.map(f=>[f.sample_id,f.deviation_min]));
    trajectoryPoints(item).forEach(p=>{
      const sid=p.sample_key;
      if(!state.visible.has(sid))return;
      const cx=x(p.injection_order),cy=y(p.apex_rt_min),circled=far.has(sid),kind=originClass(curveOrigin(item,sid));
      const mark=`<circle class="trajectory-mark" cx="${cx}" cy="${cy}" r="4" ${trajectoryMark(kind,curveColor(item,sid))}/>`;
      const ring=circled?`<circle cx="${cx}" cy="${cy}" r="8" fill="none" stroke="var(--warn)" stroke-width="1.3"/>`:'';
      const target=`data-trajectory-sample="${esc(sid)}" style="cursor:pointer" `;
      hits+=`<g class="trajectory-hit" ${target}><circle cx="${cx}" cy="${cy}" r="8" fill="transparent"/></g>`;
      marks+=`<g ${target}data-support-origin="${kind}" data-trajectory-far="${circled}">${ring}${mark}</g>`;
      if(circled){const end=cx>L+IW*.6,name=sampleById.has(sid)?sampleName(sid):p.sample_stem;labels+=`<text class="far-label" data-far-label="${esc(sid)}" x="${cx+(end?-12:12)}" y="${cy+4}" text-anchor="${end?'end':'start'}">${esc(name)} ${farShift(deviation.get(sid))}</text>`;}
    });
    svg+=hits+marks+labels;
    return `<svg role="img" data-trajectory="true" data-rt-low="${y0}" data-rt-high="${y1}" data-order-low="${x0}" data-order-high="${x1}" data-chart-left="${L}" data-chart-top="${T}" data-chart-width="${IW}" data-chart-height="${IH}" aria-label="進樣順序對峰頂 RT" viewBox="0 0 ${W} ${H}" xmlns="http://www.w3.org/2000/svg">${svg}</svg>`;
  }
  function detail(){
    deltaView?.destroy();deltaView=null;
    const item=items.find(i=>i.id===state.id);if(!item){setHTML($('workspace-content'),'<p class="empty-state">沒有可檢閱的項目。</p>');return;}
    if(item.delta_mass){
      deltaView=window.XicInspectorDeltaMass.mount($('workspace-content'),item,{
        onRequestXic:item.delta_mass.can_read_xic && requestableSamples.has(item.title)
          ? () => onRequestCurves({item_id:item.id, sample_ids:[item.title]})
          : null,
        renderXic(target,window,width,presentation){
          state.plotWindow=window;
          setHTML(target,plot(item,'raw',true,width,'raw',presentation));
        },
      });
      return;
    }
    if(mode==='curves'){
      renderCurveWorkspace(item);
      return;
    }
  }
  $('detail-panel').addEventListener('change',event=>{
    const sample=event.target.dataset.sampleVisible;
    if(!sample)return;
    if(event.target.checked)state.visible.add(sample);else state.visible.delete(sample);
    detail();
  });
  $('detail-panel').addEventListener('click',event=>{
    const item=items.find(i=>i.id===state.id);if(!item)return;
    const zoom=event.target.closest('[data-zoom]');
    if(!zoom)return;
    dialogOpener=zoom;
    $('zoom-title').textContent=`${itemTitle(item)} · 所有可見樣本 · ${timeAxisTitle(zoom.dataset.zoom)}`;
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
      event.preventDefault();event.stopPropagation();dialog.close();
    }
  });
  function syncSignalSwitch(){
    const curves=items.some(item=>item.curves?.length&&!item.delta_mass);
    root.querySelectorAll('.signal-switch').forEach(el=>el.hidden=!curves);
    root.querySelectorAll('[data-signal]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.signal===display.signal)));
  }
  function refreshViews(){displayViews.forEach(view=>view());}
  const showDisplay=()=>{syncSignalSwitch();if(!items.some(item=>item.delta_mass))detail();};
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
  window.XicInspector = Object.freeze({mount, badges});
})();
