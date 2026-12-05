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
    const stub=records[0]?.[0];
    const implicitMatrix=headerCount<=1&&columns>=4&&stub?.colSpan===2&&stub.rowSpan===1&&
      records[0].slice(1).every(cell=>cell.text.trim())&&records.slice(1).some(row=>
        row[0]?.column===0&&row[0].colSpan===1&&row[0].rowSpan>1);
    if(implicitMatrix)headerCount=1;
    const compare=headerCount>0&&columns>=4&&stub?.colSpan===2&&stub.rowSpan===headerCount&&
      (headerCount>1||implicitMatrix);
    const dateHeader=row=>row.length>2&&/(?:채취일|접수일|확인일|검사일|시행일|검사 일자)/.test(row[0].text)&&
      row.slice(1).filter(cell=>cell.text.trim()).length>=2;
    const datedForm=!headerCount&&records.some(dateHeader);
    const fullWidth=row=>row?.length===1&&row[0].colSpan===columns;
    const firstContent=records.find(row=>row.some(cell=>cell.text.trim()));
    const caption=columns>1&&headerCount!==1&&fullWidth(firstContent)&&
      !slotText(firstContent[0])&&firstContent[0].text.trim().length<=80&&
      records.some(row=>row.length>1)?firstContent[0]:null;
    const formRows=records.filter(row=>row.length>1&&!fullWidth(row));
    const alternating=row=>row.length>=2&&row.length%2===0&&row.every((cell,index)=>
      index%2?!cell.text.trim()||slotText(cell):cell.text.trim()&&!slotText(cell));
    const formTable=!headerCount&&columns>1&&(datedForm||
      formRows.some(row=>row.length>=4&&alternating(row))||
      formRows.filter(row=>row[0].text.trim()&&!slotText(row[0])&&row.slice(1).some(slotText)).length>=2||
      formRows.filter(alternating).length>=2);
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
    const form=formTable?formLayout(records,grid,fullWidth,caption,dateHeader):null;
    const dose=columns===3&&headerCount>0&&columnPath(0).at(-1)?.text.trim()==='연령'&&
      columnPath(2).at(-1)?.text.trim()==='추가 관리';
    const labelCount=compare?2:assessment?2:dose?1:0;
    const rowPath=(index,count)=>[...new Set(grid[index].slice(0,count))].filter(cell=>cell?.text.trim());
    return {grid,cells,records,columns,headerCount,columnPath,rowPath,compare,form,caption,labelCount};
  }

  function slotText(cell){
    return /[□☐]|_{2,}|\( {2,}|\[ {2,}|^\s*[./]+(?:\s+[./]+)*\s*$/.test(cell.text);
  }

  function formLayout(records,grid,fullWidth,caption,dateHeader){
    const contexts=new Map();
    const sections=[];
    const fieldsByLabel=new Map();
    const geometry=cell=>cell.column+':'+cell.colSpan;
    const covered=grid.map(row=>[...new Set(row)].filter(Boolean));
    const numbered=row=>row?.length>=3&&/^\d+[.)]?$/.test(row[0].text.trim())&&
      row[1].text.trim()&&!slotText(row[1])&&row.slice(2).some(slotText);
    const pairLayouts=new Map();
    for(const row of records){
      if(row.length!==4||dateHeader(row)||!row[0].text.trim()||!row[2].text.trim())continue;
      const layout=row.map(geometry).join(',');
      pairLayouts.set(layout,(pairLayouts.get(layout)||0)+1);
    }
    const groups=new Set(records.filter(numbered).map(row=>row[0]));
    for(const cell of records.flat().sort((a,b)=>b.column-a.column)){
      if(cell.rowSpan>1&&cell.text.trim()&&covered.slice(cell.row,cell.row+cell.rowSpan).some(row=>{
        const next=row.indexOf(cell)+1;
        return row.slice(next,-1).some(label=>groups.has(label)||label.text.trim()&&!slotText(label));
      }))groups.add(cell);
    }
    let section,dates=[],dateGaps=[],afterSection=false;
    function start(title,source){
      section={title,source,rows:[]};
      sections.push(section);
      dates=[];
      dateGaps=[];
      afterSection=false;
    }
    start('');
    for(const [index,row] of records.entries()){
      const first=row[0];
      if(!first)continue;
      if(numbered(records[index+1])&&!numbered(row)&&row.every(cell=>cell.text.trim()&&!slotText(cell))){
        section.rows.push({cells:row});
        continue;
      }
      if(fullWidth(row)){
        if(!first.text.trim()){
          dates=[];
          dateGaps=[];
          afterSection=Boolean(section.source);
          continue;
        }
        const next=records[index+1];
        if(first!==caption&&first.text.trim().length<=80&&!/^\s*[□☐[(]/.test(first.text)&&
          (index===0||fullWidth(records[index-1])&&!records[index-1][0].text.trim())&&next?.[0]?.text.trim()){
          start(first.text,first);
          continue;
        }
        section.rows.push({cells:row});
        contexts.set(first,{section});
        continue;
      }
      const person=!section.title&&row.length===2&&!row[1].text.trim()&&
        first.text.trim().match(/^(\S+) (?:성명|이름)$/);
      if(person)start(person[1]+' 정보');
      else if(afterSection)start('');
      const cells=covered[index];
      const dateRow=dateHeader(row);
      if(dateRow){
        dates=cells.slice(1).filter(cell=>cell.text.trim());
        dateGaps=cells.slice(1).filter(cell=>!cell.text.trim());
      }
      const paired=!dates.length&&pairLayouts.get(cells.map(geometry).join(','))>1;
      const fields=[];
      const parents=[];
      let field;
      function useField(label,ancestors){
        field=fieldsByLabel.get(label);
        if(field)return;
        field={label,parents:[...ancestors],values:[]};
        fieldsByLabel.set(label,field);
        fields.push(field);
        contexts.set(label,{section,parents:field.parents});
      }
      for(const [position,cell] of cells.entries()){
        if(groups.has(cell)&&position===parents.length){
          contexts.set(cell,{section,parents:[...parents]});
          parents.push(cell);
          continue;
        }
        if(dateRow&&dateGaps.includes(cell))continue;
        const dateIndex=dateRow?-1:dates.findIndex(slot=>
          slot.column<=cell.column&&cell.column+cell.colSpan<=slot.column+slot.colSpan);
        const gapLabel=!dateRow&&dateGaps.some(gap=>geometry(gap)===geometry(cell));
        const firstLabel=position===parents.length&&(!parents.length||position<cells.length-1&&!slotText(cell));
        const alternatingLabel=!dates.length&&(position-parents.length)%2===0&&(cells.length-parents.length)%2===0&&
          cells.slice(position+1).every((item,offset)=>offset%2?item.text.trim()&&!slotText(item):
            !item.text.trim()||slotText(item));
        if(firstLabel||!dateRow&&dateIndex<0&&position<cells.length-1&&cell.text.trim()&&
          (gapLabel||cell.scope.startsWith('row')||!slotText(cell)&&(paired&&position===2||alternatingLabel))){
          useField(cell,parents);
          continue;
        }
        if(cell.row!==index)continue;
        if(!field&&parents.length)useField(parents.at(-1),parents.slice(0,-1));
        if(!field)continue;
        const value={cell,date:dates[dateIndex],dateIndex:dateIndex+1,slot:field.values.length+1};
        field.values.push(value);
        contexts.set(cell,{section,parents:field.parents,field:field.label,...value});
      }
      section.rows.push({fields});
    }
    return {contexts,sections,groups};
  }

  function format(identity,caption,table,name=displayTitle(caption,identity,table)){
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
        const path=(group,withCoordinates=false)=>group.map(header=>JSON.stringify(header.text)+
          (withCoordinates?' ('+coordinate(header)+')':'')).join(' > ');
        const context=table.form?.contexts.get(cell);
        const labels=[];
        if(index>=table.headerCount&&table.labelCount&&cell.column>=table.labelCount){
          const rows=new Set();
          for(let y=index;y<Math.min(index+cell.rowSpan,table.grid.length);y++){
            const labelPath=path(table.rowPath(y,table.labelCount));
            if(labelPath)rows.add(labelPath);
          }
          const columns=path(table.columnPath(cell.column,cell.colSpan).filter(header=>header.text.trim()));
          if(columns)labels.push('열 머리글: '+columns);
          if(rows.size)labels.push('행 머리글: '+[...rows].join(' | '));
        }else if(cell.headers.length){
          labels.push(path(cell.headers));
        }
        if(context?.section.title){
          labels.push('절: '+JSON.stringify(context.section.title)+
            (context.section.source?' ('+coordinate(context.section.source)+')':''));
        }
        if(context?.parents?.length)labels.push('필드 경로: '+path(context.parents,true));
        if(context?.field){
          labels.push('필드: '+JSON.stringify(context.field.text)+' ('+coordinate(context.field)+')');
          labels.push('입력 자리 '+context.slot+(context.date?
            ' · 검사일 자리: '+coordinate(context.date)+' · 검사일 '+context.dateIndex+
            ' '+JSON.stringify(context.date.text):''));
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

  const sourceBreak=/-?[ \t]*(?:\r\n?|\n)[ \t]*/g;

  function headerParts(text,words){
    if(!words)return [{text}];
    const parts=[];
    let offset=0;
    for(const match of text.matchAll(/[a-z]+(?:-?[ \t]*(?:\r\n?|\n)[ \t]*[a-z]+)+/gi)){
      const raw=match[0],joined=raw.replace(sourceBreak,'');
      if(!words.has(joined.toLowerCase())&&!/-[ \t]*[\r\n]+[ \t]*[a-z]/.test(raw))continue;
      parts.push({text:text.slice(offset,match.index)},{text:raw,joined});
      offset=match.index+raw.length;
    }
    parts.push({text:text.slice(offset)});
    return parts;
  }

  function headerText(node,text,words){
    node.className+=(node.className?' ':'')+'table-header-text';
    for(const part of headerParts(text,words)){
      for(const token of part.joined?[part.text]:part.text.match(/[^ \t\r\n]+|[ \t\r\n]+/g)||[]){
        if(/^[ \t\r\n]/.test(token)){
          node.append(token);
          continue;
        }
        const word=element('span',undefined,'table-header-word');
        if(part.joined){
          for(const chunk of token.split(new RegExp('('+sourceBreak.source+')','g'))){
            word.append(/[\r\n]/.test(chunk)?element('span',chunk,'table-source-break'):chunk);
          }
        }else word.textContent=token;
        node.append(word);
      }
    }
    return node;
  }

  function displayTitle(caption,identity,table){
    if(table.caption)return table.caption.text;
    const leaf=caption.split(' > ').at(-1);
    const first=table.records[0]?.[0];
    const second=table.records[0]?.[1];
    if(/운동기능.*평가도구/.test(leaf))return '운동기능 평가도구';
    if(/인정 가능 2제 요법/.test(leaf)&&table.columns>=4)return '2제 요법 약제 조합';
    if(/내성 발현/.test(caption)&&table.columns>=4)return '내성 약제별 치료약제';
    if(first?.text.trim()==='붙임1'&&second?.text.trim())return second.text;
    if(first?.text.trim()&&first.colSpan===table.columns&&table.records[0].length===1&&
      (!table.headerCount||table.headerCount>1)){
      const candidate=compact(first.text);
      if(candidate.length<=40||/^◆/.test(candidate))return shortLine(candidate.split(/\s+\[출처:/)[0]);
      const heading=first.text.split('\n').map(compact).find(Boolean);
      if(first.text.trim().includes('\n')&&heading&&heading.length<=20&&!/^[□☐※(\[]/.test(heading))return heading;
    }
    if(leaf!==identity.title&&leaf.length<=43&&!leaf.startsWith('※'))return leaf;
    if(table.form)return '입력 서식';
    if(table.headerCount&&table.columns===2&&table.records[0]?.[1]?.text.trim()){
      return shortLine(table.records[0][1].text);
    }
    return shortLine(first?.text.trim()?first.text:leaf)||'고시 표';
  }

  function formView(form,caption,id,fieldNodes){
    const view=element('div',undefined,'table-reading table-form');
    for(const section of form.sections){
      const group=element('section');
      if(section.title)group.append(headerText(element('h4',undefined,'table-form-heading'),section.title));
      const groups=new Map();
      function groupFor(label,parent){
        if(groups.has(label))return groups.get(label);
        const node=element('section',undefined,'table-form-group');
        const heading=element('div',label.text,'table-form-group-label');
        heading.id=id+'-field-'+coordinate(label);
        node.tabIndex=-1;
        node.setAttribute('role','group');
        node.setAttribute('aria-labelledby',heading.id);
        node.append(heading);
        parent.append(node);
        groups.set(label,node);
        fieldNodes.set(label,node);
        return node;
      }
      for(const {cells,fields} of section.rows){
        const row=element('div',undefined,'table-record');
        if(fields){
          for(const {label,parents,values} of fields){
            let parent=group;
            for(const ancestor of parents)parent=groupFor(ancestor,parent);
            const grouped=form.groups.has(label);
            const field=grouped?groupFor(label,parent):element('div',undefined,'table-record-field');
            const labelId=id+'-field-'+coordinate(label);
            if(!grouped){
              const heading=element('div',label.text,'table-field-label');
              heading.id=labelId;
              field.append(heading);
              field.tabIndex=-1;
              field.setAttribute('role','group');
              field.setAttribute('aria-labelledby',labelId);
              fieldNodes.set(label,field);
              if(parents.length)parent.append(field);
              else row.append(field);
            }
            const choices=values.some(({cell})=>cell.text.trim())&&
              values.every(({cell})=>!cell.text.trim()||/^\s*[□☐]/.test(cell.text));
            const slots=element('div',undefined,choices?'table-form-slots table-form-choices':'table-form-slots');
            for(const {cell,date,dateIndex,slot} of values){
              const entry=element('div');
              if(date||values.length>1&&!choices){
                const caption=element('div',date?'검사일 '+dateIndex:'자리 '+slot,'table-slot-label');
                caption.id=labelId+'-'+slot;
                entry.setAttribute('role','group');
                entry.setAttribute('aria-labelledby',labelId+' '+caption.id);
                entry.append(caption);
              }
              entry.append(cellText(element('div',cell.text,'table-form-value'),cell.text));
              slots.append(entry);
            }
            field.append(slots);
          }
        }else{
          for(const cell of cells){
            if(cell.text.trim()&&cell!==caption)row.append(element('div',cell.text));
          }
        }
        if(row.children.length)group.append(row);
      }
      view.append(group);
    }
    return view;
  }

  function rowView(table,labelCount,sharedLabel='위 연령 공통'){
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
        labels.forEach(cell=>heading.append(cellText(headerText(element('span'),cell.text),cell.text)));
        record.append(heading);
      }
      const values=labelCount?[...new Set(grid)].filter(Boolean):row;
      for(const cell of values){
        if(cell.column<labelCount||shared.includes(cell)||!cell.text.trim())continue;
        const label=table.columnPath(cell.column,cell.colSpan).at(-1)?.text;
        const field=element('div',undefined,'table-record-field');
        if(label)field.append(headerText(element('div',undefined,'table-field-label'),label));
        field.append(element('div',cell.text));
        fields.append(field);
      }
      if(fields.children.length)record.append(fields);
      if(record.children.length)view.append(record);
    });
    for(const cell of shared){
      const record=element('div',undefined,'table-record');
      const label=table.columnPath(cell.column,cell.colSpan).at(-1)?.text;
      if(label)record.append(headerText(element('div',undefined,'table-field-label'),label+' · '+sharedLabel));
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
    const hint=element('div','가로로 이동하면 나머지 열을 볼 수 있습니다.','table-scroll-hint');
    hint.id=id+'-compare-hint';
    hint.hidden=true;
    scroll.setAttribute('aria-describedby',hint.id);
    const words=new Set(table.cells.filter(cell=>cell.row>=table.headerCount&&cell.column<2)
      .flatMap(cell=>cell.text.toLowerCase().match(/\S+/g)||[]));
    const optionText=text=>compact(headerParts(text,words).map(part=>part.joined??part.text).join(''));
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
        const group=path.slice(0,-1).map(optionText).join(' › ');
        const option=element('option',leaf?optionText(leaf)+(group?' · '+group:''):'열 '+(column+1));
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
        for(const text of path.length?path:['열 '+(column+1)])label.append(headerText(element('span'),text,words));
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
      reflectOverflow();
    }
    function reflectOverflow(){
      const overflow=scroll.scrollWidth>scroll.clientWidth+1;
      scroll.dataset.horizontal=String(overflow);
      hint.hidden=!overflow;
    }
    draw();
    view.append(controls,status,hint,scroll);
    if(scroll.getBoundingClientRect().width!==undefined)new ResizeObserver(([entry])=>{
      if(!entry.contentRect.width)return;
      const count=entry.contentRect.width>=720?selectors.length:2;
      if(count===visible){
        reflectOverflow();
        return;
      }
      const losingFocus=selectors.slice(count).includes(document.activeElement);
      visible=count;
      view.style.setProperty('--compare-columns',String(count));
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
        Array.from(row.cells).forEach((node,column)=>{
          cellText(node,rows[index][column][0]);
        });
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
    const qa='qa' in section.dataset;
    const labelCount=qa?1:table.labelCount;
    const reading=!table.compare&&(table.form||labelCount||table.cells.some(cell=>
      cell.row>=headerCount&&cell.text.length>=220&&(table.columns<=2||cell.colSpan===table.columns)));
    const views=new Map();
    const fieldNodes=new Map();
    if(table.compare)views.set('비교 보기',comparison(table,tableId,title));
    if(reading){
      const panel=table.form?formView(table.form,table.caption,tableId,fieldNodes):rowView(table,labelCount,qa?'모든 문답 공통':undefined);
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
    const lastField=[...fieldNodes].at(-1);
    const readButton=lastField?
      element('button','읽기 보기에서 '+compact(lastField[0].text)+' 확인','table-read-field'):null;
    function focusField(field){
      select('읽기 보기');
      field.focus({preventScroll:true});
      field.scrollIntoView({block:'start'});
    }
    if(readButton){
      readButton.type='button';
      readButton.addEventListener('click',()=>focusField(lastField[1]));
      if(originalRows){
        Array.from(originalRows).forEach((row,index)=>{
          Array.from(row.cells).forEach((node,column)=>{
            const cell=table.records[index][column];
            const field=fieldNodes.get(cell);
            if(!field)return;
            const jump=element('button',cell.text,'table-field-jump');
            jump.type='button';
            jump.setAttribute('aria-label',compact(cell.text)+' 읽기 보기에서 확인');
            jump.addEventListener('click',()=>focusField(field));
            node.replaceChildren(jump);
          });
        });
      }
    }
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
      if(readButton)readButton.hidden=!overflow;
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
    const copy=element('button','전체 표 복사','table-copy');
    copy.type='button';
    copy.addEventListener('click',async()=>{
      status.textContent='';
      try{
        await navigator.clipboard.writeText(text??=format(identity,fullTitle,table,title.textContent));
        status.textContent='전체 표를 복사했습니다.';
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
      if(readButton)section.append(readButton);
    }
    const initialMode=qa?(matchMedia('(max-width:600px)').matches?'읽기 보기':'원문 보기'):views.keys().next().value;
    select(initialMode);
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
