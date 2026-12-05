const noticeHeading=/(?:^|(?<=[\r\n]))([ \t]{0,2}(?:[가나다라마바사아자차카타파하]|[1-9][0-9]?)\.)[ \t]+\S[^\r\n]*/g;
const noticeLineBreak=/(?:\r\n|\r(?!\n)|\n)/;
const sentenceEnd=/(?:[.!?。！？]|함|됨|임|있음|없음|한다|된다|있다|없다)[ \t]*$/;
let tableId=0;
function renderTable(caption,headers,rows,identity){
  const section=el('div',undefined,'notice-table');
  const scroll=el('div',undefined,'table-scroll'),table=el('table');
  const id=`search-table-${++tableId}`;
  const title=el('caption');
  title.id=id+'-caption';
  title.append(el('span',caption));
  scroll.tabIndex=0;
  scroll.setAttribute('role','region');
  scroll.setAttribute('aria-labelledby',title.id);
  table.append(title);
  const columns=rows[0]?.reduce((count,cell)=>count+cell[2],0);
  if(columns===1)section.dataset.single='';
  const qaLabels=['연번','질의','답변','비고'];
  if(identity.attribution&&headers===1&&(columns===3||columns===4)&&rows[0].length===columns
      &&rows[0].every((cell,index)=>cell[0].replace(/\s/g,'')===qaLabels[index])){
    section.dataset.qa='';
    const cols=el('colgroup');
    for(const label of ['number','question','answer','note'].slice(0,columns)){
      cols.append(el('col',undefined,'qa-'+label));
    }
    table.append(cols);
  }
  if(headers&&columns>2&&rows[0][0][2]===2&&rows.some(row=>row.some(cell=>cell[3]&16))){
    section.dataset.matrix='';
    table.style.setProperty('--drug-columns',columns-2);
    const cols=el('colgroup');
    const drugs=el('col');
    drugs.span=columns-2;
    cols.append(el('col',undefined,'table-matrix-group'),el('col',undefined,'table-matrix-row'),drugs);
    table.append(cols);
  }
  const scopes=['','col','row','colgroup','rowgroup'];
  const prefix=id+'-h';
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
  NoticeTables.enhance(section,scroll,title,id,identity,caption,headers,rows);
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
  const identity={...record,url:hira?officialHiraUrl(record.hira_url):record.source_page||noticeLink(record.sequence).href};
  for(const part of parts){
    if(typeof part!=='string')body.append(renderTable(...part.slice(2),identity));
    else if(part)body.append(styledProse(part,hira,hasSections,style));
  }
  return {body,hasSections};
}
