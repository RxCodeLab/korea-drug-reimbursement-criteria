function appendDocuments(groups,container){
  for(const items of groups){
    const section=el('section',undefined,'notice'),head=el('h3',undefined,'revision');
    head.append(versionHeader(items[0],''));
    const source=el('p',undefined,'meta revision-source');
    source.append(noticeLink(items[0].sequence));
    section.append(head,source);
    for(const record of items){
      const summary=el('summary'),title=el('h4');
      title.append(record.title,' ',badge(actionLabel(record.role),'role'));
      summary.append(title);
      section.append(lazyDetails(summary,details=>{
        details.append(noticeBody(record,false).body);
        if(record.annex_path){
          const link=el('a','고시 원문 표 보기');link.href=record.annex_path;details.append(link);
        }
      },'rev'));
    }
    container.append(section);
  }
}
