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
    const runs=member.intervals||[],within=([first,last])=>first<=value&&(!last||value<last);
    const horizon=member.proof.reduce((latest,item)=>item.checked_through>latest?item.checked_through:latest,'');
    if((runs.length||member.kind==='deletion')&&horizon&&horizon<value)return '해당일 확인 불가';
    if(member.kind==='snapshot')return member.proof.some(item=>item.checked_through===value)
      ?'시행 중':'해당일 확인 불가';
    if(member.kind==='deletion')return horizon&&start&&within([start,end],value)&&
      (!member.unverified_from||value<member.unverified_from)?'종료':'해당일 확인 불가';
    if(runs.length){
      if(!runs.filter(span=>span.length===2).some(within)){
        if(runs.filter(span=>span.length>2).some(within))return '종료';
        return value<runs.map(span=>span[0]).sort()[0]?(member.earlier_unknown?'해당일 확인 불가':'시행 전'):'해당일 확인 불가';
      }
      return member.conflicts?.some(([first,last])=>first<=value&&(!last||value<last))?'이력 상충':
        member.unverified_from&&member.unverified_from<=value?'해당일 확인 불가':
        member.proof.some(item=>value<=item.checked_through)?'시행 중':'해당일 확인 불가';
    }
    if(end&&end<=value)return '종료';
    if(member.kind!=='operative'||!start)return '해당일 확인 불가';
    if(value<start)return member.earlier_unknown||value<(member.known_from||'')?'해당일 확인 불가':'시행 전';
    if(member.conflicts?.some(([first,last])=>first<=value&&(!last||value<last)))return '이력 상충';
    if(member.unverified_from&&member.unverified_from<=value)return '해당일 확인 불가';
    return member.proof.some(item=>value<=item.checked_through)?'시행 중':'해당일 확인 불가';
  }
  function proven(member,value){
    if(state(member,value)!=='해당일 확인 불가')return null;
    const checks=member.proof.map(item=>item.checked_through).filter(Boolean).sort();
    if(!checks.length||checks.at(-1)>=value||member.unverified_from&&member.unverified_from<=value)return null;
    const day=checks.at(-1);
    if(member.conflicts?.some(([first,last])=>first<=value&&(!last||value<last)))return null;
    const last=state(member,day);
    return last==='시행 중'||last==='종료'?{state:last,date:day}:null;
  }
  function label(member,value){
    const last=proven(member,value);
    return last?`${iso(last.date)}까지 ${last.state} 확인`:state(member,value);
  }
  function noticeMember(record){
    if(record.series!=='hira_onc')return null;
    const proof=record.notice_checked_through?[{checked_through:record.notice_checked_through}]:[];
    if(record.notice_deleted&&!record.effective_date)return {
      kind:'deletion',valid_from:record.notice_deleted,proof
    };
    if(!proof.length||!record.effective_date)return null;
    return {kind:'operative',valid_from:record.effective_date,valid_to:record.valid_to,
      earlier_unknown:Boolean(record.notice_earlier_unknown),intervals:record.notice_intervals,proof};
  }
  function noticeAt(steps,value){
    if(!valid(value)||!steps?.length)return null;
    const ordered=[...steps].sort((a,b)=>a.effective_date.localeCompare(b.effective_date));
    return ordered.filter(step=>step.effective_date<=value).at(-1)||ordered[0];
  }
  function paintNotice(element,value){
    const scope=element.closest?.('[data-notice-scope]'),steps=JSON.parse(element.dataset.steps||'[]');
    if(!scope||!steps.length)return;
    const step=noticeAt(steps,value),label=element.dataset.noticeLabel||'공고';
    const url=step&&/^https:\/\/www\.hira\.or\.kr\/[^\s"<>\\]*$/.test(step.url)?step.url:'';
    for(const target of scope.querySelectorAll('[data-notice-role]')){
      if(!('original' in target.dataset)){
        target.dataset.original=target.textContent;
        if(target.hasAttribute('href'))target.dataset.originalHref=target.getAttribute('href');
      }
      const role=target.dataset.noticeRole;
      if(!step||role==='link'&&!url){
        target.textContent=target.dataset.original;
        if('originalHref' in target.dataset)target.setAttribute('href',target.dataset.originalHref);
      }else if(role==='date')target.textContent=`${iso(step.effective_date)} ${step.kind==='삭제'?'삭제':'시행'}`;
      else if(role==='notice')target.textContent=`${label} 제${step.notice}호`;
      else if(role==='link'){target.textContent=`${label} 제${step.notice}호 원문 (심평원 게시판)`;target.setAttribute('href',url);}
    }
  }
  function memberKey(item,revision,ordinal){return JSON.stringify([item,revision,ordinal??null])}
  function forRecord(record,members){
    const revision=record.series==='mohw_benefit'?record.sequence.split(':').at(-1):record.sequence;
    return members.get(memberKey(record.key,revision,record.coverage_ordinal))??members.get(memberKey(record.key,revision));
  }
  function init(){
    const input=document.getElementById('care-date'),initial=new URLSearchParams(location.search);
    const initialDate=initial.get('date');
    let selected=valid(initialDate)?initialDate:null;
    let implicit=today(),invalidEdit=initialDate!==null&&!selected,midnightTimer,previous=selected;
    let addressValue=invalidEdit?initialDate.slice(0,20):null;
    const control=document.getElementById('care-date-control');
    const collected=control?.dataset?.collected??'';
    const fallback=()=>valid(collected)&&collected<implicit?collected:implicit;
    const current=()=>invalidEdit?'':selected??fallback();
    const toggle=document.getElementById('care-date-toggle');
    const editor=document.getElementById('care-date-editor');
    const done=document.getElementById('care-date-done');
    const cancel=document.getElementById('care-date-cancel');
    const error=document.getElementById('care-date-error');
    const inForceOnly=document.getElementById('in-force-only');
    const stale=document.getElementById('care-date-stale'),todayUse=document.getElementById('care-date-today');
    const unchecked=document.getElementById('care-date-unchecked');
    const originalHrefs=new WeakMap(),listeners=[];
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
      for(const key of ['area','type','cancer','line','in_force']){
        if(params.has(key)&&!url.searchParams.has(key))url.searchParams.set(key,params.get(key));
      }
      anchor.href=url.href;
    }
    function paintState(element){
      const {kind,start,end,unverified,checked,conflicts,knownFrom,points,intervals,earlierUnknown}=element.dataset;
      const member={kind,valid_from:start,valid_to:end,unverified_from:unverified,known_from:knownFrom,earlier_unknown:earlierUnknown==='true',
                        conflicts:JSON.parse(conflicts||'[]'),intervals:JSON.parse(intervals||'[]'),proof:(points||checked||'').split(',').filter(Boolean).map(checked_through=>({checked_through}))};
      const text=state(member,current());
      const last=text==='해당일 확인 불가'?proven(member,current()):null;
      element.textContent=last?`${iso(last.date)}까지 ${last.state} 확인`:text;
      element.dataset.status=text;
      element.dataset.provenState=last?.state||'';
      element.dataset.provenDate=last?.date||'';
      element.hidden=!text;
      element.dataset.active=String(text==='시행 중');
      paintNotice(element,current());
      paintCurrent(element,text==='시행 중'||last?.state==='시행 중');
    }
    function paintCurrent(element,running){
      const note=element.closest?.('[data-current-scope]')?.querySelector?.('[data-notice-current]');
      if(!note)return;
      const show=running&&!element.dataset.end&&Boolean(element.dataset.checked);
      note.hidden=!show;
      note.dataset.eligible=show?'true':'';
      note.dataset.checked=show?element.dataset.checked:'';
      note.dataset.dated=show&&!String(element.textContent||'').includes(iso(element.dataset.checked))?'true':'';
      note.textContent=show?' · 기준 그대로':'';
      if(!currentQueued){currentQueued=true;Promise.resolve().then(placeCurrentLead);}
    }
    let currentQueued=false;
    function placeCurrentLead(){
      currentQueued=false;
      const notes=[...(document.querySelectorAll?.('[data-notice-current]')||[])].filter(note=>note.dataset.eligible==='true');
      let lead=document.getElementById?.('notice-current-lead');
      if(!notes.length){if(lead)lead.hidden=true;return;}
      if(!lead){lead=document.createElement('p');lead.id='notice-current-lead';lead.className='meta notice-current-lead';}
      const checked=notes.map(note=>note.dataset.checked).sort()[0];
      const dated=notes[0].dataset.dated==='true';
      lead.textContent=`아래 기준의 고시가 법제처에 '현행이 아닙니다'로 나와도, 기준은 ${dated?`${iso(checked)} 확인까지 `:''}바뀌지 않았습니다.`;
      const scope=notes[0].closest('[data-current-scope]');
      const anchor=scope.closest('ul,ol')||scope.closest('article')||scope;
      if(anchor.previousElementSibling!==lead)anchor.before(lead);
      lead.hidden=false;
    }
    function refreshLinks(){
      for(const anchor of document.querySelectorAll('[data-coverage-link]'))carry(anchor);
    }
    function paint(syncInput=true){
      const value=current(),okay=valid(value);
      if(input){
        if(okay&&syncInput)input.value=iso(value);
        if(okay)input.removeAttribute('aria-invalid');else input.setAttribute('aria-invalid','true');
        const shown=selected??fallback();
        toggle.textContent=`진료일 ${iso(shown)}${shown===implicit?'(오늘)':''} · 바꾸기`;
        const message=okay?'':(addressValue!==null?`주소에 지정된 진료일 "${addressValue}"은(는) 실제 날짜가 아닙니다. `:'입력한 진료일은 실제 날짜가 아닙니다. ')+'달력에서 날짜를 선택하거나 입력란에 표시된 순서대로 다시 입력해 주세요.';
        if(error.textContent!==message)error.textContent=message;
        done.disabled=!okay;
      }
      const behind=okay&&valid(collected)&&collected<implicit,onCollected=behind&&selected===null;
      if(stale)stale.hidden=!(onCollected||behind&&value===implicit);
      if(unchecked)unchecked.textContent=`오늘(${iso(implicit)})은 아직 확인 전`;
      if(todayUse)todayUse.hidden=!onCollected;
      for(const element of document.querySelectorAll('[data-coverage-state]'))paintState(element);
      refreshLinks();
      for(const listener of listeners)listener(value);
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
      function writeDate(){
        const url=new URL(location.href);
        if(url.searchParams.get('date')===selected)return;
        if(selected===null)url.searchParams.delete('date');else url.searchParams.set('date',selected);
        history.replaceState(null,'',url);
      }
      function showEditor(open){
        editor.hidden=!open;
        toggle.hidden=open;
        toggle.setAttribute('aria-expanded',String(open));
      }
      function finish(revert){
        if(revert){
          selected=previous;
          invalidEdit=false;
          addressValue=null;
          writeDate();
          refreshDay();
          paint();
        }
        showEditor(false);
        toggle.focus();
      }
      const onDateEdit=()=>{
        addressValue=null;
        const value=input.value.replaceAll('-','');
        if(input.validity.badInput||value&&!valid(value)){
          invalidEdit=true;
          paint();
          return;
        }
        invalidEdit=false;
        selected=value||null;
        writeDate();
        refreshDay();
        paint(false);
      };
      input.addEventListener('input',onDateEdit);
      input.addEventListener('change',onDateEdit);
      toggle.addEventListener('click',()=>{
        previous=selected;
        input.value=iso(selected??fallback());
        showEditor(true);
        input.focus();
      });
      done.addEventListener('click',()=>finish(false));
      todayUse?.addEventListener('click',()=>{
        input.value=iso(implicit);
        onDateEdit();
        (editor.hidden?toggle:input).focus();
      });
      cancel.addEventListener('click',()=>finish(true));
      editor.addEventListener('keydown',event=>{
        if(event.key!=='Escape'||event.defaultPrevented)return;
        event.preventDefault();
        finish(true);
      });
      if(invalidEdit)showEditor(true);
      control.hidden=false;
      document.addEventListener('visibilitychange',()=>{if(!document.hidden)refreshDay()});
      refreshDay();
    }
    if(inForceOnly){
      inForceOnly.checked=initial.get('in_force')==='1';
      inForceOnly.addEventListener('change',()=>{
        const url=new URL(location.href);
        if(inForceOnly.checked)url.searchParams.set('in_force','1');else url.searchParams.delete('in_force');
        history.replaceState(null,'',url);
        paint(false);
      });
    }
    const onLink=event=>carry(event.target.closest?.('a[href]'));
    document.addEventListener('click',onLink,true);
    document.addEventListener('auxclick',onLink,true);
    paint();
    return {paintState,refreshLinks,carry,current,inForceOnly:()=>Boolean(inForceOnly?.checked),
      onChange:listener=>{listeners.push(listener);listener(current())}};
  }
  return {valid,today,iso,state,proven,label,noticeMember,noticeAt,memberKey,forRecord,init};
})();
if(typeof module!=='undefined'&&module.exports)module.exports=CoverageDate;
const coverageDate=typeof document==='undefined'?null:CoverageDate.init();
