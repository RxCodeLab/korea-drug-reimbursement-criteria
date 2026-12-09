let revisionId=0;
const revisionKey=record=>JSON.stringify([record.key,record.sequence,record.effective_date,record.coverage_ordinal]);
const criterionParts=new WeakMap();
const baseCriteria=new WeakMap();
function officialHiraUrl(url){
  if(typeof url!=='string'||/[\\\x00-\x20\x7f]/.test(url)||!/^https:\/\/[a-z.]+(?::[0-9]*)?(?:[/?#]|$)/i.test(url))return '';
  try{
    const parsed=new URL(url);
    if(parsed.protocol==='https:'&&!parsed.port&&!parsed.username&&!parsed.password&&
      ['www.hira.or.kr','repository.hira.or.kr'].includes(parsed.hostname))return parsed.href;
  }catch(error){
    if(!(error instanceof TypeError))throw error;
  }
  return '';
}
function revisionNode(record,latest,primary=false,recent=null,tierLabel=''){
  const hira=Boolean(record.hira_url);
  const revision=el('div',undefined,primary?'criterion-revision is-primary':'criterion-revision');
  const head=el('h4',undefined,'revision');
  const badges=el('span',undefined,'revision-badges');
  const kindDated=!hira&&record.effective_date&&DATED_KINDS.has(record.action);
  if(!kindDated&&record.action&&(!hira||!record.series&&record.action!=='기준'))badges.append(badge(actionLabel(record.action),record.action));
  const member=careDateMember(record);
  const steps=(record.notice_history||[]).filter(step=>['최초 수록','문구 시행','전부개정 문구 시행','변경','삭제'].includes(step.kind))
    .map(({effective_date,notice,url,kind})=>({effective_date,notice,url,...(kind==='삭제'?{kind}:{})}));
  let state;
  if(member){
    state=el('span',undefined,'coverage-state');
    Object.assign(state.dataset,{coverageState:'',kind:member.kind,start:member.valid_from||'',
      end:member.valid_to||'',knownFrom:member.known_from||'',unverified:member.unverified_from||'',
      checked:member.proof.reduce((latest,item)=>item.checked_through>latest?item.checked_through:latest,''),conflicts:JSON.stringify(member.conflicts||[]),
      intervals:JSON.stringify(member.intervals||[])});
    if(member.earlier_unknown)state.dataset.earlierUnknown='true';
    if(member.kind==='operative'&&steps.length&&record.notice_url){
      state.dataset.steps=JSON.stringify(steps);state.dataset.noticeLabel=record.notice_label||'공고';
      revision.dataset.noticeScope='';
    }
    if(member.kind==='snapshot')state.dataset.points=member.proof.map(item=>item.checked_through).join(',');
    coverageDates.paintState(state);
    badges.append(state);
  }
  if(filterHost&&!member){
    const status=el('span','해당일 확인 불가','coverage-state');
    badges.append(status);
  }
  if(filterHost&&primary){
    const member=record.coverageMember;
    const dated=member?.valid_from&&member.kind!=='snapshot'?{...record,effective_date:member.valid_from}:record;
    head.append(el('span',revisionDateText(dated),'criterion-care-date'));
  }
  else head.append(versionHeader(record),' ',badges);
  if(state?.dataset.steps){
    const dates=head.querySelectorAll('.criterion-care-date,.revision-date');
    if(dates[0])dates[0].dataset.noticeRole='date';
    if(dates[1])dates[1].dataset.noticeRole='notice';
  }
  if(recent)head.append(el('span',`${recent.series?"최근 기록":"최근 개정"} ${criterionRevisionDate(recent)}`,'recent-revision'));
  head.id=`revision-${++revisionId}`;head.tabIndex=-1;
  const source=el('p',undefined,'meta revision-source');
  let currentNote=null;
  if(hira){
    let label=record.attribution?.credit||'건강보험심사평가원 보험인정기준';
    if(record.book_pages){
      const [first,last]=record.book_pages;
      label=`책자 ${first===last?first:`${first}~${last}`}쪽 · 심평원 PDF 원문`;
    }
    const board=record.notice_url&&officialHiraUrl(record.notice_url);
    if(board){
      const link=el('a',`${criterionNoticeHeading(record)} 원문 (심평원 게시판)`);
      link.href=board;link.target='_blank';link.rel='noopener';source.append(link);
      if(state?.dataset.steps)link.dataset.noticeRole='link';
      if(record.book_pages)source.append(' · ');
    }
    const url=board&&!record.book_pages?'':officialHiraUrl(record.hira_url);
    const shown=filterHost&&primary&&!record.series?label.replace(/^건강보험심사평가원 보험인정기준 · /,''):label;
    if(url){
      const link=el('a',shown);
      if(shown!==label)link.setAttribute('aria-label',label);
      link.href=url;link.target='_blank';link.rel='noopener';source.append(link);
      if(tierLabel)link.setAttribute('aria-label',`${label} ${tierLabel}`);
    }else if(!board)source.append(shown);
  }else{
    const original=record.series?'보건복지부 보험급여 고시 원문':'보건복지부 고시 원문';
    const link=noticeLink(record.sequence,filterHost&&primary?(criterionNoticeHeading(record)||'').replace(/^고시 /,'')||original:original);
    if(record.source_url)link.href=record.source_url;
    if(tierLabel)link.setAttribute('aria-label',`${link.textContent} ${tierLabel}`);
    source.append(link);
    const newest=newestNotices?.[record.series||''];
    if(member&&newest&&String(record.sequence).split(':')[0]!==newest){
      revision.dataset.currentScope='';
      currentNote=el('span',undefined,'notice-current');currentNote.dataset.noticeCurrent='';currentNote.hidden=true;
    }
  }
  const credit=el('p',undefined,'meta hira-credit');
  if(record.series&&record.attribution){
    const link=el('a',record.attribution.credit),url=officialHiraUrl(record.attribution.url);
    if(url)link.href=url;
    credit.append(link,record.attribution.terms?` · ${record.attribution.terms}`:'');
  }
  const summary=el('summary');
  const openLabel=filterHost&&primary?'기준 본문 보기':record.book_pages?'수록 본문 보기':
    primary?(latest?'최신 기준 본문 보기':'일치 개정 본문 보기'):'기준 본문 펼치기';
  summary.append(el('span',openLabel,'show-body'),el('span','기준 본문 접기','hide-body'));
  if(filterHost&&primary){
    const {area,cancer,line}=criterionFacets(record);
    const row=el('div',undefined,'criterion-facts');
    const areaText=[area,cancer,line].filter(Boolean).join(' · ')||'영역 미확인';
    row.append(el('span',sourceName(record),'criterion-source'),el('span',areaText,'criterion-area'),head,source,badges);
    revision.append(row);
  }else revision.append(head,source);
  if(currentNote){source.append(currentNote);coverageDates?.paintState(state);}
  let attachment;
  if(record.attachment_name){
    const locator=record.source_locator.comparison||record.source_locator;
    const position=[`첨부 ${record.attachment_ordinal}번`,record.attachment_name];
    if('table' in locator)position.push(`표 ${locator.table}`);
    if(locator.rows?.length){
      const [first,last]=locator.rows;
      position.push(`행 ${first===last?first:`${first}~${last}`}`);
    }
    attachment=el('p',position.join(' · '),'meta attachment');
    if(!filterHost||!primary)revision.append(attachment);
  }
  const evidence=[
    record.valid_to?`${dateLabel(record.valid_to)} 종료 (해당일 제외)`:'',
    record.end_unknown?'종료일 미확인':'',
    record.unverified_from?`${dateLabel(record.unverified_from)} 이후 적용 미확인`:'',
    record.partial?'본문 일부만 확인':'',
    record.date_note||'',
  ].filter(Boolean);
  if(evidence.length)revision.append(el('p',evidence.join(' · '),'meta'));
  if(record.notice_history?.length){
    const steps=el('ul');
    for(const step of record.notice_history){
      const item=el('li',`${dateLabel(step.effective_date)} ${step.kind} · 공고 제${step.notice}호`+
        (step.disposition?` · ${step.disposition}`:''));
      if(step.successor_title){
        const path=data.criteria.latest.get(step.successor)?.page_path;
        const name=path?el('a',step.successor_title):document.createTextNode(step.successor_title);
        if(path){name.href=path;name.dataset.coverageLink='';coverageDates?.carry?.(name);}
        item.append(' (대체 요법: ',name,step.successor_scope?` · ${step.successor_scope})`:')');
      }
      item.append(' ');
      const stepUrl=officialHiraUrl(step.url);
      if(stepUrl){const link=el('a','게시판');link.href=stepUrl;link.target='_blank';link.rel='noopener';item.append(link);}
      steps.append(item);
    }
    const history=el('details',undefined,'catalog notice-history');
    history.append(el('summary',`공고별 이력 ${record.notice_history.length}건`),steps);
    revision.append(history);
  }
  if(state?.dataset.steps)coverageDates.paintState(state);
  if(record.link_only){if(filterHost&&primary&&attachment)revision.append(attachment);return revision;}
  if(record.series&&record.attribution)revision.append(credit);
  revision.append(lazyDetails(summary,details=>{
    if(filterHost&&primary){
      if(attachment)details.append(attachment);
      const classification=record.classDisplay||record.class_header;
      if(classification)details.append(el('p',classification,'meta'));
    }
    const {body,hasSections}=noticeBody(record);
    details.append(body);
    if(hasSections||Array.from(record.body).length>=600)details.append(jump('시행일·원문 링크로 돌아가기',head.id));
  },'rev'));
  return revision;
}
function criterionNode(items){
  const article=el('article',undefined,'criterion'),newest=items[0],latest=data.criteria.latest.get(newest.key);
  const heading=el('h3');
  let title=heading;
  if(newest.page_path){
    title=el('a');title.href=newest.page_path;heading.append(title);
    if(coveragePin){
      title.dataset.coverageLink='';
      coverageDates?.carry?.(title);
    }
  }
  const parts=newest.title.split(/(?<=[+/,])(?=\S)/u);
  for(const [index,part] of parts.entries()){
    if(index)title.append(el('wbr'));
    title.append(part);
  }
  const named=(view?.query||'').toLowerCase().split(/\s+/).filter(Boolean)
    .some(term=>`${newest.title} ${newest.aliases||''}`.toLowerCase().includes(term));
  const tierLabel=TIER_LABELS[items.tier]||(items.tier==='related'?'관련 기준':items.tier==='whole_phrase'&&!named?'본문에서 언급':'');
  if(tierLabel)title.append(' ',el('span',tierLabel,'match-tier'));
  article.append(heading);
  const partsByRevision=new Map();
  const drawRevision=(record,primary=false)=>{
    const tierLabel=primary&&!newest.page_path?TIER_LABELS[items.tier]||'':'';
    const revision=revisionNode(record,primary&&latest===record,primary,primary&&latest!==record?latest:null,tierLabel);
    partsByRevision.set(revisionKey(record),revision);
    return revision;
  };
  article.append(drawRevision(newest,true));
  const meta=[];
  if(newest.series_label&&!filterHost)meta.push(newest.series_label);
  if(!filterHost){
    if(newest.classDisplay)meta.push(newest.classDisplay);
    else if(distinctClassHeader(newest))meta.push(newest.class_header);
  }
  const revisionCount=data.criteria.revisionsOf.get(newest.key)||items.length;
  if(!filterHost&&!newest.book_pages)meta.push(newest.hira_url&&revisionCount===1?'기준 1건 수록':`개정 이력 ${revisionCount.toLocaleString()}건`);
  if(meta.length)article.append(el('p',meta.join(' · '),'meta'));
  if(newest.aliases&&!newest.book_pages){
    const[ingredient,brands]=newest.aliases.split('\n');
    article.append(el('p',`식약처 허가 성분명: ${ingredient}`+(brands?` · 허가 품목: ${brands} 등`:''),'meta names'));
  }
  let earlier=null;
  if(items.length>1){
    const older=items.slice(1);
    const label=latest&&newest!==latest?'다른 개정':'이전 개정';
    earlier=lazyDetails(el('summary',`${label} ${older.length.toLocaleString()}건`),details=>{
      for(const record of older)details.append(drawRevision(record));
    },'older');
    article.append(earlier);
  }
  criterionParts.set(article,{items,tier:items.tier,latest,heading,earlier,partsByRevision});
  return article;
}
function careDateMember(record){
  return record.series==='hira_onc'?CoverageDate.noticeMember(record):record.coverageMember;
}
function activeOnCareDate(record){
  const member=careDateMember(record);
  return Boolean(member&&CoverageDate.state(member,coverageDates.current())==='시행 중');
}
function dateFiltered(record){
  return !coverageDates?.inForceOnly?.()||activeOnCareDate(record);
}
function effectiveSearchTerms(terms){
  return terms.map(phrase=>criteriaPhrase(phrase,data.hiraProducts.value?.aliases||{},data.lookup.value));
}
function filteredCriteria(terms){
  const effective=effectiveSearchTerms(terms);
  const brand=brandQuery(data.hiraProducts.value,terms[0]||'');
  const records=(data.criteria.rows||[]).filter(record=>effective.some(term=>
    record.searchFields.some(field=>field.includes(term))||record.nameFields.some(field=>phraseIn(field,term)))
    ||brand&&titleNamesBrand(record.title,brand[0]));
  const candidates=criteriaCandidates(effective);
  const exactEditions=new Map();
  if(coverageDates?.inForceOnly?.()){
    const code=codeKey(effective[0]||'')||effective[0];
    for(const key of candidates.codes){
      const editions=criterionRecordsOf(key).filter(record=>record.cited_codes?.includes(code)&&activeOnCareDate(record));
      if(editions.length)exactEditions.set(key,editions);
    }
    candidates.codes=[...exactEditions.keys()];
  }
  const direct=records.filter(record=>dateFiltered(record)&&matchesFilters(criterionFacets(record))
    &&(!exactEditions.has(record.key)||exactEditions.get(record.key).includes(record)));
  for(const editions of exactEditions.values())for(const record of editions){
    if(!direct.includes(record))direct.push(record);
  }
  const groups=groupCriteria(direct,effective,candidates,key=>criterionRecordsOf(key).filter(dateFiltered),brand);
  if(coverageDates?.current?.())for(const items of groups){
    const active=items.findIndex(activeOnCareDate);
    if(active>0)items.unshift(items.splice(active,1)[0]);
  }
  return groups;
}
function countsComplete(){
  return data.criteria.state==='ready'&&data.documents.state==='ready'&&lookupSettled()&&hiraProductsSettled()&&
    ['ready','short','none'].includes(view.products.state)&&(!coveragePin||data.coverage.state==='ready');
}
function criteriaCount(groups){
  const similar=groups.filter(items=>items.tier==='semantic').length,count=groups.length-similar;
  if(filterHost&&groups.length&&!countsComplete())return '급여기준';
  const extra=similar?` · 유사 기준 ${similar.toLocaleString()}개`:'';
  if(!count)return (coveragePin&&data.coverage.state!=='ready'?'현재 검색 자료에서 일치하는 급여기준 없음':'일치하는 급여기준 없음')+extra;
  return `급여기준 ${count.toLocaleString()}개${coveragePin&&data.coverage.state!=='ready'?' (현재 검색 자료)':''}${extra}`;
}
function similarNote(list){
  if(!list.note){list.note=el('p',SIMILAR_NOTE,'meta similar-note');list.note.id='similar-criteria'}
  return list.note;
}
function criteriaNode(groups){
  const section=el('section',undefined,'block criteria');section.id='sec-criteria';
  const heading=el('h2',criteriaCount(groups));heading.tabIndex=-1;
  section.append(heading);
  if(!groups.length){
    const note=el('p','급여 적용 여부는 ','meta');
    note.append(officialDrugNoticeLink(),'에서 확인하세요.');
    section.append(note);
    return section;
  }
  const more=el('button',undefined,'more');more.type='button';
  section.append(more);
  const list={section,heading,more,cards:new Map(),visible:CRITERIA_LIMIT};
  view.criteriaList=list;
  more.addEventListener('click',()=>{
    const first=view.criteria[list.visible]?.[0].key;
    list.visible+=CRITERIA_LIMIT;
    reconcileCriteria(list,view.criteria);
    const card=list.cards.get(first);
    if(card){card.tabIndex=-1;card.focus()}
  });
  reconcileCriteria(list,groups);
  return section;
}
function relativeFocus(node,ancestor){
  const path=[];
  while(node&&node!==ancestor){
    const parent=node.parentElement;
    if(!parent)return null;
    path.unshift(Array.from(parent.children).indexOf(node));
    node=parent;
  }
  return node===ancestor?path:null;
}
function restoreCriterion(previous,next,focused){
  const old=criterionParts.get(previous),current=criterionParts.get(next);
  const detailsOf=revision=>Array.from(revision.children).find(node=>node.tagName==='DETAILS');
  if(old.earlier?.open&&current.earlier)revealDetails(current.earlier);
  let target=null;
  for(const [key,revision] of old.partsByRevision){
    const details=detailsOf(revision),path=relativeFocus(focused,revision);
    if(!details?.open&&!path)continue;
    if(!current.partsByRevision.has(key)&&current.earlier&&current.items.some(record=>revisionKey(record)===key)){
      revealDetails(current.earlier);
    }
    const replacement=current.partsByRevision.get(key);
    if(!replacement)continue;
    const nextDetails=detailsOf(replacement);
    if(details?.open&&nextDetails)revealDetails(nextDetails);
    if(path)target=path.reduce((node,index)=>node?.children[index],replacement)??replacement.firstElementChild;
  }
  if(target||!relativeFocus(focused,previous))return target;
  if(focused===old.earlier?.firstElementChild&&current.earlier)return current.earlier.firstElementChild;
  next.tabIndex=-1;
  return focused===old.heading.firstElementChild&&current.heading.firstElementChild
    ?current.heading.firstElementChild:next;
}
function reconcileCriteria(list,groups){
  const {section,heading,more,cards}=list;
  const focused=document.activeElement;
  const focusedEntry=[...cards].find(([,article])=>relativeFocus(focused,article));
  const focusedIndex=focusedEntry?groups.findIndex(([row])=>row.key===focusedEntry[0]):-1;
  list.visible=Math.max(list.visible,focusedIndex+1);
  const shown=groups.slice(0,list.visible),keys=new Set(shown.map(([row])=>row.key));
  const matchingKeys=new Set(groups.map(([row])=>row.key));
  section.className=groups.length===1?'block criteria single-criterion':'block criteria';
  const label=criteriaCount(groups);
  if(heading.textContent!==label)heading.textContent=label;
  let focusTarget=focusedIndex>=0?focused:focusedEntry?heading:null;
  for(const [key,article] of cards){
    if(!keys.has(key))article.remove();
    if(!matchingKeys.has(key))cards.delete(key);
  }
  const nodes=[];
  for(const items of shown){
    const key=items[0].key,old=cards.get(key),parts=old&&criterionParts.get(old);
    let article=old;
    if(!parts||old.parentElement!==section||parts.tier!==items.tier||parts.latest!==data.criteria.latest.get(key)||parts.items.length!==items.length||
      items.some((record,i)=>record!==parts.items[i])){
      article=criterionNode(items);
      if(old){
        focusTarget=restoreCriterion(old,article,focused)||focusTarget;
        old.remove();
      }
      cards.set(key,article);
    }
    if(items.tier==='semantic'&&!nodes.includes(list.note))nodes.push(similarNote(list));
    nodes.push(article);
  }
  if(list.note&&!nodes.includes(list.note))list.note.remove();
  for(const [index,node] of nodes.entries()){
    const position=section.children[index+1];
    if(position!==node)section.insertBefore(node,position||more);
  }
  const left=groups.length-shown.length;
  more.hidden=!left;
  if(left)more.textContent=filterHost&&!countsComplete()?'급여기준 더 보기':`남은 급여기준 ${left.toLocaleString()}개 더 보기`;
  if(focused===more&&!left)focusTarget=heading;
  if(focusTarget&&focusTarget!==document.activeElement)focusTarget.focus({preventScroll:true});
}
function updateCriteria(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  view.criteria=filteredCriteria(terms);
  if(view.criteria.length&&view.criteriaList)reconcileCriteria(view.criteriaList,view.criteria);
  else{
    document.getElementById('sec-criteria')?.remove();
    view.criteriaList=null;
    if(view.criteria.length){root.append(criteriaNode(view.criteria));orderSections();}
  }
  updateMfdsNotice();
  renderStatus();
}
async function loadBenefitMembers(){
  if(!coveragePin)return null;
  const response=await fetch(coveragePin.content);
  if(!response.ok)throw new Error('수록 범위 자료를 불러오지 못했습니다.');
  const bytes=await response.arrayBuffer();
  const hash=await crypto.subtle.digest('SHA-256',bytes);
  const hex=Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
  if(hex!==coveragePin.dataset.sha256)throw new Error('수록 범위 자료의 버전이 다릅니다.');
  const view=JSON.parse(new TextDecoder().decode(bytes));
  if(view.schema_version!==1)throw new Error('수록 범위 자료 형식을 확인할 수 없습니다.');
  return new Map([...view.benefit_members,...(view.date_members||[])].map(member=>
    [CoverageDate.memberKey(member.item_id,member.revision_id,member.attachment_ordinal),member]));
}
function applyCriteria(){
  const {raw}=data.criteria;
  const {members}=data.coverage;
  const rows=raw.map(record=>{
    const member=members&&CoverageDate.forRecord(record,members);
    if(member)return searchableCriterion({...record,title:member.title_display||record.title,
      classDisplay:member.path_display?.join(' › '),coverageMember:member});
    if(!baseCriteria.has(record))baseCriteria.set(record,searchableCriterion(record));
    return baseCriteria.get(record);
  }),latest=new Map(),revisionsOf=new Map(),byKey=new Map();
  for(const record of rows){
    const current=latest.get(record.key);if(!current||byNewest(record,current)<0)latest.set(record.key,record);
    revisionsOf.set(record.key,(revisionsOf.get(record.key)||0)+1);
    if(!byKey.has(record.key))byKey.set(record.key,[]);
    byKey.get(record.key).push(record);
  }
  Object.assign(data.criteria,{rows,latest,revisionsOf,byKey,codes:criterionCodePostings(rows),revisions:rows.length,state:'ready'});
  catalogStats.textContent=`수록 이력 ${rows.length.toLocaleString()}건`;
  updateCriteria();
}
async function loadCoverage(){
  if(data.coverage.state==='loading')return;
  data.coverage.state='loading';
  if(view)renderStatus();else setStatus();
  try{
    data.coverage.members=await loadBenefitMembers();
    data.coverage.state='ready';
  }catch(error){
    data.coverage.state='failed';
    console.error(error);
  }
  if(data.coverage.state==='ready'&&data.criteria.state==='ready')applyCriteria();
  else if(view)renderStatus();
  else setStatus();
}
function loadCriteria(){
  data.criteria.state='loading';
  if(view)renderStatus();else setStatus();
  return getJson('search-index.json').then(raw=>{
    data.criteria.raw=raw;
    applyCriteria();
  }).catch(error=>{data.criteria.state='failed';console.error(error);updateCriteria()});
}
