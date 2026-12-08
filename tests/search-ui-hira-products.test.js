const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, lookupFixture, criterion } = require('./search-ui-helpers.js');
const tiers = require('./fixtures/lookup_tiers.json');
const core = require('../drug_criteria/site/assets/search-core.js');

const cardData = {
  version: 1, aliases: { '키트루다': 'pembrolizumab', '펨브롤리주맙': 'pembrolizumab' },
  names: { '키트루다': ['073400340'] },
  rows: [
    ['073400340', '키트루다주', '제조사', '111501ATB', '급여', '638', '20260101', '전문', '정', 'pembrolizumab'],
    ['073400341', '품목 B', '제조사', '111501ATB', '급여', '', '20260101', '전문', '정', 'pembrolizumab'],
  ],
  links: { '073400340': ['a', 'ingredient_title_or_alias'] }, criteria: { a: ['Pembrolizumab', 'criteria/a.html'] },
};

async function ready(run) {
  for (let i = 0; i < 400; i++) {
    if (run("data.criteria.state==='ready'&&data.hiraProducts.state==='ready'&&lookupSettled()")) return;
    await settled();
  }
  throw Error('search results did not settle');
}

const commit = (run, query) => run(`q.value=${JSON.stringify(query)};commitInput();render()`);
const productCalls = calls => calls.filter(call => call.url.startsWith('search-products.json'));

test('pinned HIRA shards load only for the query and one expandable ingredient card leads', async () => {
  const name = core.hiraProductRoute('키트루다');
  const other = core.hiraProductRoute('Unused');
  const route = `search-products/${name}.json`;
  const group = lookupFixture({
    rows: [...cardData.rows,
      ['073400342', '현재 품목', '', '111501ATB', '급여', '300', '20260101', '전문', '정', 'pembrolizumab'],
      ['073400339', '삭제 품목', '', '111501ATB', '삭제', '', '20181006', '전문', '정', 'pembrolizumab'],
    ],
    links: cardData.links, criteria: cardData.criteria,
  });
  const groupHash = group.pin.dataset.sha256;
  const groupPath = `search-products/groups/${groupHash}.json`;
  const bucket = lookupFixture({
    queries: {'키트루다': ['pembrolizumab', '키트루다', groupHash, ['073400340', '073400344']]},
    rows: [['073400344', '다른 품목', '', '222222ATB', '급여', '500', '20260101', '전문', '정', 'other']],
    links: {}, criteria: {},
  });
  const products = lookupFixture({version: 2, routes: {[name]: bucket.pin.dataset.sha256, [other]: 'unused'}});
  products.pin.content = 'search-products.json';
  products.shards = true;
  bucket.stale = 1;
  const pinnedFetch = products.fetch;
  products.fetch = (url, options) => {
    const path = url.split('?')[0];
    if (path === route) return bucket.fetch(url, options);
    if (path === groupPath) return group.fetch(url, options);
    assert.equal(path, products.pin.content);
    return pinnedFetch(url, options);
  };
  const { run, nodes, calls } = page('', url => url === 'search-index.json'
    ? [{...criterion, title: 'Pembrolizumab'}] : [], {}, { products });
  await settled();
  assert.equal(productCalls(calls).length, 0);
  commit(run, '키트루다');
  await ready(run);
  assert.deepEqual(calls.filter(call => call.url.startsWith('search-products')).map(call =>
    [call.url.split('?')[0], call.options.cache]), [
    ['search-products.json', undefined], [route, undefined], [route, 'reload'], [groupPath, undefined],
  ]);
  const results = nodes.get('#results').children;
  assert.deepEqual(results.slice(0, 2).map(node => node.id), ['sec-hira-products', 'sec-criteria']);
  const card = results[0].children[1];
  const cards = card.children[2].children;
  assert.equal(cards.length, 3);
  assert.match(cards[0].textContent, /보험코드 073400340.*급여구분 급여.*638원 \/ 정 \(적용일 2026-01-01\).*전문/);
  assert.equal(cards[0].children[2].children[1].href, 'criteria/a.html');
  assert.equal(cards[1].children.length, 2);
  const more = card.children[3];
  assert.equal(more.children.length, 1);
  more.open = true;
  more.fire('toggle');
  assert.equal(more.children[1].children.length, 1);
  assert.match(more.children[1].textContent, /보험코드 073400339.*급여구분 삭제.*적용일 2018-10-06/);
  assert.match(results[2].textContent, /다른 주성분·제형 품목/);
});

