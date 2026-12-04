const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, criterion } = require('./search-ui-helpers.js');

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

test('a persistently stale detail is rejected after one fresh request', async () => {
  const { run, calls } = page('', url => url.startsWith('mfds/items/') ? { detail_version: 'old' } : []);
  await assert.rejects(run("loadItem({item_seq:42,detail_version:'expected'})"), /품목 상세 자료가 갱신/);
  assert.equal(calls.filter(call => call.url.startsWith('mfds/items/')).length, 2);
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

test('indication spacing keeps the displayed text and only marks sequential section starts', () => {
  const { run } = page();
  const text = '1. 제2형 당뇨병\n11. 참고\n 2. 만성 심부전\n3. 만성 신장병';
  const panel = run(`eeText(${JSON.stringify(text)})`);
  assert.equal(panel.textContent, run(`numberedLines(${JSON.stringify(text)})`));
  assert.deepEqual(panel.children.filter(child => child.className === 'ee-section').map(child => child.textContent),
    ['1. 제2형 당뇨병\n11. 참고\n', '2. 만성 심부전\n', '3. 만성 신장병']);
});

test('product metadata keeps the official link with its representative product', () => {
  const { run } = page();
  const product = run(`mfdsGroupNode(buildMfdsIndex({
    item_seq:[1],item_name:['한글정'],entp_name:[0],main_item_ingr:[0],main_item_ingr_eng:[0],
    permit_date:[0],revision_count:[1],content_group:[0],withdrawn:[0],detail_version:['1'],
    dicts:{entp_name:['제조사'],main_item_ingr:['한글'],main_item_ingr_eng:['Test'],permit_date:['20200101'],withdrawn:['']}
  }),[[0,0]])`);
  product.open = true;
  product.fire('toggle');
  const content = product.children.find(node => node.className === 'product-content') || product;
  const meta = content.children.find(node => node.className === 'meta group-meta');
  const source = meta.children.at(-1);
  assert.equal(source.className, 'group-source');
  assert.equal(source.children.length, 1);
  assert.equal(source.firstElementChild.textContent, '식약처 원문');
  assert.match(source.firstElementChild.href, /^https:\/\/nedrug\.mfds\.go\.kr\//);
});

test('closed combinations contain searchable product summaries while detail bodies stay lazy', () => {
  const { run, calls } = page();
  run(`const index=buildMfdsIndex({
    item_seq:[1,2,3],item_name:['가정','나정','다정'],entp_name:[0,0,0],main_item_ingr:[0,1,0],main_item_ingr_eng:[0,0,0],
    permit_date:[0,0,0],revision_count:[1,1,1],content_group:[0,1,2],withdrawn:[0,0,0],detail_version:['1','2','3'],
    dicts:{entp_name:['제조사'],main_item_ingr:['가','가 + 나'],main_item_ingr_eng:['Test'],permit_date:['20200101'],withdrawn:['']}
  });`);
  const { section, productName } = run('mfdsNode(index,[[2,0],[3,1],[3,2]],"가")');
  assert.equal(productName, '');
  assert.equal(section.firstElementChild.textContent, '식약처 허가 품목 3개');
  assert.match(section.children[2].textContent, /성분 조합 2개.*효능·효과가 같은 품목/);
  const [single, combination] = section.children.find(node => node.className === 'ingredient-list').children;
  assert.ok(!single.open && !combination.open);
  for (const [group, label, count] of [[single,'가','2개'],[combination,'가 +\u00a0나','1개']]) {
    assert.equal(group.tagName, 'DETAILS');
    assert.deepEqual(group.firstElementChild.firstElementChild.children.map(node => node.textContent), [label, count]);
    assert.equal(group.children.length, 2);
    for (const product of group.children[1].children) {
      assert.ok(!product.open);
      assert.equal(product.children.length, 1);
      assert.equal(product.firstElementChild.tagName, 'SUMMARY');
    }
  }
  assert.deepEqual(single.children[1].children.map(node => node.firstElementChild.textContent), ['가정', '다정']);
  assert.equal(combination.children[1].firstElementChild.firstElementChild.textContent, '나정');
  assert.ok(!calls.some(call => call.url.startsWith('mfds/items/')));
  const directMatch = run('mfdsNode(index,[[0,1]],"나정")');
  assert.equal(directMatch.productName, '나정');
  const direct = directMatch.section.children.find(node => node.id === 'mfds-product');
  assert.match(direct.textContent, /나정허가 2020-01-01/);
  assert.equal(direct.children[1].firstElementChild.children[2].href, '#mfds-product-2');
  const shared = run('index.group[2]=index.group[0]; mfdsNode(index,[[2,0],[2,2]],"정")');
  const sharedRows = shared.section.children.find(node => node.id === 'mfds-product').children[1].children;
  const links = sharedRows.map(row => row.children[2]);
  assert.deepEqual(links.map(link => link.href), ['#mfds-product-1', '#mfds-product-1']);
  assert.ok(links.every(link => link.textContent === '공통 효능·효과 보기'));
});

test('MFDS links to the single matching official notice or offers an official next step when there are no criteria', () => {
  const { run } = page();
  run(`data.criteria.state='ready';
    view={products:{notice:el('p')},criteria:[[{sequence:'123'}]]};
    updateMfdsNotice();`);
  assert.match(run('view.products.notice.children[1].href'), /admRulSeq=123$/);
  run('view.criteria.push([{sequence:"456"}]);updateMfdsNotice()');
  assert.equal(run('view.products.notice.children[1].href'), '#sec-criteria');
  run('view.criteria=[];updateMfdsNotice()');
  const official = run('view.products.notice.children[1].href');
  assert.match(official, /^https:\/\/law\.go\.kr\/.*admRulId=37382/);
  const empty = run("document.getElementById('sec-criteria')");
  assert.match(empty.textContent, /일치하는 급여기준 없음/);
  assert.equal(empty.children[1].children[1].href, official);
});

test('broad searches add 200 product summaries at a time across ingredient boundaries', () => {
  const { run, calls, document } = page();
  const { section, productSummaryCount } = run(`const rows=Array.from({length:401},(_,i)=>i);
    const zeros=rows.map(()=>0);
    const index=buildMfdsIndex({
      item_seq:rows,item_name:rows.map(i=>'일치정'+i),entp_name:zeros,main_item_ingr:rows.map(i=>i<201?0:1),
      main_item_ingr_eng:zeros,permit_date:zeros,revision_count:zeros,content_group:rows,
      withdrawn:zeros,detail_version:zeros,
      dicts:{entp_name:['제조사'],main_item_ingr:['성분가','성분나'],main_item_ingr_eng:[''],permit_date:[''],withdrawn:['']}
    });
    mfdsNode(index,rows.map(i=>[2,i]),'일치')`);
  const list = section.children.find(node => node.className === 'ingredient-list');
  const more = section.children.at(-1);
  const counts = () => list.children.map(group => group.children[1].children.length);
  assert.equal(productSummaryCount, 0);
  assert.match(section.textContent, /401개.*성분 조합 2개/);
  assert.deepEqual(counts(), [200]);
  const progress = section.children.find(node => node.className === 'meta mfds-progress');
  assert.match(progress.textContent, /200 \/ 401개 표시 · 201개 남음/);
  assert.match(more.textContent, /효능·효과 묶음 200개 더 보기/);
  const first = list.firstElementChild;
  assert.match(first.firstElementChild.textContent, /묶음 1개 추가 가능/);
  first.open = true;
  more.fire('click');
  assert.deepEqual(counts(), [201, 199]);
  assert.equal(document.activeElement, first.children[1].children[200].firstElementChild);
  assert.equal(document.activeElement.tabIndex, undefined);
  assert.doesNotMatch(first.firstElementChild.textContent, /추가 가능/);
  assert.match(list.children[1].firstElementChild.textContent, /묶음 1개 추가 가능/);
  assert.match(more.textContent, /효능·효과 묶음 1개 더 보기/);
  more.fire('click');
  assert.deepEqual(counts(), [201, 200]);
  assert.equal(document.activeElement, list.children[1].firstElementChild);
  assert.equal(document.activeElement.tabIndex, undefined);
  assert.ok(more.hidden);
  assert.match(progress.textContent, /401 \/ 401개 표시$/);
  assert.doesNotMatch(list.children[1].firstElementChild.textContent, /추가 가능/);
  assert.ok(!calls.some(call => call.url.startsWith('mfds/items/')));
});
