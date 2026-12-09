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
  assert.equal(coverage.state({...member,earlier_unknown:true},'20251231'),'해당일 확인 불가');
  assert.equal(coverage.state({...member,earlier_unknown:true},'20260101'),'시행 중');
});

test('notice intervals keep earlier proved wording and deletion gaps like the Python evaluator',()=>{
  const member={kind:'operative',valid_from:'20260402',valid_to:'',unverified_from:'',conflicts:[],
    proof:[{checked_through:'20261208'}],intervals:[['20260101',null]]};
  assert.equal(coverage.state(member,'20251231'),'시행 전');
  assert.equal(coverage.state(member,'20260101'),'시행 중');
  assert.equal(coverage.state(member,'20261209'),'해당일 확인 불가');
  assert.equal(coverage.state({...member,earlier_unknown:true},'20251231'),'해당일 확인 불가');
  const gap={...member,intervals:[['20250101','20250601'],['20250601','20260101','종료'],['20260101',null]]};
  assert.equal(coverage.state(gap,'20250701'),'종료');
  assert.equal(coverage.state(gap,'20250531'),'시행 중');
  const unread={...member,intervals:[['20060109','20120501'],['20141201',null]]};
  assert.equal(coverage.state(unread,'20060109'),'시행 중');
  assert.equal(coverage.state(unread,'20131001'),'해당일 확인 불가');
  assert.equal(coverage.state(unread,'20141201'),'시행 중');
  const ended={...member,intervals:[['20250605','20261101'],['20261101',null,'종료']],proof:[{checked_through:'20261207'}]};
  assert.equal(coverage.state(ended,'20261207'),'종료');
  assert.equal(coverage.state(ended,'20261208'),'해당일 확인 불가');
  const deletion={kind:'deletion',valid_from:'20260101',valid_to:'',unverified_from:'',conflicts:[],proof:[{checked_through:'20261207'}]};
  assert.equal(coverage.state(deletion,'20261207'),'종료');
  assert.equal(coverage.state(deletion,'20261208'),'해당일 확인 불가');
  assert.equal(coverage.state({...deletion,proof:[]},'20261208'),'해당일 확인 불가');
  assert.equal(coverage.state({...member,proof:[{checked_through:'20260331'}]},'20260401'),'해당일 확인 불가');
});

test('the search overlay binds each revision by series and exact identity',()=>{
  const first={title_display:'코일 색전술'},second={title_display:'코일 색전술 변경'};
  const members=new Map([[coverage.memberKey('item','abc'),first],[coverage.memberKey('item','def'),second]]);
  const record={series:'mohw_benefit',key:'item',title:'코일 색전술',sequence:'214:abc'};
  assert.equal(coverage.forRecord(record,members),first);
  assert.equal(coverage.forRecord({...record,sequence:'214:def'},members),second);
  assert.equal(coverage.forRecord({...record,series:'hira_onc'},members),undefined);
  assert.equal(coverage.forRecord({...record,key:'other'},members),undefined);
  const date='20251001';
  const book={kind:'snapshot',valid_from:date,proof:[{checked_through:date}]};
  const revision={series:'hira_onc',key:'hira_onc:item',sequence:'2025-210:edition'};
  members.set(coverage.memberKey(revision.key,revision.sequence),book);
  assert.equal(coverage.forRecord(revision,members),book);
  assert.equal(coverage.state(book,date),'시행 중');
  assert.equal(coverage.state(book,'20251002'),'해당일 확인 불가');
  assert.equal(coverage.state({...book,proof:[]},date),'해당일 확인 불가');
});

