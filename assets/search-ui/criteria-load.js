function updateCriteria(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  view.criteria=groupCriteria(matching(data.criteria.rows,terms),terms);
  document.getElementById('sec-criteria')?.remove();
  if(view.criteria.length)root.prepend(criteriaNode(view.criteria));
  renderStatus();
}
function loadCriteria(){
  data.criteria.state='loading';
  if(view)renderStatus();else setStatus();
  return getJson('search-index.json').then(raw=>{
    const rows=raw.map(searchableCriterion),latest=new Map(),revisionsOf=new Map();
    for(const record of rows){
      const current=latest.get(record.key);if(!current||byNewest(record,current)<0)latest.set(record.key,record);
      revisionsOf.set(record.key,(revisionsOf.get(record.key)||0)+1);
    }
    data.criteria={rows,latest,revisionsOf,revisions:rows.length,state:'ready'};
    catalogStats.textContent=`개정 이력 ${rows.length.toLocaleString()}건 수록`;
  }).catch(error=>{data.criteria.state='failed';console.error(error)}).then(updateCriteria);
}
