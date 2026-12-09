(()=>{
  if(!coverageDate)return;
  const later=['시행 전','종료','이력 상충','해당일 확인 불가'];
  const settled=new Set(['시행 전','종료']);
  const stateOf=row=>{const mark=row.querySelector('.coverage-state');return mark?.dataset.status||mark?.textContent||'해당일 확인 불가'};
  const provenOf=row=>{const mark=row.querySelector('.coverage-state');return mark?.dataset.provenState?[mark.dataset.provenState,mark.dataset.provenDate]:null};
  const blocks=[...document.querySelectorAll('[data-target-block]')].map(block=>({block,
    summary:block.querySelector('[data-block-summary]'),rows:[...block.querySelectorAll('[data-target-row]')],
    active:block.querySelector('[data-active-list]'),inactive:block.querySelector('[data-inactive-list]'),
    more:block.querySelector('[data-inactive]'),count:block.querySelector('[data-inactive-count]'),
    jump:document.querySelector(`.target-jump a[href="#${block.id}"] [data-jump-count]`)}));
  function provenParts(dated){
    const found=new Map();
    for(const state of ['시행 중','종료']){
      const days=dated.map(provenOf).filter(item=>item&&item[0]===state).map(item=>item[1]).sort();
      if(days.length)found.set(state,`${CoverageDate.iso(days[0])}까지 ${state} 확인 ${days.length}건`);
    }
    return found;
  }
  function summarize(){
    for(const {summary,rows,active,inactive,more,count,jump} of blocks){
      if(!rows.length)continue;
      const dated=rows.filter(row=>!row.dataset.coverageClass),classes=new Map(),counts=new Map();
      for(const row of rows)if(row.dataset.coverageClass)classes.set(row.dataset.coverageClass,(classes.get(row.dataset.coverageClass)||0)+1);
      for(const row of dated)if(!provenOf(row)){const state=stateOf(row);counts.set(state,(counts.get(state)||0)+1);}
      const proven=provenParts(dated),take=state=>{const text=proven.get(state);proven.delete(state);return text};
      const running=counts.get('시행 중')||0,unknown=counts.get('해당일 확인 불가')||0;
      const head=!dated.length?'':running?`시행 중 ${running}건`:proven.has('시행 중')?take('시행 중'):
        unknown===dated.length?'해당일 확인 불가':unknown?`해당일 확인 불가 ${unknown}건`:'시행 중인 행 없음';
      const lead=head?[head]:[];
      if(proven.has('시행 중'))lead.push(take('시행 중'));
      const rest=dated.length?later.filter(state=>counts.get(state)&&!(state==='해당일 확인 불가'&&head.startsWith('해당일 확인 불가'))).map(state=>`${state} ${counts.get(state)}건`):[];
      rest.push(...proven.values());
      const other=[...classes].sort(([a],[b])=>a<b?-1:a>b?1:0).map(([name,count])=>`${name} ${count}건`);
      summary.textContent=[...lead,...rest,...other].join(' · ');
      if(!active)continue;
      const moved=rows.filter(row=>settled.has(stateOf(row)));
      for(const row of rows)(moved.includes(row)?inactive:active).append(row);
      more.hidden=!moved.length;
      count.textContent=moved.length.toLocaleString();
      if(jump)jump.textContent=rows.filter(row=>stateOf(row)==='시행 중'||provenOf(row)?.[0]==='시행 중').length.toLocaleString();
    }
  }
  coverageDate.onChange(summarize);
})();
