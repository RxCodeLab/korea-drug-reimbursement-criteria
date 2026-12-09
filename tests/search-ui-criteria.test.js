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
  assert.match(revision.firstElementChild.textContent, /2026-01-01 시행 · 신설 · 고시 제2026-1호.*최근 개정 2026-02-01 시행/);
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
  const section = document.getElementById('sec-criteria');
  const drugCard = section.children.find(node => node.firstElementChild?.textContent === 'Alpha');
  const benefitCard = section.children.find(node => node.firstElementChild?.textContent === 'Alpha 기준');
  const body = card => card.children[1].children.find(node => node.tagName === 'DETAILS');
  for (const card of [drugCard, benefitCard]) {
    body(card).open = true;
    body(card).fire('toggle');
  }
  const retry = document.getElementById('recovery-coverage').children[1].children.at(-1);
  retry.fire('click');
  body(benefitCard).firstElementChild.focus();
  finishFetch({ok: true, arrayBuffer: async () => bytes.buffer});
  await awaitCoverage('ready');
  assert.equal(attempts, 2);
  assert.equal(calls.filter(call => call.url === 'search-index.json').length, 1);
  assert.equal(document.getElementById('sec-criteria'), section);
  assert.ok(section.children.includes(drugCard));
  assert.equal(body(drugCard).open, true);
  const updatedCard = section.children.find(node => node.firstElementChild?.textContent === 'Alpha 정규화');
  assert.equal(body(updatedCard).open, true);
  assert.equal(document.activeElement, body(updatedCard).firstElementChild);
  const results = section.textContent;
  assert.match(results, /Alpha 정규화.*시행 중.*치료재료 › 제4장 처치 및 수술료 등/s);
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


test('a classification search keeps the empty result provisional through failure and retry', async () => {
  const { createHash } = require('node:crypto');
  const chapter = '제4장 처치 및 수술료 등';
  const benefit = {...criterion, key: 'b', series: 'mohw_benefit', sequence: '210:def',
    class_header: 'Ⅲ. 치료재료 › 4. 처치 및 수술료 등'};
  const member = {item_id: 'b', revision_id: 'def', title_display: benefit.title,
    path_display: ['치료재료', chapter], kind: 'operative', proof: []};
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [member]}));
  const pin = {content: 'coverage/phase1.json', dataset: {sha256: createHash('sha256').update(bytes).digest('hex')}};
  let finish;
  const { nodes, document, run } = page('?q='+encodeURIComponent(chapter),
    url=>url==='search-index.json'?[benefit]:url.startsWith('mfds/grams/')?{build:'current',grams:{}}:[], {
      pin, useDateController: true, fetch: () => new Promise(resolve => { finish = resolve; }),
    });
  const status = nodes.get('#status');
  await settled();
  assert.equal(run('data.documents.state'), 'ready');
  assert.match(status.textContent, /수록 범위 자료를 불러오는 중/);
  assert.doesNotMatch(status.textContent, /결과 없음/);
  finish({ok: false});
  await settled();
  assert.match(status.textContent, /현재 불러온 검색 자료에서 일치 결과 없음/);
  const retry = document.getElementById('recovery-coverage').children[1].children.at(-1);
  retry.fire('click');
  assert.doesNotMatch(status.textContent, /결과 없음/);
  finish({ok: true, arrayBuffer: async () => bytes.buffer});
  for(let i=0;i<50&&run('data.coverage.state')!=='ready';i++){
    await new Promise(resolve=>setTimeout(resolve,5));
  }
  assert.equal(run('view.criteria[0][0].key'), 'b');
  assert.doesNotMatch(status.textContent, /결과 없음/);
});

