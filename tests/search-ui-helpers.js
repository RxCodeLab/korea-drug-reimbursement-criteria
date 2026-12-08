const fs = require('node:fs');
const vm = require('node:vm');
const core = require('../drug_criteria/site/assets/search-core.js');

const script = fs.readFileSync(require.resolve('../drug_criteria/site/assets/search-ui/order.txt'), 'utf8')
  .trim().split('\n').slice(1)
  .map(name => fs.readFileSync(require.resolve('../drug_criteria/site/assets/' + name), 'utf8')).join('')
  .replace('__ACTION_LABELS__', '{}').replace('__ROLE_RANKS__', '{}')
  .replace('__PRODUCT_SUFFIXES__', '[]').replace('__MFDS_BUILD__', '"current"');

function page(search = '', respond = () => [], coverage = {}, {filters = false, mobile = false, lookup = null, products = null, targets = null} = {}) {
  const nodes = new Map(), calls = [], urls = [];
  const descendants = node => node.children.flatMap(child => typeof child === 'object' ? [child, ...descendants(child)] : []);
  const document = {
    title: '검색', body: { style: new Map() }, querySelector: key => nodes.get(key),
    addEventListener() {},
    querySelectorAll: selector => ['#results', '#status'].flatMap(key => descendants(nodes.get(key))).filter(node =>
      selector === '[data-coverage-link]' ? 'coverageLink' in node.dataset : 'coverageState' in node.dataset),
    getElementById: key => nodes.get('#' + key) || ['#results', '#section-recovery']
      .flatMap(selector => descendants(nodes.get(selector))).find(node => node.id === key) || null,
  };
  document.body.style.setProperty = document.body.style.set.bind(document.body.style);
  function element(tag) {
    const listeners = {};
    const node = {
      tagName: tag.toUpperCase(), children: [], hidden: false, style: {}, value: '', dataset: {},
      get childElementCount() { return this.children.length; },
      get firstElementChild() { return this.children[0]; },
      get nextElementSibling() { return this.parentElement?.children[this.parentElement.children.indexOf(this) + 1]; },
      get textContent() { return this.children.map(child => typeof child === 'object' ? child.textContent : child).join(''); },
      set textContent(text) { this.replaceChildren(); if (text) this.children.push(text); },
      append(...children) { for (const child of children) this.insertBefore(child, null); },
      replaceChildren(...children) {
        for (const child of [...this.children]) child.remove?.();
        this.children = [];
        this.append(...children);
      },
      prepend(child) { this.insertBefore(child, this.firstElementChild); },
      before(child) { this.parentElement.insertBefore(child, this); },
      after(child) {
        const siblings = this.parentElement.children;
        this.parentElement.insertBefore(child, siblings[siblings.indexOf(this) + 1]);
      },
      insertBefore(child, before) {
        if (child === before) return;
        if (child.tagName === '#FRAGMENT') {
          for (const entry of [...child.children]) this.insertBefore(entry, before);
          return;
        }
        child.remove?.();
        const at = before ? this.children.indexOf(before) : this.children.length;
        this.children.splice(at, 0, child);
        if (typeof child === 'object') child.parentElement = this;
      },
      remove() {
        if (!this.parentElement) return;
        this.parentElement.children.splice(this.parentElement.children.indexOf(this), 1);
        this.parentElement = null;
        if (document.activeElement === this) document.activeElement = null;
      },
      querySelector(selector) {
        if (selector === ':scope>.empty') return this.children.find(child => child.className === 'empty');
        return null;
      },
      addEventListener(type, listener, options = {}) { (listeners[type] ??= []).push({ listener, once: options.once }); },
      fire(type, event = {}) {
        const entries = listeners[type] || [];
        listeners[type] = entries.filter(entry => !entry.once);
        for (const { listener } of entries) listener(event);
      },
      focus() { document.activeElement = this; },
      select() { this.selected = true; },
      blur() { document.activeElement = null; },
      scrollIntoView() { this.scrolled = true; },
      getBoundingClientRect() { return { height: this.height || 0 }; },
      setAttribute(key,value) { (this.attributes ??= {})[key]=value; },
      getAttribute(key) { return key === 'href' ? this.href : this.attributes?.[key]; },
      hasAttribute(key) { return this.getAttribute(key) !== undefined; },
    };
    return node;
  }
  document.createElement = element;
  document.createTextNode = text => text;
  document.createDocumentFragment = () => element('#fragment');
  for (const key of ['#q', '.bar', '.bar-input', '#search-scope', '#query-help', '#search-resources', '#result-counts', '#status', '#results', '#intro',
    '#search-recovery', '#section-recovery', '#catalog-stats']) nodes.set(key, element('div'));
  if (filters) nodes.set('#search-filters', element('section'));
  nodes.get('.bar').height = 85.5;
  nodes.get('.bar-input').height = 53.5;
  nodes.get('.bar-input').append(nodes.get('#q'), nodes.get('#query-help'));
  const guidance = nodes.get('#search-scope'), main = element('main');
  if (filters) main.append(nodes.get('#search-filters'));
  main.append(nodes.get('#results'), nodes.get('#section-recovery'));
  const resources = nodes.get('#search-resources');
  resources.append(nodes.get('#catalog-stats'));
  element('body').append(guidance, nodes.get('#intro'), main, resources);
  if (coverage.pin) nodes.set('meta[name="coverage-phase1"]', coverage.pin);
  if (lookup) nodes.set('meta[name="search-lookup"]', lookup.pin);
  if (products) nodes.set('meta[name="search-products"]', products.pin);
  if (targets) nodes.set('meta[name="search-targets"]', targets.pin);
  let resize;
  const observed = [];
  const location = new URL(search, "https://test.invalid/");
  const context = vm.createContext({
    SearchCore: core, document, URL, URLSearchParams, AbortController, TextDecoder,
    CoverageDate: require('../drug_criteria/site/assets/coverage-date.js'),
    coverageDate: coverage.controller,
    crypto: require('node:crypto').webcrypto,
    ResizeObserver: class {
      constructor(callback) { resize = callback; }
      observe(node) { observed.push(node); }
    },
    location,
    history: { replaceState: (_, __, url) => { urls.push(url); location.href = new URL(url, location); } },
    fetch: async (url, options) => {
      calls.push({ url, options });
      if (url === coverage.pin?.content) return coverage.fetch();
      if (lookup && url.split('?')[0] === lookup.pin.content) return lookup.fetch(url, options);
      if (products && (url.split('?')[0] === products.pin.content || (products.shards && url.startsWith('search-products/')))) return products.fetch(url, options);
      if (targets && url.startsWith('targets/')) return targets.fetch(url, options);
      return { ok: true, json: async () => respond(url, options) };
    },
    setTimeout: (callback, delay, ...args) => setTimeout(callback, delay, ...args).unref(), clearTimeout, matchMedia: query => ({ matches: query.includes('coarse') || (mobile && query.includes('max-width')) }), console,
  });
  const run = code => vm.runInContext(code, context);
  if (coverage.useDateController) {
    run(fs.readFileSync(require.resolve('../drug_criteria/site/assets/coverage-date.js'), 'utf8'));
  }
  run(script);
  return { run, calls, urls, nodes, document, element, resize, observed };
}

