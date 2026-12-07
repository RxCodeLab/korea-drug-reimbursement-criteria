const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, lookupFixture } = require('./search-ui-helpers.js');
const fixture = require('./fixtures/lookup_tiers.json');

const respond = url => url === 'search-index.json' ? fixture.rows : [];
const [diabetes, aliases] = fixture.queries;

async function ready(run, states = ['ready', 'failed']) {
  for (let attempt = 0; attempt < 400; attempt++) {
    if (run('data.criteria.state') === 'ready' && states.includes(run('data.lookup.state'))) return;
    await settled();
  }
  throw new Error('lookup did not settle');
}

const listed = run => JSON.parse(run('JSON.stringify(view.criteria.map(group=>[group.tier,group[0].key]))'));
const section = nodes => nodes.get('#results').children.find(node => node.id === 'sec-criteria');
const counts = nodes => nodes.get('#result-counts').textContent;
const lookupCalls = calls => calls.filter(call => call.url.startsWith('search-lookup.json'));

test('a committed query fetches the versioned lookup and lists 유사 기준 rows after the direct tiers', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const { run, calls, nodes } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  assert.deepEqual(lookupCalls(calls).map(call => call.url), [`search-lookup.json?v=${lookup.pin.dataset.sha256}`]);
  assert.deepEqual(listed(run), diabetes[1]);
  const block = section(nodes);
  assert.equal(block.children[0].textContent, '급여기준 6개 · 유사 기준 2개');
  const articles = block.children.filter(node => node.className === 'criterion');
  const links = articles.map(article => article.children[0].children.find(child => child.tagName === 'A'));
  assert.deepEqual(articles.map(article => article.children[0].textContent.endsWith('유사 기준')),
    diabetes[1].map(([tier]) => tier === 'semantic'));
  assert.ok(links.at(-1).textContent.endsWith(' 유사 기준'));
  const notes = block.children.filter(node => node.className === 'meta similar-note');
  assert.equal(notes.length, 1);
  assert.equal(notes[0].textContent, '입력한 문구가 그대로 들어 있지 않지만 관련 있을 수 있는 기준입니다.');
  assert.equal(block.children.indexOf(notes[0]) + 1, block.children.indexOf(articles[6]));
  assert.match(counts(nodes), /급여기준 6개/);
  assert.match(counts(nodes), /유사 기준 2개/);
});

