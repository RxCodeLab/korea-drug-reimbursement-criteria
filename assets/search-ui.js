// DOM rendering. render_index_page substitutes placeholders by plain string replace, so never spell them out in comments.
const {MFDS_GROUP_LIMIT,CRITERIA_LIMIT,TRUNCATED,dateLabel,searchableCriterion,distinctClassHeader,byNewest,groupsBy,groupCriteria,buildMfdsIndex,matchMfds,materializeMfds,indicationGroups,productTerms,productResults,searchTerms,groupRepresentative,shortProductName,numberedLines,ingredientLabel}=SearchCore;
const q=document.querySelector('#q'),bar=document.querySelector('.bar'),counts=document.querySelector('#result-counts'),status=document.querySelector('#status'),root=document.querySelector('#results'),intro=document.querySelector('#intro');
const pageTitle=document.title;
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n};
const actionLabels=__ACTION_LABELS__;
const actionLabel=action=>actionLabels[action]??action;
const roleRanks=__ROLE_RANKS__;
const productSuffixes=__PRODUCT_SUFFIXES__;
const roleRank=role=>roleRanks[role]??Object.keys(roleRanks).length;
// Keeps the date and notice number from breaking at their hyphens on narrow screens.
const versionHeader=(record,separator=' · ')=>{
  const header=document.createDocumentFragment();
  header.append(el('span',`${dateLabel(record.effective_date)} 시행`,'revision-date'),separator,
    el('span',`${record.hira_url?' · 관련 ':''}고시 제${record.notice_number}호`,'revision-date'));
  return header;
};
const noticeLink=(seq,label='국가법령정보센터 원문')=>{const a=el('a',label);a.href=`https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=${encodeURIComponent(seq)}`;a.target='_blank';a.rel='noopener';return a};
// data-kind selects the badge color in CSS.
const badge=(text,kind)=>{const n=el('span',text,'badge');if(kind)n.dataset.kind=kind;return n};
const byRole=(a,b)=>roleRank(a.role)-roleRank(b.role)||a.ordinal-b.ordinal;
function groupDocuments(records){return groupsBy(records,'sequence').map(items=>items.sort(byRole)).sort((a,b)=>byNewest(a[0],b[0]))}
// Builds the content on first open; bodies can be tens of KB each.
function lazyDetails(summary,build,cls){
  const details=el('details',undefined,cls);details.append(summary);
  let built=false;
  details.addEventListener('toggle',()=>{if(!details.open||built)return;built=true;build(details)});
  return details;
}
const bodyText=record=>record.body+(record.truncated?TRUNCATED:'');
const noticeHeading=/(?:^|(?<=[\r\n]))([ \t]{0,2}(?:[가나다라마바사아자차카타파하]|[1-9][0-9]?)\.)[ \t]+\S[^\r\n]*/g;
const noticeLineBreak=/(?:\r\n|\r(?!\n)|\n)/;
const hiraBodyParts=new RegExp(`${noticeHeading.source}|${noticeLineBreak.source}(?:[ \t]*${noticeLineBreak.source})+`,'g');
const sentenceEnd=/(?:[.!?。！？]|함|됨|임|있음|없음|한다|된다|있다|없다)[ \t]*$/;
let tableId=0;
function renderTable(caption,headers,rows){
  const section=el('div',undefined,'notice-table');
  const scroll=el('div',undefined,'table-scroll'),table=el('table');
  scroll.tabIndex=0;
  scroll.setAttribute('role','region');
  scroll.setAttribute('aria-label','표');
  table.append(el('caption',caption));
  const scopes=['','col','row','colgroup','rowgroup'];
  const prefix=`search-table-${++tableId}-h`;
  let cellIndex=0;
  for(const [tag,groupRows] of [['thead',rows.slice(0,headers)],['tbody',rows.slice(headers)]]){
    if(!groupRows.length)continue;
    const group=el(tag);
    for(const cells of groupRows){
      const row=el('tr');
      for(const [text,rowSpan,colSpan,flags,headerIds] of cells){
        const scope=scopes[flags&7];
        const node=el(scope?'th':'td');
        node.rowSpan=rowSpan;
        node.colSpan=colSpan;
        if(scope){
          node.id=prefix+cellIndex;
          if(scope==='col'||scope==='row')node.scope=scope;
        }
        if(headerIds)node.setAttribute('headers',headerIds.map(id=>prefix+id).join(' '));
        cellIndex++;
        if(flags&8)node.dataset.first='';
        if(flags&16){
          const mark=el('span','✓ ','table-check');
          mark.setAttribute('aria-hidden','true');
          node.append(mark);
        }
        node.append(text);
        row.append(node);
      }
      group.append(row);
    }
    table.append(group);
  }
  scroll.append(table);
  section.append(scroll);
  return section;
}
function styledProse(text,hira,hasSections,style){
  const body=el('pre',undefined,'notice-body');
  let start=0;
  for(const match of style?text.matchAll(hira?hiraBodyParts:noticeHeading):[]){
    const [part,marker]=match;
    if(marker&&!hira&&!hasSections)continue;
    const styled=marker&&hira&&sentenceEnd.test(part)?marker:part;
    body.append(text.slice(start,match.index),el('span',styled,marker?'notice-heading':'notice-paragraph-gap'));
    start=match.index+styled.length;
  }
  body.append(text.slice(start));
  return body;
}
function noticeBody(record,style=true){
  const hira=Boolean(record.hira_url);
  const parts=[];
  let offset=0;
  for(const view of record.table_views??[]){
    const [start,end]=view;
    parts.push(record.body.slice(offset,start),view);
    offset=end;
  }
  parts.push(bodyText(record).slice(offset));
  const hasSections=style&&parts.reduce((count,part)=>count+(typeof part==='string'?[...part.matchAll(noticeHeading)].length:0),0)>=2;
  if(!record.table_views?.length)return {body:styledProse(parts[0],hira,hasSections,style),hasSections};
  const body=el('div',undefined,'notice-content');
  for(const part of parts){
    if(typeof part!=='string')body.append(renderTable(...part.slice(2)));
    else if(part)body.append(styledProse(part,hira,hasSections,style));
  }
  return {body,hasSections};
}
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
function revisionNode(record,latest){
  const hira=Boolean(record.hira_url);
  const revision=el('div',undefined,latest&&!hira?'criterion-revision latest':'criterion-revision');
  const head=el('p',undefined,'revision');
  const badges=el('span',undefined,'revision-badges');
  if(hira)badges.append(badge('수록 기준'));
  else if(latest)badges.append(badge('최신','latest'));
  if(!hira||record.action!=='기준')badges.append(badge(actionLabel(record.action),record.action));
  head.append(versionHeader(record,''),badges);
  head.id=`revision-${++revisionId}`;head.tabIndex=-1;
  const source=el('p',undefined,'meta revision-source');
  if(hira){
    const label='건강보험심사평가원 보험인정기준';
    source.append('기준 본문 출처 · ');
    const url=officialHiraUrl(record.hira_url);
    if(url){
      const link=el('a',label);
      link.href=url;link.target='_blank';link.rel='noopener';source.append(link);
    }else source.append(label);
  }else source.append(noticeLink(record.sequence,'보건복지부 고시 원문'));
  const summary=el('summary');
  summary.append(el('span','기준 본문 펼치기','show-body'),el('span','기준 본문 접기','hide-body'));
  revision.append(head,source,lazyDetails(summary,details=>{
    const {body,hasSections}=noticeBody(record);
    if(!hira)details.append(el('p',`첨부 자료: ${record.source_name}`,'meta attachment'));
    details.append(body);
    if(hasSections||Array.from(record.body).length>=600)details.append(jump('시행일·원문 링크로 돌아가기',head.id));
  },'rev'));
  return revision;
}
// Draws count items limit at a time, with a '더 보기' button for the rest.
function paged(section,count,limit,drawOne,moreLabel,list=section){
  const more=el('button',undefined,'more');more.type='button';
  let drawn=0;
  const draw=(moveFocus=false)=>{
    const end=Math.min(drawn+limit,count),frag=document.createDocumentFragment();
    for(;drawn<end;drawn++)drawOne(drawn,frag);
    const first=frag.firstElementChild;
    list.insertBefore(frag,list===section?more:null);
    if(moveFocus&&first){first.tabIndex=-1;first.focus()}
    const left=count-drawn;
    more.hidden=!left;
    if(left)more.textContent=moreLabel(left.toLocaleString());
  };
  more.addEventListener('click',()=>draw(true));
  section.append(more);
  draw();
}
// items holds only matching revisions, so the first one is labeled latest only if it really is.
function criterionNode(items){
  const article=el('article',undefined,'criterion'),newest=items[0],latest=data.criteria.latest.get(newest.key);
  article.append(el('h3',newest.title));
  const meta=[];
  if(distinctClassHeader(newest))meta.push(newest.class_header);
  if(latest&&latest!==newest)meta.push(`최근 개정 ${dateLabel(latest.effective_date)} 시행`);
  const revisionCount=data.criteria.revisionsOf.get(newest.key)||items.length;
  meta.push(newest.hira_url&&revisionCount===1?'기준 1건 수록':`개정 이력 ${revisionCount.toLocaleString()}건`);
  article.append(el('p',meta.join(' · '),'meta'));
  // Korean names from the MFDS items the title matches; they are why a brand search finds this criterion.
  if(newest.aliases){
    const[ingredient,brands]=newest.aliases.split('\n');
    article.append(el('p',`식약처 허가 성분명: ${ingredient}`+(brands?` · 허가 품목: ${brands} 등`:''),'meta names'));
  }
  article.append(revisionNode(newest,latest===newest));
  if(items.length>1){
    const older=items.slice(1);
    article.append(lazyDetails(el('summary',`이전 개정 ${older.length.toLocaleString()}건`),details=>{for(const record of older)details.append(revisionNode(record,false))},'older'));
  }
  return article;
}
function criteriaNode(groups){
  const section=el('section',undefined,'block');section.id='sec-criteria';
  section.append(el('h2',`급여기준 ${groups.length.toLocaleString()}개`));
  paged(section,groups.length,CRITERIA_LIMIT,(i,frag)=>frag.append(criterionNode(groups[i])),left=>`남은 급여기준 ${left}개 더 보기`);
  return section;
}
function appendDocuments(groups,container){
  for(const items of groups){
    const section=el('section',undefined,'notice'),head=el('p',undefined,'revision');
    head.append(versionHeader(items[0]));
    for(const role of[...new Set(items.map(item=>item.role))].sort((a,b)=>roleRank(a)-roleRank(b)))head.append(' ',badge(actionLabel(role),'role'));
    head.append(' · ',noticeLink(items[0].sequence));
    section.append(head);
    for(const record of items){
      const summary=el('summary');summary.append(badge(actionLabel(record.role),'role'),` ${record.title}`);
      section.append(lazyDetails(summary,details=>{
        details.append(noticeBody(record,false).body);
        if(record.annex_path){
          const link=el('a','고시 원문 표 보기');link.href=record.annex_path;details.append(link);
        }
      },'rev'));
    }
    container.append(section);
  }
}
function loadOnOpen(details,body,label,load,draw){
  const status=el('div',undefined,'meta item-status');status.setAttribute('aria-live','polite');
  body.append(status);
  let state='idle';
  const run=async()=>{
    if(state==='busy'||state==='done')return;
    state='busy';status.textContent=`${label} 불러오는 중…`;
    let failure=`${label} 자료를 불러오지 못했습니다.`;
    const doc=await load().catch(error=>{
      if(error instanceof StaleBuild)failure+=' 사이트가 갱신되었습니다. 계속 실패하면 새로고침해 주세요.';
      return null;
    });
    if(!doc){
      state='failed';status.replaceChildren(retryNote(label,failure,run));
      return;
    }
    state='done';status.remove();draw(doc);
  };
  details.addEventListener('toggle',()=>{if(details.open)run()});
}
// Resolves the item file, or null when it could not be fetched.
async function loadItem(item){
  const version=item.detail_version,url=`mfds/items/${item.item_seq}.json?v=${version}`;
  const check=file=>{
    if(!version||file.detail_version!==version)throw new StaleBuild('품목 상세 자료가 갱신되었습니다.');
    return file;
  };
  try{
    return await getJson(url).then(check);
  }catch(error){
    if(!(error instanceof StaleBuild))return null;
    return getJson(url,{cache:'reload'}).then(check,()=>{throw error});
  }
}
const revisionDate=revision=>revision.official_revision_date?`허가사항 변경일 ${revision.official_revision_date}`
  :`${revision.first_observed_at.slice(0,10)} ~ ${revision.last_observed_at.slice(0,10)} 확인`;
