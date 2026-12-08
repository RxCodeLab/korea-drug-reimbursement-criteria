// Run with `node --test tests/*.test.js`.
const test = require('node:test');
const assert = require('node:assert');
const core = require('../drug_criteria/site/assets/search-core.js');

// Same shape as drug_criteria.search.indexes.encode_mfds_index output: one array per field, dictionary ids for repeated values.
const fieldOf = (row, field) => row[field];
const columnar = rows => {
  const dictFields = ['entp_name', 'main_item_ingr', 'main_item_ingr_eng', 'permit_date', 'withdrawn'];
  const index = { dicts: {} };
  for (const field of dictFields) {
    const table = [...new Set(rows.map(row => fieldOf(row, field)))];
    index.dicts[field] = table;
    index[field] = rows.map(row => table.indexOf(fieldOf(row, field)));
  }
  const groups = [...new Set(rows.map(row => row.content))];
  index.content_group = rows.map(row => groups.indexOf(row.content));
  index.item_seq = rows.map(row => row.seq);
  index.item_name = rows.map(row => row.name);
  index.revision_count = rows.map(row => row.revisions ?? 1);
  index.detail_version = rows.map(row => row.version ?? String(row.seq));
  return index;
};
const product = (seq, name, overrides = {}) => ({
  seq, name, entp_name: '시험제약', main_item_ingr: '다파글리플로진', main_item_ingr_eng: 'Dapagliflozin',
  permit_date: '20200101', withdrawn: '', content: 'a', ...overrides,
});
const packed = () => columnar([
  product(1, '다파진정10밀리그램(다파글리플로진)', { revisions: 2 }),
  product(2, '무관정', { entp_name: '다른제약', main_item_ingr: '메트포르민', main_item_ingr_eng: 'Metformin',
                         permit_date: '20210202', content: 'b' }),
]);

// Reference definition of the tiers matchMfds must produce.
const mfdsTier = (item, terms) => {
  const exact = [item.entp_name, item.main_item_ingr, item.main_item_ingr_eng].join('|').toLocaleLowerCase('ko');
  if (terms.some(t => item.brand === t)) return 0;
  if (terms.some(t => item.brand.startsWith(t))) return 1;
  if (terms.some(t => item.nameKey.includes(t))) return 2;
  if (terms.some(t => exact.includes(t))) return 3;
  return 4;
};
const mfds = (row = 0) => core.materializeMfds(core.buildMfdsIndex(packed()), row, 0);

test('brandName strips strength and parentheses and lowercases', () => {
  assert.equal(core.brandName('다파진정10밀리그램(다파글리플로진)'), '다파진정');
  assert.equal(core.brandName('슈글렛정50밀리그램(이프라글리플로진L-프롤린)'), '슈글렛정');
  assert.equal(core.brandName('ABC Tab 5mg'), 'abc tab');
  assert.equal(core.brandName('무관정'), '무관정');
});

test('dateLabel formats YYYYMMDD with hyphens', () => {
  assert.equal(core.dateLabel('20260901'), '2026-09-01');
});

test('reference tiers go from exact brand match to no match', () => {
  const item = mfds();
  assert.equal(mfdsTier(item, ['다파진정']), 0);
  assert.equal(mfdsTier(item, ['다파진']), 1);
  assert.equal(mfdsTier(item, ['10밀리그램']), 2);
  assert.equal(mfdsTier(item, ['dapagliflozin']), 3);
  assert.equal(mfdsTier(item, ['zzz']), 4);
  assert.equal(mfdsTier(item, ['zzz', '다파진정']), 0);
});

test('buildMfdsIndex keeps columns and precomputed search keys', () => {
  const idx = core.buildMfdsIndex(packed());
  assert.equal(idx.n, 2);
  assert.deepEqual(idx.names, ['다파진정10밀리그램(다파글리플로진)', '무관정']);
  assert.deepEqual(idx.brands, ['다파진정', '무관정']);
  assert.deepEqual(idx.entp.table, ['시험제약', '다른제약']);
  assert.deepEqual([...idx.entp.ids], [0, 1]);
  assert.deepEqual(idx.ingrEngLow, ['dapagliflozin', 'metformin']);
});

test('matchMfds returns rows ordered by tier and drops non-matches', () => {
  const idx = core.buildMfdsIndex(packed());
  assert.deepEqual(core.matchMfds(idx, ['다파진정']), [[0, 0]]);
  assert.deepEqual(core.matchMfds(idx, ['다파진']), [[1, 0]]);
  assert.deepEqual(core.matchMfds(idx, ['10밀리그램']), [[2, 0]]);
  assert.deepEqual(core.matchMfds(idx, ['metformin']), [[3, 1]]);
  assert.deepEqual(core.matchMfds(idx, ['zzz']), []);
  assert.deepEqual(core.matchMfds(idx, []), []);
  // Terms are OR-ed.
  assert.deepEqual(core.matchMfds(idx, ['metformin', '다파진정']), [[0, 0], [3, 1]]);
});

test('matchMfds agrees with the reference tiers', () => {
  const idx = core.buildMfdsIndex(packed());
  for (const terms of [['다파진정'], ['다파진'], ['10밀리그램'], ['dapagliflozin'], ['zzz'], ['시험제약']]) {
    const viaScan = new Map(core.matchMfds(idx, terms).map(([tier, row]) => [row, tier]));
    for (let row = 0; row < idx.n; row++) {
      const expected = mfdsTier(core.materializeMfds(idx, row, 0), terms);
      assert.equal(viaScan.has(row) ? viaScan.get(row) : 4, expected, `terms=${terms} row=${row}`);
    }
  }
});

test('materializeMfds builds a row object', () => {
  const idx = core.buildMfdsIndex(packed());
  const item = core.materializeMfds(idx, 0, 2);
  assert.equal(item.item_seq, 1);
  assert.equal(item.entp_name, '시험제약');
  assert.equal(item.main_item_ingr, '다파글리플로진');
  assert.equal(item.permit_date, '20200101');
  assert.equal(item.revision_count, 2);
  assert.equal(item.detail_version, '1');
  assert.equal(item.withdrawn, '');
  assert.equal(item.source_url, 'https://nedrug.mfds.go.kr/pbp/CCBBB01/getItemDetail?itemSeq=1');
  assert.equal(item.tier, 2);
});

