const assert=require('node:assert/strict');
const test=require('node:test');
const coverage=require('../drug_criteria/site/assets/coverage-date.js');

test('care dates are strict and switch at KST midnight',()=>{
  assert.equal(coverage.today(new Date('2026-12-05T14:59:59Z')),'20261205');
  assert.equal(coverage.today(new Date('2026-12-05T15:00:00Z')),'20261206');
  for(const invalid of ['20260229','2026-12-06','00000101','20261206\n','２０２６１２０６']){
    assert.equal(coverage.valid(invalid),false);
  }
  assert.equal(coverage.valid('00040229'),true);
});

test('date state uses checked spans and never activates a deletion or observation',()=>{
  const member={kind:'operative',valid_from:'20260101',valid_to:'20260701',unverified_from:'20260501',
    proof:[{checked_through:'20261206'}]};
  const cases={'20251231':'시행 전','20260101':'시행 중','20260430':'시행 중','20260501':'해당일 확인 불가',
    '20260701':'종료','20260229':''};
  for(const [date,label] of Object.entries(cases))assert.equal(coverage.state(member,date),label);
  assert.equal(coverage.state({...member,kind:'observation'},'20260101'),'해당일 확인 불가');
  assert.equal(coverage.state({...member,kind:'deletion'},'20260101'),'종료');
  assert.equal(coverage.state({...member,proof:[]},'20260101'),'해당일 확인 불가');
});

test('the search overlay binds each revision by series and exact identity',()=>{
  const first={title_display:'코일 색전술'},second={title_display:'코일 색전술 변경'};
  const members=new Map([[coverage.memberKey('item','abc'),first],[coverage.memberKey('item','def'),second]]);
  const record={series:'mohw_benefit',key:'item',title:'코일 색전술',sequence:'214:abc'};
  assert.equal(coverage.forRecord(record,members),first);
  assert.equal(coverage.forRecord({...record,sequence:'214:def'},members),second);
  assert.equal(coverage.forRecord({...record,series:'hira_onc'},members),undefined);
  assert.equal(coverage.forRecord({...record,key:'other'},members),undefined);
});

function datePage(search='', time='2026-12-05T14:59:59Z'){
  const {runInNewContext}=require('node:vm');
  const {readFileSync}=require('node:fs');
  const source=readFileSync(require.resolve('../drug_criteria/site/assets/coverage-date.js'),'utf8');
  const change={},events={},writes=[];
  const input={value:'',validity:{badInput:false},attributes:{},
    addEventListener(type,callback){change[type]=callback},
    setAttribute(name,value){this.attributes[name]=value},
    removeAttribute(name){delete this.attributes[name]}};
  const error={},label={},badges=[];
  const badge=()=>({dataset:{kind:'operative',start:'20261205',end:'20261206',checked:'20261206'}});
  badges.push(badge());
  let now=new Date(time),timer;
  const location=new URL('https://example.test/'+search);
  const document={hidden:false,addEventListener(type,callback){events[type]=callback},
    getElementById(id){return {'care-date':input,'care-date-today':label,'care-date-error':error}[id]},
    querySelectorAll(selector){return selector==='[data-coverage-state]'?badges:[]}};
  const controller=runInNewContext(source+'\ncoverageDate;',{
    document,location,URL,URLSearchParams,history:{replaceState(_,unused,url){writes.push(url.search);location.href=url}},
    Date:class extends Date{constructor(...args){super(...(args.length?args:[now.getTime()]))}},
    setTimeout(callback,delay){timer={callback,delay};return timer},
    clearTimeout(){},
  });
  return {input,error,badges,change,writes,document,events,
    newBadge(){const node=badge();controller.paintState(node);badges.push(node);return node},
    tick(time){now=new Date(time);timer.callback()},
    now(time){now=new Date(time)}, delay:()=>timer.delay};
}

test('invalid edits hide existing and lazy badges without overwriting the last valid URL date',()=>{
  const page=datePage('?date=20261205');
  assert.equal(page.badges[0].textContent,'시행 중');
  page.input.validity.badInput=true;
  page.input.value='';
  page.change.input();
  assert.equal(page.error.hidden,false);
  assert.equal(page.input.attributes['aria-invalid'],'true');
  assert.equal(page.badges[0].hidden,true);
  assert.equal(page.newBadge().hidden,true);
  assert.deepEqual(page.writes,[]);
  page.input.validity.badInput=false;
  page.input.value='2026-12-05';
  page.change.change();
  assert.equal(page.error.hidden,true);
  assert.ok(page.badges.every(badge=>badge.textContent==='시행 중'));
  page.input.value='';
  page.change.change();
  assert.equal(page.writes.at(-1),'');
});

test('open pages refresh all implicit badges at KST midnight and on visibility, with explicit dates fixed',()=>{
  const implicit=datePage();
  assert.equal(implicit.delay(),1000);
  implicit.tick('2026-12-05T15:00:00Z');
  assert.equal(implicit.input.value,'2026-12-06');
  assert.equal(implicit.badges[0].textContent,'종료');
  assert.equal(implicit.newBadge().textContent,'종료');
  implicit.now('2026-12-06T15:00:00Z');
  implicit.events.visibilitychange();
  assert.equal(implicit.input.value,'2026-12-07');
  const explicit=datePage('?date=20261205');
  explicit.tick('2026-12-05T15:00:00Z');
  assert.equal(explicit.input.value,'2026-12-05');
  assert.equal(explicit.badges[0].textContent,'시행 중');
});

test('an overlapping operative revision shows conflict only within the marked dates',()=>{
  const member={kind:'operative',valid_from:'20190801',proof:[{checked_through:'20261205'}],
    conflicts:[['20191101','20200101']]};
  assert.equal(coverage.state(member,'20191031'),'시행 중');
  assert.equal(coverage.state(member,'20191101'),'이력 상충');
  assert.equal(coverage.state(member,'20200101'),'시행 중');
});
