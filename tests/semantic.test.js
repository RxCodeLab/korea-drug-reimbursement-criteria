const assert = require('node:assert/strict');
const {test} = require('node:test');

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
