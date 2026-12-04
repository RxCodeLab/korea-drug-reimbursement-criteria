const initialQuery=new URLSearchParams(location.search).get('q');
if(initialQuery!==null)q.value=initialQuery;
let committedQuery=q.value,composing=false;
const syncUrl=()=>{history.replaceState(null,'',queryTerms().length?`?q=${encodeURIComponent(committedQuery.trim())}`:location.pathname)};
let renderTimer=null;const scheduleRender=()=>{clearTimeout(renderTimer);renderTimer=setTimeout(render,150)};
const getJson=(url,options)=>fetch(url,options).then(r=>{if(!r.ok)throw new Error(`HTTP ${r.status}`);return r.json()});
