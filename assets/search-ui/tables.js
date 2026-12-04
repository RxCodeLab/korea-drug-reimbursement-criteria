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
