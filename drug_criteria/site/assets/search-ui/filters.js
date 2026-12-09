const filterFields={area:'대상 영역',type:'자료 종류',cancer:'암종',line:'치료차수'};
const documentFacets={type:'관련 고시문 및 첨부자료'};
const productFacets={area:'약제',type:'식약처 허가 품목'};
const hiraFacets={area:'약제',type:'약가기준 품목'};
const bookTypes={hira_onc:'심평원 항암요법',hira_guideline:'심평원 심사지침'};
const ALL_CRITERIA='급여기준 (전체)';
const filterMatches=(facets,key,value)=>key==='type'&&value===ALL_CRITERIA?Boolean(facets.type?.startsWith('급여기준 · ')):facets[key]===value;
function criterionFacets(record){
  const type=`급여기준 · ${bookTypes[record.series]||(record.series_label?`보건복지부 ${record.series_label} 고시`:record.hira_url?'심평원 약제 기준':'보건복지부 약제 고시')}`;
  let area='약제';
  if(record.series==='mohw_benefit')area=record.coverageMember?.domain||'';
  if(record.series==='hira_guideline'){
    const root=(record.class_header||'').split(' › ')[0];
    area=['치료재료','요양병원','질병군'].includes(root)?root:/^제\d+장/.test(root)?'행위':'미분류';
  }
  if(record.series!=='hira_onc')return {area,type};
  const path=(record.class_header||'').split(' › ');
  const cancer=path[1]==='주요 암종별 항암요법'?path[2]?.replace(/^\d+\.\s*/,'').split(/\s*\(/)[0].trim():'';
  const stage=path.find(part=>/(?:^|\.\s*)투여단계\s*:/.test(part));
  const line=stage?.match(/투여단계\s*:\s*(\d+차(?: 이상| 또는 \d+차 이상)?)(?=\s*\(|\s*$)/)?.[1];
  return {area,type,cancer,line};
}
function matchesFilters(facets){
  if(coverageDates?.inForceOnly?.()&&(facets===documentFacets||facets===productFacets||facets===hiraFacets))return false;
  return Object.entries(activeFilters).every(([key,value])=>filterMatches(facets,key,value));
}
function filtersFromUrl(){
  const params=new URLSearchParams(location.search);
  return Object.fromEntries(Object.keys(filterFields).filter(key=>params.get(key)).map(key=>[key,params.get(key)]));
}
function createFilters(host){
  const mobile=matchMedia('(max-width:600px)');
  const open=el('button','필터','filter-open'),panel=el('div',undefined,'filter-panel');
  const fields=el('div',undefined,'filter-fields'),apply=el('button','적용','filter-apply');
  const cancel=el('button','닫기','filter-cancel'),selected=el('div',undefined,'filter-selected');
  const controls=new Map();
  panel.id='filter-options';
  open.setAttribute('aria-controls',panel.id);
  open.type=apply.type=cancel.type='button';
  panel.append(fields,apply,cancel);
  host.append(open,panel,selected);
  let expanded=false;
  function show(next,focus=false){
    expanded=next;
    panel.hidden=mobile.matches&&!next;
    open.setAttribute('aria-expanded',String(next));
    if(focus)(next?controls.values().next().value:open).focus();
  }
  function read(){
    return Object.fromEntries([...controls].filter(([,select])=>select.value).map(([key,select])=>[key,select.value]));
  }
  function commit(next){
    activeFilters=next;
    syncUrl();
    updateCriteria();
  }
  for(const [key,label] of Object.entries(filterFields)){
    const wrap=el('label',undefined,'filter-field'),select=el('select');
    select.setAttribute('aria-label',label);
    select.addEventListener('change',()=>{if(!mobile.matches)commit(read())});
    controls.set(key,select);
    wrap.append(el('span',label),select);
    fields.append(wrap);
  }
  open.addEventListener('click',()=>{update(true);show(!expanded,true)});
  cancel.addEventListener('click',()=>show(false,true));
  panel.addEventListener('keydown',event=>{
    if(event.key==='Escape'&&mobile.matches&&expanded)show(false,true);
  });
  apply.addEventListener('click',()=>{const next=read();show(false,true);commit(next)});
  mobile.addEventListener?.('change',()=>{show(false);update(true)});
  show(false);
  function update(reset=false){
    host.hidden=!view;
    if(!view)return;
    const terms=queryTerms();
    const facets=matching(data.criteria.rows,terms).filter(dateFiltered).map(criterionFacets);
    if(!coverageDates?.inForceOnly?.()){
      if(view.documents.length)facets.push(documentFacets);
      if(view.hiraRows?.length)facets.push(hiraFacets);
      if(view.products.matches?.length)facets.push(productFacets);
    }
    host.hidden=!facets.length&&!Object.keys(activeFilters).length;
    if(host.hidden)return;
    for(const [key,select] of controls){
      const value=expanded&&!reset?select.value:activeFilters[key]||'';
      const options=[...new Set(facets.map(row=>row[key]).filter(Boolean))];
      if(key==='type'&&options.some(option=>option.startsWith('급여기준 · ')))options.push(ALL_CRITERIA);
      if(value&&!options.includes(value))options.push(value);
      options.sort((a,b)=>a.localeCompare(b,'ko',{numeric:true}));
      select.parentElement.hidden=['cancer','line'].includes(key)&&!options.length;
      const signature=JSON.stringify(options);
      if(select.dataset.options!==signature){
        select.dataset.options=signature;
        select.replaceChildren();
        for(const option of ['',...options]){
          const node=el('option',option||'전체');node.value=option;select.append(node);
        }
      }
      select.value=value;
    }
    const signature=JSON.stringify(activeFilters);
    if(selected.dataset.filters===signature)return;
    selected.dataset.filters=signature;
    selected.replaceChildren();
    for(const [key,value] of Object.entries(activeFilters)){
      const remove=el('button',value+' ×','filter-remove');remove.type='button';
      remove.setAttribute('aria-label',`${filterFields[key]} ${value} 해제`);
      remove.addEventListener('click',()=>{
        const next={...activeFilters};delete next[key];commit(next);
        (mobile.matches?open:controls.get(key)).focus();
      });
      selected.append(remove);
    }
    if(Object.keys(activeFilters).length){
      const clear=el('button','필터 모두 해제','filter-clear');clear.type='button';
      clear.addEventListener('click',()=>{commit({});(mobile.matches?open:controls.get('area')).focus()});
      selected.append(clear);
    }
  }
  return update;
}
