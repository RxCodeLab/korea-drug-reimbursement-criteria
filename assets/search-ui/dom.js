const {MFDS_GROUP_LIMIT,CRITERIA_LIMIT,TRUNCATED,dateLabel,searchableCriterion,distinctClassHeader,byNewest,groupsBy,groupCriteria,buildMfdsIndex,matchMfds,materializeMfds,indicationGroups,productTerms,productResults,searchTerms,groupRepresentative,shortProductName,numberedLines,ingredientLabel}=SearchCore;
const q=document.querySelector('#q'),bar=document.querySelector('.bar'),counts=document.querySelector('#result-counts'),status=document.querySelector('#status'),root=document.querySelector('#results'),intro=document.querySelector('#intro');
const recovery=document.querySelector('#search-recovery'),sectionRecovery=document.querySelector('#section-recovery'),catalogStats=document.querySelector('#catalog-stats');
const barInput=q.parentElement,searchGuidance=document.querySelector('#search-guidance');
function updateScrollMargin(){
  const height=bar.getBoundingClientRect().height||barInput.getBoundingClientRect().height;
  document.body.style.setProperty('--search-scroll-margin',`${height+12}px`);
}
const stickyObserver=new ResizeObserver(updateScrollMargin);
stickyObserver.observe(bar,{box:'border-box'});
stickyObserver.observe(barInput,{box:'border-box'});
updateScrollMargin();
const pageTitle=document.title;
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n};
const actionLabels=__ACTION_LABELS__;
const actionLabel=action=>actionLabels[action]??action;
const roleRanks=__ROLE_RANKS__;
const productSuffixes=__PRODUCT_SUFFIXES__;
const roleRank=role=>roleRanks[role]??Object.keys(roleRanks).length;
const versionHeader=(record,separator=' · ')=>{
  const header=document.createDocumentFragment();
  header.append(el('span',`${dateLabel(record.effective_date)} 시행`,'revision-date'),separator,
    el('span',`${record.hira_url?' · 관련 ':''}고시 제${record.notice_number}호`,'revision-date'));
  return header;
};
const noticeLink=(seq,label='국가법령정보센터 원문')=>{const a=el('a',label);a.href=`https://www.law.go.kr/LSW/admRulLsInfoP.do?admRulSeq=${encodeURIComponent(seq)}`;a.target='_blank';a.rel='noopener';return a};
const badge=(text,kind)=>{const n=el('span',text,'badge');if(kind)n.dataset.kind=kind;return n};
const byRole=(a,b)=>roleRank(a.role)-roleRank(b.role)||a.ordinal-b.ordinal;
function groupDocuments(records){return groupsBy(records,'sequence').map(items=>items.sort(byRole)).sort((a,b)=>byNewest(a[0],b[0]))}
function lazyDetails(summary,build,cls){
  const details=el('details',undefined,cls);details.append(summary);
  let built=false;
  details.addEventListener('toggle',()=>{if(!details.open||built)return;built=true;build(details)});
  return details;
}
const bodyText=record=>record.body+(record.truncated?TRUNCATED:'');