function datePage(search='', time='2026-12-05T14:59:59Z', links=[], path='/', collected){
  const {runInNewContext}=require('node:vm');
  const {readFileSync}=require('node:fs');
  const source=readFileSync(require.resolve('../drug_criteria/site/assets/coverage-date.js'),'utf8');
  const change={},events={},writes=[],controls={};
  let focused;
  const input={value:'',validity:{badInput:false},attributes:{},
    addEventListener(type,callback){change[type]=callback},
    focus(){focused=this},
    setAttribute(name,value){this.attributes[name]=value},
    removeAttribute(name){delete this.attributes[name]}};
  const ids=['control','toggle','editor','done','cancel','error',...(collected===undefined?[]:['stale','today','unchecked'])];
  for(const id of ids){
    controls[id]={hidden:id==='control'||id==='editor',attributes:{},listeners:{},
      addEventListener(type,callback){this.listeners[type]=callback},
      setAttribute(name,value){this.attributes[name]=value},
      focus(){focused=this}};
  }
  if(collected!==undefined){controls.control.dataset={collected};for(const id of ['stale','today','unchecked'])controls[id].hidden=true;}
  const {error}=controls,badges=[],notes=[];
  const badge=()=>({dataset:{kind:'operative',start:'20261205',end:'20261206',checked:'20261206'}});
  badges.push(badge());
  let now=new Date(time),timer;
  const location=new URL('https://example.test'+path+search);
  const document={hidden:false,addEventListener(type,callback){events[type]=callback},
    getElementById(id){return id==='care-date'?input:controls[id.slice('care-date-'.length)]},
    querySelectorAll(selector){return selector==='[data-coverage-state]'?badges:selector==='[data-notice-current]'?notes:links},
    createElement(tag){return {tag,hidden:false,textContent:''}}};
  const controller=runInNewContext(source+'\ncoverageDate;',{
    document,location,URL,URLSearchParams,history:{replaceState(_,unused,url){writes.push(url.search);location.href=url}},
    Date:class extends Date{constructor(...args){super(...(args.length?args:[now.getTime()]))}},
    setTimeout(callback,delay){timer={callback,delay};return timer},
    clearTimeout(){},
  });
  return {input,error,badges,notes,change,writes,document,events,controls,location,controller,focused:()=>focused,
    newBadge(){const node=badge();controller.paintState(node);badges.push(node);return node},
    tick(time){now=new Date(time);timer.callback()},
    now(time){now=new Date(time)}, delay:()=>timer.delay};
}

test('catalog history hrefs carry address state before navigation and preserve the revision fragment',()=>{
  const href='criteria/benefit.html#revision-3';
  const anchor={href,getAttribute(){return this.href},hasAttribute(){return false}};
  const page=datePage('?q=coil&date=20261204','2026-12-05T14:59:59Z',[anchor]);
  assert.equal(anchor.href,'https://example.test/criteria/benefit.html?date=20261204&q=coil#revision-3');
  page.controls.toggle.listeners.click();
  page.input.value='2026-12-03';
  page.change.input();
  assert.equal(anchor.href,'https://example.test/criteria/benefit.html?date=20261203&q=coil#revision-3');
});

test('a series breadcrumb href carries date and query before navigation',()=>{
  const anchor={href:'../#mohw_benefit',getAttribute(){return this.href},hasAttribute(){return false}};
  datePage('?q=coil&date=20261204','2026-12-05T14:59:59Z',[anchor],'/criteria/benefit.html');
  assert.equal(anchor.href,'https://example.test/?date=20261204&q=coil#mohw_benefit');
});

test('invalid edits hide existing and lazy badges without overwriting the last valid URL date',()=>{
  const page=datePage('?date=20261205');
  assert.equal(page.badges[0].textContent,'시행 중');
  page.controls.toggle.listeners.click();
  page.input.validity.badInput=true;
  page.input.value='';
  page.change.input();
  assert.match(page.error.textContent,/실제 날짜가 아닙니다.*달력에서 날짜를 선택/);
  assert.equal(page.input.attributes['aria-invalid'],'true');
  assert.equal(page.badges[0].hidden,true);
  assert.equal(page.newBadge().hidden,true);
  assert.deepEqual(page.writes,[]);
  page.input.validity.badInput=false;
  page.input.value='2026-12-05';
  page.change.change();
  assert.equal(page.error.textContent,'');
  assert.ok(page.badges.every(badge=>badge.textContent==='시행 중'));
  page.input.value='';
  page.change.input();
  page.change.change();
  assert.equal(page.writes.at(-1),'');
});

