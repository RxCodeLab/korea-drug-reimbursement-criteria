const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const core = require('../assets/search-core.js');

const script = fs.readFileSync(require.resolve('../assets/search-ui/order.txt'), 'utf8')
  .trim().split('\n').slice(1)
  .map(name => fs.readFileSync(require.resolve('../assets/' + name), 'utf8')).join('')
  .replace('__ACTION_LABELS__', '{}').replace('__ROLE_RANKS__', '{}')
  .replace('__PRODUCT_SUFFIXES__', '[]').replace('__MFDS_BUILD__', '"current"');

function page(search = '', respond = () => []) {
  const nodes = new Map(), calls = [], urls = [];
  const descendants = node => node.children.flatMap(child => typeof child === 'object' ? [child, ...descendants(child)] : []);
  const document = {
    title: '검색', body: { style: new Map() }, querySelector: key => nodes.get(key),
    getElementById: key => nodes.get('#' + key) || ['#results', '#section-recovery']
      .flatMap(selector => descendants(nodes.get(selector))).find(node => node.id === key) || null,
  };
  document.body.style.setProperty = document.body.style.set.bind(document.body.style);
  function element(tag) {
    const listeners = {};
    const node = {
      tagName: tag.toUpperCase(), children: [], hidden: false, style: {}, value: '', dataset: {},
      get childElementCount() { return this.children.length; },
      get firstElementChild() { return this.children[0]; },
      get textContent() { return this.children.map(child => typeof child === 'object' ? child.textContent : child).join(''); },
      set textContent(text) { this.replaceChildren(); if (text) this.children.push(text); },
      append(...children) { for (const child of children) this.insertBefore(child, null); },
      replaceChildren(...children) {
        for (const child of [...this.children]) child.remove?.();
        this.children = [];
        this.append(...children);
      },
      prepend(child) { this.insertBefore(child, this.firstElementChild); },
      before(child) { this.parentElement.insertBefore(child, this); },
      after(child) {
        const siblings = this.parentElement.children;
        this.parentElement.insertBefore(child, siblings[siblings.indexOf(this) + 1]);
      },
      insertBefore(child, before) {
        if (child === before) return;
        if (child.tagName === '#FRAGMENT') {
          for (const entry of [...child.children]) this.insertBefore(entry, before);
          return;
        }
        child.remove?.();
        const at = before ? this.children.indexOf(before) : this.children.length;
        this.children.splice(at, 0, child);
        if (typeof child === 'object') child.parentElement = this;
      },
      remove() {
        if (!this.parentElement) return;
        this.parentElement.children.splice(this.parentElement.children.indexOf(this), 1);
        this.parentElement = null;
        if (document.activeElement === this) document.activeElement = null;
      },
      querySelector(selector) {
        if (selector === ':scope>.empty') return this.children.find(child => child.className === 'empty');
        return null;
      },
      addEventListener(type, listener) { listeners[type] = listener; },
      fire(type, event = {}) { listeners[type](event); },
      focus() { document.activeElement = this; },
      select() { this.selected = true; },
      blur() { document.activeElement = null; },
      scrollIntoView() { this.scrolled = true; },
      getBoundingClientRect() { return { height: this.height || 0 }; },
      setAttribute(key,value) { (this.attributes ??= {})[key]=value; },
      getAttribute(key) { return this.attributes?.[key]; },
    };
    return node;
  }
  document.createElement = element;
  document.createTextNode = text => text;
  document.createDocumentFragment = () => element('#fragment');
  for (const key of ['#q', '.bar', '.bar-input', '#search-guidance', '.scope', '#query-help', '#result-counts', '#status', '#results', '#intro',
    '#search-recovery', '#section-recovery', '#catalog-stats']) nodes.set(key, element('div'));
  nodes.get('.bar').height = 85.5;
  nodes.get('.bar-input').height = 53.5;
  nodes.get('.bar-input').append(nodes.get('#q'));
  const guidance = nodes.get('#search-guidance'), main = element('main');
  guidance.append(nodes.get('.scope'), nodes.get('#query-help'));
  main.append(nodes.get('#results'), nodes.get('#section-recovery'));
  element('body').append(guidance, nodes.get('#intro'), main);
  let resize;
  const observed = [];
  const context = vm.createContext({
    SearchCore: core, document, URL, URLSearchParams, AbortController,
    ResizeObserver: class {
      constructor(callback) { resize = callback; }
      observe(node) { observed.push(node); }
    },
    location: { pathname: '/', search },
    history: { replaceState: (_, __, url) => urls.push(url) },
    fetch: async (url, options) => {
      calls.push({ url, options });
      return { ok: true, json: async () => respond(url, options) };
    },
    setTimeout, clearTimeout, matchMedia: query => ({ matches: query.includes('coarse') }), console,
  });
  const run = code => vm.runInContext(code, context);
  run(script);
  return { run, calls, urls, nodes, document, element, resize, observed };
}

