const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const script = fs.readFileSync(require.resolve('../drug_criteria/site/assets/target-page.js'), 'utf8');

function node(attributes = {}, children = []) {
  const element = {attributes, children: [], parent: null, hidden: false, text: attributes.text || '', dataset: attributes.dataset || {},
    get textContent() { return this.text; }, set textContent(value) { this.text = value; },
    append(child) {
      if (child.parent) child.parent.children.splice(child.parent.children.indexOf(child), 1);
      child.parent = this; this.children.push(child);
    },
    all(selector) {
      const found = [];
      for (const child of this.children) {
        if (child.attributes[selector]) found.push(child);
        found.push(...child.all(selector));
      }
      return found;
    },
    querySelectorAll(selector) { return this.all(selector.replace(/^\[|\]$/g, '').replace(/^\./, 'class:')); },
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; },
  };
  for (const child of children) element.append(child);
  return element;
}
const row = state => node({'data-target-row': true}, state === null ? [] : [node({'class:coverage-state': true, text: state})]);

function run(blocks, jumps = {}) {
  let listener;
  const document = {querySelectorAll: selector => blocks.filter(block => block.attributes[selector.slice(1, -1)]),
    querySelector: selector => jumps[selector] || null};
  vm.runInNewContext(script, {document, coverageDate: {onChange: callback => { listener = callback; callback('20261209'); }}});
  return () => listener('20261209');
}

function block(rows, split = false) {
  const summary = node({'data-block-summary': true});
  const children = [summary];
  if (split) {
    const active = node({'data-active-list': true}, rows);
    const inactive = node({'data-inactive-list': true});
    children.push(active, node({'data-inactive': true}, [node({'data-inactive-count': true}), inactive]));
  } else children.push(node({}, rows));
  return node({'data-target-block': true}, children);
}

test('block heads keep running, unknown and no-running states apart', () => {
  const running = block([row('시행 중'), row('종료'), row('해당일 확인 불가')]);
  const unknown = block([row('해당일 확인 불가'), row(null)]);
  const none = block([row('종료'), row('시행 전')]);
  const mixed = block([row('종료'), row('해당일 확인 불가'), row('해당일 확인 불가')]);
  const candidates = block([row('종료'), node({'data-candidate-row': true}, [node({'class:coverage-state': true, text: '시행 중'})])]);
  const empty = block([]);
  empty.querySelector('[data-block-summary]').textContent = '미수록';
  run([running, unknown, none, mixed, candidates, empty]);
  assert.equal(running.querySelector('[data-block-summary]').textContent, '시행 중 1건 · 종료 1건 · 해당일 확인 불가 1건');
  assert.equal(unknown.querySelector('[data-block-summary]').textContent, '해당일 확인 불가');
  assert.equal(none.querySelector('[data-block-summary]').textContent, '시행 중인 행 없음 · 시행 전 1건 · 종료 1건');
  assert.equal(mixed.querySelector('[data-block-summary]').textContent, '해당일 확인 불가 2건 · 종료 1건');
  assert.equal(candidates.querySelector('[data-block-summary]').textContent, '시행 중인 행 없음 · 종료 1건');
  assert.equal(empty.querySelector('[data-block-summary]').textContent, '미수록');
});

test('criteria not in force on the date move below with their state', () => {
  const rows = [row('종료'), row('시행 중'), row('해당일 확인 불가')];
  const criteria = block(rows, true);
  criteria.id = 'target-criteria';
  const jump = node({text: '3'});
  const repaint = run([criteria], {'.target-jump a[href="#target-criteria"] [data-jump-count]': jump});
  assert.equal(jump.textContent, '1');
  const active = criteria.querySelector('[data-active-list]'), inactive = criteria.querySelector('[data-inactive-list]');
  assert.deepEqual(active.children, [rows[1], rows[2]]);
  assert.deepEqual(inactive.children, [rows[0]]);
  assert.equal(criteria.querySelector('[data-inactive]').hidden, false);
  assert.equal(criteria.querySelector('[data-inactive-count]').textContent, '1');
  rows[0].children[0].text = '시행 중';
  repaint();
  assert.equal(inactive.children.length, 0);
  assert.equal(criteria.querySelector('[data-inactive]').hidden, true);
  assert.equal(jump.textContent, '2');
});

test('non-benefit price rows are counted by their own class, not as running', () => {
  const classed = (name, state) => node({'data-target-row': true, dataset: {coverageClass: name}}, [node({'class:coverage-state': true, text: state})]);
  const products = block([row('시행 중'), row('해당일 확인 불가'), classed('비급여', '시행 중'), classed('비급여', ''), classed('임의불가', '')]);
  const only = block([classed('비급여', '')]);
  run([products, only]);
  assert.equal(products.querySelector('[data-block-summary]').textContent, '시행 중 1건 · 해당일 확인 불가 1건 · 비급여 2건 · 임의불가 1건');
  assert.equal(only.querySelector('[data-block-summary]').textContent, '비급여 1건');
});
