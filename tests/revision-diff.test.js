const assert=require('node:assert/strict');
const test=require('node:test');
const {compare}=require('../drug_criteria/site/assets/revision-diff-core.js');

test('revision differences mark changed lines and omit identical table rows',()=>{
  const before={prose:['공통\n기존 <조건>\n검사 | 3회\n기간 | 6개월'],rows:[
    {caption:'산정 기준',cells:['대상','횟수']},{caption:'산정 기준',cells:['외래','3회']},
  ]};
  const after={prose:['공통\n새 <조건>\n검사 | 3회\n기간 | 3개월'],rows:[
    {caption:'산정 기준',cells:['대상','횟수']},{caption:'산정 기준',cells:['외래','5회']},
  ]};
  const diff=compare(before,after);
  assert.deepEqual(diff.prose,[{kind:'del',text:'기존 <조건>'},{kind:'ins',text:'새 <조건>'}]);
  assert.deepEqual(diff.rows.map(row=>[row.kind,row.cells]),[
    ['del',['기간','6개월']],['ins',['기간','3개월']],['del',['외래','3회']],['ins',['외래','5회']],
  ]);
  assert.deepEqual(compare(after,after),{prose:[],rows:[]});
});
