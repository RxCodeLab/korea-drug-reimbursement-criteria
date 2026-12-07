const lookupPin=document.querySelector('meta[name="search-lookup"]');
const hostedCandidates=new Map();
function criterionRecordsOf(key){
  return (data.criteria.byKey.get(key)||[]).filter(record=>matchesFilters(criterionFacets(record)));
}
function criteriaCandidates(terms){
  const candidates=lookupCandidates(data.lookup.value,terms);
  const hosted=hostedCandidates.get(terms.join(' '))||[];
  return {...candidates,semantic:[...candidates.semantic,...hosted]};
}
function receiveHostedCandidates(query,keys){
  if(!view||view.query!==query||!Array.isArray(keys))return false;
  hostedCandidates.clear();
  hostedCandidates.set(query,keys.filter(key=>typeof key==='string'));
  updateCriteria();
  return true;
}
const lookupSettled=()=>!lookupPin||['ready','failed'].includes(data.lookup.state);
let lookupTimeout=15000;
class LookupMismatch extends Error{}
async function fetchLookup(cache){
  const controller=new AbortController();
  let timer;
  const expired=new Promise((_,reject)=>{timer=setTimeout(()=>{
    controller.abort();
    reject(new Error('유사 기준 자료 응답 시간이 초과되었습니다.'));
  },lookupTimeout)});
  const read=async()=>{
    const options={signal:controller.signal};
    if(cache)options.cache=cache;
    const response=await fetch(`${lookupPin.content}?v=${lookupPin.dataset.sha256}`,options);
    if(!response.ok)throw new Error(`HTTP ${response.status}`);
    const bytes=await response.arrayBuffer();
    const hash=await crypto.subtle.digest('SHA-256',bytes);
    const hex=Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
    if(hex!==lookupPin.dataset.sha256)throw new LookupMismatch('유사 기준 자료의 버전이 다릅니다.');
    return checkedLookup(JSON.parse(new TextDecoder().decode(bytes)));
  };
  try{
    return await Promise.race([read(),expired]);
  }finally{
    clearTimeout(timer);
  }
}
async function loadLookup(reload=false){
  if(!lookupPin||['loading','ready'].includes(data.lookup.state))return;
  data.lookup.state='loading';
  if(view)renderStatus();
  try{
    try{
      data.lookup.value=await fetchLookup(reload?'reload':undefined);
    }catch(error){
      if(reload||!(error instanceof LookupMismatch))throw error;
      data.lookup.value=await fetchLookup('reload');
    }
    data.lookup.state='ready';
  }catch(error){
    data.lookup.state='failed';
    console.error(error);
  }
  if(!view)return;
  if(data.lookup.state==='ready'&&data.criteria.state==='ready')updateCriteria();
  else renderStatus();
}
