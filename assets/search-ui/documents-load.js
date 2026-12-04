function ensureDocuments(){
  if(!view||data.criteria.state==='loading'||data.documents.state!=='idle'||data.mfds.state==='loading')return;
  data.documents.state='loading';
  renderStatus();
  getJson('documents-index.json',{priority:'low'}).then(raw=>{
    data.documents={rows:raw.map(searchableCriterion),state:'ready'};refreshDocuments();
  })
    .catch(e=>{data.documents={rows:null,state:'failed'};refreshDocuments();console.error(e)});
}