test('the date chip opens a labelled editor and Escape or cancel restores the previous date and focus',()=>{
  const page=datePage('?q=coil&date=20261205');
  const {control,toggle,editor,done,cancel}=page.controls;
  assert.equal(control.hidden,false);
  assert.equal(editor.hidden,true);
  assert.equal(toggle.textContent,'진료일 2026-12-05(오늘) · 바꾸기');
  toggle.listeners.click();
  assert.equal(toggle.attributes['aria-expanded'],'true');
  assert.equal(editor.hidden,false);
  assert.equal(page.focused(),page.input);
  page.input.value='2026-12-04';
  page.change.input();
  assert.equal(page.location.search,'?q=coil&date=20261204');
  page.input.validity.badInput=true;
  page.change.input();
  assert.equal(page.location.search,'?q=coil&date=20261204');
  assert.equal(done.disabled,true);
  let prevented=false;
  editor.listeners.keydown({key:'Escape',preventDefault(){prevented=true}});
  assert.equal(prevented,true);
  assert.equal(editor.hidden,true);
  assert.equal(toggle.attributes['aria-expanded'],'false');
  assert.equal(page.focused(),toggle);
  assert.equal(page.location.search,'?q=coil&date=20261205');
  assert.equal(page.badges[0].textContent,'시행 중');
  page.input.validity.badInput=false;
  toggle.listeners.click();
  page.input.value='2026-12-04';
  page.change.change();
  done.listeners.click();
  assert.equal(toggle.textContent,'진료일 2026-12-04 · 바꾸기');
  assert.equal(page.location.search,'?q=coil&date=20261204');
  toggle.listeners.click();
  cancel.listeners.click();
  assert.equal(page.focused(),toggle);
  assert.equal(page.location.search,'?q=coil&date=20261204');
});

test('invalid shared dates reveal the correction field and preserve the query',()=>{
  const page=datePage('?q=coil&date=20260230');
  assert.equal(page.controls.editor.hidden,false);
  assert.equal(page.input.attributes['aria-invalid'],'true');
  assert.equal(page.newBadge().hidden,true);
  assert.deepEqual(page.writes,[]);
  page.input.value='2026-12-05';
  page.change.input();
  page.controls.done.listeners.click();
  assert.equal(page.location.search,'?q=coil&date=20261205');
  assert.equal(page.controls.editor.hidden,true);
});

test('open pages refresh all implicit badges at KST midnight and on visibility, with explicit dates fixed',()=>{
  const implicit=datePage();
  assert.equal(implicit.delay(),1000);
  implicit.tick('2026-12-05T15:00:00Z');
  assert.equal(implicit.input.value,'2026-12-06');
  assert.equal(implicit.controls.toggle.textContent,'진료일 2026-12-06(오늘) · 바꾸기');
  assert.equal(implicit.badges[0].textContent,'종료');
  assert.equal(implicit.newBadge().textContent,'종료');
  implicit.now('2026-12-06T15:00:00Z');
  implicit.events.visibilitychange();
  assert.equal(implicit.input.value,'2026-12-07');
  const explicit=datePage('?date=20261205');
  explicit.tick('2026-12-05T15:00:00Z');
  assert.equal(explicit.input.value,'2026-12-05');
  assert.equal(explicit.controls.toggle.textContent,'진료일 2026-12-05 · 바꾸기');
  assert.equal(explicit.badges[0].textContent,'시행 중');
});

test('an overlapping operative revision shows conflict only within the marked dates',()=>{
  const member={kind:'operative',valid_from:'20190801',proof:[{checked_through:'20261205'}],
    conflicts:[['20191101','20200101']]};
  assert.equal(coverage.state(member,'20191031'),'시행 중');
  assert.equal(coverage.state(member,'20191101'),'이력 상충');
  assert.equal(coverage.state(member,'20200101'),'시행 중');
});

test('an invalid date from the address is quoted in the error until the user edits it',()=>{
  const page=datePage('?date=20261399');
  assert.match(page.error.textContent,/주소에 지정된 진료일 "20261399"은\(는\) 실제 날짜가 아닙니다/);
  page.controls.toggle.listeners.click();
  page.input.validity.badInput=true;
  page.input.value='';
  page.change.input();
  assert.doesNotMatch(page.error.textContent,/20261399/);
  assert.match(page.error.textContent,/입력한 진료일은 실제 날짜가 아닙니다/);
});

