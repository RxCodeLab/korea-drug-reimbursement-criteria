const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, criterion } = require('./search-ui-helpers.js');

test('completed document-only results open once per query and leave attachments closed', async () => {
  const record = { ...criterion, title: 'SGLT2 첨부', body: 'SGLT2 GLP1', role: 'annex', ordinal: 1 };
  let finishProducts;
  const products = new Promise(resolve => { finishProducts = resolve; });
  const { nodes, run, document } = page('?q=SGLT2', url => {
    if (url === 'documents-index.json') return [record];
    if (url.startsWith('mfds/grams/')) return products;
    return [];
  });
  const input = nodes.get('#q');
  input.focus();
  await settled();
  const section = document.getElementById('sec-docs');
  assert.ok(section && !section.open);
  assert.doesNotMatch(section.className, /documents-only/);
  finishProducts({ build: 'current', grams: {} });
  await settled();
  assert.equal(document.getElementById('sec-docs'), section);
  assert.equal(section.open, true);
  assert.equal(document.activeElement, input);
  assert.match(section.children[1].textContent, /급여기준·허가 품목은 없습니다/);
  assert.match(section.firstElementChild.textContent, /첨부자료 1건/);
  section.fire('toggle');
  const notice = section.children[2], attachment = notice.children[2];
  assert.equal(attachment.tagName, 'DETAILS');
  assert.ok(!attachment.open);
  assert.match(notice.children[1].firstElementChild.href, /admRulSeq=1$/);
  section.open = false;
  run('renderStatus(); render()');
  assert.equal(section.open, false);
  assert.equal(document.getElementById('sec-docs'), section);
  run("q.value='GLP1';q.fire('keydown',{key:'Enter'})");
  await settled();
  assert.equal(document.getElementById('sec-docs').open, true);
});

test('related documents stay closed when criteria results are present', async () => {
  const { document } = page('?q=20260101', url =>
    url === 'documents-index.json' || url === 'search-index.json' ? [criterion] : []);
  await settled();
  const docs = document.getElementById('sec-docs');
  assert.ok(docs);
  assert.ok(!docs.open);
  assert.doesNotMatch(docs.className, /documents-only/);
});