test('indicationGroups groups by ingredient, then by indication', () => {
  const index = core.buildMfdsIndex(columnar([
    product(1, '가정', { main_item_ingr: '성분A', permit_date: '20200202', content: 'k1' }),
    product(2, '나정', { main_item_ingr: '성분A', permit_date: '20200101', content: 'k1' }),
    product(3, '다정', { main_item_ingr: '성분A', permit_date: '20200202', content: 'k2' }),
    product(4, '라정', { main_item_ingr: '', content: 'k3' }),
  ]));
  const groups = core.indicationGroups(index, [[0, 0], [0, 1], [0, 2], [0, 3]]);
  assert.equal(groups.length, 2);
  assert.equal(groups[0].ingredient, '성분A');
  assert.equal(groups[0].groups.length, 2);
  // Same indication together, oldest permit first.
  assert.deepEqual(groups[0].groups[0].map(m => index.names[m[1]]), ['나정', '가정']);
  assert.equal(groups[1].ingredient, '성분 미상');
});

test('indicationGroups keeps tier order', () => {
  const index = core.buildMfdsIndex(packed());
  const groups = core.indicationGroups(index, [[0, 1], [3, 0]]);
  assert.deepEqual(groups.map(g => g.ingredient), ['메트포르민', '다파글리플로진']);
});

test('baseProductRows accepts only the query and an optional dosage form after stripping strength', () => {
  const index = core.buildMfdsIndex(columnar([
    product(1, '아모잘탄엑스큐정5/50/10/10밀리그램'),
    product(2, '아모잘탄정5/50밀리그램(성분 표기)'),
    product(3, '아모잘탄 필름코팅정 5/100밀리그램'),
    product(4, '아모잘탄서방정'),
    product(5, '뉴아모잘탄정'),
    product(6, '아모잘탄'),
    product(7, '아모잘탄액', { main_item_ingr_eng: '아모잘탄' }),
    product(8, '아모잘탄과립', { main_item_ingr: '아모잘탄' }),
  ]));
  const query = '아모잘탄';
  assert.deepEqual([...core.baseProductRows(index, core.matchMfds(index, [query]), query)], [5, 1, 2]);
});

test('indicationGroups puts base combinations and their indication buckets first and keeps other ranks', () => {
  const index = core.buildMfdsIndex(columnar([
    product(1, '아모잘탄엑스큐정', { main_item_ingr: '가나|다라', content: 'a' }),
    product(2, '아모잘탄서방정', { main_item_ingr: '마바|사아', content: 'b' }),
    product(3, '아모잘탄정5/50밀리그램', { main_item_ingr: '마바|사아', content: 'c' }),
    product(4, '아모잘탄정5/100밀리그램', { main_item_ingr: '마바|사아', content: 'c', permit_date: '20190101' }),
    product(5, '아모잘탄플러스정', { main_item_ingr: '자차|카타', content: 'd' }),
  ]));
  const query = '아모잘탄';
  const matches = core.matchMfds(index, [query]);
  const baseRows = core.baseProductRows(index, matches, query);
  const groups = core.indicationGroups(index, matches, [], baseRows);
  assert.deepEqual(groups.map(group => group.groups.map(bucket => bucket.map(([, row]) => row))),
    [[[3, 2], [1]], [[0]], [[4]]]);
  assert.equal(core.baseProductRows(index, matches, '아모').size, 0);
});

test('searchableCriterion normalizes each field independently', () => {
  const record = core.searchableCriterion({
    title: 'Dapagliflozin 경구제', body: '제2형 당뇨병', class_header: '[219] 당뇨병용제',
    effective_date: '20260601', notice_number: '2026-117',
  });
  assert.ok(record.searchFields.includes('dapagliflozin 경구제'));
  assert.ok(record.searchFields.includes('2026-06-01'));
  assert.ok(record.searchFields.includes('20260601'));
  assert.ok(record.searchFields.includes('고시 제2026-117호'));
});

test('groupsBy keeps first-seen order', () => {
  const groups = core.groupsBy([{ k: 'b', n: 1 }, { k: 'a', n: 2 }, { k: 'b', n: 3 }], 'k');
  assert.deepEqual(groups.map(g => g.map(x => x.n)), [[1, 3], [2]]);
});

test('MFDS_GROUP_LIMIT is a positive number', () => {
  assert.equal(typeof core.MFDS_GROUP_LIMIT, 'number');
  assert.ok(core.MFDS_GROUP_LIMIT > 0);
});

const criterion = (key, title, date) => ({ key, title, effective_date: date, sequence: date });

test('groupCriteria ranks title matches before body-only matches', () => {
  const records = [
    criterion('class', '당뇨병용제', '20260601'),
    criterion('class', '당뇨병용제', '20260501'),
    criterion('drug', 'Dapagliflozin 경구제', '20240101'),
  ];
  const groups = core.groupCriteria(records, ['dapagliflozin']);
  assert.deepEqual(groups.map(g => g[0].key), ['drug', 'class']);
  assert.deepEqual(groups[1].map(r => r.effective_date), ['20260601', '20260501']);
  // Without a title match the order is newest first.
  assert.deepEqual(core.groupCriteria(records, ['zzz']).map(g => g[0].key), ['class', 'drug']);
  assert.deepEqual(core.groupCriteria(records).map(g => g[0].key), ['class', 'drug']);
});