const eeText=text=>el('div',numberedLines(text),'ee');
// Current indication and its earlier versions, laid out like a criterion's latest and earlier revisions.
function currentNode(revision){
  const box=el('div',undefined,'current'),head=el('p',undefined,'revision');
  head.append(badge('최신','latest'),' ',revisionDate(revision));
  box.append(head,eeText(revision.ee_text));
  return box;
}
function olderNode(count,note,loadDoc){
  const older=el('details',undefined,'older');older.append(el('summary',`이전 효능·효과 ${count.toLocaleString()}건`));
  loadOnOpen(older,older,'이전 효능·효과',loadDoc,doc=>{
    if(note)older.append(el('p',note,'meta'));
    for(const revision of(doc.revisions||[]).slice(1)){
      const node=el('details',undefined,'rev'),summary=el('summary');
      summary.append(badge('이전'),' ',revisionDate(revision));
      node.append(summary,eeText(revision.ee_text));older.append(node);
    }
  });
  return older;
}
function mfdsGroupNode(index,bucket){
  const{best,withdrawn}=groupRepresentative(index,bucket);
  let richest=best;
  for(const match of bucket)if(index.revisions[match[1]]>index.revisions[richest[1]])richest=match;
  const representative=materializeMfds(index,best[1],best[0]);
  const historyProduct=representative.revision_count>1?representative:materializeMfds(index,richest[1],richest[0]);
  const summary=el('summary');
  summary.append(el('span',shortProductName(representative.item_name,representative.main_item_ingr),'product-name'));
  const productInfo=[];
  if(representative.withdrawn)productInfo.push(representative.withdrawn);
  const totalWithdrawn=withdrawn+Number(Boolean(representative.withdrawn));
  if(bucket.length>1)productInfo.push(`같은 효능·효과 품목 ${bucket.length.toLocaleString()}개`+(totalWithdrawn?` (허가 종료 ${totalWithdrawn.toLocaleString()}개 포함)`:''));
  if(productInfo.length)summary.append(el('span',productInfo.join(' · '),'product-info'));
  const group=lazyDetails(summary,()=>{
    if(bucket.length<2)return;
    const members=el('section',undefined,'group-members'),entries=el('ul');
    members.append(el('h4','묶음에 포함된 품목'),entries);
    paged(members,bucket.length,MFDS_GROUP_LIMIT,(i,frag)=>{
      const[tier,row]=bucket[i];
      const item=materializeMfds(index,row,tier);
      frag.append(el('li',item.item_name+(item.withdrawn?` · ${item.withdrawn}`:'')));
    },left=>`남은 묶음 품목 ${left}개 더 보기`,entries);
    group.insertBefore(members,body);
  },'product');
  const permit=representative.permit_date?`허가 ${dateLabel(representative.permit_date)}`:'허가일 미상';
  const meta=el('p',[`대표 품목: ${representative.item_name}`,representative.entp_name,permit,representative.withdrawn].filter(Boolean).join(' · '),'meta group-meta');
  const source=el('a','식약처 원문');
  source.href=representative.source_url;source.target='_blank';source.rel='noopener';
  meta.append(document.createTextNode(' · '),source);
  const body=el('div');
  group.append(meta,body);
  loadOnOpen(group,body,'효능·효과',()=>loadItem(representative),doc=>{
    const revisions=doc.revisions||[];
    body.append(revisions.length?currentNode(revisions[0]):el('p','효능·효과 정보가 없습니다.','meta'));
    if(historyProduct.revision_count>1){
      const same=historyProduct===representative;
      body.append(olderNode(historyProduct.revision_count-1,same?'':`같은 효능·효과를 가진 ${historyProduct.item_name}의 변경 이력입니다.`,
        same?()=>Promise.resolve(doc):()=>loadItem(historyProduct)));
    }
  });
  return group;
}
function mfdsNode(index,matches){
  const section=el('section',undefined,'block mfds');section.id='sec-mfds';
  section.append(el('h2',`식약처 허가 품목 ${matches.length.toLocaleString()}개`));
  const units=[];
  for(const ingredient of indicationGroups(index,matches,productSuffixes))for(const bucket of ingredient.groups)units.push([ingredient.ingredient,bucket]);
  section.append(el('p',`검색된 ${matches.length.toLocaleString()}개 품목을 효능·효과가 같은 ${units.length.toLocaleString()}개 묶음으로 표시합니다. 급여 적용 여부는 공식 고시에서 확인하세요.`,'meta'));
  let heading=null;
  paged(section,units.length,MFDS_GROUP_LIMIT,(i,frag)=>{
    const[ingredient,bucket]=units[i];
    if(ingredient!==heading){heading=ingredient;frag.append(el('h3',ingredient))}
    frag.append(mfdsGroupNode(index,bucket));
  },left=>`남은 품목 묶음 ${left}개 더 보기`);
  return section;
}
// Scrolls without touching location.hash so the ?q= URL stays intact.
function jump(label,id){
  const a=el('a',label);a.href=`#${id}`;
  a.addEventListener('click',event=>{
    event.preventDefault();const target=document.getElementById(id);if(!target)return;
    if(target.tagName==='DETAILS')target.open=true;
    const stickyHeight=bar.offsetHeight||q.parentElement.offsetHeight;
    target.style.scrollMarginTop=`${stickyHeight+12}px`;
    const focused=target.tagName==='DETAILS'?target.firstElementChild:target;
    if(focused===target)target.tabIndex=-1;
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
const countRows=new Map(),statusRows=new Map();
if(status.firstElementChild)statusRows.set('criteria-loading',status.firstElementChild);
function setStatus(links=[],empty=false){
  updateRows(counts,countRows,links);
  updateRows(status,statusRows,stateNotes(empty));
}
// mfds tracks only the full product index, which is downloaded when a query needs too many blocks.
const data={criteria:{rows:null,latest:new Map(),revisionsOf:new Map(),state:'loading'},mfds:{full:null,promise:null,state:'idle'},documents:{rows:null,state:'idle'}};
const PRODUCT_NOTES={short:'식약처 허가 품목은 검색어를 두 글자 이상 입력하세요.',loading:'식약처 허가 품목 검색 자료를 불러오는 중…'};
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
function failurePanel(title,message,label,retry){
  const panel=el('div',undefined,'search-failure');
  panel.append(el('strong',title),el('p',message),retryButton(label,retry));
  return panel;
}
function stateNotes(empty){
  const notes=[];
  const message=(key,text)=>notes.push([key,()=>el('p',text)]);
  if(data.criteria.state==='loading')message('criteria-loading','급여기준 검색 자료를 불러오는 중…');
  if(data.criteria.state==='failed'){
    const hasDocuments=Boolean(view?.documents.length);
    notes.push([`criteria-failed:${hasDocuments}`,()=>{
      const failure=failurePanel('급여기준 검색 실패',
        '급여기준을 불러오지 못했습니다. 급여 적용 여부는 공식 고시에서 확인하세요.','급여기준',loadCriteria);
      if(hasDocuments)failure.append(jump('관련 고시문 및 첨부자료 보기','sec-docs'));
      return failure;
    }]);
  }
  if(['failed','stale'].includes(view?.products.state)){
    const current=view;
    const message=current.products.state==='stale'
      ?'식약처 허가 품목을 불러오지 못했습니다. 사이트가 갱신되었습니다. 계속 실패하면 새로고침해 주세요.'
      :'식약처 허가 품목을 불러오지 못했습니다.';
    notes.push([`products:${current.query}:${current.products.state}:${Boolean(current.criteria.length)}`,()=>failurePanel(
      '식약처 허가 품목 검색 실패',message+(current.criteria.length?' 급여기준은 아래에서 볼 수 있습니다.':''),
      '식약처 허가 품목',()=>showProducts(current,productTerms([current.query])))]);
  }
  else if(view&&PRODUCT_NOTES[view.products.state])message(`products:${view.products.state}`,PRODUCT_NOTES[view.products.state]);
  if(view&&data.documents.state==='idle')message('documents-idle','관련 문서 검색 자료를 기다리는 중…');
  if(view&&data.documents.state==='loading')message('documents-loading','관련 문서 검색 자료를 불러오는 중…');
  if(data.documents.state==='failed'){
    notes.push(['documents-failed',()=>{
      const row=el('p');row.append(retryNote('관련 문서 검색 자료','관련 문서 검색 자료를 불러오지 못했습니다.',()=>{
        data.documents.state='idle';ensureDocuments();
      }));return row;
    }]);
  }
  if(empty)message(`empty:${view.query}`,'문구 일치 결과 0건');
  return notes;
}
const queryTerms=()=>searchTerms(committedQuery);
const matching=(records,terms)=>(records||[]).filter(record=>terms.some(term=>record.searchFields.some(field=>field.includes(term))));
// Results for the query on screen. Datasets that arrive later replace only their own section, so open
// entries and '더 보기' pages elsewhere survive.
let view=null;
function documentsNode(documents){
  if(!documents.length)return null;
  const heading=el('summary'),related=lazyDetails(heading,details=>appendDocuments(groupDocuments(documents),details),'block related');
  heading.append(el('h2',`관련 고시문 및 첨부자료 ${documents.length.toLocaleString()}건`));
  related.id='sec-docs';
  return related;
}
function renderStatus(){
  // Empty sections are left out; the empty-result message covers a query that finds nothing.
  const count=(n,label,unit,id)=>{
    if(!n)return null;
    const text=`${label} ${n.toLocaleString()}${unit}`,link=countRows.get(id);
    if(link&&link.textContent!==text)link.textContent=text;
    return [id,()=>jump(text,id)];
  };
  const links=[
    count(view.criteria.length,'급여기준','개','sec-criteria'),
    view.products.state==='ready'&&count(view.products.matches.length,'식약처 허가 품목','개','sec-mfds'),
    data.documents.rows&&count(view.documents.length,'관련 문서','건','sec-docs'),
  ].filter(Boolean);
  const complete=data.criteria.state==='ready'&&data.documents.state==='ready'&&['ready','short','none'].includes(view.products.state);
  const existing=root.querySelector(':scope>.empty');
  const empty=complete&&root.childElementCount===Number(Boolean(existing));
  setStatus(links,empty);
  if(!empty)existing?.remove();
  else if(!existing){
    const empty=el('section',undefined,'empty'),edit=el('button','검색어 수정','retry');
    edit.type='button';edit.addEventListener('click',()=>{q.focus();q.select()});
    const message='문구 일치 결과 0건';
    empty.append(el('h2',message),
      el('p','성분명이나 제품명으로 다시 검색해 보세요. 결과가 없어도 급여 제외를 뜻하지 않습니다. 급여 여부는 공식 고시나 심평원에서 확인하세요.'),edit);
    root.append(empty);
  }
}
function render(){
  const terms=queryTerms();
  if(view&&view.query===terms.join(' ')){
    if(view.products.state==='failed')showProducts(view,productTerms(terms));
    return;
  }
  root.replaceChildren();intro.hidden=terms.length>0;view=null;
  document.title=terms.length?`${committedQuery.trim()} - ${pageTitle}`:pageTitle;
  if(!terms.length){
    setStatus(data.criteria.state==='ready'?[['catalog',()=>el('span',
      `급여기준 ${data.criteria.latest.size.toLocaleString()}개 · 개정 이력 ${data.criteria.revisions.toLocaleString()}건 수록`)]]:[]);
    return;
  }
  const products=productTerms(terms);
  // 'short' notes the two-character minimum; 'none' is a date or notice-number query, which names no product.
  const productState=products.length?'loading':terms.some(term=>Array.from(term).length<2)?'short':'none';
  view={query:terms.join(' '),criteria:groupCriteria(matching(data.criteria.rows,terms),terms),
        products:{state:productState},documents:matching(data.documents.rows,terms)};
  if(view.criteria.length)root.append(criteriaNode(view.criteria));
  const documents=documentsNode(view.documents);if(documents)root.append(documents);
  if(products.length)showProducts(view,products);
  else renderStatus();
  ensureDocuments();
}
function placeSection(id,node,before){
  document.getElementById(id)?.remove();
  if(node)root.insertBefore(node,before?document.getElementById(before):null);
  renderStatus();
}
// Responses for a query no longer on screen are dropped.
function showProducts(current,terms){
  if(view!==current)return;
  current.products={state:'loading'};
  renderStatus();
  productsFor(terms).then(result=>{
    if(view!==current)return;
    current.products={state:'ready',...result};
    placeSection('sec-mfds',result.matches.length?mfdsNode(result.index,result.matches):null,'sec-docs');
  },error=>{
    if(view!==current)return;
    current.products={state:error instanceof StaleBuild?'stale':'failed'};
    placeSection('sec-mfds',null);console.error(error);
  });
}
// Called when the documents index finishes loading.
function refreshDocuments(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  view.documents=matching(data.documents.rows,terms);
  placeSection('sec-docs',documentsNode(view.documents));
}
const initialQuery=new URLSearchParams(location.search).get('q');
if(initialQuery!==null)q.value=initialQuery;
let committedQuery=q.value,composing=false;
const syncUrl=()=>{history.replaceState(null,'',queryTerms().length?`?q=${encodeURIComponent(committedQuery.trim())}`:location.pathname)};
let renderTimer=null;const scheduleRender=()=>{clearTimeout(renderTimer);renderTimer=setTimeout(render,150)};
const getJson=(url,options)=>fetch(url,options).then(r=>{if(!r.ok)throw new Error(`HTTP ${r.status}`);return r.json()});
// Product files of one build only: a file from another build would pair rows with the wrong row numbers.
const mfdsBuild=__MFDS_BUILD__;
class StaleBuild extends Error{}
const checkBuild=file=>{if(file.build!==mfdsBuild)throw new StaleBuild(`product data build ${file.build}`);return file};
// Bounded caches: a phone browsing many queries should not keep every block it ever loaded.
const MFDS_FILE_CACHE=200,PRODUCT_QUERY_CACHE=8;
const remember=(cache,key,value,limit)=>{cache.set(key,value);if(cache.size>limit)cache.delete(cache.keys().next().value);value.catch(()=>{if(cache.get(key)===value)cache.delete(key)})};
const mfdsFiles=new Map();
function loadMfds(path){
  if(!mfdsFiles.has(path))remember(mfdsFiles,path,getJson(`mfds/${path}?v=${mfdsBuild}`).then(checkBuild),MFDS_FILE_CACHE);
  return mfdsFiles.get(path);
}
// The full product index (~1MB) is fetched once, and only when a query needs too many blocks.
function fullIndex(){
  if(!data.mfds.promise){
    data.mfds.state='loading';
    data.mfds.promise=getJson(`mfds/search-index.json?v=${mfdsBuild}`).then(checkBuild).then(raw=>{
      data.mfds={full:buildMfdsIndex(raw),promise:data.mfds.promise,state:'ready'};ensureDocuments();return data.mfds.full;
    }).catch(error=>{data.mfds={full:null,promise:null,state:'failed'};ensureDocuments();throw error});
  }
  return data.mfds.promise;
}
const productQueries=new Map();
function productsFor(terms){
  if(data.mfds.full)return Promise.resolve({index:data.mfds.full,matches:matchMfds(data.mfds.full,terms)});
  const key=terms.join(' ');
  if(!productQueries.has(key))remember(productQueries,key,productResults(terms,loadMfds,fullIndex),PRODUCT_QUERY_CACHE);
  return productQueries.get(key);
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
  }).catch(error=>{data.criteria.state='failed';console.error(error)}).then(updateCriteria);
}
function ensureDocuments(){
  if(!view||data.criteria.state==='loading'||data.documents.state!=='idle'||data.mfds.state==='loading')return;
  data.documents.state='loading';
  renderStatus();
  getJson('documents-index.json',{priority:'low'}).then(raw=>{
    data.documents={rows:raw.map(searchableCriterion),state:'ready'};refreshDocuments();
  })
    .catch(e=>{data.documents={rows:null,state:'failed'};refreshDocuments();console.error(e)});
}
if(queryTerms().length)render();
else if(initialQuery!==null)syncUrl();
loadCriteria().then(ensureDocuments);
const commitInput=()=>{committedQuery=q.value;syncUrl()};
const handleInput=()=>{commitInput();scheduleRender()};
q.addEventListener('compositionstart',()=>{composing=true;clearTimeout(renderTimer)});
q.addEventListener('compositionend',()=>{composing=false;handleInput()});
q.addEventListener('input',event=>{if(!composing&&!event.isComposing)handleInput()});
// Enter searches at once; on touch screens it also closes the keyboard so the results are visible.
q.addEventListener('keydown',event=>{
  if(event.key!=='Enter'||composing||event.isComposing||event.keyCode===229)return;
  clearTimeout(renderTimer);
  if(committedQuery!==q.value)commitInput();
  render();
  if(matchMedia('(pointer:coarse)').matches)q.blur();
});
// Focus the box only on a fresh desktop visit; on phones and ?q= links the keyboard would cover the results.
if(!queryTerms().length&&matchMedia('(pointer:fine)').matches)q.focus();
intro.addEventListener('click',event=>{const button=event.target.closest('button[data-q]');if(!button)return;q.value=button.dataset.q;commitInput();render()});
