const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const core = require('../assets/search-core.js');

const script = fs.readFileSync(require.resolve('../assets/search-ui.js'), 'utf8')
  .replace('__ACTION_LABELS__', '{}').replace('__ROLE_RANKS__', '{}')
  .replace('__PRODUCT_SUFFIXES__', '[]').replace('__MFDS_BUILD__', '"current"');

function page(search = '', respond = () => []) {
  const nodes = new Map(), calls = [], urls = [];
  const document = { title: '검색', querySelector: key => nodes.get(key), getElementById: key => nodes.get('#' + key) };
  function element(tag) {
    const listeners = {};
    const node = {
      tagName: tag.toUpperCase(), children: [], hidden: false, style: {}, value: '', dataset: {},
      get childElementCount() { return this.children.length; },
      get firstElementChild() { return this.children[0]; },
      append(...children) { for (const child of children) this.insertBefore(child, null); },
      replaceChildren(...children) {
        for (const child of [...this.children]) child.remove?.();
        this.children = [];
        this.append(...children);
      },
      prepend(child) { this.insertBefore(child, this.firstElementChild); },
      insertBefore(child, before) {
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
      blur() { document.activeElement = null; },
      scrollIntoView() { this.scrolled = true; },
      setAttribute(key,value) { (this.attributes ??= {})[key]=value; },
      getAttribute(key) { return this.attributes?.[key]; },
    };
    return node;
  }
  document.createElement = element;
  document.createDocumentFragment = () => element('#fragment');
  for (const key of ['#q', '.bar', '#result-counts', '#status', '#results', '#intro']) nodes.set(key, element('div'));
  nodes.get('.bar').offsetHeight = 20;
  const context = vm.createContext({
    SearchCore: core, document, URL, URLSearchParams, AbortController,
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
  return { run, calls, urls, nodes, document, element };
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

test('a completed empty search announces zero results', async () => {
  const { nodes } = page('?q=20260101');
  await settled();
  const messages = nodes.get('#status').children.map(child => child.textContent);
  assert.ok(messages.includes('문구 일치 결과 0건'));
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

test('repeated rendering of a completed empty query preserves its announcement', async () => {
  const { run, nodes } = page('?q=20260101');
  await settled();
  const status = nodes.get('#status'), note = status.firstElementChild;
  assert.equal(note.textContent, '문구 일치 결과 0건');
  run('renderStatus()');
  assert.deepEqual(status.children, [note]);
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
  assert.equal(current.children[0].firstElementChild.dataset.kind, 'latest');
  assert.equal(current.children[1].className, 'ee');
  assert.equal(current.children[1].textContent, '식사요법');
});

test('home chips search by their ingredient or effective date', () => {
  const { nodes, run, urls } = page('', url => url.startsWith('mfds/grams/') ? { build: 'current', grams: {} } : []);
  const intro = nodes.get('#intro');
  const clickChip = query => intro.fire('click', { target: { closest: () => ({ dataset: { q: query } }) } });
  clickChip('Marstacimab');
  assert.equal(run('view.query'), 'marstacimab');
  clickChip('2026-12-01');
  assert.equal(run('view.query'), '2026-12-01');
  assert.deepEqual(urls, ['?q=Marstacimab', '?q=2026-12-01']);
  assert.equal(intro.hidden, true);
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
