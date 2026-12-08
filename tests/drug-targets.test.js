const test = require('node:test');
const assert = require('node:assert/strict');
const core = require('../drug_criteria/site/assets/search-core.js');
const fixture = require('./fixtures/drug_target_lookup.json');

test('code and name lookup resolves the same targets as the CLI', () => {
  for (const {phrase, expected} of fixture.cases) {
    assert.deepEqual(core.targetMatches(fixture.index, fixture.shards, phrase), expected, phrase);
  }
});

test('a code query without its shard or without an index finds nothing', () => {
  assert.deepEqual(core.targetMatches(fixture.index, {}, '653004940'), []);
  assert.deepEqual(core.targetMatches(null, fixture.shards, '653004940'), []);
  assert.equal(core.targetShard('653004940'), '653');
  assert.equal(core.targetShard('2024-55'), '');
});
