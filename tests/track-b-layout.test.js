const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const { page, settled, criterion } = require('./search-ui-helpers.js');
const coverage = require('../drug_criteria/site/assets/coverage-date.js');

const book = {
  ...criterion, title: 'atezolizumab주1+etoposide+carboplatin', series: 'hira_onc',
  effective_date: '', baseline_date: '20251001', end_unknown: true, book_pages: [17, 17],
  class_header: 'Ⅰ. 항암요법 › 주요 암종별 항암요법 › 1. 소세포폐암(Small Cell Lung Cancer) › 2. 일차요법(primary therapy) › 가. 투여단계: 1차(first-line)',
  hira_url: 'https://www.hira.or.kr/book.pdf#page=25', link_only: true, body: '',
};
const unspecified = {
  ...book, key: 'b', title: 'carboplatin',
  class_header: book.class_header.split(' › ').slice(0, -1).join(' › '),
};
const other = { ...criterion, key: 'c', title: 'carboplatin 약제' };

function setup(params, mobile = false, documents = []) {
  return page('?' + new URLSearchParams({ q: 'carboplatin', date: '20191101', ...params }),
    url => {
      if (url === 'search-index.json') return [book, unspecified, other];
      if (url.startsWith('mfds/grams/')) return { build: 'current', grams: {} };
      if (url === 'documents-index.json') return documents;
      return [];
    }, {}, { filters: true, mobile });
}

test('address filters restore the exact oncology match and its official link and clear without disturbing the date', async () => {
  let finishDocuments;
  const delayed = new Promise(resolve => { finishDocuments = resolve; });
  const { nodes, document, run } = setup({ cancer: '소세포폐암', line: '1차' }, false, delayed);
  await settled();
  const section = document.getElementById('sec-criteria');
  assert.equal(section.firstElementChild.textContent, '급여기준');
  assert.equal(run('view.criteria.length'), 1);
  const facts = section.children[1].children[1].firstElementChild;
  assert.equal(facts.children[0].textContent, '심평원 항암요법');
  assert.equal(facts.children[1].textContent, '약제 · 소세포폐암 · 1차');
  assert.match(facts.textContent, /^심평원 항암요법.*시행일 미상.*책자 17쪽.*해당일 확인 불가$/);
  assert.match(section.textContent, /종료일 미확인/);
  assert.equal(facts.children[3].firstElementChild.href, book.hira_url);
  assert.equal(section.children[1].children[1].children.some(element => element.tagName === 'DETAILS'), false);
  finishDocuments([{ ...other, key: 'doc', role: '개정문', ordinal: 1 }]);
  await settled();
  assert.equal(document.getElementById('sec-docs').hidden, true);
  assert.equal(section.firstElementChild.textContent, '급여기준 1개');
  nodes.get('#search-filters').children[2].children.at(-1).fire('click');
  assert.equal(run('location.search'), '?q=carboplatin&date=20191101');
  assert.equal(run('view.criteria.length'), 3);
  assert.equal(document.getElementById('sec-docs').hidden, false);
});

test('desktop chips update immediately and mobile choices apply as a batch', async () => {
  for (const mobile of [false, true]) {
    const { nodes, run } = setup({}, mobile);
    await settled();
    const [toggle, panel, selected] = nodes.get('#search-filters').children;
    if (mobile) {
      assert.equal(panel.hidden, true);
      toggle.fire('click');
      assert.equal(panel.hidden, false);
    }
    const [fields, apply] = panel.children;
    const [area, type, cancer, line] = fields.children.map(label => label.children[1]);
    area.value = '약제';
    area.fire('change');
    type.value = '급여기준 · 심평원 항암요법';
    type.fire('change');
    assert.equal(run('view.criteria.length'), mobile ? 3 : 2);
    cancer.value = '소세포폐암';
    cancer.fire('change');
    line.value = '1차';
    line.fire('change');
    if (mobile) {
      assert.equal(selected.children.length, 0);
      assert.equal(run("location.searchParams.has('line')"), false);
      apply.fire('click');
      assert.equal(panel.hidden, true);
    }
    assert.equal(run('view.criteria.length'), 1);
    assert.equal(run("location.searchParams.get('line')"), '1차');
    selected.children[3].fire('click');
    assert.equal(run('view.criteria.length'), 2);
    assert.equal(run("location.searchParams.has('line')"), false);
  }
});