test('groupCriteria ranks 당뇨병용제 between title or alias hits and body hits', () => {
  const records = [
    ['aflibercept', 'Aflibercept', '20261101', '[131] 안과용제', '당뇨병성 황반부종'],
    ['ranibizumab', 'Ranibizumab', '20261101', '[131] 안과용제', '당뇨병성 황반부종'],
    ['empagliflozin', 'Empagliflozin', '20260801', '[396] 당뇨병용제', '급여 기준'],
    ['dapagliflozin', 'Dapagliflozin', '20250701', '[396]', '당뇨병'],
    ['dapagliflozin', 'Dapagliflozin', '20240701', '[396] 당뇨병용제', '급여 기준'],
    ['general', '당뇨병용제', '20240101', '[일반원칙] 당뇨병용제', '급여 기준'],
    ['antithrombotic', '경구용 항혈전제', '20261001', '[일반원칙] 경구용 항혈전제', '허가사항 범위 내에서 급여를 인정함.\n위험인자: 당뇨병'],
    ['empty', '분류명 없음', '20260901', '', '당뇨병'],
    ['missing', '분류 헤더 누락', '20260902', undefined, '당뇨병'],
    ['alias', '복합경구제', '20230101', '[219] 기타', '급여 기준', '당뇨병 복합제'],
    ['number', '기타 약제', '20261201', '[219] 기타', '고시번호 396'],
  ].map(([key, title, date, class_header, body, aliases]) => core.searchableCriterion({
    ...criterion(key, title, date), class_header, body, aliases, notice_number: '2026-1',
  }));
  const groupsFor = query => {
    const terms = core.searchTerms(query);
    return core.groupCriteria(records.filter(row => row.searchFields.some(field => field.includes(terms[0]))), terms);
  };
  const groups = groupsFor('당뇨병');
  assert.deepEqual(groups.map(g => g[0].key), [
    'general', 'alias', 'empagliflozin', 'dapagliflozin', 'aflibercept', 'ranibizumab', 'antithrombotic', 'missing', 'empty',
  ]);
  assert.deepEqual(groups[3].map(row => row.effective_date), ['20250701', '20240701']);
  assert.equal(groupsFor('396')[0][0].key, 'number');
  assert.deepEqual(groupsFor('일반원칙').map(g => g[0].key), ['antithrombotic', 'general']);
});

test('groupCriteria ranks opening class lists like class headers and keeps prose scope below them', () => {
  const hypertension = '동반질환 및 합병증이 없는 고혈압 환자에게 투여하는 혈압강하제는 허가사항 범위 내에서 요양급여를 인정함.';
  const cancer = '1） 약제의 범위： 가) 항암요법제 사용 관련 ● 245 부신호르몬제； ' +
    '313 비타민B제(비타민B1（참고: 117 정신신경용제）, 396 당뇨병용제는 제외), ' +
    '399 따로 분류되지 않는 대사성 의약품 421\n항악성종양제, ' +
    '429 기타의 종양치료제, 431 방사성\n의약품, 항암면역요법제 ' +
    '나. 암성통증치료제 사용 관련\n○ 117 정신신경용제 (2) 비용부담\n○ 218 동맥경화용제';
  const records = [
    ['hypertension', '고혈압약제', '20230101', '[일반원칙] 고혈압약제', `1. ${hypertension.replace('고혈압 환자에게', '고혈압\n환자에게')}`],
    ['hypertension-drug', '혈압약 성분', '20260101', '[214] 혈압강하제', '급여 기준'],
    ['other', '다른 약제', '20270101', '[219] 기타', hypertension],
    ['cancer', '암환자 약제의 범위 및 비용부담', '20250101', '[일반원칙]', cancer],
    ['cancer-drug', '항암 성분', '20240101', '[421] 항악성종양제', '급여 기준'],
    ['tumor-drug', '종양 약제 성분', '20240101', '[429] 기타의 종양치료제', '급여 기준'],
    ['mental-drug', '루라시돈', '20240101', '[117] 정신신경용제', '급여 기준'],
    ['later', '다른 일반원칙', '20260101', '[일반원칙]', `별도 고시 참조.\n${cancer}`],
    ['diabetes-drug', '당뇨 약제 성분', '20240101', '[396] 당뇨병용제', '급여 기준'],
  ].map(([key, title, date, class_header, body]) => core.searchableCriterion({
    ...criterion(key, title, date), class_header, body, notice_number: '2026-1',
  }));
  const keysFor = (query, candidates = records) => {
    const terms = core.searchTerms(query);
    return core.groupCriteria(candidates.filter(row => row.searchFields.some(field => field.includes(query))), terms)
      .map(group => group[0].key);
  };
  assert.deepEqual(keysFor('혈압강하'), ['hypertension-drug', 'hypertension', 'other']);
  assert.deepEqual(keysFor('항악성종양제'), ['cancer', 'cancer-drug', 'later']);
  assert.deepEqual(keysFor('421'), ['later', 'cancer', 'cancer-drug']);
  for (const name of ['부신호르몬제', '비타민b제', '방사성 의약품']) {
    assert.deepEqual(keysFor(name), ['cancer', 'later']);
  }
  for (const name of ['비타민b1', '항암면역요법제', '동맥경화용제']) {
    assert.deepEqual(keysFor(name), ['later', 'cancer']);
  }
  for (const bullet of ['', '○ ', '· ', '- ']) {
    const candidates = records.map(row => row.key === 'cancer'
      ? core.searchableCriterion({ ...row, body: cancer.replace('： 가)', `： ${bullet}가)`) })
      : row);
    for (const name of ['종양치료', '종양치료제', '기타의 종양치료제']) {
      assert.deepEqual(keysFor(name, candidates), ['cancer', 'tumor-drug', 'later']);
    }
    assert.deepEqual(keysFor('항악성종양제', candidates), ['cancer', 'cancer-drug', 'later']);
  }
  assert.deepEqual(keysFor('당뇨병용제'), ['diabetes-drug', 'later', 'cancer']);
  for (const name of ['정신', '정신신경용제']) {
    assert.deepEqual(keysFor(name), ['mental-drug', 'later', 'cancer']);
  }
});

test('ingredientLabel joins ingredients', () => {
  assert.equal(core.ingredientLabel('다파글리플로진|글리메피리드'), '다파글리플로진 + 글리메피리드');
  assert.equal(core.ingredientLabel(''), '성분 미상');
});

