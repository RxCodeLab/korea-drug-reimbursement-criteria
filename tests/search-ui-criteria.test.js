const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, criterion } = require('./search-ui-helpers.js');

test('criterion headings allow wrapping at component boundaries without changing the title', () => {
  const { run } = page();
  const title = 'paclitaxel+carboplatin/cisplatin,gemcitabine';
  for (const pagePath of ['criteria/item.html', '']) {
    const record = { ...criterion, title, page_path: pagePath };
    const heading = run(`criterionNode([${JSON.stringify(record)}])`).firstElementChild;
    const label = pagePath ? heading.firstElementChild : heading;
    assert.equal(label.textContent, title);
    assert.deepEqual(label.children.map(child => child.tagName || child),
      ['paclitaxel+', 'WBR', 'carboplatin/', 'WBR', 'cisplatin,', 'WBR', 'gemcitabine']);
  }
});

test('HIRA links are added only for official HTTPS hosts', () => {
  const { run } = page();
  for (const [url, allowed] of [
    ['https://www.hira.or.kr/path', true],
    ['https://repository.hira.or.kr/path', true],
    ['http://www.hira.or.kr/path', false],
    ['https://www.hira.or.kr.example.invalid/', false],
    ['https://www.hira.or.kr@elsewhere.invalid/', false],
    ['mailto:review@example.invalid', false],
  ]) {
    const revision = run(`revisionNode({hira_url:${JSON.stringify(url)},effective_date:'20260101',notice_number:'2026-1',action:'기준'},true)`);
    assert.equal(revision.children[1].textContent, '건강보험심사평가원 보험인정기준');
    assert.equal(revision.children[1].children.some(child => child.tagName === 'A'), allowed, url);
  }
});

test('a real query displays criteria while documents are still downloading', async () => {
  const { calls, run } = page('?q=20260101', url => {
    if (url === 'documents-index.json') return new Promise(() => {});
    return [{
      key: 'a', title: '시험약', body: '본문', effective_date: '20260101',
      sequence: '1', class_header: '', notice_number: '2025-1',
    }];
  });
  await settled();
  assert.equal(run('view.criteria[0][0].title'), '시험약');
  assert.equal(run('data.documents.state'), 'loading');
  assert.deepEqual(calls.map(call => call.url), ['search-index.json', 'documents-index.json']);
});

test('phrases match within a field without crossing field boundaries', () => {
  const { run } = page();
  run(`const criteria=[searchableCriterion(${JSON.stringify(criterion)})];`);
  assert.equal(run("matching(criteria,['beta gamma']).length"), 1);
  for (const phrase of ['alpha beta', 'gamma 2026-01-01', '20260101 고시']) {
    assert.equal(run(`matching(criteria,[${JSON.stringify(phrase)}]).length`), 0, phrase);
  }
});

test('index responses during composition use only the committed query', async () => {
  let finishCriteria;
  const response = new Promise(resolve => { finishCriteria = resolve; });
  const { nodes, run, calls, urls } = page('', url => url === 'search-index.json' ? response : []);
  const input = nodes.get('#q');
  input.fire('compositionstart');
  input.value = '한글';
  input.fire('input', { isComposing: true });
  finishCriteria([]);
  await settled();
  assert.equal(run('view'), null);
  assert.deepEqual(calls.map(call => call.url), ['search-index.json']);
  assert.deepEqual(urls, []);
});

test('HIRA result links normalize the default port and preserve the official path', () => {
  const { run } = page();
  assert.equal(run("officialHiraUrl('HTTPS://WWW.HIRA.OR.KR:0443/rc/')"), 'https://www.hira.or.kr/rc/');
  for (const url of ['https://www.hira.or.kr:444/rc/', 'https://@www.hira.or.kr/',
    'https://www.hira.or.kr/\\path', 'https://www.hira.or.kr/\tpath']) {
    assert.equal(run(`officialHiraUrl(${JSON.stringify(url)})`), '', url);
  }
});

test('the primary toggle uses latest wording only for the actual latest revision', async () => {
  const latest = { ...criterion, action: '변경', effective_date: '20260201', notice_number: '2026-9', sequence: '9' };
  const earlier = { ...criterion, action: '신설' };
  const { document, run } = page('?q=20260101', url => url === 'search-index.json' ? [latest, earlier] : []);
  await settled();
  const section = document.getElementById('sec-criteria');
  assert.equal(section.className, 'block criteria single-criterion');
  const article = section.children[1];
  const revision = article.children[1], toggle = revision.children[2];
  assert.equal(revision.className, 'criterion-revision is-primary');
  assert.match(revision.firstElementChild.textContent, /2026-01-01 시행.*최근 개정 2026-02-01 시행/);
  assert.doesNotMatch(revision.firstElementChild.textContent, /최신/);
  assert.equal(toggle.firstElementChild.firstElementChild.textContent, '일치 개정 본문 보기');
  assert.match(revision.children[1].firstElementChild.href, /admRulSeq=1$/);
  assert.ok(!toggle.open);
  toggle.open = true;
  toggle.fire('toggle');
  assert.equal(toggle.children.at(-1).textContent, criterion.body);
  const recent = run("criterionNode([data.criteria.latest.get('a')])").children[1];
  assert.equal(recent.children[2].firstElementChild.firstElementChild.textContent, '최신 기준 본문 보기');
});