test('on a chosen care date the primary notice is the step in force on that date',()=>{
  const steps=[{effective_date:'20260402',notice:'2026-88',url:'https://www.hira.or.kr/b?no=2'},
               {effective_date:'20260101',notice:'2025-272',url:'https://www.hira.or.kr/b?no=1'}];
  assert.equal(coverage.noticeAt(steps,'20260101').notice,'2025-272');
  assert.equal(coverage.noticeAt(steps,'20260401').notice,'2025-272');
  assert.equal(coverage.noticeAt(steps,'20260402').notice,'2026-88');
  assert.equal(coverage.noticeAt(steps,'20251231').notice,'2025-272');
  assert.equal(coverage.noticeAt([], '20260101'),null);
  const page=datePage('?date=2026-01-01');
  const node=(role,text,href)=>({dataset:{noticeRole:role},textContent:text,attributes:href?{href}:{},
    hasAttribute(name){return name in this.attributes},getAttribute(name){return this.attributes[name]},
    setAttribute(name,value){this.attributes[name]=value}});
  const targets=[node('date','2026-04-02 시행'),node('notice','공고 제2026-88호'),
                 node('link','공고 제2026-88호 원문 (심평원 게시판)','https://www.hira.or.kr/b?no=2')];
  const scope={querySelectorAll(){return targets}};
  const state={dataset:{kind:'operative',start:'20260402',checked:'20261208',intervals:'[["20260101",null]]',
    steps:JSON.stringify(steps),noticeLabel:'공고'},closest(){return scope}};
  page.badges.push(state);
  page.input.value='2026-01-01';page.change.input();
  assert.deepEqual(targets.map(target=>target.textContent),
    ['2026-01-01 시행','공고 제2025-272호','공고 제2025-272호 원문 (심평원 게시판)']);
  assert.equal(targets[2].attributes.href,'https://www.hira.or.kr/b?no=1');
  assert.equal(state.textContent,'시행 중');
  page.input.value='2026-05-01';page.change.input();
  assert.deepEqual(targets.map(target=>target.textContent),
    ['2026-04-02 시행','공고 제2026-88호','공고 제2026-88호 원문 (심평원 게시판)']);
  assert.equal(targets[2].attributes.href,'https://www.hira.or.kr/b?no=2');
});

test('Atosiban deletion expires at reinstatement and respects the evidence horizon', () => {
  const proof = [{checked_through: '20261208'}];
  const removed = {kind: 'deletion', valid_from: '20250701', valid_to: '20251001', proof};
  const reinstated = {kind: 'operative', valid_from: '20251001', valid_to: null, proof};
  const cases = {'20250630': '해당일 확인 불가', '20250701': '종료', '20250930': '종료',
    '20251001': '해당일 확인 불가', '20261209': '해당일 확인 불가'};
  for (const [day, label] of Object.entries(cases)) assert.equal(coverage.state(removed, day), label, day);
  assert.equal(coverage.state(reinstated, '20251001'), '시행 중');
  assert.equal(coverage.state(reinstated, '20261209'), '해당일 확인 불가');
  assert.equal(coverage.state({...removed, valid_to: null}, '20261208'), '종료');
  assert.equal(coverage.state({...removed, valid_to: null}, '20261209'), '해당일 확인 불가');
});

test('withdrawn HIRA baselines end on the withdrawal date without claiming earlier days',()=>{
  const ended={kind:'operative',valid_from:'20170701',valid_to:'20171001',earlier_unknown:true,proof:[]};
  const cases={'20170630':'해당일 확인 불가','20170930':'해당일 확인 불가','20171001':'종료','20261203':'종료'};
  for(const [date,label] of Object.entries(cases))assert.equal(coverage.state(ended,date),label);
  const deletionPosting={...ended,valid_from:'20151201',valid_to:'20151201'};
  assert.equal(coverage.state(deletionPosting,'20151130'),'해당일 확인 불가');
  assert.equal(coverage.state(deletionPosting,'20151201'),'종료');
});