test('indicationGroups puts single ingredients before combinations within a tier', () => {
  const index = core.buildMfdsIndex(columnar([
    product(1, '가정', { main_item_ingr: '다파|메트', content: 'k1' }),
    product(2, '나정', { main_item_ingr: '다파', content: 'k2' }),
  ]));
  assert.deepEqual(core.indicationGroups(index, [[3, 0], [3, 1]]).map(g => g.ingredient), ['다파', '다파 + 메트']);
  // A better tier still wins over single-vs-combination.
  assert.deepEqual(core.indicationGroups(index, [[0, 0], [3, 1]]).map(g => g.ingredient), ['다파 + 메트', '다파']);
});

// Mirrors drug_criteria.search.indexes.write_mfds_shards for a handful of rows.
const shards = (rows, blockRows) => {
  const files = {};
  const blocks = [];
  const order = rows.map((row, i) => i).sort((a, b) => rows[a].main_item_ingr.localeCompare(rows[b].main_item_ingr) || a - b);
  for (let start = 0; start < order.length; start += blockRows) {
    const ids = order.slice(start, start + blockRows), block = blocks.length;
    files[`blocks/${block}.json`] = { build: 'b', row: ids,
      ...Object.fromEntries(['item_seq', 'item_name', 'revision_count', 'entp_name', 'main_item_ingr', 'main_item_ingr_eng', 'permit_date', 'withdrawn']
        .map(field => [field, ids.map(i => field === 'item_seq' ? rows[i].seq : field === 'item_name' ? rows[i].name
          : field === 'revision_count' ? (rows[i].revisions ?? 1) : fieldOf(rows[i], field))])),
      content_group: ids.map(i => columnar(rows).content_group[i]),
      detail_version: ids.map(i => columnar(rows).detail_version[i]) };
    blocks.push(ids);
    for (const i of ids) for (const text of [rows[i].name, rows[i].main_item_ingr, rows[i].main_item_ingr_eng, rows[i].entp_name]) {
      const chars = Array.from(text.toLowerCase());
      for (let k = 0; k + 1 < chars.length; k++) {
        const gram = chars[k] + chars[k + 1], path = `grams/${core.gramBucket(gram)}.json`;
        files[path] ??= { build: 'b', grams: {} };
        const list = files[path].grams[gram] ??= [];
        if (!list.includes(block)) list.push(block);
      }
    }
  }
  return path => Promise.resolve(files[path] ?? { build: 'b', grams: {} });
};

test('gramBucket matches search.mfds_indexes.gram_bucket', () => {
  assert.equal(core.gramBucket('다파'), 40);
  assert.deepEqual(core.gramsOf('다파글리'), ['다파', '파글', '글리']);
});

test('productResults returns what a full scan returns, in the same order', async () => {
  const rows = [
    product(1, '다파진정10밀리그램', { permit_date: '20200202' }),
    product(2, '메트정', { main_item_ingr: '메트포르민', main_item_ingr_eng: 'Metformin', content: 'b' }),
    product(3, '다파메트서방정', { main_item_ingr: '다파글리플로진|메트포르민', main_item_ingr_eng: 'Dapagliflozin/Metformin', content: 'c' }),
    product(4, '무관정', { main_item_ingr: '무관', main_item_ingr_eng: 'None', entp_name: '다른제약', content: 'd' }),
    product(5, '다파린정', { permit_date: '20190101' }),
  ];
  const full = core.buildMfdsIndex(columnar(rows));
  const load = shards(rows, 2);
  const key = (index, matches) => matches.map(([tier, row]) => `${tier}:${index.seqs[row]}`).join(',');
  for (const terms of [['다파'], ['메트포르민'], ['metformin'], ['다른제약'], ['다파진정'], ['없는말'], ['메트', '무관']]) {
    const result = await core.productResults(terms, load, async () => full);
    assert.equal(key(result.index, result.matches), key(full, core.matchMfds(full, terms)), terms.join(' '));
  }
  // Only blocks holding every fragment of the term are fetched.
  assert.deepEqual(await core.candidateBlocks(['무관'], load), [2]);
});

test('productResults falls back to the full index past FULL_INDEX_BLOCKS candidates', async () => {
  const rows = Array.from({ length: (core.FULL_INDEX_BLOCKS + 1) * 2 }, (_, i) => product(i + 1, `공통정${i}`, { content: `k${i}` }));
  let usedFull = false;
  const full = core.buildMfdsIndex(columnar(rows));
  const result = await core.productResults(['공통'], shards(rows, 1), async () => { usedFull = true; return full; });
  assert.ok(usedFull);
  assert.equal(result.matches.length, rows.length);
});

test('productTerms drops one-character terms', () => {
  assert.deepEqual(core.productTerms(['정', '다파', 'a', 'ab']), ['다파', 'ab']);
});

test('searchTerms keeps the input as one phrase; productTerms drops dates and notice numbers', () => {
  assert.deepEqual(core.searchTerms('  Dapagliflozin   경구제 '), ['dapagliflozin 경구제']);
  assert.deepEqual(core.searchTerms(' · , '), []);
  assert.deepEqual(core.productTerms(['2026-06-01', '20260601', '제2026-117호', '고시 제2026-117호', '2026-117', '다파', '10밀리그램']),
                   ['다파', '10밀리그램']);
});

test('a phrase with a space still finds its products through fragment files', async () => {
  const rows = [product(1, '다파진정 10밀리그램'), product(2, '다파진정'), product(3, '무관 10밀리그램', { main_item_ingr: '무관' })];
  const full = core.buildMfdsIndex(columnar(rows));
  const result = await core.productResults(['다파진정 10밀리그램'], shards(rows, 1), async () => full);
  assert.deepEqual(result.matches.map(([, row]) => full.seqs[row]), [1]);
});

test('fragments skip punctuation; a term with no indexed fragment uses the full index', async () => {
  assert.deepEqual(core.gramsOf('l-프롤린'), ['프롤', '롤린']);
  const rows = [product(1, 'a-b정'), product(2, '다파정')];
  let usedFull = false;
  const full = core.buildMfdsIndex(columnar(rows));
  const result = await core.productResults(['a-'], shards(rows, 1), async () => { usedFull = true; return full; });
  assert.ok(usedFull);
  assert.deepEqual(result.matches.map(([, row]) => full.seqs[row]), [1]);
});