test('a delayed overlay keeps open legacy cards, pagination, and focused results', async () => {
  const { createHash } = require('node:crypto');
  const rows = Array.from({length: 110}, (_, index) => ({
    ...criterion, key: String(index), title: `Alpha ${String(index).padStart(3,'0')}`,
  }));
  const benefit = {...criterion, key:'benefit', title:' 다른 기준 ', series:'mohw_benefit',sequence:'210:def'};
  const member = {item_id:'benefit',revision_id:'def',title_display:'Alpha',path_display:['치료재료'],
    kind:'operative',proof:[]};
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version:1,benefit_members:[member]}));
  const pin = {content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}};
  let finish;
  const { document, nodes, run } = page('?q=Alpha',
    url=>url==='search-index.json'?[...rows,benefit]:[],{
      pin,useDateController:true,fetch:()=>new Promise(resolve=>{finish=resolve}),
    });
  await settled();
  const section = document.getElementById('sec-criteria');
  assert.match(nodes.get('#result-counts').textContent, /110개.*현재 검색 자료/);
  const more = section.children.at(-1);
  more.fire('click');
  const card = section.children[51];
  const details = card.children[1].children.find(node=>node.tagName==='DETAILS');
  details.open = true;
  details.fire('toggle');
  details.firstElementChild.focus();
  finish({ok:true,arrayBuffer:async()=>bytes.buffer});
  for (let i=0;i<50&&run('data.coverage.state')!=='ready';i++) {
    await new Promise(resolve=>setTimeout(resolve,5));
  }
  assert.equal(document.getElementById('sec-criteria'),section);
  assert.equal(section.children[52],card);
  assert.equal(details.open,true);
  assert.equal(document.activeElement,details.firstElementChild);
  assert.equal(more.textContent,'남은 급여기준 11개 더 보기');
  assert.equal(nodes.get('#result-counts').textContent,'급여기준 111개');
});

test('the empty-state scope href carries date and query before navigation', async () => {
  const {createHash} = require('node:crypto');
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [], sources: []}));
  const pin = {content: 'coverage/phase1.json', dataset: {sha256: createHash('sha256').update(bytes).digest('hex')}};
  const {nodes, run} = page('?q=Alpha&date=20260102', url =>
    url.startsWith('mfds/grams/') ? {build: 'current', grams: {}} : [], {
      pin, useDateController: true,
      fetch: async () => ({ok: true, arrayBuffer: async () => bytes.buffer}),
    });
  const status = nodes.get('#status');
  for (let attempt = 0; attempt < 50 && !status.querySelector(':scope>.empty'); attempt++) {
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  const empty = status.querySelector(':scope>.empty');
  const link = empty.children[2].firstElementChild;
  assert.equal(link.href, 'https://test.invalid/coverage/index.html?date=20260102&q=Alpha');
  run("location.search='?q=Alpha&date=20260103'; coverageDates.refreshLinks()");
  assert.equal(link.href, 'https://test.invalid/coverage/index.html?date=20260103&q=Alpha');
});

test('criterion history hrefs carry date and query before navigation, including after pagination', async () => {
  const rows = Array.from({length: 55}, (_, index) => ({
    ...criterion,key:String(index),page_path:`criteria/${index}.html`,
  }));
  const pin = {content:'coverage/phase1.json',dataset:{}};
  const { document, nodes, run } = page('?q=Alpha&date=20260101',
    url=>url==='search-index.json'?rows:[],{
      pin,useDateController:true,fetch:()=>new Promise(()=>{}),
    });
  await settled();
  const section = document.getElementById('sec-criteria');
  const link = card=>card.firstElementChild.firstElementChild;
  const first = link(section.children[1]);
  assert.equal(first.dataset.coverageLink,'');
  assert.equal(new URL(first.href).search,'?date=20260101&q=Alpha');
  section.children.at(-1).fire('click');
  const later = link(section.children[51]);
  assert.equal(new URL(later.href).search,'?date=20260101&q=Alpha');
  run("location.search='?date=20260102&q=Alpha'; coverageDates.refreshLinks()");
  assert.equal(new URL(later.href).search,'?date=20260102&q=Alpha');
  const input = nodes.get('#q');
  input.value = 'alpha';
  input.fire('input');
  assert.equal(new URL(first.href).search,'?date=20260102&q=alpha');
  run("location.search='?q=alpha'; coverageDates.refreshLinks()");
  assert.equal(new URL(later.href).search,'?q=alpha');
});