test('after the last collection the control opens on the checked date and one click switches to today',()=>{
  const page=datePage('?q=coil','2026-12-09T03:00:00Z',[],'/','20261208');
  const {stale,toggle,today,unchecked}=page.controls;
  assert.equal(page.input.value,'2026-12-08');
  assert.equal(toggle.textContent,'진료일 2026-12-08 · 바꾸기');
  assert.equal(stale.hidden,false);
  assert.equal(unchecked.textContent,'오늘(2026-12-09)은 아직 확인 전');
  assert.equal(today.hidden,false);
  assert.equal(page.controller.current(),'20261208');
  assert.deepEqual(page.writes,[]);
  const row={dataset:{kind:'operative',start:'20260101',checked:'20261208'}};
  page.badges.push(row);
  page.controller.paintState(row);
  assert.equal(row.textContent,'시행 중');
  toggle.listeners.click();
  assert.equal(page.input.value,'2026-12-08');
  page.controls.cancel.listeners.click();
  assert.deepEqual(page.writes,[]);
  const seen=[];
  page.controller.onChange(value=>seen.push(value));
  assert.deepEqual(seen,['20261208']);
  today.listeners.click();
  assert.equal(page.input.value,'2026-12-09');
  assert.equal(page.location.search,'?q=coil&date=20261209');
  assert.equal(toggle.textContent,'진료일 2026-12-09(오늘) · 바꾸기');
  assert.equal(row.textContent,'2026-12-08까지 시행 중 확인');
  assert.equal(row.dataset.status,'해당일 확인 불가');
  assert.equal(row.dataset.active,'false');
  assert.deepEqual(seen,['20261208','20261209']);
  assert.equal(today.hidden,true);
  assert.equal(stale.hidden,false);
  assert.equal(unchecked.textContent,'오늘(2026-12-09)은 아직 확인 전');
  assert.equal(page.focused(),toggle);
  const shared=datePage('?date=20261209','2026-12-09T03:00:00Z',[],'/','20261208');
  assert.equal(shared.input.value,'2026-12-09');
  assert.equal(shared.controls.toggle.textContent,'진료일 2026-12-09(오늘) · 바꾸기');
  assert.equal(shared.controls.today.hidden,true);
  assert.equal(shared.controls.unchecked.textContent,'오늘(2026-12-09)은 아직 확인 전');
});

test('on or before the collection date, with a chosen date, or with an unusable collection date the control opens as before',()=>{
  const checked=datePage('','2026-12-08T13:00:00Z',[],'/','20261208');
  assert.equal(checked.input.value,'2026-12-08');
  assert.equal(checked.controls.toggle.textContent,'진료일 2026-12-08(오늘) · 바꾸기');
  assert.equal(checked.controls.stale.hidden,true);
  assert.equal(checked.controls.today.hidden,true);
  const ahead=datePage('','2026-12-08T13:00:00Z',[],'/','20261210');
  assert.equal(ahead.input.value,'2026-12-08');
  assert.equal(ahead.controls.stale.hidden,true);
  const chosen=datePage('?date=20261201','2026-12-09T03:00:00Z',[],'/','20261208');
  assert.equal(chosen.input.value,'2026-12-01');
  assert.equal(chosen.controls.toggle.textContent,'진료일 2026-12-01 · 바꾸기');
  assert.equal(chosen.controls.stale.hidden,true);
  assert.equal(datePage('?date=20261399','2026-12-09T03:00:00Z',[],'/','20261208').controls.stale.hidden,true);
  for(const unusable of ['','<u>2026','20261399','2026-12-08']){
    const page=datePage('','2026-12-09T03:00:00Z',[],'/',unusable);
    assert.equal(page.input.value,'2026-12-09',unusable);
    assert.equal(page.controls.toggle.textContent,'진료일 2026-12-09(오늘) · 바꾸기',unusable);
    assert.equal(page.controls.stale.hidden,true,unusable);
    assert.equal(page.controls.today.hidden,true,unusable);
  }
  const night=datePage('','2026-12-08T14:59:59Z',[],'/','20261208');
  assert.equal(night.controls.stale.hidden,true);
  night.tick('2026-12-08T15:00:00Z');
  assert.equal(night.input.value,'2026-12-08');
  assert.equal(night.controls.toggle.textContent,'진료일 2026-12-08 · 바꾸기');
  assert.equal(night.controls.unchecked.textContent,'오늘(2026-12-09)은 아직 확인 전');
  assert.equal(night.controls.stale.hidden,false);
  const editing=datePage('','2026-12-09T03:00:00Z',[],'/','20261208');
  editing.controls.toggle.listeners.click();
  editing.controls.today.listeners.click();
  assert.equal(editing.focused(),editing.input);
  assert.equal(editing.location.search,'?date=20261209');
  const cleared=datePage('?date=20261209','2026-12-09T03:00:00Z',[],'/','20261208');
  cleared.controls.toggle.listeners.click();
  cleared.input.value='';
  cleared.change.input();
  assert.equal(cleared.location.search,'');
  assert.equal(cleared.controls.toggle.textContent,'진료일 2026-12-08 · 바꾸기');
  assert.equal(cleared.controls.today.hidden,false);
});

