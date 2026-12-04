const NoticeTables=(()=>{
  const scopes=['','col','row','colgroup','rowgroup'];
  const empty='(빈칸)';
  const present=text=>text.trim()?text:empty;
  const compact=text=>text.replace(/\s+/g,' ').trim();
  const shortLine=text=>{
    const line=(text.trim().split(/\r\n?|\n/,1)[0]||'').trim();
    return line.length>42?line.slice(0,40).trimEnd()+'…':line;
  };

  function structure(rows,headerCount){
    const assessmentHeaders=['투여 시점 연령','운동 상태','주평가도구','보조평가도구'];
    const assessment=rows[0]?.length===assessmentHeaders.length&&
      rows[0].every(([text],index)=>compact(text)===assessmentHeaders[index]);
    if(assessment)headerCount=Math.max(1,headerCount);
    const grid=rows.map(()=>[]),cells=[];
    const records=rows.map((row,r)=>{
      let column=0;
      return row.map(([text,rowSpan,colSpan,flags,links])=>{
        while(grid[r][column])column++;
        const cell={text,row:r,column,rowSpan,colSpan,scope:scopes[flags&7],checked:Boolean(flags&16),links};
        cells.push(cell);
        for(let y=r;y<Math.min(r+rowSpan,grid.length);y++){
          for(let x=column;x<column+colSpan;x++)grid[y][x]=cell;
        }
        column+=colSpan;
        return cell;
      });
    });
    const columns=Math.max(0,...grid.map(row=>row.length));
    const columnHeaders=cells.filter(cell=>cell.row<headerCount);
    const rowHeaders=cells.filter(cell=>cell.scope.startsWith('row'));
    const overlaps=(start,span,otherStart,otherSpan)=>start<otherStart+otherSpan&&otherStart<start+span;
    const columnPath=(x,width=1,before=headerCount)=>columnHeaders.filter(cell=>
      cell.row<before&&overlaps(cell.column,cell.colSpan,x,width));
    for(const cell of cells){
      const headers=cell.links?.map(index=>cells[index]).filter(Boolean)??[
        ...columnPath(cell.column,cell.colSpan,Math.min(cell.row,headerCount)),
        ...rowHeaders.filter(header=>header.column<cell.column&&overlaps(header.row,header.rowSpan,cell.row,cell.rowSpan)),
      ];
      cell.path=headers.map(header=>header.text).filter(text=>text.trim());
    }
    return {grid,cells,records,columns,headerCount,columnPath,assessment};
  }

  function format(identity,caption,table,name=caption){
    const date=(identity.effective_date||'').replace(/^(\d{4})(\d{2})(\d{2})$/,'$1-$2-$3');
    const lines=[
      '기준명: '+present(identity.title||''),
      '시행일: '+present(date),
      '고시번호: '+present(identity.notice_number||''),
      '개정 공식 URL: '+(identity.url?new URL(identity.url).href:empty),
      '표: '+present(name),
    ];
    if(name!==caption)lines.push('원문 절: '+caption);
    table.records.forEach((row,index)=>{
      const context=[...new Set(table.grid[index].filter(cell=>cell.row<index&&cell.row>=table.headerCount))];
      lines.push('',(index<table.headerCount?'머리글 행 ':'레코드 ')+
        (index<table.headerCount?index+1:index-table.headerCount+1)+' · 원문 행 '+(index+1));
      if(context.length)lines.push('앞 행의 병합 셀 참조: '+context.map(cell=>
        'R'+(cell.row+1)+'C'+(cell.column+1)).join(', '));
      for(const cell of row){
        const position='R'+(cell.row+1)+'C'+(cell.column+1);
        const span=cell.rowSpan>1||cell.colSpan>1?' · 병합 '+cell.rowSpan+'행 × '+cell.colSpan+'열':'';
        const path=cell.path.length?' · '+cell.path.map(part=>JSON.stringify(part)).join(' > '):'';
        const count=cell.text.split(/\r\n?|\n/).length;
        const label=position+span+path;
        if(count>1||!cell.text.trim()&&cell.text){
          lines.push(label+(cell.text.trim()?'':' = '+empty)+' · 원문 '+count+'줄',cell.text);
        }else lines.push(label+' = '+present(cell.text));
      }
    });
    return lines.join('\n');
  }

  function readGrid(table){
    const rows=Array.from(table.rows),headerCount=table.tHead?.rows.length??0;
    const ids=new Map(rows.flatMap(row=>Array.from(row.cells)).map((cell,index)=>[cell.id,index]));
    return [headerCount,rows.map((row,r)=>Array.from(row.cells,cell=>{
      const check=cell.firstElementChild?.className==='table-check';
      const text=check?cell.textContent.slice(cell.firstElementChild.textContent.length):cell.textContent;
      const scope=cell.tagName==='TH'?(r<headerCount?(cell.colSpan>1?3:1):(cell.rowSpan>1?4:2)):0;
      const flags=scope+(cell.hasAttribute('data-first')?8:0)+(check?16:0);
      const links=cell.getAttribute('headers');
      const values=[text,cell.rowSpan,cell.colSpan,flags];
      if(links)values.push(links.split(' ').map(id=>ids.get(id)));
      return values;
    }))];
  }

  function element(tag,text,className){
    const node=document.createElement(tag);
    if(text!==undefined)node.textContent=text;
    if(className)node.className=className;
    return node;
  }

  function displayTitle(caption,identity,table){
    const leaf=caption.split(' > ').at(-1);
    const first=table.records[0]?.[0];
    const second=table.records[0]?.[1];
    if(/운동기능.*평가도구/.test(leaf))return '운동기능 평가도구';
    if(/인정 가능 2제 요법/.test(leaf)&&table.columns>=4)return '2제 요법 약제 조합';
    if(/내성 발현/.test(caption)&&table.columns>=4)return '내성 약제별 치료약제';
    if(first?.text.trim()==='붙임1'&&second?.text.trim())return second.text;
    if(first?.text.trim()==='약제 구분'&&table.records[1]?.[0]?.text.trim()==='재심사 여부')return '사전심사 요청서 양식';
    if(first?.text.trim()&&first.colSpan===table.columns&&table.records[0].length===1&&
      (!table.headerCount||table.headerCount>1)){
      const candidate=compact(first.text);
      if(candidate.length<=40||/^◆/.test(candidate))return shortLine(candidate.split(/\s+\[출처:/)[0]);
    }
    if(leaf!==identity.title&&leaf.length<=43&&!leaf.startsWith('※'))return leaf;
    if(table.headerCount&&table.columns===2&&table.records[0]?.[1]?.text.trim()){
      return shortLine(table.records[0][1].text);
    }
    return shortLine(first?.text.trim()?first.text:leaf)||'고시 표';
  }

  function rowView(table,recordStyle){
    const view=element('div',undefined,'table-reading');
    table.records.slice(table.headerCount).forEach((row,index)=>{
      const rowIndex=index+table.headerCount;
      const record=element('div',undefined,'table-record');
      const grid=table.grid[rowIndex];
      const labels=recordStyle?[...new Set(grid.slice(0,2))].filter(Boolean):[];
      const fields=element('div',undefined,'table-record-fields');
      if(labels.length&&labels[0].text.trim()){
        const heading=element('div',undefined,'table-record-title');
        const headingCells=table.columns>=4?labels:[labels[0]];
        headingCells.forEach(cell=>heading.append(element('span',present(cell.text))));
        record.append(heading);
      }
      const values=recordStyle?[...new Set(grid)].filter(Boolean):row;
      for(const cell of values){
        if((recordStyle&&cell.column<(table.columns>=4?2:1))||!cell.text.trim())continue;
        const label=table.columnPath(cell.column,cell.colSpan).at(-1)?.text;
        const field=element('div',undefined,'table-record-field');
        if(label)field.append(element('div',label,'table-field-label'));
        field.append(element('div',cell.text));
        fields.append(field);
      }
      if(fields.children.length)record.append(fields);
      if(record.children.length)view.append(record);
    });
    return view;
  }

  function comparison(table,id,title){
    const view=element('div',undefined,'table-comparison');
    const controls=element('div',undefined,'table-compare-tools');
    const scroll=element('div',undefined,'table-scroll table-compare-scroll');
    scroll.tabIndex=0;
    scroll.setAttribute('role','region');
    scroll.setAttribute('aria-labelledby',title.id);
    const options=Array.from({length:table.columns-2},(_,index)=>{
      const column=index+2;
      return {column,path:table.columnPath(column).map(cell=>cell.text).filter(text=>text.trim())};
    });
    const selectors=[0,1].map(index=>{
      const label=element('label',index===0?'비교 열 1':'비교 열 2');
      const select=element('select');
      options.forEach(({column,path})=>{
        const leaf=path.at(-1);
        const group=path.slice(0,-1).map(compact).join(' › ');
        const option=element('option',leaf?compact(leaf)+(group?' · '+group:''):'열 '+(column+1));
        option.value=String(column);
        select.append(option);
      });
      select.value=String(index+2);
      select.addEventListener('change',draw);
      label.append(select);
      controls.append(label);
      return select;
    });
    function draw(){
      const projected=element('table');
      const head=element('thead'),headerRow=element('tr'),body=element('tbody');
      const choices=selectors.map(select=>options[Number(select.value)-2]);
      choices.forEach(({path,column},index)=>{
        const label=element('th');
        label.scope='col';
        label.id=id+'-compare-'+index;
        for(const text of path.length?path:['열 '+(column+1)])label.append(element('span',text));
        headerRow.append(label);
      });
      head.append(headerRow);
      table.grid.slice(table.headerCount).forEach((row,index)=>{
        const labelRow=element('tr'),valueRow=element('tr');
        const label=element('th',undefined,'table-compare-row');
        label.colSpan=2;
        label.id=id+'-compare-row-'+index;
        const groups=[...new Set(row.slice(0,2))].filter(Boolean);
        groups.forEach(cell=>label.append(element('span',present(cell.text))));
        labelRow.append(label);
        choices.forEach(({column},selected)=>{
          const cell=row[column],value=element('td',present(cell?.text??''));
          if(cell?.checked)value.className='table-check';
          value.setAttribute('headers',id+'-compare-'+selected+' '+label.id);
          valueRow.append(value);
        });
        body.append(labelRow,valueRow);
      });
      projected.append(head,body);
      scroll.replaceChildren(projected);
      scroll.scrollTop=0;
    }
    draw();
    view.append(controls,scroll);
    return view;
  }

  function enhance(section,scroll,caption,tableId,identity,fullTitle,headerCount,rows){
    const table=structure(rows,headerCount);
    const title=element('div',displayTitle(fullTitle,identity,table),'table-title');
    title.id=tableId+'-title';
    title.setAttribute('role','heading');
    title.setAttribute('aria-level',section.id?'3':'5');
    caption.textContent=title.textContent;
    caption.className='table-caption';
    scroll.setAttribute('aria-labelledby',title.id);
    const top=element('div',undefined,'table-tools');
    const actions=element('div',undefined,'table-actions');
    const status=element('span',undefined,'table-status');
    status.setAttribute('role','status');
    const facts=element('pre',undefined,'table-facts');
    facts.tabIndex=0;
    facts.setAttribute('aria-labelledby',title.id);
    const corner=table.cells[0];
    const compare=headerCount>1&&table.columns>=4&&corner?.colSpan===2&&corner.rowSpan===headerCount;
    const recordStyle=table.assessment||title.textContent==='운동기능 평가도구';
    const reading=!compare&&(recordStyle||table.cells.some(cell=>
      cell.row>=headerCount&&cell.text.length>=220&&(table.columns<=2||cell.colSpan===table.columns)));
    const views=new Map();
    if(compare)views.set('비교 보기',comparison(table,tableId,title));
    if(reading)views.set('읽기 보기',rowView(table,recordStyle));
    views.set('원문 보기',scroll);
    views.set('텍스트 보기',facts);
    let text,activeButton;
    const buttons=new Map();
    function select(label){
      for(const [name,panel] of views){
        panel.hidden=name!==label;
        buttons.get(name).setAttribute('aria-pressed',String(name===label));
      }
      activeButton=buttons.get(label);
      if(label==='텍스트 보기')facts.textContent=text??=format(identity,fullTitle,table,title.textContent);
      status.textContent='';
    }
    for(const [label,panel] of views){
      const button=element('button',label,'table-mode');
      button.type='button';
      panel.id=tableId+'-view-'+buttons.size;
      button.setAttribute('aria-controls',panel.id);
      button.addEventListener('click',()=>select(label));
      panel.addEventListener('keydown',event=>{
        if(event.key==='Escape'){
          event.preventDefault();
          activeButton.focus();
        }
      });
      buttons.set(label,button);
      actions.append(button);
    }
    const copy=element('button','텍스트 복사','table-copy');
    copy.type='button';
    copy.addEventListener('click',async()=>{
      status.textContent='';
      try{
        await navigator.clipboard.writeText(text??=format(identity,fullTitle,table,title.textContent));
        status.textContent='텍스트를 복사했습니다.';
      }catch{
        select('텍스트 보기');
        facts.focus();
        const range=document.createRange();
        range.selectNodeContents(facts);
        const selection=window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        status.textContent='선택한 텍스트를 복사해 주세요.';
      }
    });
    actions.append(copy);
    top.append(title,actions,status);
    section.prepend(top);
    section.append(...views.values());
    select(views.keys().next().value);
  }

  function detail(section,identity){
    const scroll=section.querySelector('.table-scroll'),table=scroll.querySelector('table');
    const [headerCount,rows]=readGrid(table);
    enhance(section,scroll,table.caption,section.id,identity,table.caption.textContent,headerCount,rows);
  }

  return {detail,enhance,format,readGrid,structure};
})();
