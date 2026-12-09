const targetPin=document.querySelector('meta[name="search-targets"]');
const targetData={index:null,shards:new Map()};
const TARGET_LINK='이 대상의 급여·가격·관련 근거 보기 →';
async function verifiedJson(path,digest){
  const response=await fetch(`${path}?v=${digest}`);
  if(!response.ok)throw new Error(`HTTP ${response.status}`);
  const bytes=await response.arrayBuffer();
  const hash=await crypto.subtle.digest('SHA-256',bytes);
  const hex=Array.from(new Uint8Array(hash),byte=>byte.toString(16).padStart(2,'0')).join('');
  if(hex!==digest)throw new Error('약제 대상 자료의 버전이 다릅니다.');
  return JSON.parse(new TextDecoder().decode(bytes));
}
function targetSection(matches){
  const section=el('section',undefined,'block');section.id='sec-targets';
  section.append(el('h2','약제 대상'));
  const list=el('ul',undefined,'target-matches');
  for(const match of matches){
    const item=el('li');
    item.append(el('strong',match.label),' ',el('span',`${match.level} · ${match.reason}`,'meta'),' ');
    const anchor=el('a',TARGET_LINK);anchor.href=match.path;anchor.dataset.coverageLink='';
    item.append(anchor);
    list.append(item);
  }
  section.append(list);
  return section;
}
async function productTargets(index,current,shard){
  const [[,rows]]=hiraProductGroups(current.hiraRows);
  const found=new Map();
  for(const row of rows.slice(0,24)){
    const code=row[0].toLowerCase(),key=targetShard(code);
    const values=key&&await shard(key);
    for(const [,,id] of values?.[code]||[]){
      if(!found.has(id)&&index.targets[id]){
        const [path,label,level]=index.targets[id];
        found.set(id,{id,path,label,level,reason:`품목 일치: ${row[1].split('_(')[0]}`});
      }
    }
    if(found.size)break;
  }
  return [...found.values()];
}
async function showTargets(current){
  if(!targetPin)return;
  try{
    if(!targetData.index)targetData.index=await loadPinned(targetPin,value=>{
      if(value?.version!==1||!value.targets||!value.names||!value.shards)throw new Error('약제 대상 색인 형식이 올바르지 않습니다.');
      return value;
    });
    const index=targetData.index,code=codeKey(current.query),prefix=code&&targetShard(code),shards={};
    const shard=async key=>{
      if(!index.shards[key])return null;
      if(!targetData.shards.has(key))targetData.shards.set(key,await verifiedJson(`targets/codes/${key}.json`,index.shards[key]));
      return targetData.shards.get(key);
    };
    if(prefix&&index.shards[prefix])shards[prefix]=await shard(prefix);
    if(current!==view)return;
    let matches=targetMatches(index,shards,current.query);
    if(!matches.length&&!code&&current.hiraRows?.length)matches=await productTargets(index,current,shard);
    if(current!==view)return;
    document.getElementById('sec-targets')?.remove();
    if(!matches.length)return;
    root.prepend(targetSection(matches));
    orderSections();
    coverageDates?.refreshLinks();
  }catch(error){
    console.error(error);
  }
}