// A few entries of search.names.PRODUCT_STRIPPED, longest first as the page receives them.
const SUFFIXES = ['프로판디올수화물', '포르메이트', '오수화물', '시트르산', '염산염', '나트륨', '수화물'];
test('productBase drops salts but keeps salts that name the drug', () => {
  assert.equal(core.productBase('다파글리플로진프로판디올수화물', SUFFIXES), '다파글리플로진');
  assert.equal(core.productBase('메만틴 염산염', SUFFIXES), '메만틴');
  assert.equal(core.productBase('아셀렌산나트륨오수화물', SUFFIXES), '아셀렌산나트륨');
  assert.equal(core.productBase('다파글리플로진시트르산(미분화)', SUFFIXES), '다파글리플로진');
  // An acid, inorganic or hydrogen stem means the salt is the drug itself.
  assert.equal(core.productBase('알긴산나트륨', SUFFIXES), '알긴산나트륨');
  assert.equal(core.productBase('탄산수소나트륨', SUFFIXES), '탄산수소나트륨');
  assert.equal(core.productBaseLabel('메트포르민염산염|다파글리플로진프로판디올수화물', SUFFIXES), '다파글리플로진|메트포르민');
});

test('indicationGroups puts salt variants under one ingredient heading', () => {
  const index = core.buildMfdsIndex(columnar([
    product(1, '가정', { main_item_ingr: '다파글리플로진프로판디올수화물', content: 'k1' }),
    product(2, '나정', { main_item_ingr: '다파글리플로진포르메이트', content: 'k1' }),
  ]));
  const groups = core.indicationGroups(index, [[3, 0], [3, 1]], SUFFIXES);
  assert.deepEqual(groups.map(g => g.ingredient), ['다파글리플로진']);
  assert.deepEqual(groups[0].groups.map(bucket => bucket.map(match => match[1])), [[0, 1]]);
});

test('groupRepresentative prefers a marketed product in the best tier and counts withdrawn others', () => {
  const index = core.buildMfdsIndex(columnar([
    product(1, '오리지널정', { withdrawn: '2024-04-25 취하' }),
    product(2, '제네릭정'),
    product(3, '다른제네릭정', { withdrawn: '2025-01-01 취소' }),
  ]));
  const { best, withdrawn } = core.groupRepresentative(index, [[3, 0], [3, 1], [3, 2]]);
  assert.equal(best[1], 1);
  assert.equal(withdrawn, 2);
  // A better tier still wins over marketing status.
  assert.equal(core.groupRepresentative(index, [[0, 0], [3, 1]]).best[1], 0);
  // All withdrawn: the first (oldest) stays.
  assert.equal(core.groupRepresentative(index, [[3, 0], [3, 2]]).best[1], 0);
});

test('shortProductName drops parentheses that repeat the ingredient only', () => {
  assert.equal(core.shortProductName('포시가정10밀리그램(다파글리플로진프로판디올수화물)', '다파글리플로진프로판디올수화물'), '포시가정10밀리그램');
  assert.equal(core.shortProductName('직듀오서방정(다파글리플로진/메트포르민염산염)', '메트포르민염산염|다파글리플로진'), '직듀오서방정');
  assert.equal(core.shortProductName('가정(수출용)', '다파글리플로진'), '가정(수출용)');
  assert.equal(core.shortProductName('나정', '다파글리플로진'), '나정');
});

test('numberedLines breaks only at the next item number', () => {
  const text = "1. 제 2형 당뇨병: '사용상의 주의사항, 11. 전문가를 위한 정보' 참고 2. 만성 심부전 3. 만성 신장병";
  assert.equal(core.numberedLines(text), "1. 제 2형 당뇨병: '사용상의 주의사항, 11. 전문가를 위한 정보' 참고\n2. 만성 심부전\n3. 만성 신장병");
  assert.equal(core.numberedLines('번호 없는 문장'), '번호 없는 문장');
  assert.equal(core.numberedLines('이 약은 1. 가 2. 나'), '이 약은\n1. 가\n2. 나');
});

test('productBaseLabel gives one label for a combination in any order', () => {
  assert.equal(core.productBaseLabel('메트포르민염산염|다파글리플로진프로판디올수화물', SUFFIXES),
               core.productBaseLabel('다파글리플로진프로판디올수화물|메트포르민염산염', SUFFIXES));
});

test('criterion search normalizes whitespace in indexed text and ranking', () => {
  const drug = { ...criterion('drug', 'Drug\t Name', '20240101'), body: '', aliases: 'Trial\u00a0\u00a0Name' };
  const body = { ...criterion('body', 'Other', '20260601'), body: 'Drug\n   Name, Trial\nName' };
  for (const phrase of ['Drug Name', 'Trial Name']) {
    const terms = core.searchTerms(phrase);
    const matching = [body, drug].map(core.searchableCriterion)
      .filter(record => record.searchFields.some(field => field.includes(terms[0])));
    assert.deepEqual(core.groupCriteria(matching, terms).map(group => group[0].key), ['drug', 'body']);
  }
});

test('an older matching title ranks its criterion above a newer body-only group', () => {
  const records = [
    criterion('drug', 'Other title', '20250101'),
    criterion('drug', 'Drug name', '20240101'),
    criterion('body', 'Unrelated title', '20260101'),
  ];
  const groups = core.groupCriteria(records, ['drug name']);
  assert.deepEqual(groups.map(group => group[0].key), ['drug', 'body']);
  assert.deepEqual(groups[0].map(record => record.effective_date), ['20250101', '20240101']);
});

test('normalized product matches agree across full and shard indexes', async () => {
  const rows = [
    product(1, 'Trial\t\tName'),
    product(2, 'Other', { entp_name: 'Trial\u00a0 Name' }),
    product(3, 'Unrelated', { main_item_ingr: 'Trial\nName' }),
    product(4, 'Different', { main_item_ingr_eng: 'Trial\r\nName' }),
    product(5, 'Trial-Name'),
  ];
  const terms = core.searchTerms(' Trial   Name ');
  const full = core.buildMfdsIndex(columnar(rows));
  const sharded = await core.productResults(terms, shards(rows, 1), async () => assert.fail('Expected shard search'));
  const keys = (index, matches) => matches.map(([tier, row]) => [tier, index.seqs[row]]);
  const expected = [[0, 1], [3, 2], [3, 3], [3, 4]];
  assert.deepEqual(keys(full, core.matchMfds(full, terms)), expected);
  assert.deepEqual(keys(sharded.index, sharded.matches), expected);
  assert.equal(core.materializeMfds(sharded.index, 0, 0).detail_version, '1');
});