const settled = () => new Promise(resolve => setImmediate(resolve));

test('an empty page leaves document loading idle until a search', async () => {
  const { calls, run } = page();
  await settled();
  assert.deepEqual(calls.map(call => call.url), ['search-index.json']);
  run("q.value='20260101';q.fire('keydown',{key:'Enter'})");
  await settled();
  assert.deepEqual(calls.map(call => call.url), ['search-index.json', 'documents-index.json']);
});

test('a URL search starts criteria and product requests before documents', async () => {
  const { calls } = page('?q=abcd', url => {
    if (url === 'search-index.json') return new Promise(() => {});
    return { build: 'current', grams: {} };
  });
  assert.ok(calls.some(call => call.url.startsWith('mfds/grams/')));
  assert.ok(calls.some(call => call.url === 'search-index.json'));
  assert.ok(calls.every(call => call.url !== 'documents-index.json'));
  await settled();
});

test('only a completed empty search shows one zero-result heading and an edit action', async () => {
  let finishDocuments;
  const documents = new Promise(resolve => { finishDocuments = resolve; });
  const { nodes, document, run } = page('?q=20260101', url => url === 'documents-index.json' ? documents : []);
  const status = nodes.get('#status');
  await settled();
  assert.doesNotMatch(status.textContent, /0건/);
  finishDocuments([]);
  await settled();
  const empty = status.firstElementChild;
  assert.equal(empty.className, 'empty');
  assert.equal(empty.firstElementChild.tagName, 'H2');
  assert.equal(empty.firstElementChild.textContent, '일치 결과 0건');
  assert.equal(status.textContent.match(/0건/g).length, 1);
  assert.doesNotMatch(nodes.get('#results').textContent, /0건/);
  run('renderStatus()');
  assert.deepEqual(status.children, [empty]);
  const edit = empty.children.at(-1), input = nodes.get('#q');
  edit.fire('click');
  assert.equal(document.activeElement, input);
  assert.equal(input.selected, true);
});

test('jumping focuses the target and paging focuses the first added result', () => {
  const { nodes, document, run, element } = page();
  const target = element('section');
  nodes.set('#section', target);
  const jump = run("jump('결과 보기','section')");
  jump.fire('click', { preventDefault() {} });
  assert.equal(document.activeElement, target);
  assert.equal(target.tabIndex, -1);
  assert.ok(target.scrolled);
  const section = run("const section=el('section');paged(section,3,2,(i,frag)=>frag.append(el('article',String(i))),String);section");
  const more = section.children.at(-1);
  more.focus();
  more.fire('click');
  assert.equal(document.activeElement, section.children[2]);
  assert.equal(section.children[2].textContent, '2');
  assert.ok(more.hidden);
});

test('composing Enter neither searches nor blurs the input', () => {
  const { nodes, run, document } = page();
  const input = nodes.get('#q');
  input.focus();
  input.value = '20260101';
  input.fire('keydown', { key: 'Enter', isComposing: true });
  assert.equal(document.activeElement, input);
  assert.equal(run('view'), null);
  input.fire('keydown', { key: 'Enter', isComposing: false });
  assert.equal(run('view.query'), '20260101');
  assert.equal(document.activeElement, null);
});

