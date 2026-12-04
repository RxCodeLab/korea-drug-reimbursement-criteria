const NoticeTables=(()=>{
  const scopes=['','col','row','colgroup','rowgroup'];
  const empty='(빈칸)';
  const present=text=>text.trim()?text:empty;
  const compact=text=>text.replace(/\s+/g,' ').trim();
  const coordinate=cell=>'R'+(cell.row+1)+'C'+(cell.column+1);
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
    const first=cells[0];
    const compare=headerCount>1&&columns>=4&&first?.colSpan===2&&first.rowSpan===headerCount;
    const application=columns===10&&first?.text.trim()==='약제 구분'&&
      records[1]?.[0]?.text.trim()==='재심사 여부';
    const consent=records.some(row=>row.length===6&&
      row[0].text.trim()==='병록번호'&&row[2].text.trim()==='성별/나이'&&compact(row[4].text)==='성 명');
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
      cell.headers=headers.filter(header=>header.text.trim());
    }
    const form=application||consent?formLayout(records,grid,columns,application):null;
    return {grid,cells,records,columns,headerCount,columnPath,assessment,compare,form};
  }

  function formLayout(records,grid,columns,application){
    const contexts=new Map();
    const sections=[];
    let section,dates=[],afterSection=false;
    function start(title,source){
      section={title,source,rows:[]};
      sections.push(section);
      dates=[];
      afterSection=false;
    }
    start('');
    for(const [index,row] of records.entries()){
      const first=row[0];
      if(!first)continue;
      if(!application&&first.text.trim()!=='병록번호'){
        section.rows.push({cells:row});
        continue;
      }
      if(application&&first.text.trim()==='환자 성명')start('환자 정보');
      if(application&&row.length===1&&first.colSpan===columns){
        if(!first.text.trim()){
          dates=[];
          afterSection=Boolean(section.source);
          continue;
        }
        if(/^(항산균 검사 결과:|혈액검사 결과$|부정맥 관련 위험인자$)/.test(first.text)){
          start(first.text,first);
          continue;
        }
        section.rows.push({cells:row});
        contexts.set(first,{section});
        continue;
      }
      if(afterSection)start('');
      const cells=[...new Set(grid[index])].filter(Boolean);
      const dateRow=/^(검체채취일|검사 시행일$)/.test(first.text);
      const fields=[];
      let field;
      for(const cell of cells){
        if(dateRow&&cell.column===5&&!cell.text.trim())continue;
        const rightField=application&&cell.column===5&&!dateRow;
        if(cell.column===0||rightField||!application&&cell.column%2===0){
          field={label:cell,values:[]};
          fields.push(field);
          contexts.set(cell,{section});
          continue;
        }
        const date=dateRow?null:dates.find(slot=>slot.column===cell.column&&slot.colSpan===cell.colSpan);
        const value={cell,date,dateIndex:dates.indexOf(date)+1,slot:field.values.length+1};
        field.values.push(value);
        contexts.set(cell,{section,field:field.label,date,slot:value.slot});
      }
      if(dateRow)dates=fields.flatMap(({values})=>values.map(({cell})=>cell).filter(cell=>cell.text.trim()));
      section.rows.push({fields});
    }
    return {contexts,sections};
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
      if(context.length)lines.push('앞 행의 병합 셀 참조: '+context.map(coordinate).join(', '));
      for(const cell of row){
        const span=cell.rowSpan>1||cell.colSpan>1?' · 병합 '+cell.rowSpan+'행 × '+cell.colSpan+'열':'';
        const path=group=>group.map(header=>JSON.stringify(header.text)).join(' > ');
        const context=table.form?.contexts.get(cell);
        const labels=[];
        if(cell.headers.length){
          if(table.compare){
            const columns=path(cell.headers.filter(header=>header.row<table.headerCount));
            const rows=path(cell.headers.filter(header=>header.row>=table.headerCount));
            if(columns)labels.push('열 머리글: '+columns);
            if(rows)labels.push('행 머리글: '+rows);
          }else labels.push(path(cell.headers));
        }
        if(context?.section.title){
          labels.push('절: '+JSON.stringify(context.section.title)+
            (context.section.source?' ('+coordinate(context.section.source)+')':''));
        }
        if(context?.field){
          labels.push('필드: '+JSON.stringify(context.field.text)+' ('+coordinate(context.field)+')');
          labels.push('입력 자리 '+context.slot+(context.date?' · 검사일 자리: '+coordinate(context.date):''));
        }
        const count=cell.text.split(/\r\n?|\n/).length;
        const label=coordinate(cell)+span+(labels.length?' · '+labels.join(' · '):'');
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

  function cellText(node,text){
    if(!text.trim()){
      node.setAttribute('aria-label','빈칸');
      if(node.tagName!=='TH'&&node.tagName!=='TD')node.setAttribute('role','img');
    }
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

  function formView(form,title){
    const view=element('div',undefined,'table-reading table-form');
    for(const section of form.sections){
      const group=element('section');
      if(section.title)group.append(element('h4',section.title,'table-form-heading'));
      for(const {cells,fields} of section.rows){
        const row=element('div',undefined,'table-record');
        if(fields){
          for(const {label,values} of fields){
            const field=element('div',undefined,'table-record-field');
            field.append(element('div',label.text,'table-field-label'));
            const slots=element('div',undefined,'table-form-slots');
            for(const {cell,date,dateIndex,slot} of values){
              const entry=element('div');
              if(values.length>1)entry.append(element('div',
                date?'검사일 '+dateIndex:'자리 '+slot,'table-slot-label'));
              entry.append(cellText(element('div',cell.text,'table-form-value'),cell.text));
              slots.append(entry);
            }
            field.append(slots);
            row.append(field);
          }
        }else{
          for(const cell of cells){
            if(cell.text.trim()&&!(cell.row===0&&cell.text===title))row.append(element('div',cell.text));
          }
        }
        if(row.children.length)group.append(row);
      }
      view.append(group);
    }
    return view;
  }

  function rowView(table,labelCount){
    const view=element('div',undefined,'table-reading');
    const shared=labelCount===1?table.cells.filter(cell=>cell.column>=labelCount&&
      cell.row===table.headerCount&&cell.rowSpan===table.grid.length-table.headerCount&&cell.rowSpan>1):[];
    table.records.slice(table.headerCount).forEach((row,index)=>{
      const rowIndex=index+table.headerCount;
      const record=element('div',undefined,'table-record');
      const grid=table.grid[rowIndex];
      const labels=[...new Set(grid.slice(0,labelCount))].filter(Boolean);
      const fields=element('div',undefined,'table-record-fields');
      if(labels.length&&labels[0].text.trim()){
        const heading=element('div',undefined,'table-record-title');
        labels.forEach(cell=>heading.append(cellText(element('span',cell.text),cell.text)));
        record.append(heading);
      }
      const values=labelCount?[...new Set(grid)].filter(Boolean):row;
      for(const cell of values){
        if(cell.column<labelCount||shared.includes(cell)||!cell.text.trim())continue;
        const label=table.columnPath(cell.column,cell.colSpan).at(-1)?.text;
        const field=element('div',undefined,'table-record-field');
        if(label)field.append(element('div',label,'table-field-label'));
        field.append(element('div',cell.text));
        fields.append(field);
      }
      if(fields.children.length)record.append(fields);
      if(record.children.length)view.append(record);
    });
    for(const cell of shared){
      const record=element('div',undefined,'table-record');
      const label=table.columnPath(cell.column,cell.colSpan).at(-1)?.text;
      if(label)record.append(element('div',label+' · 위 연령 공통','table-field-label'));
      record.append(cellText(element('div',cell.text),cell.text));
      view.append(record);
    }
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
    const status=element('div',undefined,'table-status');
    status.setAttribute('role','status');
    const selected=options.slice(0,4).map(({column})=>String(column));
    let visible=2;
    const selectors=selected.map((initial,index)=>{
      const label=element('label','비교 열 '+(index+1));
      const select=element('select');
      options.forEach(({column,path})=>{
        const leaf=path.at(-1);
        const group=path.slice(0,-1).map(compact).join(' › ');
        const option=element('option',leaf?compact(leaf)+(group?' · '+group:''):'열 '+(column+1));
        option.value=String(column);
        select.append(option);
      });
      select.value=initial;
      label.hidden=index>=visible;
      select.addEventListener('change',()=>{
        const duplicate=selected.indexOf(select.value);
        if(duplicate>=0&&duplicate!==index){
          selected[duplicate]=selected[index];
          selectors[duplicate].value=selected[index];
        }
        selected[index]=select.value;
        status.textContent=duplicate>=0&&duplicate<visible&&duplicate!==index?'이미 선택한 열과 자리를 바꿨습니다.':'';
        draw();
      });
      label.append(select);
      controls.append(label);
      return select;
    });
    function draw(){
      const projected=element('table');
      const head=element('thead'),headerRow=element('tr'),body=element('tbody');
      const choices=selected.slice(0,visible).map(value=>options[Number(value)-2]);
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
        label.colSpan=choices.length;
        label.id=id+'-compare-row-'+index;
        const groups=[...new Set(row.slice(0,2))].filter(Boolean);
        groups.forEach(cell=>label.append(cellText(element('span',cell.text),cell.text)));
        labelRow.append(label);
        choices.forEach(({column},selected)=>{
          const cell=row[column],text=cell?.text??'',value=cellText(element('td',text),text);
          if(cell?.checked)value.className='table-check';
          value.setAttribute('headers',id+'-compare-'+selected+' '+label.id);
          valueRow.append(value);
        });
        body.append(labelRow,valueRow);
      });
      projected.append(head,body);
      scroll.replaceChildren(projected);
    }
    draw();
    view.append(controls,status,scroll);
    if(scroll.getBoundingClientRect().width!==undefined)new ResizeObserver(([entry])=>{
      if(!entry.contentRect.width)return;
      const count=entry.contentRect.width>=720?selectors.length:2;
      if(count===visible)return;
      const losingFocus=selectors.slice(count).includes(document.activeElement);
      visible=count;
      controls.style.setProperty('--compare-columns',String(count));
      selectors.forEach((select,index)=>{select.parentElement.hidden=index>=count;});
      if(losingFocus)selectors[0].focus();
      draw();
    }).observe(view);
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
    const originalRows=scroll.firstElementChild?.rows;
    if(originalRows){
      Array.from(originalRows).forEach((row,index)=>{
        Array.from(row.cells).forEach((node,column)=>cellText(node,rows[index][column][0]));
      });
    }
    const top=element('div',undefined,'table-tools');
    const actions=element('div',undefined,'table-actions');
    const status=element('span',undefined,'table-status');
    status.setAttribute('role','status');
    const horizontal=element('div','가로로 이동하면 나머지 열을 볼 수 있습니다.','table-scroll-hint');
    horizontal.id=tableId+'-scroll-hint';
    horizontal.hidden=true;
    const facts=element('pre',undefined,'table-facts');
    facts.tabIndex=0;
    facts.setAttribute('aria-labelledby',title.id);
    const dose=table.columns===3&&table.headerCount>0&&
      table.columnPath(0).at(-1)?.text.trim()==='연령'&&
      table.columnPath(2).at(-1)?.text.trim()==='추가 관리';
    const labelCount=table.assessment||title.textContent==='운동기능 평가도구'?2:dose?1:0;
    const reading=!table.compare&&(table.form||labelCount||table.cells.some(cell=>
      cell.row>=headerCount&&cell.text.length>=220&&(table.columns<=2||cell.colSpan===table.columns)));
    const views=new Map();
    if(table.compare)views.set('비교 보기',comparison(table,tableId,title));
    if(reading){
      const panel=table.form?formView(table.form,title.textContent):rowView(table,labelCount);
      panel.tabIndex=0;
      panel.setAttribute('role','region');
      panel.setAttribute('aria-labelledby',title.id);
      views.set('읽기 보기',panel);
    }
    views.set('원문 보기',scroll);
    views.set('텍스트 보기',facts);
    const fragment=table.cells.length===1&&table.cells[0].text===title.textContent;
    if(fragment){
      section.dataset.tableFragment='';
      scroll.tabIndex=-1;
    }
    const returnButton=element('button','표 도구로 돌아가기','table-return');
    returnButton.type='button';
    let text,activeButton,activePanel;
    const buttons=new Map();
    function returnToTools(){
      activeButton.focus({preventScroll:true});
      top.scrollIntoView({block:'start'});
    }
    returnButton.addEventListener('click',returnToTools);
    returnButton.addEventListener('keydown',event=>{
      if(event.key==='Escape'){
        event.preventDefault();
        returnToTools();
      }
    });
    function reflectLayout(){
      const overflow=!scroll.hidden&&scroll.scrollWidth>scroll.clientWidth+1;
      horizontal.hidden=!overflow;
      scroll.dataset.horizontal=overflow?'true':'false';
      if(activePanel.getBoundingClientRect().height>innerHeight*.75){
        if(!returnButton.parentElement)section.append(returnButton);
        returnButton.hidden=false;
      }else returnButton.hidden=true;
    }
    function select(label){
      for(const [name,panel] of views){
        panel.hidden=name!==label;
        buttons.get(name).setAttribute('aria-pressed',String(name===label));
      }
      activeButton=buttons.get(label);
      activePanel=views.get(label);
      section.dataset.tableMode=label==='원문 보기'?'original':'alternate';
      if(label==='텍스트 보기')facts.textContent=text??=format(identity,fullTitle,table,title.textContent);
      status.textContent='';
      if(typeof innerHeight==='number')reflectLayout();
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
          returnToTools();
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
    if(originalRows){
      top.append(horizontal);
      scroll.setAttribute('aria-describedby',horizontal.id);
    }
    if(fragment)section.append(scroll,top,facts);
    else{
      section.prepend(top);
      section.append(...views.values());
    }
    select(views.keys().next().value);
    if(originalRows){
      const observer=new ResizeObserver(reflectLayout);
      observer.observe(section);
      observer.observe(scroll.firstElementChild);
    }
  }

  function detail(section,identity){
    const scroll=section.querySelector('.table-scroll'),table=scroll.querySelector('table');
    const [headerCount,rows]=readGrid(table);
    enhance(section,scroll,table.caption,section.id,identity,table.caption.textContent,headerCount,rows);
  }

  return {detail,enhance,format,readGrid,structure};
})();
