(()=>{
  function readRevision(article){
    const operative=article.querySelector('[data-operative-text]');
    const prose=[article.dataset.title,...(operative?[operative.textContent]:
      Array.from(article.querySelectorAll('.notice-body'),node=>node.textContent))];
    const rows=[];
    for(const table of operative?[]:article.querySelectorAll('.notice-table table')){
      if(table.closest('.table-source'))continue;
      const caption=table.caption?.textContent||'원문 표';
      for(const row of table.rows)rows.push({caption,cells:[...row.cells].map(cell=>cell.textContent),
        spans:[...row.cells].map(cell=>[cell.rowSpan,cell.colSpan])});
    }
    return {prose,rows};
  }
  function textNode(tag,text){
    const node=document.createElement(tag);
    node.textContent=text;
    return node;
  }
  const label=kind=>kind==='ins'?'추가':'삭제';
  for(const details of document.querySelectorAll('[data-diff-previous]')){
    details.addEventListener('toggle',()=>{
      if(!details.open||details.childElementCount>1)return;
      const article=details.closest('article');
      const prior=document.getElementById(details.dataset.diffPrevious).closest('[data-criterion-edition],article');
      const previous=prior.matches('article')?prior:prior.querySelector('article');
      if('operativeIncomplete' in article.dataset||'operativeIncomplete' in previous.dataset){
        details.append(textNode('p','비교할 시행 본문을 확인할 수 없습니다.'));
        return;
      }
      const diff=RevisionDiff.compare(readRevision(previous),readRevision(article));
      if(!diff.prose.length&&!diff.rows.length)details.append(textNode('p','본문과 표의 변경 사항이 없습니다.'));
      if(diff.prose.length){
        const list=document.createElement('ul');
        for(const {kind,text} of diff.prose){
          const item=textNode('li',`${label(kind)} `);
          item.append(textNode(kind,text));
          list.append(item);
        }
        details.append(list);
      }
      for(const {kind,caption,cells,spans} of diff.rows){
        const row=textNode('p',`${caption} · ${label(kind)} `);
        row.className='revision-diff-row';
        const values=cells.map((cell,index)=>{
          const [height,width]=spans?.[index]||[1,1];
          const geometry=[height>1?`${height}행`:'',width>1?`${width}열`:''].filter(Boolean).join(' × ');
          return geometry?`${cell} (${geometry} 병합)`:cell;
        });
        row.append(textNode(kind,values.join(' | ')));
        details.append(row);
      }
    });
  }
})();