test('the detail layout promotes the supported revision, preserves conflicts, and opens deep links', () => {
  const layout = fs.readFileSync(require.resolve('../drug_criteria/site/assets/criterion-layout.js'), 'utf8');
  const { element } = page();
  const current = element('section'), history = element('section'), note = element('p');
  const reviewed = [
    { kind: 'operative', valid_from: '20191101', conflicts: [['20191115', '20261201']], proof: [{ checked_through: '20261130' }] },
    { kind: 'operative', valid_from: '20190801', valid_to: '20191101', proof: [{ checked_through: '20261130' }] },
  ];
  const editions = reviewed.map((_, index) => {
    const details = element('details'), target = element('h3'), state = element('span');
    target.id = 'revision-' + (index + 1);
    target.closest = () => details;
    details.append(target);
    details.querySelector = () => state;
    return details;
  });
  current.append(editions[0]);
  history.append(editions[1]);
  const nodes = {
    'criterion-current': current, 'criterion-history': history, 'criterion-date-status': note,
    'revision-1': editions[0].firstElementChild, 'revision-2': editions[1].firstElementChild,
  };
  let change, hashchange;
  const location = { hash: '' };
  vm.runInNewContext(layout, {
    document: { getElementById: id => nodes[id], querySelectorAll: () => editions, addEventListener() {} },
    window: { addEventListener: (_, callback) => { hashchange = callback; } },
    coverageDate: { onChange: callback => { change = callback; } }, location,
  });
  function select(date) {
    editions.forEach((edition, index) => {
      const state = edition.querySelector();
      state.textContent = coverage.state(reviewed[index], date);
      state.dataset.active = String(state.textContent === '시행 중');
    });
    change(date);
  }
  select('20191031');
  assert.deepEqual(current.children, [editions[1]]);
  assert.equal(editions[1].open, true);
  assert.equal(editions[0].open, false);
  select('20191101');
  assert.deepEqual(current.children, [editions[0]]);
  assert.equal(editions[0].open, true);
  assert.equal(editions[1].open, false);
  select('20191115');
  assert.match(note.textContent, /적용판을 확인할 수 없습니다/);
  assert.equal(editions[0].querySelector().textContent, '이력 상충');
  assert.equal(editions[0].open, false);
  location.hash = '#revision-2';
  hashchange();
  assert.equal(editions[1].open, true);
  assert.equal(nodes['revision-2'].scrolled, true);
});

test('a reviewed succession names the other page only on its side of the boundary', () => {
  const read = name => fs.readFileSync(require.resolve(`../drug_criteria/site/assets/${name}`), 'utf8');
  const proof = [{ checked_through: '20261130' }];
  const pages = [
    { relation: 'successor', status: '선택한 진료일에는 이 기준이 종료되고 치료재료 기준으로 이어졌습니다.',
      members: [{ kind: 'operative', valid_from: '20190801', valid_to: '20191101', proof },
                { kind: 'observation', valid_from: '', valid_to: '20190801', proof: [] }],
      expected: { 20191031: '선택한 진료일에 시행 중', 20191101: 'status', 20191231: 'status' } },
    { relation: 'predecessor', status: '선택한 진료일은 이 기준의 시행 전입니다. 이전 행위 기준을 확인하세요.',
      members: [{ kind: 'operative', valid_from: '20191101', proof },
                { kind: 'observation', valid_from: '', valid_to: '20191101', proof: [] }],
      expected: { 20190101: 'status', 20191031: 'status', 20191101: '선택한 진료일에 시행 중' } },
  ];
  for (const spec of pages) {
    const { element } = page();
    const current = element('section'), history = element('section'), note = element('p'), link = element('p');
    Object.assign(link.dataset, { relation: spec.relation, effective: '20191101', status: spec.status });
    const states = spec.members.map(() => element('span'));
    const editions = states.map(state => {
      const details = element('details');
      details.querySelector = () => state;
      return details;
    });
    const listeners = [];
    const nodes = { 'criterion-current': current, 'criterion-history': history, 'criterion-date-status': note };
    const context = vm.createContext({
      document: {
        getElementById: id => nodes[id], addEventListener() {},
        querySelectorAll: selector => ({ '[data-criterion-edition]': editions, '[data-succession]': [link] })[selector] ?? states,
      },
      window: { addEventListener() {} }, location: { hash: '' },
      coverageDate: { onChange: callback => { listeners.push(callback); } },
    });
    vm.runInContext(read('criterion-layout.js'), context);
    vm.runInContext(read('criterion-succession.js'), context);
    for (const [date, text] of Object.entries(spec.expected)) {
      states.forEach((state, index) => {
        state.textContent = coverage.state(spec.members[index], date);
        state.dataset.active = String(state.textContent === '시행 중');
      });
      for (const listener of listeners) listener(date);
      assert.equal(note.textContent, text === 'status' ? spec.status : text, `${spec.relation} ${date}`);
      assert.equal(note.hidden, false);
    }
    for (const listener of listeners) listener('');
    assert.equal(note.hidden, true);
  }
});