test('only 유사 기준 rows keep the direct count at zero and are not an empty result', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const { run, nodes } = page('?q=' + encodeURIComponent(aliases[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  assert.deepEqual(listed(run), aliases[1]);
  assert.equal(section(nodes).children[0].textContent, '일치하는 급여기준 없음 · 유사 기준 6개');
  assert.equal(counts(nodes), '유사 기준 6개');
  assert.ok(!nodes.get('#status').children.some(node => node.className === 'empty'));
});

test('the explanation line is absent when no 유사 기준 row is shown', async () => {
  const lookup = lookupFixture({ ...fixture.lookup, terms: {} });
  const { run, nodes } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  assert.ok(!section(nodes).children.some(node => node.className === 'meta similar-note'));
  assert.equal(section(nodes).children[0].textContent, '급여기준 6개');
});

test('no lookup is requested before a query is committed', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const { run, calls } = page('', respond, {}, { lookup });
  for (let attempt = 0; attempt < 5; attempt++) await settled();
  assert.equal(run('data.lookup.state'), 'idle');
  assert.equal(lookupCalls(calls).length, 0);
});

test('a stale cached lookup is fetched again with cache reload', async () => {
  const lookup = lookupFixture(fixture.lookup);
  lookup.stale = 1;
  const { run, calls } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  assert.deepEqual(lookupCalls(calls).map(call => call.options.cache), [undefined, 'reload']);
  assert.deepEqual(listed(run), diabetes[1]);
});

test('after a failed lookup new queries do not refetch, and retry reloads', async () => {
  const lookup = lookupFixture(fixture.lookup);
  lookup.failures = 1;
  const { run, calls } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  await ready(run, ['failed']);
  assert.equal(lookupCalls(calls).length, 1);
  assert.deepEqual(listed(run), [['exact_title_alias', 'alias-hit'], ['exact_title_alias', 'title-hit'],
    ['whole_phrase', 'phrase-title'], ['whole_phrase', 'phrase-body'], ['whole_phrase', 'code-hit']]);
  run(`q.value=${JSON.stringify(aliases[0])};commitInput();render()`);
  for (let attempt = 0; attempt < 5; attempt++) await settled();
  assert.equal(lookupCalls(calls).length, 1);
  run("sourceFailures().find(failure=>failure.id==='lookup').retry()");
  await ready(run, ['ready']);
  assert.deepEqual(lookupCalls(calls).map(call => call.options.cache), [undefined, 'reload']);
  assert.deepEqual(listed(run), aliases[1]);
});

test('a stalled lookup times out and the direct results and counts become final', { timeout: 10000 }, async () => {
  const lookup = lookupFixture(fixture.lookup);
  lookup.hold = true;
  const { run, nodes } = page('', respond, {}, { lookup });
  try {
    run('lookupTimeout=30');
    run("q.value='쀍';commitInput();render()");
    for (let attempt = 0; attempt < 5; attempt++) await settled();
    assert.equal(run('data.lookup.state'), 'loading');
    assert.doesNotMatch(nodes.get('#status').textContent, /일치 결과 0건/);
    await new Promise(resolve => setTimeout(resolve, 60));
    await ready(run, ['failed']);
    assert.ok(run('lookupSettled()'));
    assert.match(nodes.get('#status').textContent, /일치 결과 0건/);
  } finally {
    lookup.release();
  }
});

test('a pageless 유사 기준 row with a HIRA source names the label on the HIRA link', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const url = 'https://www.hira.or.kr/rc/insu/insuadtcrtr/InsuAdtCrtrPopup.do?mtgHmeDd=20250101&sno=1&mtgMtrRegSno=1';
  const rows = fixture.rows.map(row => row.key === 'alias-token' ? { ...row, hira_url: url } : row);
  const { run, nodes } = page('?q=' + encodeURIComponent(aliases[0]), sent => sent === 'search-index.json' ? rows : [], {}, { lookup });
  await ready(run, ['ready']);
  const links = node => [...(node.tagName === 'A' ? [node] : []), ...(node.children || []).flatMap(links)];
  const article = section(nodes).children.find(node => node.className === 'criterion'
    && node.children[0].textContent.startsWith('Sitagliptin'));
  const hira = links(article).filter(link => link.href && link.href.startsWith('https://www.hira.or.kr/'));
  assert.equal(hira.length, 1);
  assert.equal(hira[0].getAttribute('aria-label'), `${hira[0].textContent} 유사 기준`);
});

test('a 유사 기준 row without a criterion page names the label on its source link', async () => {
  const lookup = lookupFixture(fixture.lookup);
  const { run, nodes } = page('?q=' + encodeURIComponent(aliases[0]), respond, {}, { lookup });
  await ready(run, ['ready']);
  const links = node => [...(node.tagName === 'A' ? [node] : []), ...(node.children || []).flatMap(links)];
  const articles = section(nodes).children.filter(node => node.className === 'criterion');
  const pageless = articles.filter(article => !links(article.children[0]).length);
  assert.ok(pageless.length >= 1);
  for (const article of pageless) {
    assert.ok(article.children[0].textContent.endsWith('유사 기준'));
    const named = links(article).filter(link => link.getAttribute('aria-label'));
    assert.ok(named.length >= 1);
    for (const link of named) assert.equal(link.getAttribute('aria-label'), `${link.textContent} 유사 기준`);
  }
  const paged = articles.filter(article => links(article.children[0]).length);
  assert.ok(paged.length >= 1);
  assert.ok(paged.every(article => links(article).every(link => !link.getAttribute('aria-label'))));
});

test('a lookup that arrives after the query changed ranks only the current query and hosted replies for old queries are ignored', async () => {
  const lookup = lookupFixture(fixture.lookup);
  lookup.hold = true;
  const { run } = page('?q=' + encodeURIComponent(diabetes[0]), respond, {}, { lookup });
  for (let attempt = 0; attempt < 5; attempt++) await settled();
  assert.equal(run('data.lookup.state'), 'loading');
  run(`q.value=${JSON.stringify(aliases[0])};commitInput();render()`);
  lookup.release();
  await ready(run, ['ready']);
  assert.deepEqual(listed(run), aliases[1]);
  assert.equal(run(`receiveHostedCandidates('당뇨병',['related-hit'])`), false);
  assert.deepEqual(listed(run), aliases[1]);
  assert.equal(run(`receiveHostedCandidates(view.query,['title-hit','alias-token','code-hit'])`), true);
  assert.deepEqual(listed(run), [...aliases[1], ['semantic', 'title-hit'], ['semantic', 'code-hit']]);
  run(`q.value='당뇨병';commitInput();render()`);
  assert.deepEqual(listed(run), diabetes[1]);
});