test('an evicted rejection leaves a newer promise for the same key cached', async () => {
  const { run } = page();
  run(`const cache=new Map();let rejectOld;
    const old=new Promise((resolve,reject)=>{rejectOld=reject});
    const fresh=Promise.resolve('new');
    remember(cache,'x',old,1);remember(cache,'y',Promise.resolve(),1);
    remember(cache,'x',fresh,1);rejectOld(new Error('old'))`);
  await settled();
  assert.equal(run("cache.get('x')===fresh"), true);
});

test('invalid queries leave the intro visible and clear the URL', () => {
  const { urls, nodes, run } = page('?q=!!!');
  assert.equal(nodes.get('#intro').hidden, false);
  assert.deepEqual(urls, ['/']);
  run("q.value='20260101';q.fire('input');q.fire('keydown',{key:'Enter'});q.value='!!!';q.fire('input');q.fire('keydown',{key:'Enter'})");
  assert.deepEqual(urls, ['/', '?q=20260101', '/']);
  assert.equal(nodes.get('#intro').hidden, false);
});

test('a stale product detail is fetched again with cache reload', async () => {
  const { run, calls } = page('', (url, options) => url.startsWith('mfds/items/')
    ? { detail_version: options?.cache === 'reload' ? 'expected' : 'old' } : []);
  const result = await run("loadItem({item_seq:42,detail_version:'expected'})");
  assert.equal(result.detail_version, 'expected');
  const items = calls.filter(call => call.url.startsWith('mfds/items/'));
  assert.deepEqual(items.map(call => [call.url, call.options?.cache]), [
    ['mfds/items/42.json?v=expected', undefined],
    ['mfds/items/42.json?v=expected', 'reload'],
  ]);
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
    assert.equal(revision.children[1].firstElementChild.className, 'source-label');
    assert.equal(revision.children[1].firstElementChild.textContent, '기준 본문 출처 ·');
    assert.equal(revision.children[1].children.some(child => child.tagName === 'A'), allowed, url);
  }
});

