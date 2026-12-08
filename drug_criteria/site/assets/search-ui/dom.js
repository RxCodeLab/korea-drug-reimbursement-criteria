const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n};
const actionLabels=__ACTION_LABELS__;
const actionLabel=action=>actionLabels[action]??action;
const criterionRevisionDate=record=>[
  record.baseline_date&&!record.notice_url?`${dateLabel(record.baseline_date)} 기준 수록`:'',
  record.effective_date?`${dateLabel(record.effective_date)} 시행`:record.notice_deleted?`${dateLabel(record.notice_deleted)} 삭제`:record.date_note?'해당일 확인 불가':'시행일 미상',
].filter(Boolean).join(' · ');
const versionHeader=(record,separator=' · ')=>{
  const header=document.createDocumentFragment();
  header.append(el('span',criterionRevisionDate(record),'revision-date'),separator);
  const notice=criterionNoticeHeading(record);
  if(notice&&(!record.hira_url||record.series))header.append(el('span',notice,'revision-date'));
  return header;
};
const noticeLink=(seq,label='국가법령정보센터 원문')=>{const a=el('a',label);a.href=`https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=${encodeURIComponent(seq)}`;a.target='_blank';a.rel='noopener';return a};
const officialHiraCriteriaLink=()=>{
  const link=el('a','심평원 보험인정기준');
  link.href='https://www.hira.or.kr/rc/insu/insuadtcrtr/InsuAdtCrtrList.do?pgmid=HIRAA030069000410';
  link.target='_blank';link.rel='noopener';
  return link;
};
const officialDrugNoticeLink=()=>{
  const link=el('a','국가법령정보센터 약제 급여기준 고시');
  link.href='https://law.go.kr/LSW/admRulLsInfoP.do?admRulId=37382&efYd=0';
  link.target='_blank';link.rel='noopener';
  return link;
};
const badge=(text,kind)=>{const n=el('span',text,'badge');if(kind)n.dataset.kind=kind;return n};
const detailBuilders=new WeakMap();
function lazyDetails(summary,build,cls){
  const details=el('details',undefined,cls);details.append(summary);
  detailBuilders.set(details,()=>build(details));
  details.addEventListener('toggle',()=>{if(details.open)revealDetails(details)});
  return details;
}
function revealDetails(details){
  details.open=true;
  const build=detailBuilders.get(details);
  detailBuilders.delete(details);
  build?.();
}
const bodyText=record=>record.body+(record.truncated?TRUNCATED:'');
function paged(section,count,limit,drawOne,moreLabel,list=section,onProgress){
  const more=el('button',undefined,'more');more.type='button';
  let drawn=0;
  const draw=(moveFocus=false)=>{
    const end=Math.min(drawn+limit,count),frag=document.createDocumentFragment();
    let first;
    for(;drawn<end;drawn++){
      const item=drawOne(drawn,frag);
      first??=item||frag.firstElementChild;
    }
    list.insertBefore(frag,list===section?more:null);
    const left=count-drawn;
    onProgress?.(drawn,left);
    if(moveFocus&&first){
      if(first.tagName!=='SUMMARY')first.tabIndex=-1;
      first.focus();
    }
    more.hidden=!left;
    if(left)more.textContent=moreLabel(left.toLocaleString(),Math.min(left,limit).toLocaleString());
  };
  more.addEventListener('click',()=>draw(true));
  section.append(more);
  draw();
}
function placeSection(id,node,before){
  document.getElementById(id)?.remove();
  if(node)root.insertBefore(node,before?document.getElementById(before):null);
  renderStatus();
}
const queryTerms=()=>searchTerms(committedQuery);
const matching=(records,terms)=>(records||[]).filter(record=>terms.some(term=>record.searchFields.some(field=>field.includes(term))));
const getJson=(url,options)=>fetch(url,options).then(r=>{if(!r.ok)throw new Error(`HTTP ${r.status}`);return r.json()});