test('a cited exact criterion leads an exact insurance-code card', async () => {
  const products = lookupFixture(cardData);
  products.pin.content = 'search-products.json';
  const lookup = lookupFixture({...tiers.lookup, targets: [['a', '20260101']], codes: { '073400340': [0] },
    aliases: {}, relations: {}, terms: {}, title_terms: {}, forms: {}, formless: []});
  const { run, nodes } = page('?q=073400340', url => url === 'search-index.json' ? [criterion] : [], {}, { products, lookup });
  await ready(run);
  assert.deepEqual(nodes.get('#results').children.slice(0, 2).map(node => node.id), ['sec-criteria', 'sec-hira-products']);
  assert.equal(run('view.criteria[0].tier'), 'exact_code');
});

test('HIRA cards omit blank prescription classifications', async () => {
  const code = 'A19700871';
  const data = {...cardData, rows: [[code, '큐리제닉정', '삼환제약', '286500ATB', '비급여', '0', '20020401', '', '정']]};
  const products = lookupFixture(data);
  products.pin.content = 'search-products.json';
  const {run, nodes} = page(`?q=${code}`, () => [], {}, {products});
  await ready(run);
  const row = nodes.get('#results').firstElementChild.children[1].children[2].children[0];
  assert.match(row.textContent, /급여구분 비급여.*상한금액 0원.*업체 삼환제약/);
  assert.doesNotMatch(row.textContent, /전문\/일반|자료 없음/);
});

test('an MFDS result settling last leaves the product card ahead of the empty criterion panel', async () => {
  const products = lookupFixture(cardData);
  products.pin.content = 'search-products.json';
  products.hold = true;
  const lookup = lookupFixture({...tiers.lookup, targets: [], codes: {}, aliases: {}, relations: {}, terms: {},
    title_terms: {}, forms: {}, formless: [], generic: []});
  lookup.hold = true;
  let finishGrams;
  const grams = new Promise(resolve => { finishGrams = resolve; });
  const one = {
    build: 'current', item_seq: [1], item_name: ['키트루다주'], content_group: [1], detail_version: ['v1'],
    revision_count: [0], entp_name: [0], main_item_ingr: [0], main_item_ingr_eng: [0], permit_date: [0],
    withdrawn: [0], dicts: {entp_name: ['제조사'], main_item_ingr: ['펨브롤리주맙'],
      main_item_ingr_eng: ['Pembrolizumab'], permit_date: ['20200101'], withdrawn: ['']},
  };
  const { run, nodes } = page('?q=키트루다', url => {
    if (url.startsWith('mfds/grams/')) return grams;
    if (url.startsWith('mfds/search-index')) return one;
    return [];
  }, {}, {products, lookup});
  await settled();
  products.hold = false;
  products.release();
  await settled();
  lookup.hold = false;
  lookup.release();
  await ready(run);
  assert.equal(run("data.lookup.state"), 'ready');
  assert.equal(run("view.products.state"), 'loading');
  assert.equal(nodes.get('#results').firstElementChild.id, 'sec-hira-products');
  const postings = Array.from({length: 81}, (_, i) => i);
  finishGrams({build: 'current', grams: {'키트': postings, '트루': postings, '루다': postings}});
  for (let i = 0; i < 400 && run("view.products.state==='loading'"); i++) await settled();
  assert.equal(run('view.products.state'), 'ready');
  const results = nodes.get('#results').children;
  assert.equal(results[0].id, 'sec-hira-products');
  assert.equal(results[1].id, 'sec-criteria');
  assert.match(results[1].textContent, /일치하는 급여기준 없음/);
});
