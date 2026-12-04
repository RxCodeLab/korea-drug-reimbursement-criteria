function render(){
  const terms=queryTerms();
  if(view&&view.query===terms.join(' ')){
    if(view.products.state==='failed')showProducts(view,productTerms(terms));
    return;
  }
  root.replaceChildren();intro.hidden=terms.length>0;view=null;
  const layout=terms.length?'has-results':'';
  if(document.body.className!==layout){
    if(terms.length)sectionRecovery.parentElement.after(searchGuidance);
    else intro.before(searchGuidance);
    document.body.className=layout;
  }
  document.title=terms.length?`${committedQuery.trim()} - ${pageTitle}`:pageTitle;
  if(!terms.length){
    setStatus();
    return;
  }
  const products=productTerms(terms);
  const productState=products.length?'loading':terms.some(term=>Array.from(term).length<2)?'short':'none';
  view={query:terms.join(' '),criteria:groupCriteria(matching(data.criteria.rows,terms),terms),
        products:{state:productState},documents:matching(data.documents.rows,terms)};
  if(view.criteria.length)root.append(criteriaNode(view.criteria));
  view.documentsSection=documentsNode(view.documents);
  if(view.documentsSection)root.append(view.documentsSection);
  if(products.length)showProducts(view,products);
  else renderStatus();
  ensureDocuments();
}
function placeSection(id,node,before){
  document.getElementById(id)?.remove();
  if(node)root.insertBefore(node,before?document.getElementById(before):null);
  renderStatus();
}
