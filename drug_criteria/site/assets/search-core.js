// Pure search logic, shared by the page and tests/search-core.test.js. Must not touch the DOM.
const SearchCore=(()=>{
const MFDS_DETAIL_URL='https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=';
const dateLabel=date=>date?`${date.slice(0,4)}-${date.slice(4,6)}-${date.slice(6)}`:'';
const criterionNoticeHeading=record=>record.series&&!record.notice_number?'':`${record.notice_label||'고시'} 제${record.notice_number}호`;
const byNewest=(a,b)=>b.effective_date.localeCompare(a.effective_date)||b.sequence.localeCompare(a.sequence);
const baseName=name=>name.replace(/[(].*$/,'');
const brandName=name=>baseName(name).replace(/[0-9][0-9./]*(밀리그램|밀리그람|그램|그람|밀리리터|리터|마이크로그램|mg|㎎|㎍|ml|㎖|g|iu|%|만단위|단위).*$/i,'').trim().toLowerCase();
const normalizeSearchText=text=>text.toLowerCase().replace(/\s+/g,' ').trim();
const compactName=text=>String(text).normalize('NFKC').toLowerCase().replace(/\s+/g,'');
const koreanPhrase=text=>/^[가-힣 ]+$/.test(text);
const phraseIn=(field,phrase)=>field.includes(phrase)||(koreanPhrase(phrase)&&compactName(field).includes(compactName(phrase)));
const noticeCode=/^(?:(?:고시|공고)\s*)?제?\s*((?:19|20)[0-9]{2}-[0-9]{1,4})\s*호?$/;
const codeShape=/^(?:[0-9]{9}|[A-Z][0-9]{8}|[0-9]{8}[A-Z]|[0-9]{4}[0-9A-Z]{2}[A-Z]{3}|[A-Z][0-9]{4,5}|[가나다라마바사아자차카타파하거너더러머버서어저처고노도로모보소오조초][0-9]{2,4}(?:[가-힣][0-9]{1,2}|-[0-9]{1,3})?|[A-Z][0-9]{2}(?:\.[0-9]{1,3})?|[A-Z][0-9]{7}|[0-9]{6})$/;
const latinFeeCode=/^[A-Z]{2}[0-9]{3,4}$/;
const koreanProcedure=/^([가나다라마바사아자차카타파하거너더러머버서어저처고노도로모보소오조초])[ \t]*(?:-[ \t]*)?(\d{2,4}(?:[가-힣]\d{1,2}|-\d{1,3})?)$/;
function codeKey(phrase){
  const text=phrase.normalize('NFKC').replace(/[‐‑‒–−]/g,'-').trim();
  const procedure=text.match(koreanProcedure);
  if(procedure)return procedure[1]+procedure[2];
  const upper=text.toUpperCase();
  return text.match(noticeCode)?.[1]||((codeShape.test(upper)||latinFeeCode.test(upper))?text.toLowerCase():'');
}
const productFormEnd=/(?:장용코팅정|필름코팅정|구강붕해정|서방정|서방캡슐|연질캡슐|프리필드주|주사액|주사제|캡슐|시럽|과립|점안액|흡입액|주|정)$/;
const dosePattern=/(?<![\d./])([0-9]+(?:\.[0-9]+)?(?:\s*\/\s*[0-9]+(?:\.[0-9]+)?)*)\s*(마이크로그램|밀리그램|밀리그람|그램|그람|mcg|μg|µg|ug|mg|g|단위|iu|%)(?![a-z가-힣])/g;
const doseVector=/(?<![\d./])([0-9]+(?:\.[0-9]+)?(?:\s*\/\s*[0-9]+(?:\.[0-9]+)?)+)$/;
const doseUnits={마이크로그램:['mg',.001],mcg:['mg',.001],μg:['mg',.001],ug:['mg',.001],밀리그램:['mg',1],밀리그람:['mg',1],
  그램:['mg',1000],그람:['mg',1000],g:['mg',1000],단위:['iu',1]};
function productDose(match){
  const [unit,factor]=doseUnits[match[2]]||[match[2],1];
  return unit+':'+match[1].split('/').map(value=>Math.round(Number(value)*factor*1e9)/1e9).join('/');
}
function productQuery(phrase){
  const text=phrase.normalize('NFKC').toLowerCase().trim();
  const match=[...text.matchAll(dosePattern)].find(entry=>entry.index+entry[0].length===text.length);
  if(match&&/[a-z가-힣]/.test(text.slice(0,match.index)))return [compactName(text.slice(0,match.index)),productDose(match)];
  const vector=text.match(doseVector);
  if(vector&&/[a-z가-힣]/.test(text.slice(0,vector.index)))return [compactName(text.slice(0,vector.index)),':'+vector[1].split('/').map(Number).join('/')];
  return [compactName(text),''];
}
function productDoseMatches(name,wanted){
  if(!wanted)return false;
  const [label,pack='']=name.normalize('NFKC').toLowerCase().split('_(',2);
  const match=label.split('(',1)[0].matchAll(dosePattern).next().value||pack.matchAll(dosePattern).next().value;
  return !!match&&(wanted.startsWith(':')?':'+match[1].split('/').map(Number).join('/')===wanted:productDose(match)===wanted);
}
function productQueryKey(phrase,names){
  const [key]=productQuery(phrase),base=key.replace(productFormEnd,'');
  return own(names,key)&&own(names,base)&&names[base]===names[key]?base:key;
}
function queryShape(phrase,names={},productCodes=new Set(),citations={}){
  const code=codeKey(phrase);
  if(code&&(productCodes.has(code)||own(citations,code)))return 'code';
  return own(names,productQuery(phrase)[0])?'product':'general';
}
function criteriaPhrase(phrase,aliases,lookup){
  const [key]=productQuery(phrase);
  if(own(aliases,key)&&aliases[key])return aliases[key];
  if(lookup&&koreanPhrase(phrase)&&(own(lookup.terms,key)||own(lookup.title_terms,key)))return key;
  return phrase;
}
function brandQuery(index,phrase){
  if(!index)return null;
  const key=productQueryKey(phrase,index.aliases);
  const codes=new Set(own(index.names,key)?index.names[key]:[]);
  const rows=index.rows.filter(row=>codes.has(row[0]));
  if(!rows.length)return null;
  const current=rows.filter(row=>row[4]!=='삭제');
  return [key.replace(productFormEnd,''),new Set((current.length?current:rows).map(row=>row[11]).filter(Boolean))];
}
function titleNamesBrand(title,brand){
  const clauses=title.matchAll(/\(\s*품명\s*[:∶]?\s*([^)]*)\)/g);
  for(const clause of clauses)for(const name of clause[1].split(/[,，;]|\s+(?:및|등)(?![가-힣])/)){
    if(name.trim()&&productQuery(name)[0].replace(productFormEnd,'')===brand)return true;
  }
  return false;
}
function criterionMatchesBrand(record,[brand,classes]){
  return classes.has(record.series==='hira_onc'?'421':record.class_no)||titleNamesBrand(record.title,brand);
}
const productsFirst=(shape,exactCriterion)=>shape==='product'||(shape==='code'&&!exactCriterion);
function hiraProductRoute(phrase){
  const code=codeKey(phrase);
  if(code)return /^[a-z0-9]{9}$/.test(code)?`codes/${code.slice(0,3)}`:'';
  const [a='\0',b='\0']=Array.from(productQuery(phrase)[0]);
  return a==='\0'?'':`names/${(a.codePointAt(0)*65599+b.codePointAt(0))%512}`;
}
function hiraProductGroups(rows){
  const groups=new Map();
  for(const row of rows){
    const ingredient=row[10]||row[9]||row[3]||row[0];
    if(!groups.has(ingredient))groups.set(ingredient,[]);
    groups.get(ingredient).push(row);
  }
  return [...groups];
}
function checkedProducts(index){
  if(index?.version!==1||!Array.isArray(index.rows)||['aliases','names','links','criteria'].some(field=>!isPlainObject(index[field])))
    throw new Error('약가기준 품목 형식을 확인할 수 없습니다.');
  return index;
}
function hiraProductResults(index,phrase){
  if(!index)return [];
  const key=productQueryKey(phrase,index.aliases);
  const [requested,wanted]=productQuery(phrase);
  const shape=queryShape(phrase,index.aliases,new Set(index.rows.flatMap(row=>[row[0].toLowerCase(),row[3].toLowerCase()])));
  if(shape==='general')return [];
  const canonical=own(index.aliases,key)?index.aliases[key]:'',named=new Set(own(index.names,key)?index.names[key]:[]);
  const matches=index.rows.filter(row=>shape==='code'?[row[0].toLowerCase(),row[3].toLowerCase()].includes(codeKey(phrase)):
    named.has(row[0])||(canonical&&canonical===row[9]));
  const exact=row=>named.has(row[0])&&productDoseMatches(row[1],wanted)&&productQuery(row[1].split('_(',1)[0].split('(',1)[0])[0]===requested;
  return matches.sort((a,b)=>Number(exact(b))-Number(exact(a))||Number(a[4]==='삭제')-Number(b[4]==='삭제')||Number(!named.has(a[0]))-Number(!named.has(b[0]))||
    Number(!productDoseMatches(a[1],wanted))-Number(!productDoseMatches(b[1],wanted))||
    Number(!compactName(a[1]).startsWith(key))-Number(!compactName(b[1]).startsWith(key))||a[0].localeCompare(b[0]));
}
const classDisplayText=record=>typeof record.classDisplay==='string'?record.classDisplay:'';
const searchableCriterion=record=>{
  const classDisplay=classDisplayText(record);
  const member=record.coverageMember;
  const effective=member?.valid_from&&member.kind!=='snapshot'?member.valid_from:record.effective_date;
  const searchFields=[
    record.title,record.body,record.class_header||'',dateLabel(effective),
    effective,criterionNoticeHeading(record),record.aliases||'',record.series_label||'',
    record.baseline_date||'',dateLabel(record.baseline_date),classDisplay,
  ].map(normalizeSearchText);
  return {...record,classDisplay,searchFields,nameFields:[searchFields[0],searchFields[6]]};
};
const distinctClassHeader=record=>{const header=record.class_header.replace(/^\[[^\]]+\]\s*/,'').replace(/\s+/g,''),title=record.title.replace(/\s+/g,'');return header&&!header.startsWith(title)&&!title.startsWith(header)};
const TRUNCATED='\n\n[검색 색인에는 본문 일부만 표시됩니다. 전체 내용은 DB에서 확인하세요.]';
// Results drawn per '더 보기' page; common one-letter terms match hundreds of criteria and thousands of products.
const MFDS_GROUP_LIMIT=200,CRITERIA_LIMIT=50;
// Product search works on two-character fragments (build_site.write_mfds_shards). GRAM_BUCKETS must equal
// build_site.MFDS_GRAM_BUCKETS. Past FULL_INDEX_BLOCKS candidate blocks the full index is the cheaper download.
const GRAM_BUCKETS=256,FULL_INDEX_BLOCKS=80,MIN_PRODUCT_TERM=2;
function groupsBy(records,field){const groups=new Map();for(const record of records){if(!groups.has(record[field]))groups.set(record[field],[]);groups.get(record[field]).push(record)}return[...groups.values()]}
const PARAGRAPH_NUMBER=/[（(]?[0-9]{1,2}[.)．）] *|[①-⑳] */;
const SUBSECTION_NUMBER=/[가나다라마바사아자차카타파하][.)．）] */;
const SCOPE_HEADING=new RegExp(
  `^(?:${PARAGRAPH_NUMBER.source})?(?:약(?:효분류|제)의? +(?:적용 +)?범위|적용 +범위)`+
  '(?=$|[ :：.．○●◦•·–—-])[ :：.．]*'
);
const SCOPE_OPENING=/^(?:[○●◦•·–—-] *)*가[.)．）] *(?:항암요법제 사용 관련 *)?/;
const SCOPE_END=new RegExp(` +(?:(?:${PARAGRAPH_NUMBER.source})(?=[가-힣])|(?:${SUBSECTION_NUMBER.source}))`);
const SCOPE_STATEMENT=new RegExp(
  `^(?:${PARAGRAPH_NUMBER.source})?[^.!?:：]*?환자에게[,， ]*투여하는 +`+
  '([가-힣]+(?: [가-힣]+)*?제)(?:은|는)[ ,，:：]*허가사항 범위'
);
function withoutScopeParentheses(text){
  const parts=[];
  let depth=0,start=0;
  for(const token of text.matchAll(/[（(][0-9]{1,2}[)）]|[()（）]/g)){
    if(token[0]==='('||token[0]==='（'){
      if(depth===0)parts.push(text.slice(start,token.index),',');
      depth++;
    }else if((token[0]===')'||token[0]==='）')&&depth){
      depth--;
      start=token.index+token[0].length;
    }
  }
  if(depth===0)parts.push(text.slice(start));
  return parts.join('');
}
function scopeClassNames(text){
  const opening=text.replace(SCOPE_OPENING,'');
  const section=withoutScopeParentheses(opening).split(SCOPE_END,1)[0];
  const names=[];
  for(const segment of section.replace(/^[○●◦• ]+/,'').split(/[○●◦•]/)){
    const part=segment.trim();
    const entries=[...part.matchAll(/(?:^|[ ,，;；/、.．])\[?([0-9]{3})\]? *(?=[가-힣])/g)];
    if(!entries.length||entries[0].index!==0)break;
    for(const [index,entry] of entries.entries()){
      const start=entry.index+entry[0].length,end=entries[index+1]?.index??part.length;
      const name=part.slice(start,end).split(/[(（,，;；/、.．:：]/,1)[0].trim();
      if(name)names.push(name);
    }
  }
  return names;
}
const criterionRank=(record,terms)=>{
  const title=normalizeSearchText(record.title),aliases=normalizeSearchText(record.aliases||'');
  if(terms.some(term=>phraseIn(title,term)||phraseIn(aliases,term)))return 3;
  const className=normalizeSearchText(record.class_header||'').replace(/^\[\d+\] */,'');
  const classDisplay=normalizeSearchText(classDisplayText(record));
  if(terms.some(term=>className.includes(term)||classDisplay.includes(term)))return 2;
  if(className.startsWith('[일반원칙]')){
    const text=normalizeSearchText(record.body||'');
    const heading=text.match(SCOPE_HEADING);
    if(heading){
      const names=scopeClassNames(text.slice(heading[0].length));
      return names.some(name=>terms.some(term=>name.includes(term)))?2:0;
    }
    const statement=text.match(SCOPE_STATEMENT);
    if(statement&&terms.some(term=>statement[1].includes(term)))return 1;
  }
  return 0;
};
const MATCH_TIERS=['exact_code','exact_title_alias','whole_phrase','related','semantic'];
const TIER_LABELS={semantic:'유사 기준'};
const SIMILAR_NOTE='입력한 문구가 그대로 들어 있지 않지만 관련 있을 수 있는 기준입니다.';
const LOOKUP_LIMIT=10,LOOKUP_VERSION=3,LOOKUP_ORDER=['score','date','target'];
const aliasNames=record=>String(record.aliases||'').split(/[\n,]/).map(normalizeSearchText).filter(Boolean);
const exactTitleOrAlias=(record,terms)=>[normalizeSearchText(record.title),...aliasNames(record)].some(name=>
  terms.some(term=>name===term||(koreanPhrase(term)&&compactName(name)===compactName(term))));
const lookupWords=text=>String(text).normalize('NFKC').toLowerCase().match(/[a-z][가-힣]+|[가-힣]+|[a-z0-9]+/g)||[];
const isIndexList=(value,size)=>Array.isArray(value)&&value.every(index=>Number.isInteger(index)&&index>=0&&index<size);
const isPlainObject=value=>value!==null&&typeof value==='object'&&!Array.isArray(value);
const positiveCounts=(value,names)=>isPlainObject(value)&&Object.keys(value).length===names.length&&
  names.every(name=>Number.isInteger(value[name])&&value[name]>0);
const isStrings=value=>Array.isArray(value)&&value.every(part=>typeof part==='string'&&part.length>0);
const validForms=forms=>isPlainObject(forms)&&Object.values(forms).every(rule=>isPlainObject(rule)&&
  Object.keys(rule).sort().join()==='brand_suffix,query,title'&&isStrings(rule.query)&&rule.query.length>0&&
  isStrings(rule.title)&&isStrings(rule.brand_suffix));
function validScoring(scoring){
  if(!isPlainObject(scoring)||Object.keys(scoring).sort().join()!=='aliases,classes,forms,order,terms')return false;
  const terms=scoring.terms,counted=['expand_length','offset','scale','words'];
  const classes=scoring.classes;
  return positiveCounts(scoring.aliases,['exact','prefix','prefix_length','scale','targets'])&&validForms(scoring.forms)&&
    isPlainObject(classes)&&Object.keys(classes).sort().join()==='ignored,particles,words'&&
    ['ignored','particles','words'].every(name=>isStrings(classes[name]))&&
    Array.isArray(scoring.order)&&scoring.order.join()===LOOKUP_ORDER.join()&&
    isPlainObject(terms)&&Object.keys(terms).sort().join()==='bigrams,coverage,expand_length,offset,scale,words'&&
    typeof terms.bigrams==='boolean'&&positiveCounts(Object.fromEntries(counted.map(name=>[name,terms[name]])),counted)&&
    Array.isArray(terms.coverage)&&terms.coverage.length===2&&terms.coverage.every(part=>Number.isInteger(part)&&part>0);
}
function unpackTerms(rows){
  const terms=Object.create(null);
  let previous='';
  for(const row of rows){
    const letters=Array.from(previous);
    if(!Array.isArray(row)||row.length!==4||!Number.isInteger(row[0])||
      row[0]<0||row[0]>letters.length||typeof row[1]!=='string'||!row[1])
      throw new Error('유사 기준 자료 형식을 확인할 수 없습니다.');
    const [prefix,suffix,weight,targets]=row;
    const term=letters.slice(0,prefix).join('')+suffix;
    if(own(terms,term))throw new Error('유사 기준 자료 형식을 확인할 수 없습니다.');
    terms[term]=[weight,targets];
    previous=term;
  }
  return terms;
}
function checkedLookup(lookup){
  if(!isPlainObject(lookup)||lookup.version!==LOOKUP_VERSION||!Array.isArray(lookup.targets))throw new Error('유사 기준 자료 형식을 확인할 수 없습니다.');
  if(Array.isArray(lookup.terms))lookup={...lookup,terms:unpackTerms(lookup.terms)};
  const size=lookup.targets.length;
  const valid=lookup.targets.every(target=>Array.isArray(target)&&target.length===2&&typeof target[0]==='string'&&typeof target[1]==='string'&&/^(\d{8})?$/.test(target[1]))&&
    typeof lookup.index_sha256==='string'&&/^[0-9a-f]{64}$/.test(lookup.index_sha256)&&validScoring(lookup.scoring)&&
    ['codes','relations','aliases'].every(name=>isPlainObject(lookup[name])&&Object.values(lookup[name]).every(list=>isIndexList(list,size)))&&
    ['terms','title_terms'].every(name=>isPlainObject(lookup[name])&&Object.values(lookup[name]).every(entry=>Array.isArray(entry)&&entry.length===2&&
      Number.isInteger(entry[0])&&entry[0]>0&&isIndexList(entry[1],size)))&&
    isPlainObject(lookup.forms)&&Object.keys(lookup.forms).every(name=>own(lookup.scoring.forms,name))&&
    Object.values(lookup.forms).every(list=>isIndexList(list,size))&&isIndexList(lookup.formless,size)&&isStrings(lookup.generic);
  if(!valid)throw new Error('유사 기준 자료 형식을 확인할 수 없습니다.');
  return lookup;
}
const own=(object,key)=>Object.prototype.hasOwnProperty.call(object,key);
const compareScores=(a,b)=>{
  for(let i=0;i<a.length;i++)if(a[i]!==b[i])return b[i]-a[i];
  return 0;
};
function rankedScores(lookup,scores){
  return [...scores].sort((a,b)=>compareScores(a[1],b[1])||lookup.targets[b[0]][1].localeCompare(lookup.targets[a[0]][1])||a[0]-b[0]);
}
function aliasScores(lookup,words){
  const rule=lookup.scoring.aliases,scores=new Map();
  const prefixes=words.filter(word=>/^[가-힣]+$/.test(word)&&word.length>=rule.prefix_length);
  for(const [alias,targets] of Object.entries(lookup.aliases)){
    if(!targets.length||targets.length>rule.targets)continue;
    const parts=alias.split(' ');
    const exact=words.some((_,i)=>parts.every((part,j)=>words[i+j]===part));
    const prefix=!exact&&parts.length===1&&prefixes.some(word=>parts[0].startsWith(word));
    if(!exact&&!prefix)continue;
    const score=Math.floor(rule[exact?'exact':'prefix']*rule.scale/targets.length);
    for(const target of targets)if(!scores.has(target)||scores.get(target)[0]<score)scores.set(target,[score]);
  }
  return rankedScores(lookup,scores);
}
const formBases=(scoring,word)=>new Set([word,...scoring.classes.particles
  .filter(particle=>word.endsWith(particle)&&word.length>particle.length).map(particle=>word.slice(0,-particle.length))]);
function queryForms(scoring,words){
  const forms=new Set(),formWords=new Set();
  for(const word of words){
    const bases=formBases(scoring,word);
    for(const [name,rule] of Object.entries(scoring.forms))
      if(rule.query.some(base=>bases.has(base))){forms.add(name);formWords.add(word)}
  }
  return [forms,formWords];
}
function classStem(scoring,word){
  const rule=scoring.classes,names=new Set([...rule.words,...rule.ignored]);
  if(names.has(word))return word;
  for(const particle of rule.particles)
    if(word.endsWith(particle)&&names.has(word.slice(0,-particle.length)))return word.slice(0,-particle.length);
  return word;
}
const classWord=(scoring,word)=>scoring.classes.words.includes(word);
function expandedTerms(lookup,word){
  if(!/[가-힣]/.test(word)||word.length<lookup.scoring.terms.expand_length)return [];
  if(lookup.generic.some(generic=>generic.includes(word)))return null;
  return Object.keys(lookup.terms).filter(term=>!term.includes(' ')&&term.includes(word)).sort();
}
function termScores(lookup,allWords){
  const rule=lookup.scoring.terms,terms=lookup.terms;
  const [forms,formWords]=queryForms(lookup.scoring,allWords);
  const ignored=new Set(lookup.scoring.classes.ignored);
  const words=allWords.filter(word=>!formWords.has(word)).map(word=>classStem(lookup.scoring,word)).filter(word=>!ignored.has(word));
  const unique=[...new Set(words)];
  const bigrams=rule.bigrams?words.slice(1).map((word,i)=>words[i]+' '+word):[];
  const scores=new Map(),evidence=new Map(),required=[];
  let total=0;
  for(const key of new Set([...unique,...bigrams])){
    let sources;
    if(own(terms,key))sources=[key];
    else if(key.includes(' ')||own(lookup.title_terms,key))continue;
    else{
      sources=expandedTerms(lookup,key);
      if(sources&&!sources.length&&classWord(lookup.scoring,key))return [];
      if(!sources||!sources.length)continue;
    }
    const best=new Map();
    for(const source of sources){
      const [weight,posting]=terms[source];
      for(const [position,target] of posting.entries())
        best.set(target,Math.max(best.get(target)||0,Math.floor(weight*rule.scale/(rule.offset+position))));
    }
    for(const [target,score] of best)scores.set(target,(scores.get(target)||0)+score);
    if(!key.includes(' ')){
      const weight=Math.min(...sources.map(source=>terms[source][0]));
      total+=weight;
      for(const target of best.keys())evidence.set(target,(evidence.get(target)||0)+weight);
      if(classWord(lookup.scoring,key))required.push(new Set(best.keys()));
    }
  }
  const [needed,of]=rule.coverage,passing=new Map();
  for(const [target,score] of scores)
    if(total&&(evidence.get(target)||0)*of>=total*needed&&required.every(shown=>shown.has(target)))passing.set(target,score);
  for(const word of unique){
    if(!own(lookup.title_terms,word))continue;
    const [weight,targets]=lookup.title_terms[word];
    for(const target of targets)if(passing.has(target))passing.set(target,passing.get(target)+Math.floor(weight*rule.scale/rule.offset));
  }
  const shown=new Map([...passing.keys()].map(target=>[target,new Set()]));
  for(const [name,targets] of Object.entries(lookup.forms))for(const target of targets)if(shown.has(target))shown.get(target).add(name);
  const ranked=[],formless=new Set(lookup.formless);
  for(const [target,score] of passing){
    const matching=[...shown.get(target)].some(name=>forms.has(name));
    if(!forms.size||matching||formless.has(target))ranked.push([target,[matching?1:0,score]]);
  }
  return rankedScores(lookup,ranked);
}
function criterionCodePostings(rows){
  const postings=new Map();
  for(const row of rows)for(const code of row.cited_codes||[]){
    if(!postings.has(code))postings.set(code,new Set());
    postings.get(code).add(row.key);
  }
  return postings;
}
function lookupCandidates(lookup,terms,postings){
  const code=codeKey(terms[0]||'')||terms[0];
  const posted=postings?.get(code)||[];
  if(!lookup||!terms.length)return {codes:[...posted].sort(),relations:[],semantic:[]};
  const phrase=terms[0],words=lookupWords(phrase).slice(0,lookup.scoring.terms.words),key=index=>lookup.targets[index][0];
  const exact=(name,query)=>own(lookup[name],query)?lookup[name][query].map(key):[];
  const ranked=[...aliasScores(lookup,words),...termScores(lookup,words)].map(([target])=>key(target));
  return {codes:[...new Set([...posted,...exact('codes',code)])].sort(),
    relations:exact('relations',phrase),semantic:[...new Set(ranked)]};
}
function groupCriteria(records,terms=[],candidates={codes:[],relations:[],semantic:[]},recordsOf=()=>[],brand=null){
  const groups=new Map(groupsBy(records,'key').map(items=>[items[0].key,items.sort(byNewest)]));
  const direct=new Set(groups.keys()),codes=new Set(candidates.codes);
  const tierOf=(key,items)=>{
    if(codes.has(key))return 'exact_code';
    if(!direct.has(key))return 'related';
    const exact=brand?criterionMatchesBrand(items[0],brand):items.some(record=>exactTitleOrAlias(record,terms));
    return exact?'exact_title_alias':'whole_phrase';
  };
  for(const key of [...candidates.codes,...candidates.relations]){
    if(groups.has(key))continue;
    const items=recordsOf(key);
    if(items.length)groups.set(key,[...items].sort(byNewest));
  }
  const ranks=new Map();
  for(const [key,items] of groups){
    items.tier=tierOf(key,items);
    ranks.set(items,items.tier==='whole_phrase'?items.reduce((rank,record)=>Math.max(rank,criterionRank(record,terms)),0):0);
  }
  const ordered=[...groups.values()].sort((a,b)=>MATCH_TIERS.indexOf(a.tier)-MATCH_TIERS.indexOf(b.tier)||
    ranks.get(b)-ranks.get(a)||byNewest(a[0],b[0]));
  const similar=[];
  for(const key of candidates.semantic){
    if(similar.length>=LOOKUP_LIMIT)break;
    if(groups.has(key))continue;
    const items=recordsOf(key);
    if(!items.length)continue;
    const group=[...items].sort(byNewest);
    group.tier='semantic';
    groups.set(key,group);
    similar.push(group);
  }
  return [...ordered,...similar];
}
// Kept column-oriented as shipped (build_site.encode_mfds_index): building ~40k row objects is too slow on
// mobile. Use materializeMfds for rows being drawn.
function buildMfdsIndex(index){
  const names=index.item_name,n=names.length,brands=new Array(n),nameKeys=new Array(n);
  for(let r=0;r<n;r++){nameKeys[r]=normalizeSearchText(names[r]);brands[r]=brandName(nameKeys[r])}
  const column=name=>({table:index.dicts[name],ids:Int32Array.from(index[name])});
  const entp=column('entp_name'),ingr=column('main_item_ingr'),ingrEng=column('main_item_ingr_eng'),permit=column('permit_date'),withdrawn=column('withdrawn');
  const lower=table=>table.map(value=>normalizeSearchText(String(value)));
  return {n,names,brands,nameKeys,seqs:index.item_seq,revisions:index.revision_count,detailVersions:index.detail_version,entp,ingr,ingrEng,permit,withdrawn,
          group:Int32Array.from(index.content_group),
          entpLow:lower(entp.table),ingrLow:lower(ingr.table),ingrEngLow:lower(ingrEng.table)};
}
// Returns [tier, row] pairs sorted by tier: 0 brand, 1 brand prefix, 2 product name, 3 maker or ingredient.
function matchMfds(index,terms){
  if(!terms.length)return[];
  const dictionaryHits=low=>{const out=new Uint8Array(low.length);
    for(let i=0;i<low.length;i++){const value=low[i];
      for(const term of terms)if(value.includes(term)){out[i]=1;break}}
    return out};
  const entpHit=dictionaryHits(index.entpLow),ingrHit=dictionaryHits(index.ingrLow),ingrEngHit=dictionaryHits(index.ingrEngLow);
  const matches=[];
  for(let r=0;r<index.n;r++){
    const brand=index.brands[r];
    let tier=4;
    for(const term of terms)if(brand===term){tier=0;break}
    if(tier===4)for(const term of terms)if(brand.startsWith(term)){tier=1;break}
    if(tier===4){const nameKey=index.nameKeys[r];for(const term of terms)if(nameKey.includes(term)){tier=2;break}}
    if(tier===4&&(entpHit[index.entp.ids[r]]||ingrHit[index.ingr.ids[r]]||ingrEngHit[index.ingrEng.ids[r]]))tier=3;
    if(tier<4)matches.push([tier,r]);
  }
  return matches.sort((a,b)=>a[0]-b[0]);
}
function materializeMfds(index,row,tier){
  const seq=index.seqs[row];
  return {item_seq:seq,item_name:index.names[row],entp_name:index.entp.table[index.entp.ids[row]],
    main_item_ingr:index.ingr.table[index.ingr.ids[row]],
    main_item_ingr_eng:index.ingrEng.table[index.ingrEng.ids[row]],
    permit_date:index.permit.table[index.permit.ids[row]],
    revision_count:index.revisions[row],detail_version:index.detailVersions[row],withdrawn:index.withdrawn.table[index.withdrawn.ids[row]],
    source_url:MFDS_DETAIL_URL+encodeURIComponent(seq),
    brand:index.brands[row],nameKey:index.nameKeys[row],tier};
}
// 'A|B' -> ['A', 'B'] (the build already removed ingredient codes and repeats).
const ingredientParts=raw=>String(raw||'').split('|').filter(Boolean);
const ingredientLabel=raw=>ingredientParts(raw).join(' + ')||'성분 미상';
// Ingredient name without salt, hydrate and formulation words, so salt variants share a heading
// (다파글리플로진프로판디올수화물 -> 다파글리플로진). suffixes is build_site.PRODUCT_STRIPPED, longest first. A stem
// ending in 산, 화 or 소 is an acid or inorganic name, and there the salt is the drug itself (알긴산나트륨,
// 수산화마그네슘, 탄산수소나트륨).
function productBase(label,suffixes){
  label=label.replace(/\s*\([^()]*\)$/,'').trim()||label;
  label=(label.startsWith('미분화')?label.slice(3):label).trim()||label;
  for(;;){
    const suffix=suffixes.find(s=>label.endsWith(s)),rest=suffix?label.slice(0,-suffix.length).trimEnd():'';
    if(!suffix||rest.replace(/\s/g,'').length<3||!/[가-힣]/.test(rest)||/[산화소]$/.test(rest))return label.replace(/(?<=[가-힣])[\d.]+$/,'');
    label=rest;
  }
}
// Parts repeat across thousands of ingredient values, so each is worked out once per suffix list.
const baseCache=new WeakMap();
function cachedBase(part,suffixes){
  let cache=baseCache.get(suffixes);if(!cache){cache=new Map();baseCache.set(suffixes,cache)}
  let base=cache.get(part);if(base===undefined){base=productBase(part,suffixes);cache.set(part,base)}
  return base;
}
// Parts are sorted so one combination has one heading whatever order the permit lists them in.
const productBaseLabel=(raw,suffixes)=>[...new Set(ingredientParts(raw).map(part=>cachedBase(part,suffixes)))].sort().join('|');
const DOSAGE_FORM=/^(?:정|필름코팅정|캡슐|경질캡슐|연질캡슐|산|과립|시럽|액|내복액|현탁액|주|주사|주사액|점안액|점비액|크림|연고|겔|패취|패치|좌약)$/;
function baseProductRows(index,matches,query){
  const rows=new Set();
  if(!query)return rows;
  for(const [tier,row] of matches){
    if(tier>1)break;
    const suffix=index.brands[row].slice(query.length).trim();
    if(suffix&&!DOSAGE_FORM.test(suffix))continue;
    if(index.ingrLow[index.ingr.ids[row]].includes(query)||index.ingrEngLow[index.ingrEng.ids[row]].includes(query))continue;
    rows.add(row);
  }
  return rows;
}
// Groups by ingredient name without salts (productBase), then by identical current indication. Ordered by best
// tier, single ingredients before combinations. Names are worked out once per distinct ingredient.
function indicationGroups(index,matches,suffixes=[],baseRows){
  const byIngredient=new Map(),rankOf=new Map(),labelOf=new Map();
  const baseIngredients=new Set(),baseBuckets=new Set();
  for(const match of matches){
    const row=match[1],id=index.ingr.ids[row];
    let label=labelOf.get(id);
    if(label===undefined){label=ingredientLabel(productBaseLabel(index.ingr.table[id],suffixes));labelOf.set(id,label);
      if(!rankOf.has(label))rankOf.set(label,match[0]*2+(label.includes(' + ')?1:0))}
    let groups=byIngredient.get(label);
    if(!groups){groups=new Map();byIngredient.set(label,groups)}
    const contentId=index.group[row];
    let bucket=groups.get(contentId);
    if(!bucket){bucket=[];groups.set(contentId,bucket)}
    bucket.push(match);
    if(baseRows?.has(row)){baseIngredients.add(label);baseBuckets.add(bucket)}
  }
  // Oldest permit first, then name. Permit dates are fixed-width digits and rows are already in name order
  // (build_site sorts them), so plain comparisons do; localeCompare was the slowest step for broad terms.
  const permitOf=row=>index.permit.table[index.permit.ids[row]]||'99999999';
  const byPermit=(a,b)=>{const pa=permitOf(a[1]),pb=permitOf(b[1]);return pa<pb?-1:pa>pb?1:a[1]-b[1]};
  return [...byIngredient].sort((a,b)=>Number(baseIngredients.has(b[0]))-Number(baseIngredients.has(a[0]))||
    rankOf.get(a[0])-rankOf.get(b[0])).map(([ingredient,groups])=>({
    ingredient,groups:[...groups.values()].sort((a,b)=>Number(baseBuckets.has(b))-Number(baseBuckets.has(a)))
      .map(bucket=>bucket.sort(byPermit))
  }));
}
// The whole input is one phrase (lowercased, spaces collapsed); input without a letter or digit searches nothing.
// Kept as a one-element list so matching code takes the same shape for criteria and products.
const searchTerms=text=>{const phrase=normalizeSearchText(text);return /[\p{L}\p{N}]/u.test(phrase)?[phrase]:[]};
// Dates and notice numbers ('2026-06-01', '고시 제2026-117호') name criteria, never products.
const NOTICE_TERM=/^(\d{4}-\d{2}-\d{2}|\d{8}|(고시 )?제?\d{4}-\d+호?)$/;
const productTerms=terms=>terms.filter(term=>Array.from(term).length>=MIN_PRODUCT_TERM&&!NOTICE_TERM.test(term));
const CASE_STABLE_GRAM=/^[0-9a-zㄱ-ㆎ一-鿿가-힣]{2}$/u;
function gramsOf(term){const chars=Array.from(term),grams=new Set();for(let i=0;i+1<chars.length;i++){const gram=chars[i]+chars[i+1];if(CASE_STABLE_GRAM.test(gram))grams.add(gram)}return[...grams]}
const gramBucket=gram=>{const[a,b]=Array.from(gram);return(a.codePointAt(0)*65599+b.codePointAt(0))%GRAM_BUCKETS};
// A block holding a term holds every fragment of it, so the blocks listed under all of the term's fragments
// are a complete candidate set. load(path) resolves a parsed file under mfds/. Null when a term has no
// indexed fragment (e.g. 'l-'), so only the full index can answer it.
function candidateBlocks(terms,load){
  const fragments=terms.map(gramsOf);
  if(fragments.some(grams=>!grams.length))return null;
  return Promise.all(fragments.map(async grams=>{
    const lists=await Promise.all(grams.map(gram=>load(`grams/${gramBucket(gram)}.json`).then(file=>file.grams[gram]||[])));
    return lists.reduce((found,list)=>{const keep=new Set(list);return found.filter(id=>keep.has(id))});
  })).then(perTerm=>[...new Set(perTerm.flat())].sort((a,b)=>a-b));
}
// Joins blocks into the full index's shape, in global row order, so ranking ties break as in the full index.
function mergeBlocks(blocks){
  const dictFields=['entp_name','main_item_ingr','main_item_ingr_eng','permit_date','withdrawn'];
  const rows=[];
  for(const block of blocks)for(let i=0;i<block.row.length;i++)rows.push([block.row[i],block,i]);
  rows.sort((a,b)=>a[0]-b[0]);
  const index={dicts:{},item_seq:[],item_name:[],revision_count:[],content_group:[],detail_version:[]},ids={};
  for(const field of dictFields){index.dicts[field]=[];index[field]=[];ids[field]=new Map()}
  for(const[,block,i]of rows){
    for(const field of['item_seq','item_name','revision_count','content_group','detail_version'])index[field].push(block[field][i]);
    for(const field of dictFields){
      const value=block[field][i];let id=ids[field].get(value);
      if(id===undefined){id=index.dicts[field].length;ids[field].set(value,id);index.dicts[field].push(value)}
      index[field].push(id);
    }
  }
  return index;
}
// {index, matches} for terms of at least MIN_PRODUCT_TERM characters. fullIndex() resolves the built full index.
async function productResults(terms,load,fullIndex){
  const candidates=candidateBlocks(terms,load),ids=candidates&&await candidates;
  const index=!ids||ids.length>FULL_INDEX_BLOCKS?await fullIndex():buildMfdsIndex(mergeBlocks(await Promise.all(ids.map(id=>load(`blocks/${id}.json`)))));
  return {index,matches:matchMfds(index,terms)};
}
// The group's shown product: best tier, then a marketed one, then the bucket's order (oldest permit first).
// withdrawn counts the other products that are no longer marketed.
function groupRepresentative(index,bucket){
  const off=match=>index.withdrawn.table[index.withdrawn.ids[match[1]]]?1:0;
  let best=bucket[0],withdrawn=0;
  for(const match of bucket)if(match[0]<best[0]||(match[0]===best[0]&&off(match)<off(best)))best=match;
  for(const match of bucket)if(match!==best)withdrawn+=off(match);
  return {best,withdrawn};
}
const compact=text=>String(text).replace(/[\s·ㆍ]/g,'');
// '포시가정10밀리그램(다파글리플로진프로판디올수화물)' -> '포시가정10밀리그램' when the parentheses repeat an ingredient
// shown in the group heading; other notes such as '(수출용)' stay.
function shortProductName(name,ingredientRaw){
  const match=/^(.*\S)\s*\(([^()]*)\)$/.exec(name);
  if(!match)return name;
  const inside=compact(match[2]);
  return ingredientParts(ingredientRaw).some(part=>{const head=compact(part).slice(0,3);return head.length===3&&inside.includes(head)})?match[1]:name;
}
// Puts '1. … 2. … 3. …' items of one paragraph on their own lines. Only the next number in sequence starts a
// line, so a reference such as '11. 전문가를 위한 정보' inside item 1 stays in place.
function numberedLines(text){
  let next=1;
  return String(text).replace(/(^|\s+)(\d{1,2})\.\s/g,(all,space,number)=>{
    if(Number(number)!==next)return all;
    next++;
    return(next===2&&!space?'':'\n')+number+'. ';
  }).replace(/^\n/,'');
}
const TARGET_SHARD=/^[a-z0-9]{9}$/;
const targetShard=code=>TARGET_SHARD.test(code)?code.slice(0,3):'';
function targetMatches(index,shards,phrase){
  if(!index)return [];
  const code=codeKey(phrase),prefix=code&&targetShard(code),found=[];
  if(code&&prefix){
    for(const [scheme,,id] of shards?.[prefix]?.[code]||[])found.push([id,`${scheme} 일치: ${code.toUpperCase()}`]);
  }else{
    for(const id of index.names?.[compactName(phrase)]||[])found.push([id,'이름 일치']);
  }
  const seen=new Set(),results=[];
  for(const [id,reason] of found){
    if(seen.has(id)||!index.targets?.[id])continue;
    seen.add(id);
    const [path,label,level]=index.targets[id];
    results.push({id,path,label,level,reason});
  }
  return results;
}
return {codeKey,targetShard,targetMatches,queryShape,productQuery,compactName,hiraProductRoute,hiraProductGroups,productQueryKey,criteriaPhrase,brandQuery,titleNamesBrand,phraseIn,productsFirst,checkedProducts,hiraProductResults,MATCH_TIERS,TIER_LABELS,SIMILAR_NOTE,LOOKUP_LIMIT,lookupWords,checkedLookup,criterionCodePostings,lookupCandidates,aliasScores,termScores,exactTitleOrAlias,productBase,productBaseLabel,baseProductRows,groupRepresentative,shortProductName,numberedLines,MFDS_DETAIL_URL,GRAM_BUCKETS,searchTerms,NOTICE_TERM,FULL_INDEX_BLOCKS,MIN_PRODUCT_TERM,productTerms,gramsOf,gramBucket,candidateBlocks,mergeBlocks,productResults,MFDS_GROUP_LIMIT,CRITERIA_LIMIT,TRUNCATED,dateLabel,criterionNoticeHeading,baseName,brandName,searchableCriterion,distinctClassHeader,byNewest,groupsBy,groupCriteria,buildMfdsIndex,matchMfds,materializeMfds,ingredientParts,ingredientLabel,indicationGroups};
})();
if(typeof module!=='undefined'&&module.exports)module.exports=SearchCore;
