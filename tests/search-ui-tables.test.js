const test = require('node:test');
const assert = require('node:assert/strict');
const { page } = require('./search-ui-helpers.js');

test('renders compact table cells between intact notice text', () => {
  const {run}=page();
  const result=run(`{
    const before='📋 앞 문단\\n', text='구분\\nA\\n인정', after='\\n뒤 문단';
    noticeBody({body: before+text+after, table_views:[[before.length,before.length+text.length,'2제 요법',1,[
      [['구분',1,2,11]],
      [['A',2,1,12],['인정',1,1,16,[0,1]]],
      [['',1,1,0,[0,1]]]
    ]]]})}`);
  const [before,section,after]=result.body.children;
  assert.deepEqual(before.children,['📋 앞 문단\n']);
  assert.deepEqual(after.children,['\n뒤 문단']);
  const [scroll]=section.children;
  assert.equal(section.children.length,1);
  assert.equal(scroll.tabIndex,0);
  const [table]=scroll.children;
  const [caption,thead,tbody]=table.children;
  assert.equal(table.tagName,'TABLE');
  assert.equal(caption.textContent,'2제 요법');
  const [header]=thead.children[0].children;
  assert.equal(header.tagName,'TH');
  assert.equal(header.scope,undefined);
  assert.equal(header.colSpan,2);
  const [label,mark]=tbody.children[0].children;
  assert.equal(label.rowSpan,2);
  assert.equal(label.scope,undefined);
  assert.equal(label.dataset.first,'');
  assert.ok(header.id&&label.id&&header.id!==label.id);
  assert.equal(mark.getAttribute('headers'),`${header.id} ${label.id}`);
  assert.equal(mark.children[0].textContent,'✓ ');
  assert.equal(mark.children[1],'인정');
  assert.deepEqual(tbody.children[1].children[0].children,['']);
  const second=run("renderTable('다른 표',1,[[['제목',1,2,3]]])");
  assert.notEqual(second.children[0].children[0].children[1].children[0].children[0].id,header.id);
});