test('HIRA book results show dates and official PDF links, with headings in body mode', () => {
  const { run } = page();
  const snapshot = {
    ...criterion, series: 'hira_guideline', action: '수록 기준',
    baseline_date: '20260701', end_unknown: true, partial: true, book_pages: [1455, 1456],
    hira_url: 'https://www.hira.or.kr/book.pdf#page=1463',
    body: '가. 적용 범위\n\n1. 검사방법',
  };
  const create = record => run(`revisionNode(${JSON.stringify(record)}, true, true)`);
  const links = create({ ...snapshot, link_only: true });
  assert.match(links.textContent, /2026-07-01 기준 수록 · 2026-01-01 시행/);
  assert.match(links.textContent, /종료일 미확인 · 본문 일부만 확인/);
  assert.doesNotMatch(links.textContent, /최신|적용 범위/);
  assert.ok(!links.children.some(child => child.tagName === 'DETAILS'));
  assert.equal(links.children[1].firstElementChild.textContent, '책자 1455~1456쪽 · 심평원 PDF 원문');
  assert.equal(links.children[1].firstElementChild.href, snapshot.hira_url);
  const body = create(snapshot);
  const toggle = body.children.find(child => child.tagName === 'DETAILS');
  assert.equal(toggle.firstElementChild.firstElementChild.textContent, '수록 본문 보기');
  toggle.open = true;
  toggle.fire('toggle');
  const headings = toggle.children.find(child => child.tagName === 'PRE').children
    .filter(child => child.className === 'notice-heading').map(child => child.textContent);
  assert.deepEqual(headings, ['가. 적용 범위', '1. 검사방법']);
});

test('a mismatched coverage digest preserves criterion results and retries the overlay independently', async () => {
  const { createHash } = require('node:crypto');
  const benefit = {...criterion, key: 'b', title: 'Alpha 기준', series: 'mohw_benefit',
    class_header: 'Ⅲ. 치료재료 › 4. 처치 및 수술료 등', sequence: '210:def'};
  const member = {item_id: 'b', revision_id: 'def', title_display: 'Alpha 정규화',
    path_display: ['치료재료', '제4장 처치 및 수술료 등'],
    kind: 'operative', valid_from: '20260101', proof: [{checked_through: '20261205'}]};
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [member]}));
  const pin = {content: 'coverage/phase1.json', dataset: {
    sha256: createHash('sha256').update(bytes).digest('hex'),
  }};
  let attempts = 0, finishFetch;
  const { calls, document, run } = page('?q=Alpha', url => url === 'search-index.json' ? [criterion, benefit] : [], {
    pin, controller: {paintState: node => { node.textContent = '시행 중'; }, refreshLinks() {}},
    fetch: () => new Promise(resolve => { finishFetch = resolve; attempts++; }),
  });
  const awaitCoverage = async state => {
    for (let attempt = 0; attempt < 100 && run('data.coverage.state') !== state; attempt++) {
      await new Promise(resolve => setTimeout(resolve, 5));
    }
    assert.equal(run('data.coverage.state'), state);
  };
  await settled();
  assert.equal(run('data.criteria.state'), 'ready');
  assert.equal(run('view.criteria.length'), 2);
  finishFetch({ok: true, arrayBuffer: async () => new Uint8Array([1]).buffer});
  await awaitCoverage('failed');
  assert.equal(run('view.criteria.length'), 2);
  assert.match(document.getElementById('sec-criteria').textContent, /Alpha 기준/);
  const retry = document.getElementById('recovery-coverage').children[1].children.at(-1);
  retry.fire('click');
  finishFetch({ok: true, arrayBuffer: async () => bytes.buffer});
  await awaitCoverage('ready');
  assert.equal(attempts, 2);
  assert.equal(calls.filter(call => call.url === 'search-index.json').length, 1);
  const results = document.getElementById('sec-criteria').textContent;
  assert.match(results, /Alpha 정규화.*시행 중.*치료재료 › 제4장 처치 및 수술료 등/);
  assert.equal(document.getElementById('recovery-coverage'), null);
  assert.equal(run("matching(data.criteria.rows,['제4장 처치 및 수술료 등']).length"), 1);
  assert.equal(run("matching(data.criteria.rows,['4. 처치 및 수술료 등']).length"), 1);
});


test('canonical chapter phrases match and rank as classifications alongside original paths', () => {
  const { run } = page();
  const chapter = '제4장 처치 및 수술료 등';
  const original = '4. 처치 및 수술료 등';
  const rows = [
    {...criterion, key: 'class', class_header: original, classDisplay: `치료재료 › ${chapter}`},
    {...criterion, key: 'body', effective_date: '20260201', body: chapter},
    {...criterion, key: 'title', title: chapter, effective_date: '20251201'},
  ];
  run(`const chapterRows=${JSON.stringify(rows)}.map(searchableCriterion);`);
  const keys = term => JSON.parse(run(`JSON.stringify(groupCriteria(
    matching(chapterRows,[${JSON.stringify(term)}]),[${JSON.stringify(term)}]).map(group=>group[0].key))`));
  assert.deepEqual(keys(chapter), ['title', 'class', 'body']);
  assert.deepEqual(keys(original), ['class']);
});
