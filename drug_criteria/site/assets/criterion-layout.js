(()=>{
  const current=document.getElementById('criterion-current');
  const history=document.getElementById('criterion-history');
  const note=document.getElementById('criterion-date-status');
  const editions=[...document.querySelectorAll('[data-criterion-edition]')];
  const states=editions.map(edition=>edition.querySelector('[data-coverage-state]'));
  let previousDate;
  coverageDate.onChange(value=>{
    if(value===previousDate)return;
    previousDate=value;
    const applicable=editions.filter((edition,index)=>states[index]?.dataset.active==='true');
    const lead=applicable.length?applicable:[editions[0]];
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
    const uncertain=states.some(state=>!state||['이력 상충','해당일 확인 불가'].includes(state.textContent));
    note.textContent=!value?'':applicable.length?'선택한 진료일에 시행 중':
      uncertain?'선택한 진료일의 적용판을 확인할 수 없습니다.':'선택한 진료일에 시행 중인 판 없음';
    note.hidden=!note.textContent;
  });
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