const settled = () => new Promise(resolve => setImmediate(resolve));

const criterion = {
  key: 'a', title: 'Alpha', body: 'Beta\n   Gamma', class_header: '',
  effective_date: '20260101', notice_number: '2026-1', sequence: '1',
};

function lookupFixture(value) {
  const bytes = new TextEncoder().encode(JSON.stringify(value));
  const sha256 = require('node:crypto').createHash('sha256').update(bytes).digest('hex');
  const pending = [];
  const fixture = {
    pin: { content: 'search-lookup.json', dataset: { sha256 } },
    hold: false,
    stale: 0,
    failures: 0,
    fetch(url, options) {
      if (fixture.failures > 0) {
        fixture.failures--;
        return Promise.resolve({ ok: false, status: 503 });
      }
      const served = fixture.stale > 0 && options?.cache !== 'reload' ? new TextEncoder().encode('{}') : bytes;
      if (fixture.stale > 0 && options?.cache !== 'reload') fixture.stale--;
      const response = { ok: true, arrayBuffer: async () => served.slice().buffer };
      if (!fixture.hold) return Promise.resolve(response);
      return new Promise(resolve => pending.push(() => resolve(response)));
    },
    release() { for (const resolve of pending.splice(0)) resolve(); },
  };
  return fixture;
}

module.exports = { page, settled, criterion, lookupFixture };
