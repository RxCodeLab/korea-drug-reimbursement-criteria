export const MODEL = 'Xenova/multilingual-e5-small';
export const REVISION = '761b726dd34fb83930e26aab4e9ac3899aa1fa78';
const ONNX_SHA256 = 'f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193';
export const DIMENSIONS = 384;
export const MODEL_OPTIONS = { revision: REVISION, dtype: 'q8' };

const normalize = (value) => value.toLowerCase();

export function substringMatches(items, query) {
  const needle = normalize(query.trim());
  if (!needle) return [];
  return items
    .flatMap((item, index) => {
      if (normalize(item.title).includes(needle)) return [{ index, titleHit: true }];
      if (normalize(item.text).includes(needle)) return [{ index, titleHit: false }];
      return [];
    })
    .sort((a, b) => Number(b.titleHit) - Number(a.titleHit)
      || Number(items[b.index].valid_from) - Number(items[a.index].valid_from)
      || a.index - b.index)
    .map(({ index }) => index);
}

function cosineScores(manifest, vectors, query) {
  const { items, dimensions } = manifest;
  return items.map((item, index) => {
    let best = -Infinity;
    for (let chunk = item.chunk_start; chunk < item.chunk_start + item.chunk_count; chunk++) {
      let dot = 0;
      let square = 0;
      const offset = chunk * dimensions;
      for (let j = 0; j < dimensions; j++) {
        const value = vectors[offset + j];
        dot += value * query[j];
        square += value * value;
      }
      if (square > 0) best = Math.max(best, dot / Math.sqrt(square));
    }
    return { index, score: best };
  }).sort((a, b) => b.score - a.score
    || Number(items[b.index].valid_from) - Number(items[a.index].valid_from)
    || a.index - b.index);
}

export function cosineRank(manifest, vectors, query) {
  return cosineScores(manifest, vectors, query).map(({ index }) => index);
}

export function relatedCriteria(manifest, vectors, query) {
  const ranked = cosineScores(manifest, vectors, query);
  const best = ranked[0]?.score ?? 0;
  const maxGap = Math.max(0.005, 0.8825 - best);
  const minimum = Math.max(0.847, best - maxGap);
  return ranked.filter(({ score }) => score >= minimum).map(({ index }) => manifest.items[index]);
}

export function semanticSupplement(lexical, semantic) {
  const seen = new Set(lexical);
  return semantic.filter((index) => !seen.has(index));
}

export async function checkedVectors(manifest, buffer) {
  if (manifest.version !== 1 || manifest.model !== MODEL || manifest.commit !== REVISION
      || manifest.onnx_sha256 !== ONNX_SHA256 || manifest.dtype !== 'int8' || manifest.dimensions !== DIMENSIONS
      || buffer.byteLength !== manifest.chunks * DIMENSIONS) {
    throw new Error('의미 검색 색인 형식이 올바르지 않습니다.');
  }
  let nextChunk = 0;
  for (const item of manifest.items) {
    if (item.chunk_start !== nextChunk || !Number.isInteger(item.chunk_count) || item.chunk_count < 1) {
      throw new Error('의미 검색 색인의 항목 위치가 올바르지 않습니다.');
    }
    nextChunk += item.chunk_count;
  }
  const hash = new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', buffer));
  const hex = Array.from(hash, (byte) => byte.toString(16).padStart(2, '0')).join('');
  if (nextChunk !== manifest.chunks || hex !== manifest.binary_sha256) {
    throw new Error('의미 검색 색인 파일이 일치하지 않습니다.');
  }
  return new Int8Array(buffer);
}
