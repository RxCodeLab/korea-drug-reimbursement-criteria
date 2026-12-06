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
