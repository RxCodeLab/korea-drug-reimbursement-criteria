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
  if(hira)badges.append(badge('수록 기준'));
  else if(latest)badges.append(badge('최신','latest'));
  if(!hira||record.action!=='기준')badges.append(badge(actionLabel(record.action),record.action));
  head.append(versionHeader(record,''),badges);
  if(recent)head.append(el('span',`최근 개정 ${dateLabel(recent.effective_date)} 시행`,'recent-revision'));
  head.id=`revision-${++revisionId}`;head.tabIndex=-1;
  const source=el('p',undefined,'meta revision-source');
  if(hira){
    const label='건강보험심사평가원 보험인정기준';
    source.append(el('span','기준 본문 출처 ·','source-label'),' ');
    const url=officialHiraUrl(record.hira_url);
    if(url){
      const link=el('a',label);
      link.href=url;link.target='_blank';link.rel='noopener';source.append(link);
    }else source.append(label);
  }else source.append(noticeLink(record.sequence,'보건복지부 고시 원문'));
  const summary=el('summary');
  const openLabel=primary?(latest?'최신 기준 본문 보기':'일치 개정 본문 보기'):'기준 본문 펼치기';
  summary.append(el('span',openLabel,'show-body'),el('span','기준 본문 접기','hide-body'));
  revision.append(head,source,lazyDetails(summary,details=>{
    const {body,hasSections}=noticeBody(record);
    if(!hira)details.append(el('p',`첨부 자료: ${record.source_name}`,'meta attachment'));
    details.append(body);
    if(hasSections||Array.from(record.body).length>=600)details.append(jump('시행일·원문 링크로 돌아가기',head.id));
  },'rev'));
  return revision;
}
function criterionNode(items){
  const article=el('article',undefined,'criterion'),newest=items[0],latest=data.criteria.latest.get(newest.key);
  article.append(el('h3',newest.title));
  article.append(revisionNode(newest,latest===newest,true,latest!==newest?latest:null));
  if(items.length>1){
    const older=items.slice(1);
    article.append(lazyDetails(el('summary',`이전 개정 ${older.length.toLocaleString()}건`),details=>{for(const record of older)details.append(revisionNode(record,false))},'older'));
  }
  const meta=[];
  if(distinctClassHeader(newest))meta.push(newest.class_header);
  const revisionCount=data.criteria.revisionsOf.get(newest.key)||items.length;
  meta.push(newest.hira_url&&revisionCount===1?'기준 1건 수록':`개정 이력 ${revisionCount.toLocaleString()}건`);
  article.append(el('p',meta.join(' · '),'meta'));
  if(newest.aliases){
    const[ingredient,brands]=newest.aliases.split('\n');
    article.append(el('p',`식약처 허가 성분명: ${ingredient}`+(brands?` · 허가 품목: ${brands} 등`:''),'meta names'));
  }
  return article;
}
function criteriaNode(groups){
  const section=el('section',undefined,'block');section.id='sec-criteria';
  section.append(el('h2',`급여기준 ${groups.length.toLocaleString()}개`));
  paged(section,groups.length,CRITERIA_LIMIT,(i,frag)=>frag.append(criterionNode(groups[i])),left=>`남은 급여기준 ${left}개 더 보기`);
  return section;
}
function render(){
  const terms=queryTerms();
  if(view&&view.query===terms.join(' ')){
    if(view.products.state==='failed')showProducts(view,productTerms(terms));
    return;
  }
  root.replaceChildren();intro.hidden=terms.length>0;view=null;
  const layout=terms.length?'has-results':'';
  if(document.body.className!==layout){
    if(terms.length)sectionRecovery.parentElement.after(searchGuidance);
    else intro.before(searchGuidance);
    document.body.className=layout;
  }
  document.title=terms.length?`${committedQuery.trim()} - ${pageTitle}`:pageTitle;
  if(!terms.length){
    setStatus();
    return;
  }
  const products=productTerms(terms);
  const productState=products.length?'loading':terms.some(term=>Array.from(term).length<2)?'short':'none';
  view={query:terms.join(' '),criteria:groupCriteria(matching(data.criteria.rows,terms),terms),
        products:{state:productState},documents:matching(data.documents.rows,terms)};
  if(view.criteria.length)root.append(criteriaNode(view.criteria));
  view.documentsSection=documentsNode(view.documents);
  if(view.documentsSection)root.append(view.documentsSection);
  if(products.length)showProducts(view,products);
  else renderStatus();
  ensureDocuments();
}
function updateCriteria(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  view.criteria=groupCriteria(matching(data.criteria.rows,terms),terms);
  document.getElementById('sec-criteria')?.remove();
  if(view.criteria.length)root.prepend(criteriaNode(view.criteria));
  renderStatus();
}
function loadCriteria(){
  data.criteria.state='loading';
  if(view)renderStatus();else setStatus();
  return getJson('search-index.json').then(raw=>{
    const rows=raw.map(searchableCriterion),latest=new Map(),revisionsOf=new Map();
    for(const record of rows){
      const current=latest.get(record.key);if(!current||byNewest(record,current)<0)latest.set(record.key,record);
      revisionsOf.set(record.key,(revisionsOf.get(record.key)||0)+1);
    }
    data.criteria={rows,latest,revisionsOf,revisions:rows.length,state:'ready'};
    catalogStats.textContent=`개정 이력 ${rows.length.toLocaleString()}건 수록`;
  }).catch(error=>{data.criteria.state='failed';console.error(error)}).then(updateCriteria);
}