test('section hashes focus and scroll to headings on load and jump menu activation', () => {
  const layout = fs.readFileSync(require.resolve('../drug_criteria/site/assets/criterion-layout.js'), 'utf8');
  const { element, document } = page();
  const nodes = {};
  for (const id of ['criterion-current', 'criterion-history']) {
    const section = element('section');
    section.append(element('h2'));
    section.querySelector = selector => selector === ':scope > h2[tabindex="-1"]' ? section.firstElementChild : null;
    nodes[id] = section;
  }
  const [current, history] = Object.values(nodes).map(section => section.firstElementChild);
  const location = { hash: '#criterion-history' };
  let click, hashchange;
  vm.runInNewContext(layout, {
    document: { getElementById: id => nodes[id], querySelectorAll: () => [], addEventListener: (_, callback) => { click = callback; } },
    window: { addEventListener: (_, callback) => { hashchange = callback; } },
    coverageDate: { onChange() {} }, location,
  });
  assert.equal(document.activeElement, history);
  assert.equal(history.scrolled, true);

  const link = element('a');
  link.href = '#criterion-current';
  link.closest = () => element('nav');
  const event = { target: { closest: () => link }, button: 0, preventDefault() { this.defaultPrevented = true; } };
  click({ ...event, ctrlKey: true });
  assert.equal(location.hash, '#criterion-history');
  click(event);
  assert.equal(event.defaultPrevented, true);
  assert.equal(location.hash, '#criterion-current');
  hashchange();
  assert.equal(document.activeElement, current);
  assert.equal(current.scrolled, true);

  link.focus();
  click({ ...event, defaultPrevented: false });
  assert.equal(document.activeElement, current);
});

test('with no edition in force the undecided edition with the latest proof, then the latest start, leads', () => {
  const read = name => fs.readFileSync(require.resolve(`../drug_criteria/site/assets/${name}`), 'utf8');
  const cases = [
    { name: 'notice first, book proven later',
      editions: [{ status: '해당일 확인 불가', provenState: '시행 중', provenDate: '20210101', checked: '20210101', start: '20210101' },
                 { status: '해당일 확인 불가', provenState: '시행 중', provenDate: '20260701', checked: '20260701', start: '20260701' },
                 { status: '종료', checked: '20201231', start: '20200101' }],
      lead: 1, note: '2026-07-01' },
    { name: 'ended edition first, amendment proven latest',
      editions: [{ status: '종료', checked: '20261201', start: '20240901' },
                 { status: '해당일 확인 불가', provenState: '시행 중', provenDate: '20260701', checked: '20260701', start: '20260701' },
                 { status: '해당일 확인 불가', provenState: '시행 중', provenDate: '20261201', checked: '20261201', start: '20261201' }],
      lead: 2, note: '2026-12-01' },
    { name: 'same proof date, later start',
      editions: [{ status: '해당일 확인 불가', provenState: '시행 중', provenDate: '20260701', checked: '20260701', start: '20210101' },
                 { status: '해당일 확인 불가', provenState: '시행 중', provenDate: '20260701', checked: '20260701', start: '20250101' }],
      lead: 1, note: '2026-07-01' },
    { name: 'no undecided edition keeps page order',
      editions: [{ status: '종료', checked: '20201231', start: '20200101' }, { status: '종료', checked: '20251231', start: '20210101' }],
      lead: 0, note: '' },
  ];
  for (const spec of cases) {
    const { element } = page();
    const current = element('section'), history = element('section'), note = element('p');
    const states = spec.editions.map(values => {
      const state = element('span');
      Object.assign(state.dataset, values, { active: 'false' });
      state.textContent = values.status;
      return state;
    });
    const editions = states.map(state => {
      const details = element('details');
      details.querySelector = () => state;
      return details;
    });
    const listeners = [];
    const nodes = { 'criterion-current': current, 'criterion-history': history, 'criterion-date-status': note };
    const context = vm.createContext({
      document: {
        getElementById: id => nodes[id], addEventListener() {},
        querySelectorAll: selector => ({ '[data-criterion-edition]': editions })[selector] ?? [],
      },
      window: { addEventListener() {} }, location: { hash: '' },
      coverageDate: { onChange: callback => { listeners.push(callback); } },
      CoverageDate: coverage,
    });
    vm.runInContext(read('criterion-layout.js'), context);
    for (const listener of listeners) listener('20261208');
    editions.forEach((edition, index) => {
      assert.equal(edition.parentElement, index === spec.lead ? current : history, `${spec.name} ${index}`);
    });
    if (spec.note) assert.equal(note.textContent, '', spec.name);
  }
});
