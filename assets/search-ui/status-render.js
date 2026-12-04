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