test('rows past their horizon show the last proven state with its date, as in Python',()=>{
  const {cases}=require('./fixtures/proven_states.json');
  for(const [member,value,expected] of cases){
    const row={conflicts:[],...member,valid_to:member.valid_to||'',unverified_from:member.unverified_from||''};
    assert.equal(coverage.label(row,value),expected,JSON.stringify([member,value]));
    assert.equal(coverage.state(row,value),expected.includes('까지')?'해당일 확인 불가':expected);
  }
});

test('one lead sentence above the first eligible row and a marker on every eligible row',async()=>{
  const page=datePage('?date=20261201','2026-12-09T03:00:00Z',[],'/','20261208');
  const placed=[];
  const scope=(note)=>({querySelector:selector=>selector==='[data-notice-current]'?note:null,
    closest:()=>null,previousElementSibling:null,before(node){placed.push(node);this.previousElementSibling=node}});
  const note={hidden:true,textContent:'',dataset:{}},later={hidden:true,textContent:'',dataset:{}};
  note.closest=()=>first;later.closest=()=>second;
  const first=scope(note),second=scope(later);
  page.notes.push(note,later);
  const row=(dataset,owner)=>({dataset,closest:selector=>selector==='[data-current-scope]'?owner:null});
  const open=row({kind:'operative',start:'20250201',checked:'20261208'},first);
  page.controller.paintState(open);
  page.controller.paintState(row({kind:'operative',start:'20250201',checked:'20261208'},second));
  await null;
  assert.equal(note.hidden,false);
  assert.equal(later.hidden,false);
  assert.equal(note.textContent,' · 기준 그대로');
  assert.equal(later.textContent,' · 기준 그대로');
  assert.equal(placed.length,1);
  assert.equal(placed[0].textContent,"아래 기준의 고시가 법제처에 '현행이 아닙니다'로 나와도, 기준은 2026-12-08 확인까지 바뀌지 않았습니다.");
  assert.equal(placed[0].hidden,false);
  page.controller.paintState(row({kind:'operative',start:'20250201',end:'20261101',checked:'20261208'},first));
  await null;
  assert.equal(note.hidden,true);
  assert.equal(note.textContent,'');
  assert.equal(later.hidden,false);
  page.controller.paintState(row({kind:'operative',start:'20261205',checked:'20261208'},second));
  await null;
  assert.equal(later.hidden,true);
  const afterCheck=datePage('?date=20261209','2026-12-09T03:00:00Z',[],'/','20261208');
  const beyondScope=scope(note);note.closest=()=>beyondScope;
  afterCheck.notes.push(note);
  const beyond=row({kind:'operative',start:'20250201',checked:'20261208'},beyondScope);
  afterCheck.controller.paintState(beyond);
  await null;
  assert.equal(beyond.textContent,'2026-12-08까지 시행 중 확인');
  assert.equal(note.textContent,' · 기준 그대로');
  assert.equal(placed.at(-1).textContent,"아래 기준의 고시가 법제처에 '현행이 아닙니다'로 나와도, 기준은 바뀌지 않았습니다.");
});

