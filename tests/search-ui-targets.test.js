const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, lookupFixture, criterion } = require('./search-ui-helpers.js');
const fixture = require('./fixtures/drug_target_lookup.json');

function targetFixture() {
  const shard = lookupFixture(fixture.shards['653']);
  const index = lookupFixture({...fixture.index, shards: {'653': shard.pin.dataset.sha256}});
  index.pin.content = 'targets/index.json';
  return {
    pin: index.pin,
    fetch: (url, options) => url.split('?')[0] === 'targets/codes/653.json' ? shard.fetch(url, options) : index.fetch(url, options),
  };
}

async function waitFor(run, condition) {
  for (let i = 0; i < 400; i++) {
    if (run(condition)) return;
    await settled();
  }
  throw Error(`not reached: ${condition}`);
}

const commit = (run, query) => run(`q.value=${JSON.stringify(query)};commitInput();render()`);

test('a product code query shows its drug target with the link to the target page', async () => {
  const { run, nodes, calls } = page('', url => url === 'search-index.json' ? [{...criterion, title: 'Pregabalin'}] : [], {},
                                     { targets: targetFixture() });
  await settled();
  assert.equal(calls.filter(call => call.url.startsWith('targets/')).length, 0);
  commit(run, '653004940');
  await waitFor(run, "Boolean(document.getElementById('sec-targets'))&&data.criteria.state==='ready'");
  await waitFor(run, "data.documents.state==='ready'");
  const section = nodes.get('#results').children.find(node => node.id === 'sec-targets');
  assert.ok(section, 'target section stays after later result passes');
  const item = section.children[1].children[0];
  assert.match(item.textContent, /Pregabalin.*성분 · 약가기준 보험코드 일치: 653004940/);
  const link = item.children.at(-1);
  assert.equal(link.textContent, '이 대상의 급여·가격·관련 근거 보기 →');
  assert.equal(link.href, 'targets/drug/pregabalin.html');
  assert.deepEqual(calls.filter(call => call.url.startsWith('targets/')).map(call => call.url.split('?')[0]),
                   ['targets/index.json', 'targets/codes/653.json']);
});

test('a name query uses the index alone and an unknown code shows no target section', async () => {
  const { run, nodes, calls } = page('', () => [], {}, { targets: targetFixture() });
  await settled();
  commit(run, '프레가발린');
  await waitFor(run, "Boolean(document.getElementById('sec-targets'))");
  assert.equal(calls.filter(call => call.url.startsWith('targets/codes/')).length, 0);
  commit(run, '999999999');
  for (let i = 0; i < 50; i++) await settled();
  assert.equal(nodes.get('#results').children.find(node => node.id === 'sec-targets'), undefined);
});

test('a brand query shows the target of its leading product card above the products', async () => {
  const products = lookupFixture({
    version: 1, aliases: {'리가린': 'pregabalin'}, names: {'리가린': ['653004940']},
    rows: [['653004940', '리가린캡슐75mg_(75mg/1캡슐)', '제조사', '222801ACH', '급여', '500', '20260101', '전문', '캡슐', 'pregabalin']],
    links: {}, criteria: {},
  });
  products.pin.content = 'search-products.json';
  const { run, nodes } = page('', () => [], {}, { targets: targetFixture(), products });
  await settled();
  commit(run, '리가린');
  await waitFor(run, "Boolean(document.getElementById('sec-targets'))&&Boolean(document.getElementById('sec-hira-products'))");
  for (let i = 0; i < 20; i++) await settled();
  const children = nodes.get('#results').children;
  const section = children.find(node => node.id === 'sec-targets');
  assert.match(section.children[1].children[0].textContent, /Pregabalin.*품목 일치: 리가린캡슐75mg/);
  assert.ok(children.indexOf(section) < children.findIndex(node => node.id === 'sec-hira-products'));
});
