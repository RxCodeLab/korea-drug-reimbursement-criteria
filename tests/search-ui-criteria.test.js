const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, criterion } = require('./search-ui-helpers.js');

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
