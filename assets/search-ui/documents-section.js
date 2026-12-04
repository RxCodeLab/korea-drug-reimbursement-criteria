function documentsNode(documents){
  if(!documents.length)return null;
  const heading=el('summary'),related=lazyDetails(heading,details=>appendDocuments(groupDocuments(documents),details),'block related');
  const title=el('h2',`관련 고시문 및 첨부자료 ${documents.length.toLocaleString()}건`);
  title.append(' ',el('span','펼치기','show-body'),el('span','접기','hide-body'));
  heading.append(title);
  related.id='sec-docs';
  return related;
}