test('a persistently stale detail is rejected after one fresh request', async () => {
  const { run, calls } = page('', url => url.startsWith('mfds/items/') ? { detail_version: 'old' } : []);
  await assert.rejects(run("loadItem({item_seq:42,detail_version:'expected'})"), /품목 상세 자료가 갱신/);
  assert.equal(calls.filter(call => call.url.startsWith('mfds/items/')).length, 2);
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

const criterion = {
  key: 'a', title: 'Alpha', body: 'Beta\n   Gamma', class_header: '',
  effective_date: '20260101', notice_number: '2026-1', sequence: '1',
};

test('the shared scroll margin follows the pinned bar and both result and revision jumps', async () => {
  const record = { ...criterion, body: '가. 첫 문단\n\n나. 두 번째 문단' };
  const { document, nodes, resize, observed } = page('?q=20260101', url => url === 'search-index.json' ? [record] : []);
  await settled();
  const bar = nodes.get('.bar'), input = nodes.get('.bar-input');
  const margin = () => document.body.style.get('--search-scroll-margin');
  assert.deepEqual(observed, [bar, input]);
  assert.equal(margin(), '97.5px');
  bar.height = 118.25;
  resize();
  assert.equal(margin(), '130.25px');
  const count = nodes.get('#result-counts').firstElementChild;
  count.fire('click', { preventDefault() {} });
  const section = document.getElementById('sec-criteria');
  assert.equal(document.activeElement, section);
  assert.ok(section.scrolled);

  bar.height = 0;
  resize();
  assert.equal(margin(), '65.5px');
  const revision = section.children[1].children[1];
  const [heading, source, details] = revision.children;
  details.open = true;
  details.fire('toggle');
  const back = details.children.at(-1);
  assert.equal(back.href, `#${heading.id}`);
  assert.equal(details.children.at(-2).textContent, record.body);
  assert.match(source.firstElementChild.href, /admRulSeq=1$/);
  back.fire('click', { preventDefault() {} });
  assert.equal(document.activeElement, heading);
  assert.ok(heading.scrolled);
  assert.equal(margin(), '65.5px');
});

test('phrases match within a field without crossing field boundaries', () => {
  const { run } = page();
  run(`const criteria=[searchableCriterion(${JSON.stringify(criterion)})];`);
  assert.equal(run("matching(criteria,['beta gamma']).length"), 1);
  for (const phrase of ['alpha beta', 'gamma 2026-01-01', '20260101 고시']) {
    assert.equal(run(`matching(criteria,[${JSON.stringify(phrase)}]).length`), 0, phrase);
  }
});

test('composition confirmation Enter preserves focus until a regular Enter', () => {
  const { nodes, run, document } = page();
  const input = nodes.get('#q');
  input.focus();
  input.fire('compositionstart');
  input.value = '20260101';
  input.fire('compositionend');
  input.fire('keydown', { key: 'Enter', isComposing: false, keyCode: 229 });
  assert.equal(run('view'), null);
  assert.equal(document.activeElement, input);
  input.fire('keydown', { key: 'Enter', isComposing: false, keyCode: 13 });
  assert.equal(run('view.query'), '20260101');
  assert.equal(document.activeElement, null);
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

test('late gram fallback keeps the document request already in flight', async () => {
  let finishGram;
  const grams = new Promise(resolve => { finishGram = resolve; });
  const fields = ['entp_name', 'main_item_ingr', 'main_item_ingr_eng', 'permit_date', 'withdrawn'];
  const dicts = Object.fromEntries(fields.map(field => [field, []]));
  const { run, calls } = page('?q=al', url => {
    if (url.startsWith('mfds/grams/')) return grams;
    if (url === 'documents-index.json') return new Promise(() => {});
    if (url.startsWith('mfds/search-index')) return {
      build: 'current', dicts, ...dicts, item_seq: [], item_name: [],
      content_group: [], detail_version: [], revision_count: [],
    };
    return [criterion];
  });
  await settled();
  assert.equal(run('view.criteria.length'), 1);
  finishGram({ build: 'current', grams: { al: Array.from({ length: 81 }, (_, index) => index) } });
  await settled();
  assert.equal(run('view.products.state'), 'ready');
  const documents = calls.filter(call => call.url === 'documents-index.json');
  assert.equal(documents.length, 1);
  assert.ok(!documents[0].options?.signal?.aborted);
});

test('a failed reload after a stale detail displays refresh guidance', async () => {
  const { run, calls, nodes, element } = page('', (url, options) => {
    if (!url.startsWith('mfds/items/')) return [];
    if (options?.cache === 'reload') throw new Error('offline');
    return { detail_version: 'old' };
  });
  nodes.set('#item', element('details'));
  run(`const item=document.getElementById('item');
    loadOnOpen(item,item,'효능·효과',()=>loadItem({item_seq:42,detail_version:'expected'}),()=>{throw new Error('stale detail rendered')});
    item.open=true;item.fire('toggle');`);
  await settled();
  assert.match(nodes.get('#item').children[0].children[0].textContent, /사이트가 갱신되었습니다.*새로고침/);
  assert.equal(calls.filter(call => call.url.startsWith('mfds/items/')).length, 2);
});

test('unrelated responses preserve a loading announcement and a focused count link', async () => {
  let finishGram;
  const grams = new Promise(resolve => { finishGram = resolve; });
  const { run, nodes, document } = page('?q=al', url => {
    if (url.startsWith('mfds/grams/')) return grams;
    if (url === 'documents-index.json') return new Promise(() => {});
    return [criterion];
  });
  await settled();
  const counts = nodes.get('#result-counts'), status = nodes.get('#status');
  const link = counts.firstElementChild, note = status.children.find(node => node.textContent.includes('관련 문서'));
  link.focus();
  finishGram({ build: 'current', grams: {} });
  await settled();
  assert.equal(run('view.products.state'), 'ready');
  assert.equal(counts.firstElementChild, link);
  assert.equal(document.activeElement, link);
  assert.ok(status.children.includes(note));
});

test('HIRA result links normalize the default port and preserve the official path', () => {
  const { run } = page();
  assert.equal(run("officialHiraUrl('HTTPS://WWW.HIRA.OR.KR:0443/rc/')"), 'https://www.hira.or.kr/rc/');
  for (const url of ['https://www.hira.or.kr:444/rc/', 'https://@www.hira.or.kr/',
    'https://www.hira.or.kr/\\path', 'https://www.hira.or.kr/\tpath']) {
    assert.equal(run(`officialHiraUrl(${JSON.stringify(url)})`), '', url);
  }
});

test('current product text has a single inner text panel and keeps the latest badge', () => {
  const { run } = page();
  const current = run("currentNode({official_revision_date:'2026-01-01',ee_text:'식사요법'})");
  assert.equal(current.className, 'current');
  const heading = current.children[0];
  assert.match(heading.textContent, /허가사항 변경일 2026-01-01/);
  const dateEnd = heading.children[1];
  assert.equal(dateEnd.className, 'revision-date-end');
  assert.equal(dateEnd.children[0], '2026-01-01');
  assert.equal(dateEnd.children[1].dataset.kind, 'latest');
  assert.equal(current.children[1].className, 'ee');
  assert.equal(current.children[1].textContent, '식사요법');
  const observed = run("currentNode({first_observed_at:'2026-01-01',last_observed_at:'2026-02-01',ee_text:'식사요법'})");
  const observedHeading = observed.firstElementChild;
  assert.match(observedHeading.textContent, /2026-01-01 ~ 2026-02-01 확인/);
  assert.deepEqual(observedHeading.children[1].children.map(child => child.textContent ?? child), ['확인', '최신']);
});

test('home chips search by their ingredient or effective date', () => {
  const { nodes, run, urls } = page('', url => url.startsWith('mfds/grams/') ? { build: 'current', grams: {} } : []);
  const intro = nodes.get('#intro');
  const scope = nodes.get('.scope'), queryHelp = nodes.get('#query-help'), recovery = nodes.get('#section-recovery');
  const guidance = nodes.get('#search-guidance'), main = recovery.parentElement;
  assert.deepEqual(guidance.children, [scope, queryHelp]);
  assert.deepEqual(intro.parentElement.children, [guidance, intro, main]);
  const clickChip = query => intro.fire('click', { target: { closest: () => ({ dataset: { q: query } }) } });
  clickChip('Marstacimab');
  assert.equal(run('view.query'), 'marstacimab');
  clickChip('2026-12-01');
  assert.equal(run('view.query'), '2026-12-01');
  assert.deepEqual(urls, ['?q=Marstacimab', '?q=2026-12-01']);
  assert.equal(intro.hidden, true);
  assert.deepEqual(intro.parentElement.children, [intro, main, guidance]);
  assert.deepEqual(guidance.children, [scope, queryHelp]);
  run("q.value='';q.fire('keydown',{key:'Enter'})");
  assert.deepEqual(intro.parentElement.children, [guidance, intro, main]);
});

test('keyboard example activation transfers focus without focusing on touch clicks', () => {
  for (const detail of [0, 1]) {
    const { nodes, run, document, element } = page();
    const intro = nodes.get('#intro'), button = element('button');
    const input = nodes.get('#q'), other = element('div');
    button.dataset.q = '2026-12-01';
    (detail === 0 ? button : other).focus();
    intro.fire('click', { detail, target: { closest: () => button } });
    assert.equal(run('view.query'), '2026-12-01');
    assert.equal(intro.hidden, true);
    assert.equal(document.activeElement, detail === 0 ? input : other);
  }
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

test('the primary toggle uses latest wording only for the actual latest revision', async () => {
  const latest = { ...criterion, action: '변경', effective_date: '20260201', notice_number: '2026-9', sequence: '9' };
  const earlier = { ...criterion, action: '신설' };
  const { document, run } = page('?q=20260101', url => url === 'search-index.json' ? [latest, earlier] : []);
  await settled();
  const article = document.getElementById('sec-criteria').children[1];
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

test('partial failures put retries beside their own sections and preserve available criteria', async () => {
  let failProducts = true;
  const { nodes, document } = page('?q=Alpha', url => {
    if (url === 'search-index.json') return [criterion];
    if (url === 'documents-index.json' || failProducts) throw new Error('offline');
    return { build: 'current', grams: {} };
  });
  await settled();
  const criteria = document.getElementById('sec-criteria');
  const status = nodes.get('#status'), local = nodes.get('#section-recovery'), top = nodes.get('#search-recovery');
  assert.ok(criteria);
  assert.equal(top.children.length, 0);
  assert.doesNotMatch(status.textContent, /다시 불러오기|0건/);
  assert.match(status.firstElementChild.textContent, /^식약처 허가 품목 검색 결과를 불러오지 못했습니다\. 식약처 복구로 이동$/);
  assert.match(status.children[1].textContent, /관련 문서 검색 자료를 불러오지 못했습니다/);
  assert.match(local.children[0].textContent, /식약처 허가 품목 다시 불러오기/);
  assert.match(local.children[1].textContent, /관련 문서 검색 자료 다시 불러오기/);
  const jumpToRecovery = status.firstElementChild.children.at(-1);
  assert.equal(jumpToRecovery.href, '#recovery-mfds');
  jumpToRecovery.fire('click', { preventDefault() {} });
  assert.equal(document.activeElement, local.firstElementChild);
  failProducts = false;
  local.children[0].children[1].children.at(-1).fire('click');
  await settled();
  assert.equal(document.getElementById('sec-criteria'), criteria);
  assert.equal(local.children.length, 1);
  assert.doesNotMatch(local.textContent, /식약처/);
  assert.doesNotMatch(status.textContent, /식약처 복구로 이동/);
  assert.doesNotMatch(status.textContent, /식약처 허가 품목 검색 결과를 불러오지 못했습니다/);
});

test('criteria failure links to surviving documents and total failure keeps every retry together', async () => {
  for (const documents of [[criterion], null]) {
    const { nodes, document } = page('?q=Alpha', url => {
      if (url === 'documents-index.json' && documents) return documents;
      throw new Error('offline');
    });
    await settled();
    const top = nodes.get('#search-recovery'), local = nodes.get('#section-recovery');
    assert.equal(top.children.length, 1);
    assert.match(top.textContent, /급여기준 다시 불러오기/);
    if (documents) {
      const link = top.firstElementChild.children.at(-1);
      assert.equal(link.textContent, '관련 고시문 및 첨부자료 보기');
      link.fire('click', { preventDefault() {} });
      assert.equal(document.getElementById('sec-docs').open, true);
      assert.equal(local.children.length, 1);
    } else {
      assert.equal(top.firstElementChild.firstElementChild.textContent, '검색 자료를 불러오지 못했습니다');
      assert.match(top.textContent, /식약처 허가 품목 다시 불러오기.*관련 문서 검색 자료 다시 불러오기/);
      assert.equal(local.children.length, 0);
    }
    assert.doesNotMatch(nodes.get('#status').textContent, /0건/);
  }
});

test('product metadata keeps the official link with its representative product', () => {
  const { run } = page();
  const product = run(`mfdsGroupNode(buildMfdsIndex({
    item_seq:[1],item_name:['한글정'],entp_name:[0],main_item_ingr:[0],main_item_ingr_eng:[0],
    permit_date:[0],revision_count:[1],content_group:[0],withdrawn:[0],detail_version:['1'],
    dicts:{entp_name:['제조사'],main_item_ingr:['한글'],main_item_ingr_eng:['Test'],permit_date:['20200101'],withdrawn:['']}
  }),[[0,0]])`);
  const content = product.children.find(node => node.className === 'product-content') || product;
  const meta = content.children.find(node => node.className === 'meta group-meta');
  const source = meta.children.at(-1);
  assert.equal(source.className, 'group-source');
  assert.equal(source.children.length, 1);
  assert.equal(source.firstElementChild.textContent, '식약처 원문');
  assert.match(source.firstElementChild.href, /^https:\/\/nedrug\.mfds\.go\.kr\//);
});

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
