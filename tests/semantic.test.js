const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {test} = require('node:test');
const {pathToFileURL} = require('node:url');

const source = readFileSync(require.resolve('../drug_criteria/site/assets/search-ui/semantic.js'), 'utf8');
const dateSource = readFileSync(require.resolve('../drug_criteria/site/assets/coverage-date.js'), 'utf8');
const searchModule = import('../drug_criteria/site/assets/semantic/search.mjs');

test('보충 후보에 최소 유사도와 최고 점수와의 차이를 적용한다', async () => {
  const {cosineRank, relatedCriteria} = await searchModule;
  const items = Array.from({length: 3}, (_, chunk_start) => ({
    chunk_start, chunk_count: 1, valid_from: '20261201',
  }));
  const manifest = {items, dimensions: 2};
  assert.deepEqual(cosineRank(manifest, [9, 4, 9, 5, 7, 7], [1, 0]), [0, 1, 2]);
  assert.deepEqual(relatedCriteria(manifest, [9, 4, 9, 5, 7, 7], [1, 0]), [items[0]]);
  assert.deepEqual(relatedCriteria(manifest, [7, 7, 4, 5, 3, 4], [1, 0]), []);
  assert.deepEqual(relatedCriteria(manifest, [74, 45, 67, 42, 121, 76], [1, 0]), items.slice(0, 2));
  assert.deepEqual(relatedCriteria(manifest, [48, 27, 105, 62, 60, 36], [1, 0]), items.slice(0, 2));
  assert.deepEqual(relatedCriteria(manifest, [47, 26, 124, 71, 59, 34], [1, 0]), items.slice(0, 2));
});

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return {promise, resolve};
}

async function semanticUi() {
  const {MODEL, REVISION, DIMENSIONS} = await searchModule;
  const binary = new Int8Array(DIMENSIONS);
  binary[0] = 127;
  const manifest = {
    version: 1, model: MODEL, commit: REVISION, dtype: 'int8', dimensions: DIMENSIONS,
    onnx_sha256: 'f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193',
    chunks: 1, binary_sha256: createHash('sha256').update(binary).digest('hex'),
    items: [{
      chunk_start: 0, chunk_count: 1, item_id: 'sample', title: '약제 기준',
      valid_from: '20261201', url: 'https://www.law.go.kr/notice', page: 'criteria/sample.html',
    }],
  };
  const node = () => ({
    children: [],
    dataset: {},
    get firstChild() { return this.children[0]; },
    get lastChild() { return this.children.at(-1); },
    getAttribute(name) { return this[name]; },
    hasAttribute(name) { return this[name] !== undefined; },
    append(...children) { this.children.push(...children); },
    addEventListener(type, listener) { this[type] = listener; },
    replaceChildren(...children) { this.children = children; },
  });
  const [section, button, help, status, list] = Array.from({length: 5}, node);
  const elements = {'#semantic-results': section, '#semantic-start': button,
    '#semantic-help': help, '#semantic-status': status, '#semantic-list': list, title: node()};
  const document = {
    querySelector: selector => elements[selector],
    querySelectorAll: () => [],
    getElementById: () => null,
    addEventListener() {},
    baseURI: pathToFileURL(require.resolve('../drug_criteria/site/assets/search-core.js')).href,
  };
  let sync;
  const pending = deferred();
  const workerPost = deferred();
  let fetchSignal;
  const timers = new Map();
  const run = new Function('document', 'fetch', 'Worker', 'MutationObserver', 'setTimeout', 'clearTimeout', 'console', 'node', `
    let view = {query: '이전 검색어', criteria: []};
    const location = new URL('https://test.invalid/?q=Alpha&date=20260102');
    const coveragePin = true;
    ${dateSource}
    const coverageDates = coverageDate;
    const dateLabel = date => date;
    const el = (tag, text) => Object.assign(node(), {textContent: text});
    const root = {};
    const queryTerms = () => [view.query];
    ${source}
    return query => { view = {query, criteria: []}; };
  `);
  const changeView = run(document, (url, {signal}) => {
    fetchSignal = signal;
    return pending.promise.then(() => ({
      ok: true, json: async () => manifest, arrayBuffer: async () => binary.buffer,
    }));
  }, class {
    postMessage(data) { workerPost.resolve({worker: this, data}); }
    terminate() {}
  }, class {
    constructor(callback) { sync = callback; }
    observe() {}
  }, (callback, delay) => {
    timers.set(delay, callback);
    return delay;
  }, delay => { timers.delete(delay); }, {error() {}}, node);
  return {
    button, status, list, timers, help,
    changeQuery(query) { changeView(query); sync(); },
    resolveIndex() { pending.resolve(); },
    didAbortIndex() { return fetchSignal.aborted; },
    workerStarted() { return workerPost.promise; },
  };
}

