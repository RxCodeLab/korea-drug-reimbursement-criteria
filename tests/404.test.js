const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { runInNewContext } = require('node:vm');

const page = readFileSync(join(__dirname, '../drug_criteria/site/static/404.html'), 'utf8');
const script = page.match(/<script>([\s\S]*?)<\/script>/)[1];
const homePath = page.match(/id="home" href="([^"]+)"/)[1];
const origin = 'https://example.test';
const project = '/korea-drug-reimbursement-criteria/';

function visit(path) {
  const home = new URL(homePath, origin);
  const location = new URL(path, origin);
  const replacements = [];
  location.replace = href => replacements.push(new URL(href));
  const document = {
    getElementById(id) {
      assert.equal(id, 'home');
      return {
        get pathname() { return home.pathname; },
        set href(href) { home.href = new URL(href, origin).href; }
      };
    }
  };
  runInNewContext(script, { URL, location, document });
  return { replacements, home };
}

test('unknown criterion pages search decoded slugs within the same site', () => {
  const cases = [
    [project, encodeURIComponent('일반원칙-보조생식술-호르몬'), '보조생식술 호르몬'],
    ['/', '249-lutropinalpha-r-hlh', 'lutropinalpha r hlh'],
    ['/preview/', 'drug-name', 'drug name']
  ];
  for (const [base, slug, query] of cases) {
    const { replacements, home } = visit(`${base}criteria/${slug}.html?other=1#notice`);
    assert.equal(replacements.length, 1);
    const [target] = replacements;
    assert.equal(target.origin, origin);
    assert.equal(target.pathname, base);
    assert.deepEqual([...target.searchParams], [['q', query]]);
    assert.equal(target.hash, '');
    assert.equal(home.pathname, base);
  }
});

test('other missing pages and malformed criterion addresses link to the site root', () => {
  assert.match(page, /페이지를 찾을 수 없습니다/);
  assert.equal(homePath, project);
  const cases = [
    [`${project}missing/deep/page.html`, project],
    ['/missing/deep/page.html', '/'],
    [`${project}criteria/%E0%A4.html`, project],
    [`${project}criteria/`, project]
  ];
  for (const [path, base] of cases) {
    const { replacements, home } = visit(path);
    assert.deepEqual(replacements, []);
    assert.equal(home.href, origin + base);
  }
});
