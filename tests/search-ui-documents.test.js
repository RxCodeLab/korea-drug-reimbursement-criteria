const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, criterion } = require('./search-ui-helpers.js');

test('a lazy annex link carries date and query before navigation', async () => {
  const record = {...criterion, role: 'annex', ordinal: 1, annex_path: 'criteria/annex-test.html#table'};
  const pin = {content: 'coverage/phase1.json', dataset: {}};
  const {document} = page('?q=Alpha&date=20260102', url =>
    url === 'documents-index.json' ? [record] : [], {
      pin, useDateController: true, fetch: () => new Promise(() => {}),
    });
  await settled();
  const section = document.getElementById('sec-docs');
  section.open = true;
  section.fire('toggle');
  const annex = section.children.find(child => child.className === 'notice').children[2];
  annex.open = true;
  annex.fire('toggle');
  const link = annex.children.at(-1);
  assert.equal(link.dataset.coverageLink, '');
  assert.equal(link.href, 'https://test.invalid/criteria/annex-test.html?date=20260102&q=Alpha#table');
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

test('document headers identify duplicate files and show the matching text or metadata', () => {
  const { run } = page();
  const records = [
    { ...criterion, title: '일부개정고시.hwpx', body: '시작\n   Beta Gamma 끝', role: 'notice', ordinal: 1 },
    { ...criterion, title: '일부개정고시.hwpx', role: 'notice', ordinal: 2 },
    { ...criterion, title: '일부개정고시.hwpx', notice_number: '2026-2', sequence: '2', role: 'notice', ordinal: 1 },
    { ...criterion, title: '약제 고시 개정 주요내용.hwp', role: 'notice', ordinal: 3 },
  ];
  const container = run(`const container=el('div');
    appendDocuments(groupDocuments(${JSON.stringify(records)}),container,['beta gamma']);
    container`);
  const summaries = container.children.flatMap(notice => notice.children.slice(2).map(details => details.firstElementChild));
  const titles = summaries.map(summary => summary.firstElementChild.textContent);
  assert.equal(new Set(titles).size, 4);
  assert.equal(titles.filter(title => title.startsWith('일부개정고시')).length, 2);
  assert.equal(titles.filter(title => title.startsWith('개정 주요내용')).length, 1);
  assert.ok(summaries.every(summary => records.some(record => summary.children[1].textContent === record.title)));
  assert.ok(summaries.every(summary => summary.children[2].children.some(child => child.tagName === 'MARK'
    && child.textContent === 'Beta Gamma')));
  const indexed = JSON.stringify(records[0]);
  assert.match(run(`documentMatch(${indexed},['20260101']).textContent`), /시행일 2026-01-01 일치/);
  assert.match(run(`documentMatch(${indexed},['2026-1']).textContent`), /고시번호 제2026-1호 일치/);
  assert.match(run(`documentMatch(${indexed},['hwpx']).textContent`), /파일명 일치/);
});
