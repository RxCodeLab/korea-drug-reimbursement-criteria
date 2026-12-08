const hiraProductPin=document.querySelector('meta[name="search-products"]');
const hiraProductsSettled=()=>!hiraProductPin||['ready','failed'].includes(data.hiraProducts.state);
const hiraFiles=new Map();
function hiraFile(pin,reload){
  const key=pin.content;
  if(reload||!hiraFiles.has(key))remember(hiraFiles,key,loadPinned(pin,value=>value,reload),64);
  return hiraFiles.get(key);
}
async function hiraQuery(phrase,reload){
  const route=hiraProductRoute(phrase);
  if(!route)return null;
  const manifest=await hiraFile(hiraProductPin,reload);
  if(manifest?.version===1)return checkedProducts(manifest);
  if(manifest?.version!==2||!manifest.routes)throw Error('약가기준 품목 형식을 확인할 수 없습니다.');
  const read=(name,sha256)=>hiraFile({content:`search-products/${name}.json`,dataset:{sha256}},reload);
  const digest=manifest.routes[route];
  if(!digest)return null;
  const shard=await read(route,digest);
  if(route.startsWith('codes/'))return checkedProducts({version:1,aliases:{},names:{},...shard});
  const [key]=productQuery(phrase);
  if(!Object.hasOwn(shard.queries,key))return null;
  const [canonical,base,group,codes]=shard.queries[key];
  const data=group?await read(`groups/${group}`,group):{rows:[],links:{},criteria:{}};
  const wanted=new Set(codes);
  return checkedProducts({version:1,aliases:{[key]:canonical,[base]:canonical},names:{[base]:codes},
    rows:[...data.rows,...shard.rows.filter(row=>wanted.has(row[0]))],
    links:{...data.links,...shard.links},criteria:{...data.criteria,...shard.criteria}});
}
async function loadHiraProducts(reload=false){
  if(!hiraProductPin||!view||['loading','ready'].includes(data.hiraProducts.state))return;
  const current=view;
  data.hiraProducts.state='loading';
  renderStatus();
  try{
    const index=await hiraQuery(current.query,reload);
    if(current!==view)return;
    data.hiraProducts={state:'ready',value:index};
  }catch(error){
    if(current!==view)return;
    data.hiraProducts.state='failed';
    console.error(error);
  }
  showHiraProducts();
  showTargets(view);
  const mfdsTerms=mfdsSearchTerms([view.query]);
  if(mfdsTerms.length&&view.products.terms&&view.products.terms!==mfdsTerms.join(' '))showProducts(view,mfdsTerms);
  if(data.documents.state==='ready'&&view.documentTerms!==effectiveSearchTerms([view.query]).join(' '))refreshDocuments();
  updateCriteria();
}
function hiraProductRow(row,index){
  const [code,name,manufacturer,,coverage,price,effective,prescription,unit]=row;
  const card=el('li',undefined,'hira-product-row');
  card.append(el('h4',name));
  const displayPrice=/^[0-9]+$/.test(price)?Number(price).toLocaleString('ko-KR'):price;
  const amount=price?`${displayPrice}원${unit?` / ${unit}`:''}`:'자료 없음';
  const applied=/^[0-9]{8}$/.test(effective)?dateLabel(effective):effective;
  const facts=[`보험코드 ${code}`,`급여구분 ${coverage||'자료 없음'}`,
    `상한금액 ${amount}${applied?` (적용일 ${applied})`:''}`];
  if(prescription)facts.push(`전문/일반 ${prescription}`);
  if(manufacturer)facts.push(`업체 ${manufacturer}`);
  card.append(el('p',facts.join(' · '),'meta'));
  const target=index.links[code]?.[0];
  const criterion=target&&index.criteria[target];
  if(criterion&&/^criteria\/[a-zA-Z0-9%._~-]+\.html$/.test(criterion[1])){
    const a=el('a',criterion[0]);a.href=criterion[1];
    const line=el('p','급여기준 ');line.append(a);card.append(line);
  }
  return card;
}
function hiraIngredientCard([ingredient,rows],index){
  const card=el('article',undefined,'hira-product');
  const label=rows[0][9]||(ingredient.includes(':')&&ingredient.split(':')[1])||`주성분코드 ${rows[0][3]||ingredient}`;
  card.append(el('h3',rows.length===1?rows[0][1]:label));
  card.append(el('p',`약가기준 품목 ${rows.length.toLocaleString()}개`,'meta'));
  const previewList=el('ul');
  for(const row of rows.slice(0,3))previewList.append(hiraProductRow(row,index));
  card.append(previewList);
  if(rows.length>3){
    const summary=el('summary',`나머지 ${(rows.length-3).toLocaleString()}개 품목 보기`);
    card.append(lazyDetails(summary,details=>{
      const remainder=el('ul');
      for(const row of rows.slice(3))remainder.append(hiraProductRow(row,index));
      details.append(remainder);
    }));
  }
  return card;
}
function showHiraProducts(){
  const index=data.hiraProducts.value;
  view.hiraRows=hiraProductResults(index,view.query);
  if(!view.hiraRows.length)return;
  const groups=hiraProductGroups(view.hiraRows);
  const section=el('section',undefined,'block');section.id='sec-hira-products';
  const heading=el('h2',`약가기준 품목 ${view.hiraRows.length.toLocaleString()}개`);heading.tabIndex=-1;
  section.append(heading,hiraIngredientCard(groups[0],index));
  view.hiraSection=section;
  if(groups.length>1){
    const remaining=el('section',undefined,'block');
    remaining.append(el('h2','다른 주성분·제형 품목'));
    for(const group of groups.slice(1))remaining.append(hiraIngredientCard(group,index));
    view.hiraRemaining=remaining;
  }
}
function placeHiraProducts(){
  const section=view.hiraSection;
  if(!section)return;
  const remaining=view.hiraRemaining;
  const visible=matchesFilters(productFacets);
  section.hidden=!visible;
  if(remaining)remaining.hidden=!visible;
  const codes=new Set(view.hiraRows.flatMap(row=>[row[0].toLowerCase(),row[3].toLowerCase()]));
  const shape=queryShape(view.query,data.hiraProducts.value.aliases,codes);
  const leads=!view.criteria.length||productsFirst(shape,view.criteria.some(items=>items.tier==='exact_code'));
  const criteria=document.getElementById('sec-criteria');
  const after= document.getElementById('sec-mfds')||document.getElementById('sec-docs')||null;
  const place=(node,before)=>{
    if(node!==before&&(node.parentElement!==root||node.nextElementSibling!==before))
      root.insertBefore(node,before||null);
  };
  if(remaining)place(remaining,after);
  const top=document.getElementById('sec-targets');
  place(section,leads||!criteria?(top?top.nextElementSibling:root.firstElementChild):remaining||after);
}
