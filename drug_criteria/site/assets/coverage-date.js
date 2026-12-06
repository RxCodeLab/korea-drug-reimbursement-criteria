const CoverageDate=(()=>{
  function valid(value){
    if(typeof value!=='string'||!/^\d{8}$/.test(value)||value.length!==8)return false;
    const year=Number(value.slice(0,4)),month=Number(value.slice(4,6)),day=Number(value.slice(6,8));
    const leap=year%4===0&&(year%100!==0||year%400===0);
    const days=[31,leap?29:28,31,30,31,30,31,31,30,31,30,31];
    return year>0&&month>=1&&month<=12&&day>=1&&day<=days[month-1];
  }
  function today(now=new Date()){
    const kst=new Date(now.getTime()+9*60*60*1000);
    return kst.toISOString().slice(0,10).replaceAll('-','');
  }
  const iso=value=>value.replace(/^(\d{4})(\d{2})(\d{2})$/,'$1-$2-$3');
  function state(member,value){
    if(!valid(value))return '';
    const start=member.valid_from,end=member.valid_to;
    if(member.kind==='deletion')return start&&start<=value?'종료':'해당일 확인 불가';
    if(end&&end<=value)return '종료';
    if(member.kind!=='operative'||!start)return '해당일 확인 불가';
    if(value<start)return '시행 전';
    if(member.conflicts?.some(([first,last])=>first<=value&&(!last||value<last)))return '이력 상충';
    if(member.unverified_from&&member.unverified_from<=value)return '해당일 확인 불가';
    return member.proof.some(item=>value<=item.checked_through)?'시행 중':'해당일 확인 불가';
  }
  function memberKey(item,revision){return JSON.stringify(['mohw_benefit',item,revision])}
  function forRecord(record,members){
    if(record.series!=='mohw_benefit')return undefined;
    return members.get(memberKey(record.key,record.sequence.split(':').at(-1)));
  }
  function init(){
    const input=document.getElementById('care-date'),initial=new URLSearchParams(location.search);
    let selected=initial.get('date');
    let implicit=today(),invalidEdit=false,midnightTimer;
    const current=()=>invalidEdit?'':selected??implicit;
    const dateLabel=document.getElementById('care-date-today');
    const error=document.getElementById('care-date-error');
    const originalHrefs=new WeakMap();
    function carry(anchor){
      if(!anchor)return;
      const raw=originalHrefs.get(anchor)??anchor.getAttribute('href');
      if(!raw||raw.startsWith('#')||anchor.hasAttribute('download'))return;
      const url=new URL(raw,location.href);
      if(url.origin!==location.origin||!/(?:\/|\.html)$/.test(url.pathname))return;
      originalHrefs.set(anchor,raw);
      const params=new URLSearchParams(location.search);
      if(params.has('date'))url.searchParams.set('date',params.get('date'));
      if(params.has('q')&&!url.searchParams.has('q'))url.searchParams.set('q',params.get('q'));
      anchor.href=url.href;
    }
    function paintState(element){
      const {kind,start,end,unverified,checked,conflicts}=element.dataset;
      const text=state({kind,valid_from:start,valid_to:end,unverified_from:unverified,
                        conflicts:JSON.parse(conflicts||'[]'),proof:checked?[{checked_through:checked}]:[]},current());
      element.textContent=text;
      element.hidden=!text;
      element.dataset.active=String(text==='시행 중');
    }
    function refreshLinks(){
      for(const anchor of document.querySelectorAll('[data-coverage-link]'))carry(anchor);
    }
    function paint(){
      const value=current(),okay=valid(value);
      if(input){
        if(!invalidEdit)input.value=okay?iso(value):'';
        if(okay)input.removeAttribute('aria-invalid');else input.setAttribute('aria-invalid','true');
        dateLabel.textContent=okay&&value===implicit?'오늘 (한국 시간)':'';
        error.textContent=okay?'':'진료일을 확인해 주세요. 실제 날짜를 YYYYMMDD 형식으로 입력해야 합니다.';
        error.hidden=okay;
      }
      for(const element of document.querySelectorAll('[data-coverage-state]'))paintState(element);
      refreshLinks();
    }
    function refreshDay(){
      clearTimeout(midnightTimer);
      const now=new Date(),next=today(now),changed=next!==implicit;
      implicit=next;
      if(changed)paint();
      const day=24*60*60*1000;
      midnightTimer=setTimeout(refreshDay,day-(now.getTime()+9*60*60*1000)%day);
    }
    if(input){
      const onDateEdit=()=>{
        if(input.validity.badInput||input.value&&!valid(input.value.replaceAll('-',''))){
          invalidEdit=true;
          paint();
          return;
        }
        invalidEdit=false;
        selected=input.value?input.value.replaceAll('-',''):null;
        const url=new URL(location.href);
        if(selected===null)url.searchParams.delete('date');else url.searchParams.set('date',selected);
        history.replaceState(null,'',url);
        refreshDay();
        paint();
      };
      input.addEventListener('input',onDateEdit);
      input.addEventListener('change',onDateEdit);
      document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshDay()});
      refreshDay();
    }
    const onLink=event=>carry(event.target.closest?.('a[href]'));
    document.addEventListener('click',onLink,true);
    document.addEventListener('auxclick',onLink,true);
    paint();
    return {paintState,refreshLinks};
  }
  return {valid,today,iso,state,memberKey,forRecord,init};
})();
if(typeof module!=='undefined'&&module.exports)module.exports=CoverageDate;
const coverageDate=typeof document==='undefined'?null:CoverageDate.init();
