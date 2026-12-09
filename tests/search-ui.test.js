const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settled, criterion } = require('./search-ui-helpers.js');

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

test('an empty page leaves document loading idle until a search', async () => {
  const { calls, run } = page();
  await settled();
  assert.deepEqual(calls.map(call => call.url), ['search-index.json']);
  run("q.value='20260101';q.fire('keydown',{key:'Enter'})");
  await settled();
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

test('the document count link uses a shortcut only for completed document-only results', async () => {
  for (const hasCriteria of [true, false]) {
    const { document, nodes } = page('?q=20260101', url =>
      url === 'documents-index.json' || (hasCriteria && url === 'search-index.json') ? [criterion] : []);
    await settled();
    const docs = document.getElementById('sec-docs');
    assert.ok(docs);
    const link = nodes.get('#result-counts').children.at(-1);
    assert.equal(link.textContent, hasCriteria ? '관련 고시문 및 첨부자료 1건' : '고시 목록으로 이동');
    assert.equal(link.className, hasCriteria ? 'jump-link' : 'jump-link documents-shortcut');
    docs.open = false;
    link.fire('click', { preventDefault() {} });
    assert.equal(docs.open, true);
    assert.equal(document.activeElement, docs.firstElementChild);
  }
});

test('the document count link becomes a shortcut once the product lookup finds nothing', async () => {
  const record = { ...criterion, title: 'SGLT2 첨부', body: 'SGLT2', role: 'annex', ordinal: 1 };
  let finishProducts;
  const products = new Promise(resolve => { finishProducts = resolve; });
  const { document, nodes } = page('?q=SGLT2', url => {
    if (url === 'documents-index.json') return [record];
    if (url.startsWith('mfds/grams/')) return products;
    return [];
  });
  await settled();
  const pending = nodes.get('#result-counts').children.at(-1);
  assert.equal(pending.textContent, '관련 고시문 및 첨부자료 1건');
  assert.equal(pending.className, 'jump-link');
  finishProducts({ build: 'current', grams: {} });
  await settled();
  const link = nodes.get('#result-counts').children.at(-1);
  assert.equal(link.textContent, '고시 목록으로 이동');
  assert.equal(link.className, 'jump-link documents-shortcut');
  const docs = document.getElementById('sec-docs');
  docs.open = false;
  link.fire('click', { preventDefault() {} });
  assert.equal(docs.open, true);
  assert.equal(document.activeElement, docs.firstElementChild);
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
  assert.equal(empty.children[1].textContent, '기준명, 성분명, 제품명, 보험코드, 고시번호 또는 YYYY-MM-DD 형식의 시행일로 다시 검색해 보세요.');
  const source = empty.children.find(child => child.className === 'empty-official-source');
  const links = source.children.filter(child => child.tagName === 'A');
  assert.equal(links.length, 2);
  assert.equal(links[0].textContent, '국가법령정보센터 약제 급여기준 고시');
  assert.equal(links[0].href, 'https://law.go.kr/LSW/admRulLsInfoP.do?admRulId=37382&efYd=0');
  assert.equal(links[1].textContent, '심평원 보험인정기준');
  assert.equal(links[1].href, 'https://www.hira.or.kr/rc/insu/insuadtcrtr/InsuAdtCrtrList.do?pgmid=HIRAA030069000410');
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

test('invalid queries leave the intro visible and clear the URL', () => {
  const { urls, nodes, run } = page('?q=!!!');
  assert.equal(nodes.get('#intro').hidden, false);
  assert.deepEqual(urls, ['/']);
  run("q.value='20260101';q.fire('input');q.fire('keydown',{key:'Enter'});q.value='!!!';q.fire('input');q.fire('keydown',{key:'Enter'})");
  assert.deepEqual(urls, ['/', '?q=20260101', '/']);
  assert.equal(nodes.get('#intro').hidden, false);
});

test('the shared scroll margin follows the pinned input row and both result and revision jumps', async () => {
  const record = { ...criterion, body: '가. 첫 문단\n\n나. 두 번째 문단' };
  const { document, nodes, resize, observed } = page('?q=20260101', url => url === 'search-index.json' ? [record] : []);
  await settled();
  const input = nodes.get('.bar-input');
  const margin = () => document.body.style.get('--search-scroll-margin');
  assert.deepEqual(observed, [input]);
  assert.equal(margin(), '65.5px');
  input.height = 118.25;
  resize();
  assert.equal(margin(), '130.25px');
  const count = nodes.get('#result-counts').firstElementChild;
  count.fire('click', { preventDefault() {} });
  const section = document.getElementById('sec-criteria');
  assert.equal(document.activeElement, section);
  assert.ok(section.scrolled);

  input.height = 53.5;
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

test('home chips search by their ingredient or effective date', () => {
  const { nodes, run, urls } = page('', url => url.startsWith('mfds/grams/') ? { build: 'current', grams: {} } : []);
  const intro = nodes.get('#intro');
  const scope = nodes.get('#search-scope'), queryHelp = nodes.get('#query-help'), recovery = nodes.get('#section-recovery');
  const main = recovery.parentElement;
  assert.equal(queryHelp.parentElement, nodes.get('.bar-input'));
  assert.deepEqual(intro.parentElement.children, [scope, intro, main, nodes.get('#search-resources')]);
  const clickChip = query => intro.fire('click', { target: { closest: () => ({ dataset: { q: query } }) } });
  clickChip('Marstacimab');
  assert.equal(run('view.query'), 'marstacimab');
  clickChip('2026-12-01');
  assert.equal(run('view.query'), '2026-12-01');
  assert.deepEqual(urls, ['?q=Marstacimab', '?q=2026-12-01']);
  assert.equal(intro.hidden, true);
  assert.deepEqual(intro.parentElement.children, [scope, intro, main, nodes.get('#search-resources')]);
  assert.equal(queryHelp.parentElement, nodes.get('.bar-input'));
  run("q.value='';q.fire('keydown',{key:'Enter'})");
  assert.deepEqual(intro.parentElement.children, [scope, intro, main, nodes.get('#search-resources')]);
});

test('an expanded benefit revision shows its attachment and extraction location once', () => {
  const { run } = page();
  const revision = run("revisionNode({ ...searchableCriterion(" + JSON.stringify(criterion) + "),"
    + " series: 'mohw_benefit', attachment_name: '공식 첨부.hwp', source_name: '공식 첨부.hwp',"
    + " attachment_ordinal: 3, source_locator: { comparison: { table: 9, rows: [23] } } }, true)");
  const details = revision.children.find(child => child.tagName === 'DETAILS');
  details.open = true;
  details.fire('toggle');
  assert.equal(revision.textContent.match(/공식 첨부\.hwp/g).length, 1);
  assert.match(revision.textContent, /첨부 3번 · 공식 첨부\.hwp · 표 9 · 행 23/);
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
    let criteriaRecovered = false;
    const { nodes, document } = page('?q=Alpha', url => {
      if (url === 'documents-index.json' && documents) return documents;
      if (url === 'search-index.json' && criteriaRecovered) return [criterion];
      throw new Error('offline');
    });
    await settled();
    const top = nodes.get('#search-recovery'), local = nodes.get('#section-recovery');
    assert.equal(top.children.length, 1);
    assert.match(top.textContent, /급여기준 다시 불러오기/);
    if (documents) {
      const link = top.firstElementChild.children.at(-1);
      assert.equal(link.textContent, '관련 고시문 및 첨부자료 1건 보기');
      assert.ok(!nodes.get('#result-counts').children.some(child => child.href === '#sec-docs'));
      link.fire('click', { preventDefault() {} });
      assert.equal(document.getElementById('sec-docs').open, true);
      assert.equal(local.children.length, 1);
      criteriaRecovered = true;
      top.firstElementChild.children[1].firstElementChild.fire('click');
      await settled();
      assert.equal(top.children.length, 0);
      assert.equal(nodes.get('#result-counts').children.filter(child => child.href === '#sec-docs').length, 1);
    } else {
      assert.equal(top.firstElementChild.firstElementChild.textContent, '검색 자료를 불러오지 못했습니다');
      assert.match(top.textContent, /식약처 허가 품목 다시 불러오기.*관련 문서 검색 자료 다시 불러오기/);
      assert.equal(local.children.length, 0);
    }
    assert.doesNotMatch(nodes.get('#status').textContent, /0건/);
  }
});

test('reviewed documents render a question table and link the official attachment', () => {
  const { run } = page();
  const result = run(`
    (() => {
      const container = el('div');
      const sourcePage = 'https://www.mohw.go.kr/board.es?bid=0026&list_no=42&act=view';
      const sourceUrl = 'https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=42&seq=4';
      appendDocuments([[{
        ...${JSON.stringify(criterion)}, role: 'qa', sequence: 'mohw-42', ordinal: 1004,
        source_ordinal: 4, publisher: 'mohw.go.kr', attribution: '보건복지부',
        source_page: sourcePage, source_url: sourceUrl, has_source_figure: true,
        table_views: [[0, 4, '질의응답', 1, [
          [['연번', 1, 1, 9], ['질의', 1, 1, 1], ['답변', 1, 1, 1]],
          [['1', 1, 1, 8], ['질문', 1, 1, 0], ['답', 1, 1, 0]],
        ]]],
      }]], container, []);
      const [, source, card] = container.firstElementChild.children;
      card.open = true;
      card.fire('toggle');
      const [, credit, note, body] = card.children;
      function descendants(node) {
        return [node, ...node.children.filter(child => typeof child === 'object').flatMap(descendants)];
      }
      const section = descendants(body).find(node => 'qa' in node.dataset);
      const table = descendants(section).find(node => node.tagName === 'TABLE');
      const [, columns, head, rows] = table.children;
      return {
        source: source.firstElementChild.href, credit: credit.textContent,
        figure: note.firstElementChild.href, figureLabel: note.textContent,
        columns: Array.from(columns.children, col => col.className),
        header: Array.from(head.firstElementChild.children, cell => [cell.scope, cell.textContent]),
        answer: rows.firstElementChild.children[2].textContent,
      };
    })()
  `);
  assert.equal(result.source, 'https://www.mohw.go.kr/board.es?bid=0026&list_no=42&act=view');
  assert.match(result.credit, /복지부 게시물 · 첨부 4번/);
  assert.equal(result.figure, 'https://www.mohw.go.kr/boardDownload.es?bid=0026&list_no=42&seq=4');
  assert.equal(result.figureLabel, '그림은 원문에서 확인');
  assert.deepEqual(JSON.parse(JSON.stringify(result.header)), [['col', '연번'], ['col', '질의'], ['col', '답변']]);
  assert.deepEqual(Array.from(result.columns), ['qa-number', 'qa-question', 'qa-answer']);
  assert.equal(result.answer, '답');
});
