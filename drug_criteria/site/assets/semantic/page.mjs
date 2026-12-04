import { checkedVectors, cosineRank, semanticSupplement, substringMatches } from './search.mjs';

const form = document.querySelector('#search-form');
const queryField = document.querySelector('#query');
const submit = document.querySelector('#submit');
const status = document.querySelector('#status');
const retryIndex = document.querySelector('#retry-index');
const retrySemantic = document.querySelector('#retry-semantic');
const semanticStatus = document.querySelector('#semantic-status');
const lexicalSection = document.querySelector('#lexical');
const lexicalHeading = document.querySelector('#lexical-heading');
const semanticSection = document.querySelector('#semantic');
const candidateFilter = document.querySelector('.candidate-filter');
const candidateSeries = document.querySelector('#candidate-series');
const template = document.querySelector('#result');
const labels = {
  mohw_drug: '보건복지부 고시 · 약제',
  mohw_benefit: '보건복지부 고시 · 보험급여',
  hira_onc: '심평원 항암요법 공고',
  hira_guideline: '심평원 심사지침',
};

let manifestRequest;
let vectors;
let worker;
const limit = 10;

const date = (value) => `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6)}`;

async function fetchIndex(file) {
  const response = await fetch(new URL(`./embeddings/${file}`, import.meta.url), { cache: 'no-cache' });
  if (!response.ok) throw new Error(`색인을 읽을 수 없습니다 (${response.status}).`);
  return response;
}

function loadManifest() {
  manifestRequest ??= fetchIndex('index.json')
    .then((response) => response.json())
    .then((data) => {
      const indexedCount = data.items.length.toLocaleString('ko-KR');
      document.querySelector('#index-date').textContent = `색인 기준일 ${date(data.as_of)} · ${indexedCount}개 항목`;
      return data;
    })
    .catch((error) => {
      manifestRequest = undefined;
      throw error;
    });
  return manifestRequest;
}

async function loadVectors(index) {
  if (vectors?.index !== index) {
    const buffer = await (await fetchIndex('index.bin')).arrayBuffer();
    try {
      vectors = { index, binary: await checkedVectors(index, buffer) };
    } catch (error) {
      manifestRequest = undefined;
      throw error;
    }
  }
  return vectors.binary;
}

function embedQuery(query) {
  worker ??= new Worker(new URL('./model-worker.mjs', import.meta.url), { type: 'module' });
  return new Promise((resolve, reject) => {
    worker.onmessage = ({ data }) => {
      if (typeof data.progress === 'number' && Number.isFinite(data.progress)) {
        semanticStatus.textContent = `유사도 검색 모델을 내려받는 중… ${data.progress}%`;
      } else if (data.error) {
        reject(new Error(data.error));
      } else {
        resolve(data.vector);
      }
    };
    worker.onerror = (event) => reject(new Error(event.message));
    worker.postMessage({ query });
  });
}

function render(section, items, indexes) {
  const list = section.querySelector('ol');
  const count = section.querySelector('.result-count');
  const more = section.querySelector('.more');
  const isLexical = section === lexicalSection;
  if (isLexical) {
    lexicalHeading.textContent = indexes.length ? '입력한 문구가 포함된 결과' : '문구 일치 결과 0건';
    section.querySelector('.empty').hidden = indexes.length > 0;
  }
  list.replaceChildren();
  let shown = 0;
  const appendPage = (focusNew) => {
    const group = document.createDocumentFragment();
    const start = shown;
    const end = Math.min(start + limit, indexes.length);
    for (; shown < end; shown++) {
      const item = items[indexes[shown]];
      const entry = template.content.cloneNode(true);
      entry.querySelector('.series').textContent = labels[item.series] ?? item.series;
      entry.querySelector('.effective').textContent = `시행일 ${date(item.valid_from)}`;
      entry.querySelector('h3').textContent = item.title;
      const link = entry.querySelector('a');
      if (/^https?:\/\//i.test(item.url ?? '')) link.href = item.url;
      else link.remove();
      group.append(entry);
    }
    list.append(group);
    const displayed = shown.toLocaleString('ko-KR');
    if (isLexical) {
      count.textContent = `${indexes.length.toLocaleString('ko-KR')}개 중 ${displayed}개 표시`;
    } else {
      count.textContent = shown ? `유사도순 ${displayed}개 표시` : '이 범위에 표시할 후보가 없습니다.';
    }
    count.hidden = isLexical && indexes.length === 0;
    more.hidden = shown === indexes.length;
    if (focusNew) {
      const heading = list.children[start].querySelector('h3');
      heading.tabIndex = -1;
      heading.focus();
    }
  };
  more.onclick = () => appendPage(true);
  appendPage(false);
  section.hidden = false;
}

async function searchSemantic(index, query, lexical) {
  submit.disabled = true;
  retrySemantic.hidden = true;
  retrySemantic.disabled = true;
  semanticSection.hidden = false;
  semanticStatus.textContent = '유사도 검색 자료를 준비하는 중…';
  try {
    const binary = await loadVectors(index);
    semanticStatus.textContent = worker ? '유사도를 비교하는 중…' : '유사도 검색 모델을 준비하는 중…';
    const vector = await embedQuery(query);
    const ranked = cosineRank(index, binary, vector);
    const candidates = semanticSupplement(lexical, ranked);
    candidateSeries.onchange = () => {
      const scope = candidateSeries.value;
      const filtered = scope === 'all' ? candidates : candidates.filter((row) =>
        (index.items[row].series === 'mohw_drug') === (scope === 'drug'));
      render(semanticSection, index.items, filtered);
    };
    candidateSeries.onchange();
    candidateFilter.hidden = false;
    semanticSection.querySelector('.candidate-note').hidden = false;
    semanticStatus.textContent = '';
  } catch (error) {
    console.error(error);
    worker?.terminate();
    worker = undefined;
    semanticStatus.textContent = '유사도 검색을 완료하지 못했습니다.';
    retrySemantic.hidden = false;
  } finally {
    retrySemantic.disabled = false;
    submit.disabled = false;
  }
}

async function search(query) {
  submit.disabled = true;
  retryIndex.hidden = true;
  lexicalSection.hidden = true;
  semanticSection.hidden = true;
  candidateFilter.hidden = true;
  candidateSeries.value = 'all';
  semanticSection.querySelector('.candidate-note').hidden = true;
  semanticSection.querySelector('.result-count').hidden = true;
  semanticSection.querySelector('.more').hidden = true;
  semanticSection.querySelector('ol').replaceChildren();
  status.textContent = '급여기준 검색 자료를 불러오는 중…';
  try {
    const index = await loadManifest();
    status.textContent = '';
    const lexical = substringMatches(index.items, query);
    render(lexicalSection, index.items, lexical);
    retrySemantic.onclick = () => searchSemantic(index, query, lexical);
    await searchSemantic(index, query, lexical);
  } catch (error) {
    console.error(error);
    status.textContent = '급여기준 검색 자료를 불러오지 못했습니다.';
    retryIndex.onclick = () => search(query);
    retryIndex.hidden = false;
    submit.disabled = false;
  }
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  const query = queryField.value.trim();
  if (query && !submit.disabled) search(query);
});

document.querySelector('#edit-query').addEventListener('click', () => {
  queryField.focus();
  queryField.select();
});

loadManifest().catch(() => {});