const lookupFixture = require('./fixtures/lookup_tiers.json');
const lookupRows = lookupFixture.rows.map(core.searchableCriterion);
const tieredGroups = (query, lookup = lookupFixture.lookup) => {
  const terms = core.searchTerms(query);
  const matches = lookupRows.filter(row => terms.some(term => row.searchFields.some(field => field.includes(term))));
  return core.groupCriteria(matches, terms, core.lookupCandidates(lookup && core.checkedLookup(lookup), terms),
    key => lookupRows.filter(row => row.key === key));
};

test('one ranked list keeps code, title or alias, phrase, relation and 유사 기준 tiers in order', () => {
  for (const [query, expected] of lookupFixture.queries) {
    assert.deepStrictEqual(tieredGroups(query).map(group => [group.tier, group[0].key]), expected, query);
  }
  const similar = tieredGroups('당뇨병').find(group => group[0].key === 'similar-b');
  assert.deepStrictEqual(similar.map(row => row.sequence), ['108', '098']);
  assert.strictEqual(core.TIER_LABELS[similar.tier], '유사 기준');
});

test('a criterion appears once, in its highest tier, and exact hits never fall below 유사 기준', () => {
  const groups = tieredGroups('당뇨병');
  const keys = groups.map(group => group[0].key);
  assert.strictEqual(new Set(keys).size, keys.length);
  assert.strictEqual(groups.find(group => group[0].key === 'title-hit').tier, 'exact_title_alias');
  assert.strictEqual(groups.find(group => group[0].key === 'code-hit').tier, 'exact_code');
  assert.strictEqual(groups.find(group => group[0].key === 'phrase-body').tier, 'whole_phrase');
  const order = groups.map(group => core.MATCH_TIERS.indexOf(group.tier));
  assert.deepStrictEqual(order, [...order].sort((a, b) => a - b));
  assert.deepStrictEqual(tieredGroups('당뇨병', null).map(group => group.tier),
    ['exact_title_alias', 'exact_title_alias', 'whole_phrase', 'whole_phrase', 'whole_phrase']);
});

const scoringContract = require('../drug_criteria/contracts/lookup_scoring.json');
const lookupOf = fields => ({version: 3, index_sha256: '0'.repeat(64), scoring: scoringContract, codes: {}, relations: {},
  aliases: {}, title_terms: {}, terms: {}, forms: {}, formless: [], generic: [], ...fields});

test('the 유사 기준 tier is capped and ordered by lookup score, then newest date, then target order', () => {
  const targets = Array.from({length: 12}, (_, i) => [`k${i}`, i % 2 ? '20260101' : '20250101']);
  const lookup = lookupOf({targets, terms: {가나: [1000, targets.map((_, i) => i)], 다라: [1000, [11, 1]]}});
  const rows = targets.map(([key, date]) => core.searchableCriterion({
    key, title: key, body: '', action: '변경', class_header: '', effective_date: date, notice_number: '', sequence: key,
  }));
  const single = core.lookupCandidates(core.checkedLookup(lookup), core.searchTerms('가나'));
  assert.deepStrictEqual(single.semantic.slice(0, 3), ['k0', 'k1', 'k2']);
  const groups = core.groupCriteria([], core.searchTerms('가나'), single, key => rows.filter(row => row.key === key));
  assert.strictEqual(groups.length, core.LOOKUP_LIMIT);
  const byDate = lookupOf({targets, terms: {가나: [1000, [0, 1]], 다라: [1000, [1, 0]]}});
  assert.deepStrictEqual(core.lookupCandidates(byDate, core.searchTerms('가나 다라')).semantic, ['k1', 'k0']);
  const byTarget = lookupOf({targets, terms: {가나: [1000, [2, 0]], 다라: [1000, [0, 2]]}});
  assert.deepStrictEqual(core.lookupCandidates(byTarget, core.searchTerms('가나 다라')).semantic, ['k0', 'k2']);
});

test('유사 기준 needs evidence for two thirds of the query weight, and title words only reorder', () => {
  const targets = [['a', '20250101'], ['b', '20250101'], ['c', '20250101']];
  const lookup = lookupOf({targets, title_terms: {급여: [800, [2, 1]]}, generic: ['급여'],
    terms: {골다공증: [3000, [0, 2]], 골밀도: [1000, [1, 0]]}});
  const candidates = words => core.lookupCandidates(lookup, core.searchTerms(words)).semantic;
  assert.deepStrictEqual(candidates('골다공증 골밀도'), ['a', 'c']);
  assert.deepStrictEqual(candidates('골다공증 급여'), ['c', 'a']);
  assert.deepStrictEqual(candidates('급여'), []);
  assert.deepStrictEqual(candidates('골밀도 급여'), ['b', 'a']);
  assert.deepStrictEqual(candidates('골다공증 치료제'), candidates('골다공증'));
  assert.deepStrictEqual(candidates('골다공증 약제'), candidates('골다공증'));
});

test('a whole-token dosage form keeps drug targets only: that form first, then formless drugs; compounds are content words', () => {
  const targets = [['inj', '20250101'], ['oral', '20260101'], ['none', '20240101'], ['act', '20260101']];
  const lookup = lookupOf({targets, forms: {injection: [0], oral: [1]}, formless: [2],
    terms: {골다공증: [3000, [3, 1, 2, 0]]}});
  const candidates = words => core.lookupCandidates(lookup, core.searchTerms(words)).semantic;
  assert.deepStrictEqual(candidates('골다공증'), ['act', 'oral', 'none', 'inj']);
  assert.deepStrictEqual(candidates('골다공증 주사'), ['inj', 'none']);
  assert.deepStrictEqual(candidates('골다공증 주사를'), ['inj', 'none']);
  assert.deepStrictEqual(candidates('골다공증 피하주사'), ['inj', 'none']);
  assert.deepStrictEqual(candidates('골다공증 주사제로'), ['inj', 'none']);
  assert.deepStrictEqual(candidates('먹는 골다공증 약'), ['oral', 'none']);
  assert.deepStrictEqual(candidates('골다공증 캡슐내시경'), ['act', 'oral', 'none', 'inj']);
  assert.deepStrictEqual(candidates('골다공증 주사침'), ['act', 'oral', 'none', 'inj']);
  assert.deepStrictEqual(candidates('주사'), []);
});

