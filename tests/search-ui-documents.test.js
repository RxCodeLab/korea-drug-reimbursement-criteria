const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, criterion } = require('./search-ui-helpers.js');

test('an empty page leaves document loading idle until a search', async () => {
  const { calls, run } = page();
  await settled();
  assert.deepEqual(calls.map(call => call.url), ['search-index.json']);
  run("q.value='20260101';q.fire('keydown',{key:'Enter'})");
  await settled();
  assert.deepEqual(calls.map(call => call.url), ['search-index.json', 'documents-index.json']);
});

test('a full-index search from an empty page downloads documents once', async () => {
  const fields = ['entp_name', 'main_item_ingr', 'main_item_ingr_eng', 'permit_date', 'withdrawn'];
  const dictionaries = Object.fromEntries(fields.map(field => [field, []]));
  const full = {
    build: 'current', dicts: dictionaries, ...dictionaries, item_seq: [], item_name: [],
    revision_count: [], content_group: [], detail_version: [],
  };
  let finishFull;
  const fullResponse = new Promise(resolve => { finishFull = resolve; });
  const { calls, run } = page('', url => {
    if (url.startsWith('mfds/search-index')) return fullResponse;
    if (url === 'documents-index.json') return new Promise(() => {});
    return [];
  });
  await settled();
  run("q.value='a-';q.fire('keydown',{key:'Enter'})");
  await settled();
  finishFull(full);
  await settled();
  assert.deepEqual(calls.map(call => [call.url, Boolean(call.options?.signal?.aborted)]), [
    ['search-index.json', false],
    ['mfds/search-index.json?v=current', false],
    ['documents-index.json', false],
  ]);
});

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
  const link = nodes.get('#result-counts').firstElementChild;
  assert.equal(link.textContent, '고시 목록으로 이동');
  assert.equal(link.className, 'documents-shortcut');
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
  link.fire('click', { preventDefault() {} });
  assert.equal(section.open, true);
  assert.equal(document.activeElement, section.firstElementChild);
  run("q.value='GLP1';q.fire('keydown',{key:'Enter'})");
  await settled();
  assert.equal(document.getElementById('sec-docs').open, true);
});

test('criteria results keep an accompanying document list closed until its count link is activated', async () => {
  const { document, nodes } = page('?q=20260101', url => url === 'search-index.json' || url === 'documents-index.json'
    ? [criterion] : []);
  await settled();
  const docs = document.getElementById('sec-docs');
  assert.ok(docs && !docs.open);
  const link = nodes.get('#result-counts').children.at(-1);
  assert.equal(link.textContent, '관련 고시문 및 첨부자료 1건 보기');
  assert.equal(link.className, '');
  link.fire('click', { preventDefault() {} });
  assert.equal(docs.open, true);
  assert.equal(document.activeElement, docs.firstElementChild);
});