test('pagination restores an open card displaced by the overlay while focus is elsewhere', async () => {
  const { createHash } = require('node:crypto');
  const rows = Array.from({length:55}, (_, index) => ({
    ...criterion,key:String(index),title:`Alpha ${String(index).padStart(3,'0')}`,
  }));
  const benefit = {...criterion,key:'benefit',title:'다른 기준',series:'mohw_benefit',sequence:'210:def'};
  const member = {item_id:'benefit',revision_id:'def',title_display:'Alpha',path_display:['치료재료'],
    kind:'operative',proof:[]};
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version:1,benefit_members:[member]}));
  const pin = {content:'coverage/phase1.json',dataset:{sha256:createHash('sha256').update(bytes).digest('hex')}};
  let finish;
  const {document,run} = page('?q=Alpha',url=>url==='search-index.json'?[...rows,benefit]:[],{
    pin,useDateController:true,fetch:()=>new Promise(resolve=>{finish=resolve}),
  });
  await settled();
  const section = document.getElementById('sec-criteria');
  const details = card=>card.children[1].children.find(node=>node.tagName==='DETAILS');
  const displaced = section.children[50];
  details(displaced).open = true;
  details(displaced).fire('toggle');
  const focused = section.children[1].firstElementChild;
  focused.focus();
  finish({ok:true,arrayBuffer:async()=>bytes.buffer});
  for(let i=0;i<50&&run('data.coverage.state')!=='ready';i++){
    await new Promise(resolve=>setTimeout(resolve,5));
  }
  assert.equal(document.activeElement,focused);
  assert.ok(!section.children.includes(displaced));
  section.children.at(-1).fire('click');
  const restored = section.children[51];
  assert.equal(restored.firstElementChild.textContent,'Alpha 049');
  assert.equal(details(restored).open,true);
});

test('in-force switch removes unsupported criterion cards from the rendered results', async () => {
  const { createHash } = require('node:crypto');
  const rows = [criterion, {...criterion, key: 'b', title: 'Alpha history'}];
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [], date_members: [
    {item_id: 'a', revision_id: '1', kind: 'operative', valid_from: '20260101',
      proof: [{checked_through: '20261231'}]},
  ]}));
  const pin = {content: 'coverage/phase1.json', dataset: {sha256: createHash('sha256').update(bytes).digest('hex')}};
  let enabled = false, update, day = '20260102';
  const { document, run } = page('?q=Alpha', url => url === 'search-index.json' ? rows : [], {
    pin, fetch: async () => ({ok: true, arrayBuffer: async () => bytes.buffer}),
    controller: {current: () => day, inForceOnly: () => enabled,
      onChange: callback => {update = callback}, paintState() {}, refreshLinks() {}},
  }, {filters: true});
  await settled();
  await settled();
  assert.equal(run('data.coverage.state'), 'ready');
  assert.match(document.getElementById('sec-criteria').textContent, /Alpha history/);
  enabled = true;
  update(day);
  assert.equal(run('view.criteria.length'), 1);
  assert.doesNotMatch(document.getElementById('sec-criteria').textContent, /Alpha history/);
  day = '20100101';
  update(day);
  assert.equal(document.getElementById('sec-criteria'), null);
});

test('oncology care-date filter excludes a regimen past the certified horizon', async () => {
  const coverage = require('../drug_criteria/site/assets/coverage-date.js');
  const row = {...criterion, series:'hira_onc', title:'Alpha regimen', link_only:true,
    notice_checked_through:'20261207', notice_earlier_unknown:true, notice_intervals:[['20260101',null]]};
  let day = '20261207', enabled = true, update;
  const controller = {current:() => day, inForceOnly:() => enabled, onChange:callback => {update=callback},
    paintState:node => {node.textContent=coverage.state(coverage.noticeMember(row),day)},refreshLinks() {}};
  const {document,run} = page('?q=Alpha', url => url==='search-index.json'?[row]:[], {controller}, {filters:true});
  await settled();
  assert.equal(run('view.criteria.length'),1);
  assert.match(document.getElementById('sec-criteria').textContent,/시행 중/);
  day = '20261208';
  update(day);
  assert.equal(run('view.criteria.length'),0);
  enabled = false;
  update(day);
  assert.match(document.getElementById('sec-criteria').textContent,/해당일 확인 불가/);
});