test('listed class words must be shown or give no rows, other words never act as class words, and unknown Korean words match the terms that contain them', () => {
  const targets = [['a', '20250101'], ['b', '20250101'], ['c', '20250101']];
  const lookup = lookupOf({targets, generic: ['치료'],
    terms: {건선: [3000, [0, 1, 2]], 생물학적제제: [1500, [1]], 항암제: [2500, [2, 0]], 항암화학요법: [2800, [0]],
      b형간염: [3000, [1]], 치료제: [3000, [0]], 실제: [500, [0, 1]]}});
  const candidates = words => core.lookupCandidates(lookup, core.searchTerms(words)).semantic;
  assert.deepStrictEqual(candidates('건선 생물학적제제'), ['b']);
  assert.deepStrictEqual(candidates('건선 생물학적제제를'), ['b']);
  assert.deepStrictEqual(candidates('건선 표적치료제'), []);
  assert.deepStrictEqual(candidates('건선 치료제'), ['a', 'b', 'c']);
  assert.deepStrictEqual(candidates('제2형 건선'), ['a', 'b', 'c']);
  assert.deepStrictEqual(candidates('건선 제가 제도'), ['a', 'b', 'c']);
  assert.deepStrictEqual(candidates('건선 실제'), ['a', 'b', 'c']);
  assert.deepStrictEqual(candidates('건선 치료'), ['a', 'b', 'c']);
  assert.deepStrictEqual(candidates('항암 건선'), ['a', 'c']);
  assert.deepStrictEqual(candidates('B형'), ['b']);
});

test('scores match the golden file Python generates from the shared scoring contract', () => {
  const golden = require('./fixtures/lookup_golden.json');
  assert.deepStrictEqual(golden.cases[0].lookup.scoring, scoringContract);
  assert.deepStrictEqual(lookupFixture.lookup.scoring, scoringContract);
  assert.notStrictEqual(golden.cases[1].lookup.scoring.terms.bigrams, scoringContract.terms.bigrams);
  for (const {lookup: raw, expected: cases} of golden.cases) {
    const lookup = core.checkedLookup(raw), key = target => lookup.targets[target][0];
    for (const expected of cases) {
      const words = core.lookupWords(expected.query).slice(0, lookup.scoring.terms.words);
      assert.deepStrictEqual({
        query: expected.query,
        aliases: core.aliasScores(lookup, words).map(([target, score]) => [key(target), score]),
        terms: core.termScores(lookup, words).map(([target, score]) => [key(target), score]),
        candidates: core.lookupCandidates(lookup, [expected.query]).semantic,
      }, expected);
    }
  }
});

test('the lookup is checked before use and its words fold like the build', () => {
  assert.deepStrictEqual(core.lookupWords('Ｅliquis 5㎎, 엘리퀴스 B형간염 ab형'), ['eliquis', '5mg', '엘리퀴스', 'b형간염', 'ab', '형']);
  const valid = lookupFixture.lookup;
  for (const broken of [
    {...valid, version: 1}, {...valid, targets: [['a', '2026-01-01']]}, {...valid, aliases: {a: [99]}},
    {...valid, terms: {a: [0, [0]]}}, {...valid, terms: {a: [1.5, [0]]}}, {...valid, codes: []},
    {...valid, terms: [[5, 'bad', 1, [0]]]}, {...valid, terms: [[0, 'a', 1, [9999]]]},
    {...valid, title_terms: {a: [0]}}, {...valid, index_sha256: 'x'}, {...valid, scoring: {...valid.scoring, order: ['date']}},
    {...valid, scoring: {...valid.scoring, terms: {...valid.scoring.terms, offset: 0}}},
    {...valid, scoring: {...valid.scoring, terms: {...valid.scoring.terms, expand_length: 0}}},
    {...valid, scoring: {...valid.scoring, forms: {injection: {query: [], title: [], brand_suffix: []}}}},
    {...valid, scoring: {...valid.scoring, classes: {ending: ''}}},
    {...valid, forms: {injection: [99]}}, {...valid, forms: {unknown: [0]}}, {...valid, formless: undefined},
    {...valid, generic: [1]}, {...valid, targets: [['a', 20260101]]},
  ]) assert.throws(() => core.checkedLookup(broken), /유사 기준 자료 형식/);
  assert.strictEqual(core.checkedLookup(valid), valid);
});

test('prefix-packed lookup terms retain posting order and match legacy scores', () => {
  const terms = {'신장': [3000, [0, 1]], '신장병': [2500, [1, 0]]};
  const lookup = {...lookupFixture.lookup, terms};
  const packed = {...lookup, terms: [[0, '신장', 3000, [0, 1]], [2, '병', 2500, [1, 0]]]};
  const decoded = core.checkedLookup(packed);
  assert.deepStrictEqual({...decoded.terms}, terms);
  assert.deepStrictEqual(core.lookupCandidates(decoded, ['신장병']), core.lookupCandidates(lookup, ['신장병']));
});

const queryShapeGolden = require('./fixtures/query_shapes.json');
test('query shape and block order match the shared golden cases', () => {
  const core = require('../drug_criteria/site/assets/search-core.js');
  for (const [query, expected, exactCriterion, leads] of queryShapeGolden.cases) {
    const shape = core.queryShape(query, queryShapeGolden.names, new Set(queryShapeGolden.product_codes), queryShapeGolden.citations);
    assert.equal(shape, expected, query);
    assert.equal(core.productsFirst(shape, exactCriterion), leads, query);
  }
  assert.equal(core.productQueryKey('리피토 정', queryShapeGolden.names), '리피토');
  const lookup = {terms: {'고지혈증치료제': [1, []]}, title_terms: {}};
  assert.equal(core.criteriaPhrase('고지혈증 치료제', {}, lookup), '고지혈증치료제');
  for (const query of ['키트루다', '펨브롤리주맙', 'pembrolizumab']) {
    assert.equal(core.criteriaPhrase(query, queryShapeGolden.names, null), 'pembrolizumab');
  }
});