test('semantic history hrefs carry date and query before navigation', async () => {
  const ui = await semanticUi();
  const pending = ui.button.click();
  ui.resolveIndex();
  const {worker} = await ui.workerStarted();
  const vector = new Float32Array(384);
  vector[0] = 1;
  worker.onmessage({data: {vector}});
  await pending;
  const link = ui.list.firstChild.firstChild.firstChild;
  assert.equal(link.dataset.coverageLink, '');
  assert.equal(link.href, 'https://test.invalid/criteria/sample.html?date=20260102&q=Alpha');
});

test('지연된 색인 중 검색어를 바꾸면 상태가 보이고 이전 추론을 시작하지 않는다', async () => {
  const ui = await semanticUi();
  const previous = ui.button.click();
  ui.changeQuery('새 검색어');
  assert.equal(ui.button.disabled, true);
  assert.match(ui.status.textContent, /의미 검색 색인.*새 검색어/);
  ui.resolveIndex();
  await previous;
  assert.equal(ui.button.disabled, false);
  assert.deepEqual(ui.list.children, []);

  const current = ui.button.click();
  const {worker, data} = await ui.workerStarted();
  assert.equal(data.query, '새 검색어');
  worker.onmessage({data: {error: '모델 오류'}});
  await current;
});

test('모델 다운로드 중 검색어를 바꾼 뒤 진행률을 유지하고 이전 결과를 폐기한다', async () => {
  const ui = await semanticUi();
  const previous = ui.button.click();
  ui.resolveIndex();
  const {worker} = await ui.workerStarted();
  ui.changeQuery('새 검색어');
  worker.onmessage({data: {progress: 45}});
  assert.match(ui.status.textContent, /45%.*새 검색어/);
  const vector = new Float32Array(384);
  vector[0] = 1;
  worker.onmessage({data: {vector}});
  await previous;
  assert.equal(ui.button.disabled, false);
  assert.equal(ui.help.hidden, true);
  assert.deepEqual(ui.list.children, []);
  assert.equal(ui.status.textContent, '');
});

test('색인 요청은 30초 후 취소되며 다시 요청할 수 있다', async () => {
  const ui = await semanticUi();
  const previous = ui.button.click();
  ui.timers.get(30000)();
  await previous;
  assert.equal(ui.didAbortIndex(), true);
  assert.match(ui.status.textContent, /색인을 불러오거나 확인할 수 없습니다/);
  assert.equal(ui.button.disabled, false);

  const retry = ui.button.click();
  assert.equal(ui.didAbortIndex(), false);
  ui.resolveIndex();
  const {worker} = await ui.workerStarted();
  worker.onmessage({data: {error: '모델 오류'}});
  await retry;
});

test('문구 결과 바로가기 뒤에 의미 검색 링크를 표시하고 제목으로 이동한다', async () => {
  const {page, settled, criterion} = require('./search-ui-helpers');
  const home = page('', url => {
    if (url.startsWith('mfds/grams/')) return {build: 'current', grams: {}};
    return url === 'search-index.json' ? [criterion] : [];
  });
  const section = home.element('section');
  const heading = home.element('h2');
  section.append(heading);
  home.nodes.set('#semantic-results', section);
  home.nodes.set('#semantic-heading', heading);
  await settled();
  assert.equal(home.nodes.get('#result-counts').childElementCount, 0);
  home.run("committedQuery = 'Alpha'; render()");
  const links = home.nodes.get('#result-counts').children;
  assert.deepEqual(links.map(link => link.href), ['#sec-criteria', '#semantic-heading']);
  links[1].fire('click', {preventDefault() {}});
  assert.equal(home.document.activeElement, heading);
  assert.equal(heading.scrolled, true);
  assert.equal(heading.tabIndex, -1);
  assert.equal(home.calls.some(({url}) => String(url).includes('semantic/')), false);
});
