const roleRanks=__ROLE_RANKS__;
const roleRank=role=>roleRanks[role]??Object.keys(roleRanks).length;
const byRole=(a,b)=>roleRank(a.role)-roleRank(b.role)||a.ordinal-b.ordinal;
function groupDocuments(records){return groupsBy(records,'sequence').map(items=>items.sort(byRole)).sort((a,b)=>byNewest(a[0],b[0]))}
function appendDocuments(groups,container){
  for(const items of groups){
    const section=el('section',undefined,'notice'),head=el('h3',undefined,'revision');
    head.append(versionHeader(items[0],''));
    const source=el('p',undefined,'meta revision-source');
    source.append(noticeLink(items[0].sequence));
    section.append(head,source);
    for(const record of items){
      const summary=el('summary'),title=el('h4');
      title.append(record.title,' ',badge(actionLabel(record.role),'role'));
      summary.append(title);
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
function documentsNode(documents){
  if(!documents.length)return null;
  const heading=el('summary'),related=lazyDetails(heading,details=>appendDocuments(groupDocuments(documents),details),'block related');
  const title=el('h2',`관련 고시문 및 첨부자료 ${documents.length.toLocaleString()}건`);
  title.append(' ',el('span','펼치기','show-body'),el('span','접기','hide-body'));
  heading.append(title);
  related.id='sec-docs';
  return related;
}
function refreshDocuments(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  view.documents=matching(data.documents.rows,terms);
  view.documentsSection=documentsNode(view.documents);
  placeSection('sec-docs',view.documentsSection);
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
function retryDocuments(){
  data.documents.state='idle';
  ensureDocuments();
}
function renderStatus(){
  const productCount=view.products.state==='ready'?view.products.matches.length:0;
  const complete=data.criteria.state==='ready'&&data.documents.state==='ready'&&['ready','short','none'].includes(view.products.state);
  const documentsOnly=complete&&view.documents.length>0&&!view.criteria.length&&!productCount;
  const count=(n,label,unit,id)=>{
    if(!n)return null;
    const shortcut=documentsOnly&&id==='sec-docs';
    const text=shortcut?'고시 목록으로 이동':`${label} ${n.toLocaleString()}${unit} 보기`;
    const link=countRows.get(id)||jump(text,id);
    if(link.textContent!==text)link.textContent=text;
    link.className=shortcut?'documents-shortcut':'';
    return [id,()=>link];
  };
  const links=[
    count(view.criteria.length,'급여기준','개','sec-criteria'),
    count(productCount,'식약처 허가 품목','개','sec-mfds'),
    data.documents.rows&&count(view.documents.length,'관련 고시문 및 첨부자료','건','sec-docs'),
  ].filter(Boolean);
  const empty=complete&&!links.length;
  setStatus(links,empty);
  const documents=view.documentsSection;
  if(documents){
    documents.className=documentsOnly?'block related documents-only':'block related';
    if(documentsOnly&&!view.documentsOpened){
      view.documentsOpened=true;
      const label=view.products.state==='ready'?'급여기준·허가 품목은':'급여기준은';
      const note=el('p',`입력한 문구와 일치하는 ${label} 없습니다. 급여 적용 여부는 공식 고시 또는 심평원에서 확인하세요.`,'meta document-scope');
      documents.insertBefore(note,documents.children[1]||null);
      documents.open=true;
    }
  }
}
