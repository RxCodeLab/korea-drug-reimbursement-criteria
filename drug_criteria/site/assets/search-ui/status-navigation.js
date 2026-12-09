function updateScrollMargin(){
  const height=barInput.getBoundingClientRect().height;
  document.body.style.setProperty('--search-scroll-margin',`${height+12}px`);
}
function jump(label,id){
  const a=el('a',label,'jump-link');a.href=`#${id}`;
  a.addEventListener('click',event=>{
    event.preventDefault();const target=document.getElementById(id);if(!target)return;
    if(target.tagName==='DETAILS'&&!target.open){
      target.addEventListener('toggle',()=>{
        if(target.open&&document.activeElement===target.firstElementChild)target.scrollIntoView({block:'start'});
      },{once:true});
      target.open=true;
    }
    let ancestor=target.tagName==='SUMMARY'?target.parentElement:target;
    while((ancestor=ancestor.parentElement)){
      if(ancestor.tagName==='DETAILS')ancestor.open=true;
    }
    updateScrollMargin();
    const focused=target.tagName==='DETAILS'?target.firstElementChild:target;
    if(focused===target&&target.tagName!=='SUMMARY')target.tabIndex=-1;
    focused.focus({preventScroll:true});
    target.scrollIntoView({block:'start'});
  });
  return a;
}
function updateRows(container,rows,entries){
  const keys=new Set(entries.map(([key])=>key));
  for(const [key,node] of rows){
    if(keys.has(key))continue;
    node.remove();
    rows.delete(key);
  }
  entries.forEach(([key,create],index)=>{
    if(rows.has(key))return;
    const node=create();
    container.insertBefore(node,container.children[index]||null);
    rows.set(key,node);
  });
}
const resultCountLabel=(label,n,unit)=>`${label} ${n.toLocaleString()}${unit} 보기`;
const documentsLabel='관련 고시문 및 첨부자료';
function setStatus(links=[],empty=false){
  updateRows(counts,countRows,links);
  const failures=sourceFailures();
  const criteriaFailure=failures.find(failure=>failure.id==='criteria');
  const allFailed=Boolean(view&&criteriaFailure)&&data.documents.state==='failed'&&hiraProductsSettled()&&
    !view.hiraRows?.length&&view.products.state!=='loading'&&view.products.state!=='ready';
  const top=allFailed?failures.filter(failure=>failure.id!=='coverage'):criteriaFailure?[criteriaFailure]:[];
  const local=failures.filter(failure=>!top.includes(failure));
  updateRows(status,statusRows,stateNotes(empty,local));
  const documentCount=view?.documents.length||0;
  updateRows(recovery,recoveryRows,top.length?[[`${top.map(failure=>failure.id+failure.message).join('|')}:${documentCount}:${view?.query}:${matchesFilters(documentFacets)}`,()=>{
    const panel=failurePanel(allFailed?'검색 자료를 불러오지 못했습니다':criteriaFailure.message,top);
    if(documentCount&&matchesFilters(documentFacets)){
      const link=jump(filterHost?documentsLabel:resultCountLabel(documentsLabel,documentCount,'건'),'sec-docs');
      link.className='jump-link recovery-documents';panel.append(link);
    }
    return panel;
  }]]:[]);
  updateRows(sectionRecovery,sectionRecoveryRows,local.map(failure=>[`${view?.query}:${failure.id}:${failure.message}`,()=>{
    const panel=failurePanel(failure.label,[failure]);
    panel.id=`recovery-${failure.id}`;
    return panel;
  }]));
}
function retryButton(label,retry){
  const button=el('button',`${label} 다시 불러오기`,'retry');button.type='button';
  button.addEventListener('click',retry);
  return button;
}
function retryNote(label,message,retry){
  const note=el('span',`${message} `);
  note.append(retryButton(label,retry));
  return note;
}
function failurePanel(title,failures){
  const panel=el('section',undefined,'search-failure');
  panel.append(el('h2',title));
  for(const {label,message,retry} of failures){
    const row=el('div',undefined,'failure-source');
    if(message!==title)row.append(el('p',message));
    row.append(retryButton(label,retry));
    panel.append(row);
  }
  return panel;
}
function sourceFailures(){
  const failures=[];
  if(data.criteria.state==='failed')failures.push({id:'criteria',label:'급여기준',
    message:'급여기준을 불러오지 못했습니다',retry:loadCriteria});
  const current=view;
  if(['failed','stale'].includes(current?.products.state))failures.push({id:'mfds',label:'식약처 허가 품목',
    message:'식약처 허가 품목을 불러오지 못했습니다.'+(current.products.state==='stale'
      ?' 사이트가 갱신되었습니다. 계속 실패하면 새로고침해 주세요.':''),
    retry:()=>showProducts(current,mfdsSearchTerms([current.query]))});
  if(data.coverage.state==='failed')failures.push({id:'coverage',label:'수록 범위 자료',
    message:'수록 범위 자료를 불러오지 못했습니다.',retry:loadCoverage});
  if(current&&data.hiraProducts.state==='failed')failures.push({id:'hira-products',label:'약가기준 품목',
    message:'약가기준 품목을 불러오지 못했습니다.',retry:()=>loadHiraProducts(true)});
  if(current&&data.lookup.state==='failed')failures.push({id:'lookup',label:'유사 기준 자료',
    message:'유사 기준 자료를 불러오지 못했습니다.',retry:()=>loadLookup(true)});
  if(current&&data.documents.state==='failed')failures.push({id:'docs',label:'관련 문서 검색 자료',
    message:'관련 문서 검색 자료를 불러오지 못했습니다.',retry:retryDocuments});
  return failures;
}
function stateNotes(empty,localFailures){
  const notes=[];
  const message=(key,text)=>notes.push([key,()=>el('p',text)]);
  if(data.criteria.state==='loading')message('criteria-loading','급여기준 검색 자료를 불러오는 중…');
  if(data.coverage.state==='loading')message('coverage-loading','수록 범위 자료를 불러오는 중…');
  if(view&&PRODUCT_NOTES[view.products.state])message(`products:${view.products.state}`,PRODUCT_NOTES[view.products.state]);
  if(view&&data.documents.state==='idle')message('documents-idle','관련 문서 검색 자료를 기다리는 중…');
  if(view&&data.documents.state==='loading')message('documents-loading','관련 문서 검색 자료를 불러오는 중…');
  if(view&&data.hiraProducts.state==='loading')message('hira-products-loading','약가기준 품목을 불러오는 중…');
  if(view&&data.lookup.state==='loading')message('lookup-loading','유사 기준 자료를 불러오는 중…');
  for(const failure of localFailures){
    if(failure.id==='mfds'){
      notes.push(['failed:mfds',()=>{
        const note=el('p','식약처 허가 품목 검색 결과를 불러오지 못했습니다.');
        note.append(' ',jump('식약처 복구로 이동','recovery-mfds'));
        return note;
      }]);
    }else message(`failed:${failure.id}`,failure.message);
  }
  if(empty)notes.push([`empty:${view.query}:${data.coverage.state}:${JSON.stringify(activeFilters)}`,()=>{
    const empty=el('section',undefined,'empty'),edit=el('button','검색어 수정','retry');
    edit.type='button';edit.addEventListener('click',()=>{q.focus();q.select()});
    const note=el('p',Object.keys(activeFilters).length?'필터를 해제하거나 조건을 바꿔 보세요.':'기준명, 성분명, 제품명, 보험코드, 고시번호 또는 YYYY-MM-DD 형식의 시행일로 다시 검색해 보세요.');
    const source=el('p',undefined,'empty-official-source');
    source.append(officialDrugNoticeLink(),' 또는 ',officialHiraCriteriaLink(),'에서 급여기준을 확인하세요.');
    if(coveragePin){
      const scope=el('a','수록 범위');scope.href='coverage/index.html';scope.dataset.coverageLink='';
      coverageDates?.carry?.(scope);
      source.prepend(scope,' · ');
    }
    empty.append(el('h2',data.coverage.state==='failed'?'현재 불러온 검색 자료에서 일치 결과 없음':
      coveragePin?'검색 결과 0건 · 수록 자료에서 찾지 못했습니다':'일치 결과 0건'),note,source,edit);
    return empty;
  }]);
  return notes;
}
const syncUrl=()=>{
  if(!coveragePin&&!filterHost){
    history.replaceState(null,'',queryTerms().length?`?q=${encodeURIComponent(committedQuery.trim())}`:location.pathname);
    return;
  }
  const url=new URL(location.href);
  if(queryTerms().length)url.searchParams.set('q',committedQuery.trim());else url.searchParams.delete('q');
  if(filterHost)for(const key of Object.keys(filterFields)){
    if(activeFilters[key])url.searchParams.set(key,activeFilters[key]);else url.searchParams.delete(key);
  }
  history.replaceState(null,'',url);
  coverageDates?.refreshLinks();
};
let renderTimer=null;const scheduleRender=()=>{clearTimeout(renderTimer);renderTimer=setTimeout(render,150)};
function render(){
  const terms=queryTerms();
  if(view&&view.query===terms.join(' ')){
    if(view.products.state==='failed')showProducts(view,mfdsSearchTerms(terms));
    return;
  }
  root.replaceChildren();intro.hidden=terms.length>0;view=null;
  data.hiraProducts={state:'idle',value:null};
  const layout=terms.length?'has-results':'';
  if(document.body.className!==layout)document.body.className=layout;
  document.title=terms.length?`${committedQuery.trim()} - ${pageTitle}`:pageTitle;
  if(!terms.length){
    updateFilters?.();
    setStatus();
    return;
  }
  const products=mfdsSearchTerms(terms);
  const productState=products.length?'loading':terms.some(term=>Array.from(term).length<2)?'short':'none';
  const effective=effectiveSearchTerms(terms);
  view={query:terms.join(' '),criteria:filteredCriteria(terms),
        products:{state:productState},documentTerms:effective.join(' '),documents:matching(data.documents.rows,effective)};
  if(view.criteria.length)root.append(criteriaNode(view.criteria));
  view.documentsSection=documentsNode(view.documents,effective);
  if(view.documentsSection)root.append(view.documentsSection);
  if(products.length)showProducts(view,products);
  else renderStatus();
  showTargets(view);
  ensureDocuments();
  if(data.lookup.state==='idle')loadLookup();
  if(data.hiraProducts.state==='idle')loadHiraProducts();
}
function renderStatus(){
  updateFilters?.();
  placeHiraProducts();
  const showProductsSection=matchesFilters(productFacets);
  const showDocumentsSection=matchesFilters(documentFacets);
  const productsSection=document.getElementById('sec-mfds');
  if(productsSection)productsSection.hidden=!showProductsSection;
  if(view.documentsSection)view.documentsSection.hidden=!showDocumentsSection;
  const productCount=showProductsSection&&view.products.state==='ready'?view.products.matches.length:0;
  const complete=data.criteria.state==='ready'&&data.documents.state==='ready'&&lookupSettled()&&hiraProductsSettled()&&['ready','short','none'].includes(view.products.state);
  const hiraCount=matchesFilters(hiraFacets)?view.hiraRows?.length||0:0;
  const documentCount=showDocumentsSection?view.documents.length:0;
  const coveragePending=coveragePin&&['idle','loading'].includes(data.coverage.state);
  const provisional=coveragePin&&data.coverage.state!=='ready';
  const hasCounts=!filterHost||countsComplete();
  if(filterHost&&view.criteriaList&&!view.criteriaList.more.hidden){
    const left=view.criteria.length-view.criteriaList.visible;
    view.criteriaList.more.textContent=hasCounts?`남은 급여기준 ${left.toLocaleString()}개 더 보기`:'급여기준 더 보기';
  }
  const title=view.documentsSection?.firstElementChild?.firstElementChild;
  if(filterHost&&title?.firstElementChild)title.firstElementChild.textContent=hasCounts
    ?`${documentsLabel} ${documentCount.toLocaleString()}건`:documentsLabel;
  const heading=document.getElementById('sec-criteria')?.firstElementChild;
  if(heading){
    const label=criteriaCount(view.criteria);
    if(heading.textContent!==label)heading.textContent=label;
  }
  const similar=view.criteria.filter(items=>items.tier==='semantic'),direct=view.criteria.filter(items=>items.tier!=='semantic');
  const documentsOnly=complete&&!provisional&&documentCount>0&&!view.criteria.length&&!productCount&&!hiraCount;
  const count=(n,label,unit,id,destinationLabel)=>{
    if(!n)return null;
    const shortcut=documentsOnly&&id==='sec-docs';
    const text=!hasCounts?label:destinationLabel||(shortcut?'고시 목록으로 이동':`${label} ${n.toLocaleString()}${unit}`);
    const link=countRows.get(id)||jump(text,id);
    if(link.textContent!==text)link.textContent=text;
    link.className=shortcut?'jump-link documents-shortcut':'jump-link';
    return [id,()=>link];
  };
  const {productName,productSummaryCount}=view.products;
  const productLabel=productName&&productSummaryCount===1?`${productName} 허가 정보`:null;
  const hiraLink=count(hiraCount,'약가기준 품목','개','sec-hira-products');
  const hiraLeads=Boolean(view.productsLead);
  const links=[
    hiraLeads?hiraLink:null,
    direct.length?count(direct.length,'급여기준','개','sec-criteria',provisional?criteriaCount(direct):null):
      hiraLeads&&document.getElementById('product-criterion')?count(1,'급여기준','개','product-criterion'):null,
    count(similar.length,'유사 기준','개',view.criteriaList?.note?.parentElement?'similar-criteria':'sec-criteria'),
    hiraLeads?null:hiraLink,
    count(productCount,'식약처 허가 품목','개',productName?'mfds-product':'sec-mfds',productLabel),
    data.criteria.state!=='failed'&&count(documentCount,'관련 고시문 및 첨부자료','건','sec-docs'),
  ].filter(Boolean);
  const empty=complete&&!coveragePending&&!links.length;
  setStatus(links,empty);
  updateDocumentScope(documentsOnly&&!Object.keys(activeFilters).length);
}
