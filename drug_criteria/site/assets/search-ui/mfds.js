const productSuffixes=__PRODUCT_SUFFIXES__;
const PRODUCT_NOTES={short:'식약처 허가 품목은 검색어를 두 글자 이상 입력하세요.',loading:'식약처 허가 품목 검색 자료를 불러오는 중…'};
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
  if(details.open)run();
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
function eeText(text){
  const formatted=numberedLines(text),starts=[];
  for(const match of formatted.matchAll(/^[ \t]*(\d{1,2})\.[ \t]+/gm)){
    if(Number(match[1])===starts.length+1)starts.push(match.index);
  }
  if(starts.length<2)return el('div',formatted,'ee');
  const body=el('div',undefined,'ee');
  body.append(formatted.slice(0,starts[0]));
  starts.forEach((start,i)=>body.append(el('span',formatted.slice(start,starts[i+1]),'ee-section')));
  return body;
}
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
function mfdsGroupNode(index,bucket,productId){
  const{best,withdrawn}=groupRepresentative(index,bucket);
  const representative=materializeMfds(index,best[1],best[0]);
  const summary=el('summary'),title=el('h4');
  title.append(el('span',shortProductName(representative.item_name,representative.main_item_ingr)));
  summary.append(title);
  if(representative.withdrawn)title.append(el('span',representative.withdrawn,'product-status'));
  const totalWithdrawn=withdrawn+Number(Boolean(representative.withdrawn));
  if(bucket.length>1)summary.append(el('span',`같은 효능·효과 품목 ${bucket.length.toLocaleString()}개`+
    (totalWithdrawn?` (허가 종료 ${totalWithdrawn.toLocaleString()}개 포함)`:''),'product-info'));
  const details=lazyDetails(summary,group=>appendMfdsGroupBody(group,index,bucket,representative),'product');
  if(productId)details.id=productId;
  return details;
}
function appendMfdsGroupBody(group,index,bucket,representative){
  const permit=representative.permit_date?`허가 ${dateLabel(representative.permit_date)}`:'허가일 미상';
  const meta=el('p',[`대표 품목: ${representative.item_name}`,representative.entp_name,permit,representative.withdrawn].filter(Boolean).join(' · '),'meta group-meta');
  const source=el('a',bucket.length>1
    ?`대표 품목 ${shortProductName(representative.item_name,representative.main_item_ingr)} 식약처 원문`
    :'식약처 원문');
  source.href=representative.source_url;source.target='_blank';source.rel='noopener';
  const sourceGroup=el('span',undefined,'group-source');
  sourceGroup.append(source);
  meta.append(' ',sourceGroup);
  const content=el('div',undefined,'product-content'),body=el('div');
  content.append(meta,body);group.append(content);
  loadOnOpen(group,body,'효능·효과',()=>loadItem(representative),doc=>{
    const revisions=doc.revisions||[];
    body.append(revisions.length?currentNode(revisions[0]):el('p','효능·효과 정보가 없습니다.','meta'));
    const richest=bucket.reduce((best,match)=>index.revisions[match[1]]>index.revisions[best[1]]?match:best,bucket[0]);
    const historyProduct=representative.revision_count>1?representative:materializeMfds(index,richest[1],richest[0]);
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
}
function ingredientNode(ingredient,count){
  const group=el('details',undefined,'ingredient-group'),summary=el('summary',undefined,'ingredient-summary');
  const heading=el('h3',undefined,'ingredient-label'),name=el('span',undefined,'ingredient-name');
  ingredient.split(' + ').forEach((part,i)=>{
    if(i)name.append(' ',el('wbr'));
    name.append(el('span',(i?'+\u00a0':'')+part));
  });
  heading.append(name,el('span',`${count.toLocaleString()}개`,'ingredient-count'));
  const list=el('div',undefined,'ingredient-products');
  summary.append(heading);group.append(summary,list);
  return {group,list};
}
function appendIngredientList(section,index,ingredients,productTargets){
  const list=el('div',undefined,'ingredient-list');
  const units=ingredients.flatMap(({ingredient,groups})=>{
    const count=groups.reduce((total,bucket)=>total+bucket.length,0);
    return groups.map((bucket,i)=>({ingredient,count,bucket,remaining:groups.length-i-1}));
  });
  const progress=el('p',undefined,'meta mfds-progress');
  const footer=units.length>MFDS_GROUP_LIMIT?el('p',undefined,'meta mfds-progress mfds-progress-footer'):null;
  if(footer)footer.setAttribute('role','status');
  section.append(el('p',`성분 조합 ${ingredients.length.toLocaleString()}개 · 조합을 펼치면 효능·효과가 같은 품목끼리 표시됩니다.`,'meta'),progress,list);
  if(footer)section.append(footer);
  let current,name,partial;
  paged(section,units.length,MFDS_GROUP_LIMIT,(i,frag)=>{
    const {ingredient,count,bucket}=units[i];
    const isNew=ingredient!==name;
    if(isNew){
      name=ingredient;
      current=ingredientNode(ingredient,count);
      frag.append(current.group);
    }
    const id=productTargets?`mfds-product-${index.seqs[bucket[0][1]]}`:'';
    const product=mfdsGroupNode(index,bucket,id);
    current.list.append(product);
    if(productTargets)for(const [,row] of bucket)productTargets.set(row,{id,shared:bucket.length>1});
    return !isNew&&current.group.open?product.firstElementChild:current.group.firstElementChild;
  },(_,next)=>`효능·효과 묶음 ${next}개 더 보기`,list,(drawn,left)=>{
    progress.textContent=`효능·효과 묶음 ${drawn.toLocaleString()} / ${units.length.toLocaleString()}개 표시`+
      (left?` · ${left.toLocaleString()}개 남음`:'');
    if(footer)footer.textContent=progress.textContent;
    partial?.remove();
    const remaining=units[drawn-1].remaining;
    if(remaining){
      partial=el('span',`효능·효과 묶음 ${remaining.toLocaleString()}개 추가 가능`,'ingredient-pending');
      current.group.firstElementChild.append(partial);
    }
  });
}
const MATCHED_PRODUCT_LIMIT=8,MATCHED_FAMILY_LIMIT=16;
const productNameOrder=new Intl.Collator('ko',{numeric:true});
function mfdsNode(index,matches,query){
  const section=el('section',undefined,'block mfds');section.id='sec-mfds';
  section.append(el('h2',`식약처 허가 품목 ${matches.length.toLocaleString()}개`));
  const baseRows=baseProductRows(index,matches,query);
  const ingredients=indicationGroups(index,matches,productSuffixes,baseRows);
  const {best:[tier,row]}=groupRepresentative(index,ingredients[0].groups[0]);
  const ingredientId=index.ingr.ids[row],englishId=index.ingrEng.ids[row];
  const ingredientQuery=index.ingrLow[ingredientId].includes(query)||index.ingrEngLow[englishId].includes(query);
  const isFamily=matches.length<=MATCHED_FAMILY_LIMIT&&matches.every(([tier])=>tier<2);
  const nameMatches=(matches.length<=MATCHED_PRODUCT_LIMIT||isFamily)&&tier<3&&!ingredientQuery
    ?matches.filter(([tier])=>tier<3):[];
  const baseOnly=!nameMatches.length&&baseRows.size>0;
  const notice=el('p',undefined,'meta mfds-notice');
  section.append(notice);
  const productTargets=nameMatches.length||baseOnly?new Map():null;
  appendIngredientList(section,index,ingredients,productTargets);
  let productName='',productSummaryCount=0;
  if(productTargets){
    const products=el('section',undefined,'matched-products'),entries=el('ul');
    products.id='mfds-product';
    products.append(el('h3',baseOnly?'검색어와 가까운 품목과 허가 상태':'검색된 품목과 허가 상태'),entries);
    const expandedFamily=nameMatches.length>MATCHED_PRODUCT_LIMIT;
    const primaryBrand=expandedFamily&&!baseRows.size?nameMatches.reduce((shortest,[,row])=>
      index.brands[row].length<shortest.length?index.brands[row]:shortest,index.brands[nameMatches[0][1]]):null;
    const otherEntries=el('ul');
    const compare=([aTier,a],[bTier,b])=>Number(baseRows.has(b))-Number(baseRows.has(a))||
      aTier-bTier||productNameOrder.compare(index.names[a],index.names[b]);
    const ordered=baseOnly
      ?matches.filter(([,row])=>baseRows.has(row)&&productTargets.has(row)).sort(compare).slice(0,MATCHED_FAMILY_LIMIT)
      :nameMatches.sort(compare);
    for(const [tier,row] of ordered){
      const item=materializeMfds(index,row,tier),entry=el('li');
      const name=shortProductName(item.item_name,item.main_item_ingr);
      const {id,shared}=productTargets.get(row);
      const label=shared?'공통 효능·효과 보기':'효능·효과 보기';
      const link=jump(label,id);
      link.setAttribute('aria-label',`${name} ${label}`);
      entry.append(el('span',name,'matched-product-name'),
        el('span',item.withdrawn||(item.permit_date?`허가 ${dateLabel(item.permit_date)}`:'허가일 미상'),'product-status'),link);
      const primary=baseRows.size?baseRows.has(row):item.brand===primaryBrand;
      (expandedFamily&&!primary?otherEntries:entries).append(entry);
      productName||=name;
    }
    if(otherEntries.childElementCount){
      const other=el('details',undefined,'matched-products-other');
      other.append(el('summary',`다른 일치 품목 ${otherEntries.childElementCount.toLocaleString()}개 보기`),otherEntries);
      products.append(other);
    }
    notice.after(products);
    productSummaryCount=ordered.length;
  }
  return {section,notice,productName,productSummaryCount};
}
function updateMfdsNotice(){
  const notice=view.products.notice;
  if(!notice)return;
  const criterion=view.criteria.length===1?view.criteria[0][0]:null;
  if(criterion?.sequence&&!criterion.hira_url){
    notice.replaceChildren('급여 적용 여부 확인 ',noticeLink(criterion.sequence,'보건복지부 급여기준 고시 원문'));
  }else if(view.criteria.length){
    notice.replaceChildren('급여 적용 여부는 급여기준의 공식 고시에서 확인하세요. ',jump('급여기준으로 이동','sec-criteria'));
  }else{
    if(!Object.keys(activeFilters).length&&data.criteria.state==='ready'&&!document.getElementById('sec-criteria')){root.append(criteriaNode([]));orderSections();}
    notice.replaceChildren('급여 적용 여부 확인 ',officialDrugNoticeLink());
  }
  placeHiraProducts();
}
function mfdsSearchTerms(terms){
  const aliases=data.hiraProducts.value?.aliases||{};
  return productTerms(terms.map(term=>queryShape(term,aliases)==='product'?productQueryKey(term,aliases):term));
}
function showProducts(current,terms){
  if(view!==current)return;
  const request={state:'loading',terms:terms.join(' ')};
  current.products=request;
  renderStatus();
  productsFor(terms).then(result=>{
    if(view!==current||current.products!==request)return;
    const {section,notice,productName,productSummaryCount}=result.matches.length?mfdsNode(result.index,result.matches,current.query):{};
    current.products={state:'ready',terms:request.terms,...result,notice,productName,productSummaryCount};
    placeSection('sec-mfds',section);
    updateMfdsNotice();
  },error=>{
    if(view!==current||current.products!==request)return;
    current.products={state:error instanceof StaleBuild?'stale':'failed'};
    placeSection('sec-mfds',null);console.error(error);
  });
}
const mfdsBuild=__MFDS_BUILD__;
class StaleBuild extends Error{}
const checkBuild=file=>{if(file.build!==mfdsBuild)throw new StaleBuild(`product data build ${file.build}`);return file};
const MFDS_FILE_CACHE=200,PRODUCT_QUERY_CACHE=8;
const remember=(cache,key,value,limit)=>{cache.set(key,value);if(cache.size>limit)cache.delete(cache.keys().next().value);value.catch(()=>{if(cache.get(key)===value)cache.delete(key)})};
function loadMfds(path){
  if(!mfdsFiles.has(path))remember(mfdsFiles,path,getJson(`mfds/${path}?v=${mfdsBuild}`).then(checkBuild),MFDS_FILE_CACHE);
  return mfdsFiles.get(path);
}
function fullIndex(){
  if(!data.mfds.promise){
    data.mfds.state='loading';
    data.mfds.promise=getJson(`mfds/search-index.json?v=${mfdsBuild}`).then(checkBuild).then(raw=>{
      data.mfds={full:buildMfdsIndex(raw),promise:data.mfds.promise,state:'ready'};ensureDocuments();return data.mfds.full;
    }).catch(error=>{data.mfds={full:null,promise:null,state:'failed'};ensureDocuments();throw error});
  }
  return data.mfds.promise;
}
function productsFor(terms){
  if(data.mfds.full)return Promise.resolve({index:data.mfds.full,matches:matchMfds(data.mfds.full,terms)});
  const key=terms.join(' ');
  if(!productQueries.has(key))remember(productQueries,key,productResults(terms,loadMfds,fullIndex),PRODUCT_QUERY_CACHE);
  return productQueries.get(key);
}