test('printed Hangul procedure codes resolve the same exact criterion', () => {
  const core = require('../drug_criteria/site/assets/search-core.js');
  const {lookup} = require('./fixtures/lookup_tiers.json');
  for (const phrase of queryShapeGolden.procedure_queries) {
    const matches = core.lookupCandidates({...lookup, codes: {'나799': [0]}}, [phrase]);
    assert.equal(matches.codes[0], lookup.targets[0][0], phrase);
  }
});

test('strength suffixes preserve the brand route and promote the requested strength', () => {
  const core = require('../drug_criteria/site/assets/search-core.js');
  for (const [brand, name, low, high] of [['리피토', '리피토정', 10, 20], ['엔트레스토', '엔트레스토필름코팅정', 50, 100]]) {
    const rows = [low, high].map((value, i) =>
      [`07340034${i}`, `${name}${value}밀리그램`, '', '111501ATB', '급여', '100', '20260101', '전문', '정', '', 'oral/정']);
    const index = {rows, aliases: {[brand]: ''}, names: {[brand]: rows.map(row => row[0])}, links: {}, criteria: {}};
    assert.equal(core.hiraProductRoute(`${brand} ${high}mg`), core.hiraProductRoute(brand));
    assert.deepEqual(core.hiraProductResults(index, `${brand} ${high}mg`).map(row => row[0]), ['073400341', '073400340']);
  }
});

test('a deleted exact brand and strength stays visible and a unitless vector matches', () => {
  const core = require('../drug_criteria/site/assets/search-core.js');
  const index = {rows: [
    ['650700840', '포시가정10밀리그램_(10mg/1정)', '', '111501ATB', '삭제'],
    ['650700841', '포시가정5밀리그램_(5mg/1정)', '', '111501ATB', '급여'],
    ['650700250', '심비코트터부헬러80/4.5마이크로그램', '', '543800CSI', '급여'],
    ['650700251', '심비코트터부헬러160/4.5마이크로그램', '', '543800CSI', '급여'],
  ], aliases: {'포시가정': '', '심비코트터부헬러': ''},
  names: {'포시가정': ['650700840', '650700841'], '심비코트터부헬러': ['650700250', '650700251']}};
  assert.equal(core.hiraProductResults(index, '포시가정 10 mg')[0][4], '삭제');
  assert.equal(core.hiraProductResults(index, '포시가정')[0][4], '급여');
  assert.equal(core.hiraProductResults(index, '심비코트터부헬러 160/4.5')[0][0], '650700251');
});

test('a Latin fee code needs an exact posting for the code shape', () => {
  const core = require('../drug_criteria/site/assets/search-core.js');
  assert.equal(core.queryShape('EZ942', {}, new Set(), {ez942: [0]}), 'code');
  assert.equal(core.queryShape('EZ942'), 'general');
  assert.equal(core.queryShape('999999'), 'general');
  assert.equal(core.queryShape('B5801'), 'general');
});


test('HIRA product routes and ingredient groups match the shared golden cases', () => {
  const core = require('../drug_criteria/site/assets/search-core.js');
  for (const [query, route] of Object.entries(queryShapeGolden.routes)) {
    assert.equal(core.hiraProductRoute(query), route);
  }
  for (const [query, names, expected] of queryShapeGolden.groups) {
    const rows = names.map((name, id) => [String(id), '', '', '', '', '', '', '', '', name]);
    assert.deepEqual(core.hiraProductGroups(rows).map(([key, group]) => [key, group.length]), expected);
    assert.ok(core.productsFirst(core.queryShape(query, {[query.toLowerCase()]: query}), false));
  }
});

test('brand criteria rank an official name or product class ahead of another class', () => {
  const core = require('../drug_criteria/site/assets/search-core.js');
  const index = {
    aliases: {'써티칸': 'everolimus', '아피니토': 'everolimus'},
    names: {'써티칸': ['653601521'], '아피니토': ['653601520']},
    rows: [
      ['653601521', '써티칸정0.5밀리그램', '', '', '급여', '', '', '', '', '', '', '142'],
      ['653601520', '아피니토정5밀리그램', '', '', '급여', '', '', '', '', '', '', '421'],
    ],
  };
  const records = [
    {key: 'transplant', title: 'Everolimus 경구제 (품명: 써티칸정 등)', class_no: '142',
      effective_date: '20230601', sequence: '1', aliases: '아피니토정', body: ''},
    {key: 'oncology', title: 'Everolimus', series: 'hira_onc', effective_date: '20260101', sequence: '2', body: ''},
  ].map(core.searchableCriterion);
  for (const [term, preferred] of [['써티칸', 'transplant'], ['써티칸 0.5mg', 'transplant'], ['아피니토', 'oncology']]) {
    const groups = core.groupCriteria(records, ['everolimus'], undefined, undefined, core.brandQuery(index, term));
    assert.equal(groups[0][0].key, preferred, term);
    assert.deepEqual(groups.map(group => group.tier), ['exact_title_alias', 'whole_phrase'], term);
  }
});

test('published criterion codes work with the semantic lookup unavailable', () => {
  const core = require('../drug_criteria/site/assets/search-core.js');
  const rows = [{key: 'rule', cited_codes: ['2026-159', 'ez942']}, {key: 'rule', cited_codes: ['2026-159']}];
  const postings = core.criterionCodePostings(rows);
  for (const query of ['2026-159', '고시 제2026-159호', 'EZ942']) {
    assert.deepEqual(core.lookupCandidates(null, [query], postings).codes, ['rule']);
  }
  assert.deepEqual(core.lookupCandidates(null, ['B5801'], postings).codes, []);
});
