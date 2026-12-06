{
  const section = document.querySelector('#semantic-results');
  if (section) {
    const button = document.querySelector('#semantic-start');
    const help = document.querySelector('#semantic-help');
    const message = document.querySelector('#semantic-status');
    const list = document.querySelector('#semantic-list');
    const base = new URL('semantic/', document.baseURI);
    let indexRequest;
    let worker;
    let modelReady = false;
    let request;
    let activeQuery = '';
    let results;
    let renderedCriteria;
    let renderedResults;

    async function loadIndex(signal) {
      const [search, manifestResponse, vectorResponse] = await Promise.all([
        import(new URL('search.mjs', base)),
        fetch(new URL('index.json', base), {cache: 'no-cache', signal}),
        fetch(new URL('index.bin', base), {cache: 'no-cache', signal}),
      ]);
      if (!manifestResponse.ok || !vectorResponse.ok) throw new Error('semantic index HTTP error');
      const manifest = await manifestResponse.json();
      const vectors = await search.checkedVectors(manifest, await vectorResponse.arrayBuffer());
      if (!manifest.items.every(item =>
        typeof item.item_id === 'string' && typeof item.title === 'string' &&
        /^criteria\/[a-z0-9%~-]+\.html$/i.test(item.page) &&
        /^https:\/\/(www\.law\.go\.kr|www\.hira\.or\.kr|repository\.hira\.or\.kr)\//.test(item.url) &&
        /^\d{8}$/.test(item.valid_from))) {
        throw new Error('semantic index entries are invalid');
      }
      return {search, manifest, vectors};
    }

    async function getIndex() {
      const controller = new AbortController();
      let deadline;
      try {
        return await Promise.race([
          loadIndex(controller.signal),
          new Promise((_, reject) => {
            deadline = setTimeout(() => {
              controller.abort();
              reject(new Error('semantic index timeout'));
            }, 30000);
          }),
        ]);
      } finally {
        clearTimeout(deadline);
      }
    }

    function ownsQuery(job) {
      return !job.stale && view?.query === job.query && queryTerms().join(' ') === job.query;
    }

    function showProgress(job, status) {
      job.status = status;
      message.textContent = job.stale
        ? `${status} 완료 후 새 검색어로 실행할 수 있습니다.`
        : status;
    }

    function embed(job) {
      worker ??= new Worker(new URL('model-worker.mjs', base), {type: 'module'});
      return new Promise((resolve, reject) => {
        const deadline = setTimeout(() => reject(new Error('semantic model timeout')), 600000);
        worker.onmessage = ({data}) => {
          if (Number.isFinite(data.progress)) {
            showProgress(job, `검색 모델을 내려받는 중… ${data.progress}%`);
            return;
          }
          clearTimeout(deadline);
          if (data.error) reject(new Error(data.error));
          else if (data.vector?.length === 384 && data.vector.every(Number.isFinite)) resolve(data.vector);
          else reject(new Error('semantic query vector is invalid'));
        };
        worker.onerror = event => {
          clearTimeout(deadline);
          reject(new Error(event.message));
        };
        worker.postMessage({query: job.query, published: true});
      });
    }

    function renderSupplement() {
      if (!results || view?.query !== results.query) return;
      if (renderedResults === results && renderedCriteria === view.criteria) return;
      renderedResults = results;
      renderedCriteria = view.criteria;
      const exactKeys = new Set(view.criteria.map(group => group[0].key));
      const items = results.rows.filter(item => !exactKeys.has(item.item_id)).slice(0, 10);
      list.replaceChildren(...items.map(item => {
        const entry = el('li');
        const page = el('a', item.title);
        page.href = item.page;
        if (coveragePin) {
          page.dataset.coverageLink = '';
          coverageDates?.carry?.(page);
        }
        const notice = el('a', item.hira ? '심평원 보험인정기준' : '보건복지부 고시 원문');
        notice.href = item.url;
        entry.append(el('h3'), el('p', `시행일 ${dateLabel(item.valid_from)} · `, 'meta'));
        entry.firstChild.append(page);
        entry.lastChild.append(notice);
        return entry;
      }));
      message.textContent = items.length
        ? `유사도순 ${items.length}개 · 급여 적용 여부는 기준 본문과 원문에서 확인하세요.`
        : '추가로 표시할 약제 급여기준이 없습니다.';
    }

    function syncSupplement() {
      const query = view?.query || '';
      section.hidden = !query;
      if (activeQuery !== query) {
        activeQuery = query;
        results = undefined;
        if (request) {
          request.stale = true;
          showProgress(request, request.status);
        } else message.textContent = '';
        list.replaceChildren();
      }
      renderSupplement();
    }

    button.addEventListener('click', async () => {
      if (view?.query !== queryTerms().join(' ')) render();
      syncSupplement();
      const query = view?.query;
      if (!query || button.disabled) return;
      const job = {query, stale: false};
      request = job;
      results = undefined;
      list.replaceChildren();
      button.disabled = true;
      showProgress(job, '의미 검색 색인을 불러오는 중…');
      let stage = 'index';
      try {
        indexRequest ??= getIndex();
        const {search, manifest, vectors} = await indexRequest;
        if (!ownsQuery(job)) return;
        stage = 'model';
        showProgress(job, modelReady ? '비슷한 급여기준을 찾는 중…' : '검색 모델을 준비하는 중…');
        const vector = await embed(job);
        modelReady = true;
        if (!ownsQuery(job)) return;
        results = {query, rows: search.relatedCriteria(manifest, vectors, vector)};
        renderSupplement();
      } catch (error) {
        console.error(error);
        if (stage === 'index') indexRequest = undefined;
        else {
          worker?.terminate();
          worker = undefined;
          modelReady = false;
        }
        if (ownsQuery(job)) {
          message.textContent = stage === 'index'
            ? '의미 검색 색인을 불러오거나 확인할 수 없습니다. 문구 검색은 계속 사용할 수 있습니다.'
            : '검색 모델을 불러오거나 실행할 수 없습니다. 문구 검색은 계속 사용할 수 있습니다.';
        }
      } finally {
        if (!ownsQuery(job)) message.textContent = '';
        request = undefined;
        button.disabled = false;
        button.textContent = modelReady ? '의미 검색' : '모델 내려받고 의미 검색';
        help.hidden = modelReady;
      }
    });
    const observer = new MutationObserver(syncSupplement);
    observer.observe(root, {childList: true});
    observer.observe(document.querySelector('title'), {childList: true});
    syncSupplement();
  }
}
