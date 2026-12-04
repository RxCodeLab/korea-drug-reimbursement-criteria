function refreshDocuments(){
  const terms=queryTerms();
  if(!view||view.query!==terms.join(' ')){render();return}
  view.documents=matching(data.documents.rows,terms);
  view.documentsSection=documentsNode(view.documents);
  placeSection('sec-docs',view.documentsSection);
}
