function showProducts(current,terms){
  if(view!==current)return;
  current.products={state:'loading'};
  renderStatus();
  productsFor(terms).then(result=>{
    if(view!==current)return;
    current.products={state:'ready',...result};
    placeSection('sec-mfds',result.matches.length?mfdsNode(result.index,result.matches):null,'sec-docs');
  },error=>{
    if(view!==current)return;
    current.products={state:error instanceof StaleBuild?'stale':'failed'};
    placeSection('sec-mfds',null);console.error(error);
  });
}
