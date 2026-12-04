function loadOnOpen(details,body,label,load,draw){
  const status=el('div',undefined,'meta item-status');status.setAttribute('aria-live','polite');
  body.append(status);
  let state='idle';
  const run=async()=>{
    if(state==='busy'||state==='done')return;
    state='busy';status.textContent=`${label} 불러오는 중…`;
    let failure=`${label} 자료를 불러오지 못했습니다.`;
    const doc=await load().catch(error=>{
      if(error instanceof StaleBuild)failure+=' 사이트가 갱신되었습니다. 계속 실패하면 새로고침해 주세요.';
      return null;
    });
    if(!doc){
      state='failed';status.replaceChildren(retryNote(label,failure,run));
      return;
    }
    state='done';status.remove();draw(doc);
  };
  details.addEventListener('toggle',()=>{if(details.open)run()});
}
async function loadItem(item){
  const version=item.detail_version,url=`mfds/items/${item.item_seq}.json?v=${version}`;
  const check=file=>{
    if(!version||file.detail_version!==version)throw new StaleBuild('품목 상세 자료가 갱신되었습니다.');
    return file;
  };
  try{
    return await getJson(url).then(check);
  }catch(error){
    if(!(error instanceof StaleBuild))return null;
    return getJson(url,{cache:'reload'}).then(check,()=>{throw error});
  }
}
const revisionDate=revision=>revision.official_revision_date?`허가사항 변경일 ${revision.official_revision_date}`
  :`${revision.first_observed_at.slice(0,10)} ~ ${revision.last_observed_at.slice(0,10)} 확인`;
const eeText=text=>el('div',numberedLines(text),'ee');
function currentNode(revision){
  const box=el('div',undefined,'current'),head=el('h5',undefined,'revision');
  const date=revisionDate(revision),end=date.lastIndexOf(' ');
  const dateEnd=el('span',date.slice(end+1),'revision-date-end');
  dateEnd.append(badge('최신','latest'));
  head.append(`효능·효과 · ${date.slice(0,end)} `,dateEnd);
  box.append(head,eeText(revision.ee_text));
  return box;
}
function olderNode(count,sourceName,loadDoc){
  const older=el('details',undefined,'older'),heading=el('summary');
  heading.append(el('h5',`이전 효능·효과 ${count.toLocaleString()}건`));older.append(heading);
  loadOnOpen(older,older,'이전 효능·효과',loadDoc,doc=>{
    if(sourceName)older.append(el('p',`같은 효능·효과를 가진 ${sourceName}의 변경 이력입니다.`,'meta'));
    for(const revision of(doc.revisions||[]).slice(1)){
      const node=el('details',undefined,'rev'),summary=el('summary');
      summary.append(revisionDate(revision));
      if(sourceName)summary.append(el('span',`이력 출처 품목: ${sourceName}`,'meta history-source'));
      node.append(summary,eeText(revision.ee_text));older.append(node);
    }
  });
  return older;
}
function mfdsGroupNode(index,bucket){
  const{best,withdrawn}=groupRepresentative(index,bucket);
  let richest=best;
  for(const match of bucket)if(index.revisions[match[1]]>index.revisions[richest[1]])richest=match;
  const representative=materializeMfds(index,best[1],best[0]);
  const historyProduct=representative.revision_count>1?representative:materializeMfds(index,richest[1],richest[0]);
  const summary=el('summary'),title=el('h4',shortProductName(representative.item_name,representative.main_item_ingr));
  summary.append(title);
  const productInfo=[];
  if(representative.withdrawn)title.append(el('span',representative.withdrawn,'product-status'));
  const totalWithdrawn=withdrawn+Number(Boolean(representative.withdrawn));
  if(bucket.length>1)productInfo.push(`같은 효능·효과 품목 ${bucket.length.toLocaleString()}개`+(totalWithdrawn?` (허가 종료 ${totalWithdrawn.toLocaleString()}개 포함)`:''));
  if(productInfo.length)title.append(el('span',productInfo.join(' · '),'product-info'));
  const group=el('details',undefined,'product');
  group.append(summary);
  const permit=representative.permit_date?`허가 ${dateLabel(representative.permit_date)}`:'허가일 미상';
  const meta=el('p',[`대표 품목: ${representative.item_name}`,representative.entp_name,permit,representative.withdrawn].filter(Boolean).join(' · '),'meta group-meta');
  const source=el('a','식약처 원문');
  source.href=representative.source_url;source.target='_blank';source.rel='noopener';
  const sourceGroup=el('span',undefined,'group-source');
  sourceGroup.append(source);
  meta.append(' ',sourceGroup);
  const content=el('div',undefined,'product-content'),body=el('div');
  content.append(meta,body);group.append(content);
  loadOnOpen(group,body,'효능·효과',()=>loadItem(representative),doc=>{
    const revisions=doc.revisions||[];
    body.append(revisions.length?currentNode(revisions[0]):el('p','효능·효과 정보가 없습니다.','meta'));
    if(historyProduct.revision_count>1){
      const same=historyProduct===representative;
      body.append(olderNode(historyProduct.revision_count-1,same?'':historyProduct.item_name,
        same?()=>Promise.resolve(doc):()=>loadItem(historyProduct)));
    }
  });
  if(bucket.length>1){
    const heading=el('summary',`포함 품목 ${bucket.length.toLocaleString()}개`);
    content.append(lazyDetails(heading,members=>{
      const entries=el('ul');
      members.append(entries);
      paged(members,bucket.length,MFDS_GROUP_LIMIT,(i,frag)=>{
        const[tier,row]=bucket[i];
        const item=materializeMfds(index,row,tier);
        frag.append(el('li',item.item_name+(item.withdrawn?` · ${item.withdrawn}`:'')));
      },left=>`남은 묶음 품목 ${left}개 더 보기`,entries);
    },'group-members'));
  }
  return group;
}
function mfdsNode(index,matches){
  const section=el('section',undefined,'block mfds');section.id='sec-mfds';
  section.append(el('h2',`식약처 허가 품목 ${matches.length.toLocaleString()}개`));
  const units=[];
  for(const ingredient of indicationGroups(index,matches,productSuffixes))for(const bucket of ingredient.groups)units.push([ingredient.ingredient,bucket]);
  section.append(el('p',`검색된 ${matches.length.toLocaleString()}개 품목을 효능·효과가 같은 ${units.length.toLocaleString()}개 묶음으로 표시합니다. 급여 적용 여부는 공식 고시에서 확인하세요.`,'meta'));
  let heading=null;
  paged(section,units.length,MFDS_GROUP_LIMIT,(i,frag)=>{
    const[ingredient,bucket]=units[i];
    if(ingredient!==heading){heading=ingredient;frag.append(el('h3',ingredient))}
    frag.append(mfdsGroupNode(index,bucket));
  },left=>`남은 품목 묶음 ${left}개 더 보기`);
  return section;
}
