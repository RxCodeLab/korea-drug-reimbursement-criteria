let revisionId=0;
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
function revisionNode(record,latest,primary=false,recent=null){
  const hira=Boolean(record.hira_url);
  const revision=el('div',undefined,primary?'criterion-revision is-primary':'criterion-revision');
  const head=el('h4',undefined,'revision');
  const badges=el('span',undefined,'revision-badges');
  if(hira&&!record.series)badges.append(badge('수록 기준'));
  else if(!hira&&latest&&record.effective_date)badges.append(badge('최신','latest'));
  if(!hira||!record.series&&record.action!=='기준')badges.append(badge(actionLabel(record.action),record.action));
  if(record.coverageMember){
    const member=record.coverageMember;
    const state=el('span',undefined,'coverage-state');
    Object.assign(state.dataset,{coverageState:'',kind:member.kind,start:member.valid_from||'',
      end:member.valid_to||'',unverified:member.unverified_from||'',
      checked:member.proof[0]?.checked_through||'',conflicts:JSON.stringify(member.conflicts||[])});
    coverageDates.paintState(state);
    badges.append(state);
  }
  head.append(versionHeader(record,' '),badges);
  if(recent)head.append(el('span',`${recent.series?"최근 기록":"최근 개정"} ${criterionRevisionDate(recent)}`,'recent-revision'));
  head.id=`revision-${++revisionId}`;head.tabIndex=-1;
  const source=el('p',undefined,'meta revision-source');
  if(hira){
    let label=record.attribution?.credit||'건강보험심사평가원 보험인정기준';
    if(record.book_pages){
      const [first,last]=record.book_pages;
      label=`책자 ${first===last?first:`${first}~${last}`}쪽 · 심평원 PDF 원문`;
    }
    const url=officialHiraUrl(record.hira_url);
    if(url){
      const link=el('a',label);
      link.href=url;link.target='_blank';link.rel='noopener';source.append(link);
    }else source.append(label);
  }else{
    const link=noticeLink(record.sequence,record.series?'보건복지부 보험급여 고시 원문':'보건복지부 고시 원문');
    if(record.source_url)link.href=record.source_url;
    source.append(link);
  }
  const credit=el('p',undefined,'meta hira-credit');
  if(record.series&&record.attribution){
    const link=el('a',record.attribution.credit),url=officialHiraUrl(record.attribution.url);
    if(url)link.href=url;
    credit.append(link,record.attribution.terms?` · ${record.attribution.terms}`:'');
  }
  const summary=el('summary');
  const openLabel=record.book_pages?'수록 본문 보기':
    primary?(latest?'최신 기준 본문 보기':'일치 개정 본문 보기'):'기준 본문 펼치기';
  summary.append(el('span',openLabel,'show-body'),el('span','기준 본문 접기','hide-body'));
  revision.append(head,source);
  if(record.attachment_name){
    const locator=record.source_locator.comparison||record.source_locator;
    const position=[`첨부 ${record.attachment_ordinal}번`,record.attachment_name];
    if('table' in locator)position.push(`표 ${locator.table}`);
    if(locator.rows?.length){
      const [first,last]=locator.rows;
      position.push(`행 ${first===last?first:`${first}~${last}`}`);
    }
    revision.append(el('p',position.join(' · '),'meta attachment'));
  }
  const evidence=[
    record.valid_to?`${dateLabel(record.valid_to)} 종료 (해당일 제외)`:'',
    record.end_unknown?'종료일 미확인':'',
    record.unverified_from?`${dateLabel(record.unverified_from)} 이후 적용 미확인`:'',
    record.partial?'본문 일부만 확인':'',
  ].filter(Boolean);
  if(evidence.length)revision.append(el('p',evidence.join(' · '),'meta'));
  if(record.link_only)return revision;
  if(record.series&&record.attribution)revision.append(credit);
  revision.append(lazyDetails(summary,details=>{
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
  }
  const parts=newest.title.split(/(?<=[+/,])(?=\S)/u);
  for(const [index,part] of parts.entries()){
    if(index)title.append(el('wbr'));
    title.append(part);
  }
  article.append(heading);
  article.append(revisionNode(newest,latest===newest,true,latest!==newest?latest:null));
  const meta=[];
  if(newest.series_label)meta.push(newest.series_label);
  if(newest.classDisplay)meta.push(newest.classDisplay);
  else if(distinctClassHeader(newest))meta.push(newest.class_header);
  const revisionCount=data.criteria.revisionsOf.get(newest.key)||items.length;
  if(!newest.book_pages)meta.push(newest.hira_url&&revisionCount===1?'기준 1건 수록':`개정 이력 ${revisionCount.toLocaleString()}건`);
  if(meta.length)article.append(el('p',meta.join(' · '),'meta'));
  if(newest.aliases&&!newest.book_pages){
    const[ingredient,brands]=newest.aliases.split('\n');
    article.append(el('p',`식약처 허가 성분명: ${ingredient}`+(brands?` · 허가 품목: ${brands} 등`:''),'meta names'));
  }
  if(items.length>1){
    const older=items.slice(1);
    article.append(lazyDetails(el('summary',`이전 개정 ${older.length.toLocaleString()}건`),details=>{for(const record of older)details.append(revisionNode(record,false))},'older'));
  }
  return article;
}
function criteriaNode(groups){
  const section=el('section',undefined,groups.length===1?'block criteria single-criterion':'block criteria');section.id='sec-criteria';
  section.append(el('h2',groups.length?`급여기준 ${groups.length.toLocaleString()}개`:'일치하는 급여기준 없음'));
  if(!groups.length){
    const note=el('p','급여 적용 여부는 ','meta');
    note.append(officialDrugNoticeLink(),'에서 확인하세요.');
    section.append(note);
    return section;
  }
  paged(section,groups.length,CRITERIA_LIMIT,(i,frag)=>frag.append(criterionNode(groups[i])),left=>`남은 급여기준 ${left}개 더 보기`);
  return section;
}
function updateCriteria(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  view.criteria=groupCriteria(matching(data.criteria.rows,terms),terms);
  document.getElementById('sec-criteria')?.remove();
  if(view.criteria.length)root.prepend(criteriaNode(view.criteria));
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
  return new Map(view.benefit_members.map(member=>[CoverageDate.memberKey(member.item_id,member.revision_id),member]));
}
function applyCriteria(){
  const {raw}=data.criteria;
  const {members}=data.coverage;
  const rows=raw.map(record=>{
    const member=members&&CoverageDate.forRecord(record,members);
    return searchableCriterion(member?{...record,title:member.title_display,
      classDisplay:member.path_display.join(' › '),coverageMember:member}:record);
  }),latest=new Map(),revisionsOf=new Map();
  for(const record of rows){
    const current=latest.get(record.key);if(!current||byNewest(record,current)<0)latest.set(record.key,record);
    revisionsOf.set(record.key,(revisionsOf.get(record.key)||0)+1);
  }
  Object.assign(data.criteria,{rows,latest,revisionsOf,revisions:rows.length,state:'ready'});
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
