(()=>{
  const current=document.getElementById('criterion-current');
  const history=document.getElementById('criterion-history');
  const note=document.getElementById('criterion-date-status');
  const editions=[...document.querySelectorAll('[data-criterion-edition]')];
  const states=editions.map(edition=>edition.querySelector('[data-coverage-state]'));
  const UNDECIDED=['해당일 확인 불가','이력 상충'];
  let previousDate;
  coverageDate.onChange(value=>{
    if(value===previousDate)return;
    previousDate=value;
    const applicable=editions.filter((edition,index)=>states[index]?.dataset.active==='true');
    const lead=applicable.length?applicable:[undecided()];
    for(const edition of lead){
      if(edition.parentElement!==current)current.append(edition);
    }
    for(const edition of editions){
      if(lead.includes(edition)){
        edition.open=applicable.length>0||editions.length===1||states.every(state=>!state);
      }else{
        history.append(edition);
        edition.open=false;
      }
    }
    const uncertain=states.some(state=>!state||['이력 상충','해당일 확인 불가'].includes(state.dataset.status||state.textContent));
    const leadState=states[editions.indexOf(lead[0])];
    const provenDay=leadState?.dataset.provenState==='시행 중'?leadState.dataset.provenDate:'';
    note.textContent=!value?'':applicable.length?'선택한 진료일에 시행 중':
      provenDay?`${CoverageDate.iso(provenDay)}까지 시행 중으로 확인한 판입니다. 선택한 진료일의 적용 여부는 그 뒤 자료가 없어 확인하지 못했습니다.`:
      uncertain?'선택한 진료일의 적용판을 확인할 수 없습니다.':'선택한 진료일에 시행 중인 판 없음';
    note.hidden=!note.textContent;
  });
  function undecided(){
    const rank=state=>UNDECIDED.indexOf(state?.dataset.status||state?.textContent);
    const open=editions.map((edition,index)=>[edition,states[index]]).filter(([,state])=>rank(state)>=0);
    if(!open.length)return editions[0];
    const key=state=>[rank(state),state.dataset.checked||'',state.dataset.start||''];
    return open.reduce((best,item)=>{
      const [a,b]=[key(item[1]),key(best[1])];
      return a[0]<b[0]||a[0]===b[0]&&(a[1]>b[1]||a[1]===b[1]&&a[2]>b[2])?item:best;
    })[0];
  }
  function reveal(hash){
    const target=document.getElementById(hash.slice(1));
    const edition=target?.closest('[data-criterion-edition]');
    if(edition)edition.open=true;
    const notice=target?.closest('.notice-history');
    if(notice)notice.open=true;
    return edition?target:null;
  }
  const sectionHeading=hash=>document.getElementById(hash.slice(1))?.querySelector(':scope > h2[tabindex="-1"]');
  const openHash=()=>{
    const heading=sectionHeading(location.hash);
    if(heading)heading.focus({preventScroll:true});
    const target=heading??reveal(location.hash);
    target?.scrollIntoView({block:'start'});
  };
  document.addEventListener('click',event=>{
    if(event.defaultPrevented||event.button!==0||event.altKey||event.ctrlKey||event.metaKey||event.shiftKey)return;
    const anchor=event.target.closest('a');
    const href=anchor?.getAttribute('href');
    if(!href?.startsWith('#'))return;
    if(anchor.closest('.criterion-jump')&&sectionHeading(href)){
      event.preventDefault();
      if(location.hash===href)openHash();
      else location.hash=href;
    }else reveal(href);
  });
  window.addEventListener('hashchange',openHash);
  openHash();
  window.addEventListener('load',()=>{if(document.activeElement===document.body)openHash();},{once:true});
})();