async function datedCriteriaPage(query, day, rows, dates) {
  const {createHash} = require('node:crypto');
  const dateMembers = rows.map((row, index) => ({
    item_id: row.key, revision_id: row.sequence, kind: 'operative',
    valid_from: dates[index][0], valid_to: dates[index][1],
    proof: [{checked_through: '20261208'}],
  }));
  const bytes = new TextEncoder().encode(JSON.stringify({schema_version: 1, benefit_members: [], date_members: dateMembers}));
  const pin = {content: 'coverage/phase1.json', dataset: {sha256: createHash('sha256').update(bytes).digest('hex')}};
  const params = new URLSearchParams({q: query, date: day, in_force: '1'});
  const result = page(`?${params}`, url => url === 'search-index.json' ? rows : [], {
    pin, fetch: async () => ({ok: true, arrayBuffer: async () => bytes.buffer}),
    controller: {current: () => day, inForceOnly: () => true, paintState() {}, refreshLinks() {}},
  }, {filters: true});
  for (let attempt = 0; attempt < 100 && result.run('data.coverage.state') !== 'ready'; attempt++) {
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.equal(result.run('data.coverage.state'), 'ready');
  return result;
}

test('dated exact codes and notice numbers belong to the active citing edition', async () => {
  const edition = (key, sequence, date, notice, codes) => ({
    ...criterion, key, sequence, effective_date: date, notice_number: notice, cited_codes: codes,
  });
  const rows = [
    edition('Dupilumab', '1', '20250301', '2025-34', ['2025-34']),
    edition('Dupilumab', '2', '20260101', '2025-224', ['2025-224', '가25']),
    edition('Tocilizumab', '3', '20240101', '2023-296', ['2023-296']),
    edition('Tocilizumab', '4', '20260401', '2026-69', ['2026-69']),
  ];
  const dates = [['20250301', '20260101'], ['20260101', null],
    ['20240101', '20260401'], ['20260401', null]];
  for (const [query, day] of [['가25', '20250501'], ['2026-69', '20240101']]) {
    const {run} = await datedCriteriaPage(query, day, rows, dates);
    assert.equal(run("view.criteria.filter(group=>group.tier==='exact_code').length"), 0, `${query} on ${day}`);
  }
  const {run, document} = await datedCriteriaPage('가25', '20260101', rows, dates);
  assert.equal(run('view.criteria[0].tier'), 'exact_code');
  assert.equal(run('view.criteria[0][0].notice_number'), '2025-224');
  assert.match(document.getElementById('sec-criteria').textContent, /2025-224/);
});

test('search uses all nine verified start exceptions in place of the default notice date', async () => {
  const groups = [
    ['20191201', '20191205', '2019-252', ['Methylphenidate ER', 'Methylphenidate IR', 'Atomoxetine',
      'Clonidine', 'Somatropin ER', 'Somatropin']],
    ['20200501', '20200508', '2020-79', ['액제형 철분제제', '철분주사제']],
    ['20240601', '20250101', '2024-100', ['GnRH agonist']],
  ];
  for (const [defaultDay, startDay, notice, titles] of groups) {
    const rows = titles.map((title, index) => ({...criterion, key: title, title, sequence: String(index),
      effective_date: defaultDay, notice_number: notice}));
    const dates = titles.map(() => [startDay, null]);
    const asQuery = day => day.replace(/^(....)(..)(..)$/, '$1-$2-$3');
    const corrected = await datedCriteriaPage(asQuery(startDay), startDay, rows, dates);
    assert.equal(corrected.run('view.criteria.length'), titles.length, notice);
    const fallback = await datedCriteriaPage(asQuery(defaultDay), startDay, rows, dates);
    assert.equal(fallback.run('view.criteria.length'), 0, notice);
  }
});
