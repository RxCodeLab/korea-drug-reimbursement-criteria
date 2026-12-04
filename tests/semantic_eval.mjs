import assert from 'node:assert/strict';
import { access, readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import {
  checkedVectors, cosineRank, MODEL, MODEL_OPTIONS, semanticSupplement, substringMatches,
} from '../drug_criteria/site/assets/semantic/search.mjs';

const [nodePrefix, models, pythonReference, indexPath] = process.argv.slice(2);
const available = async (paths) => {
  try {
    await Promise.all(paths.map((path) => access(path)));
    return true;
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    return false;
  }
};
if (!nodePrefix || !models || !pythonReference || !await available([
  pythonReference,
  ...['config.json', 'tokenizer.json', 'tokenizer_config.json', 'onnx/model_quantized.onnx']
    .map((name) => resolve(models, MODEL, name)),
  resolve(nodePrefix, 'node_modules/@huggingface/transformers/package.json'),
])) {
  console.log('건너뜀: 로컬 모델, Transformers.js 또는 Python 참조 벡터가 없습니다.');
  process.exit(0);
}
const require = createRequire(resolve(nodePrefix, 'package.json'));
const { env, pipeline } = require('@huggingface/transformers');
assert.equal(env.version, '3.8.1');
env.localModelPath = resolve(models);
env.allowRemoteModels = false;
env.useFSCache = false;

const extractor = await pipeline('feature-extraction', MODEL, {
  ...MODEL_OPTIONS,
  local_files_only: true,
  device: 'cpu',
  session_options: { intraOpNumThreads: 4 },
});
const embed = async (text) => (await extractor(text, { pooling: 'mean', normalize: true })).data;
const reference = JSON.parse(await readFile(pythonReference, 'utf8'));
assert.equal(reference.texts.length, 20);
const comparisons = [];
for (const [index, sample] of reference.texts.entries()) {
  const tokenized = extractor.tokenizer(sample, { padding: true, truncation: true });
  assert.deepEqual(Array.from(tokenized.input_ids.data, Number), reference.token_ids[index]);
  const node = await embed(sample);
  const python = reference.vectors[index];
  assert.equal(node.length, python.length);
  let maxAbs = 0;
  let dot = 0;
  let left = 0;
  let right = 0;
  for (const [dimension, value] of node.entries()) {
    const expected = python[dimension];
    maxAbs = Math.max(maxAbs, Math.abs(value - expected));
    dot += value * expected;
    left += value * value;
    right += expected * expected;
  }
  comparisons.push({ maxAbs, cosine: dot / Math.sqrt(left * right) });
}
const maxAbs = Math.max(...comparisons.map((row) => row.maxAbs));
const minCosine = Math.min(...comparisons.map((row) => row.cosine));
console.log(JSON.stringify({ parity: { n: comparisons.length, maxAbs, minCosine,
  meanCosine: comparisons.reduce((sum, row) => sum + row.cosine, 0) / comparisons.length,
  samples: comparisons } }));
assert.ok(maxAbs < 0.05 && minCosine > 0.995, 'Python과 Node 임베딩의 차이가 허용 범위를 벗어났습니다.');

const indexFiles = indexPath && indexPath !== '--parity-only'
  ? ['index.json', 'index.bin'].map((name) => resolve(indexPath, name))
  : ['index.json', 'index.bin'].map((name) => new URL(`../data/embeddings/${name}`, import.meta.url));
if (indexPath !== '--parity-only' && await available(indexFiles)) {
  const tsv = await readFile(new URL('./semantic_smoke.tsv', import.meta.url), 'utf8');
  const fixtures = tsv.trim().split('\n').map((line) => line.split('\t'));
  assert.equal(fixtures.length, 30);
  const manifest = JSON.parse(await readFile(indexFiles[0], 'utf8'));
  const file = await readFile(indexFiles[1]);
  const vectors = await checkedVectors(manifest, Uint8Array.from(file).buffer);
  const itemKey = ({ series, item_id }) => `${series}\t${item_id}`;
  const items = new Map(manifest.items.map((item, index) => [itemKey(item), index]));
  assert.equal(items.size, manifest.items.length);
  const sums = {};
  const results = [];
  for (const [query, series, ...ids] of fixtures) {
    const expected = ids.map((id) => items.get(`${series}\t${id}`));
    assert.ok(expected.every(Number.isInteger), `검색 색인에 기대 항목이 없습니다: ${query}`);
    const substring = substringMatches(manifest.items, query);
    const semantic = cosineRank(manifest, vectors, await embed(`query: ${query}`));
    const hybrid = [...substring, ...semanticSupplement(substring, semantic)];
    const ranks = {};
    for (const [method, ranking] of Object.entries({ semantic, substring, hybrid })) {
      const found = expected.map((index) => ranking.indexOf(index) + 1 || null);
      ranks[method] = found;
      sums[method] ??= { at5: 0, at10: 0 };
      for (const k of [5, 10]) {
        sums[method][`at${k}`] += found.filter((rank) => rank && rank <= k).length / expected.length;
      }
    }
    results.push({ query, series, ids, ranks });
  }
  const recall = Object.fromEntries(Object.entries(sums).map(([method, scores]) => [
    method, { recall5: scores.at5 / fixtures.length, recall10: scores.at10 / fixtures.length },
  ]));
  console.log(JSON.stringify({ recall, results }));
} else if (indexPath !== '--parity-only') {
  console.log('건너뜀: 로컬 검색 색인이 없습니다.');
}

await extractor.dispose();
