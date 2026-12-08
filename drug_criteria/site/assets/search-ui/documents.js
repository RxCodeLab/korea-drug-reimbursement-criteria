const roleRanks=__ROLE_RANKS__;
const roleRank=role=>roleRanks[role]??Object.keys(roleRanks).length;
const byRole=(a,b)=>roleRank(a.role)-roleRank(b.role)||a.ordinal-b.ordinal;
function groupDocuments(records){return groupsBy(records,'sequence').map(items=>items.sort(byRole)).sort((a,b)=>byNewest(a[0],b[0]))}
function documentMatch(record,terms){
  const body=record.body.replace(/\s+/g,' ').trim(),folded=body.toLowerCase();
  const term=terms.find(value=>folded.includes(value));
  if(term){
    const hit=folded.indexOf(term),start=Math.max(0,hit-24),end=hit+term.length+48;
    const match=el('p',undefined,'document-match');
    match.append(start?'…':'',body.slice(start,hit),el('mark',body.slice(hit,hit+term.length)),
      body.slice(hit+term.length,end),end<body.length?'…':'');
    return match;
  }
  const date=dateLabel(record.effective_date);
  const fields=[
    ['시행일',date,[date,record.effective_date]],
    ['고시번호',`제${record.notice_number}호`,[`고시 제${record.notice_number}호`.toLowerCase()]],
    ['파일명','',[record.title.replace(/\s+/g,' ').trim().toLowerCase()]],
  ];
  const labels=fields.filter(([, ,values])=>terms.some(value=>values.some(field=>field.includes(value))))
    .map(([label,value])=>value?`${label} ${value}`:label);
  return labels.length?el('p',`${labels.join(' · ')} 일치`,'document-match'):null;
}
function documentSourceLink(record){
  const name=record.publisher==='mohw.go.kr'?'복지부 게시물':record.publisher==='hira.or.kr'?'심평원 게시물':'공식 게시물';
  const link=el('a',name);
  link.href=record.source_page;
  return link;
}
const attachmentName=title=>title.match(/개정\s*주요내용|일부\s*개정\s*고시/)?.[0]||title;
function appendDocuments(groups,container,terms){
  for(const items of groups){
    const section=el('section',undefined,'notice'),head=el('h3',undefined,'revision');
    head.append(versionHeader(items[0],''));
    const source=el('p',undefined,'meta revision-source');
    const first=items[0];
    source.append(first.sequence.startsWith('mohw-')&&first.source_page
      ?documentSourceLink(first):noticeLink(first.sequence));
    section.append(head,source);
    for(const record of items){
      const summary=el('summary'),title=el('h4');
      const peers=items.filter(other=>other!==record&&other.role===record.role);
      const name=attachmentName(record.title);
      const duplicate=peers.some(other=>other.title===record.title);
      if(peers.length){
        title.append(peers.some(other=>other.title!==record.title&&attachmentName(other.title)===name)?record.title:name);
      }
      title.append(`${peers.length?' · ':''}제${record.notice_number}호 · ${actionLabel(record.role)}`);
      if(duplicate)title.append(` · 첨부 ${record.ordinal}번`);
      summary.append(title,el('span',record.title,'document-filename'));
      const match=documentMatch(record,terms);
      if(match)summary.append(match);
      section.append(lazyDetails(summary,details=>{
        if(record.source_page&&record.attribution){
          const credit=el('p',record.attribution+' · ','meta');
          credit.append(documentSourceLink(record));
          if(record.source_ordinal)credit.append(` · 첨부 ${record.source_ordinal}번`);
          details.append(credit);
        }
        if(record.has_source_figure&&record.source_url){
          const link=el('a','그림은 원문에서 확인');
          link.href=record.source_url;
          const note=el('p',undefined,'meta');
          note.append(link);
          details.append(note);
        }
        details.append(noticeBody(record,false).body);
        if(record.annex_path){
          const link=el('a','고시 원문 표 보기');link.href=record.annex_path;
          if(coveragePin){
            link.dataset.coverageLink='';
            coverageDates?.carry?.(link);
          }
          details.append(link);
        }
      },'rev'));
    }
    container.append(section);
  }
}
function documentsNode(documents,terms){
  if(!documents.length)return null;
  const heading=el('summary'),related=lazyDetails(heading,details=>appendDocuments(groupDocuments(documents),details,terms),'block related');
  const title=el('h2');
  title.append(el('span',filterHost?documentsLabel:`${documentsLabel} ${documents.length.toLocaleString()}건`));
  title.append(' ',el('span','펼치기','show-body'),el('span','접기','hide-body'));
  heading.append(title);
  related.id='sec-docs';
  return related;
}
function refreshDocuments(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  const effective=effectiveSearchTerms(terms);
  view.documentTerms=effective.join(' ');
  view.documents=matching(data.documents.rows,effective);
  view.documentsSection=documentsNode(view.documents,effective);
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
function updateDocumentScope(documentsOnly){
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
