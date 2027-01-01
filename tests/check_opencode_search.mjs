import assert from 'node:assert/strict';
import plugin from '../ai_sandbox_factory/containers/opencode/searxng.mjs';

let provider;
await plugin.setup({
  options: {endpoint: 'https://search.example.org/base/'},
  websearch: {transform: register => register({add: entry => { provider = entry; }})},
});
assert.equal(provider.id, 'searxng');
const search = (data, status = 200) => {
  globalThis.fetch = async (url, options) => {
    assert.equal(url.href, 'https://search.example.org/base/search?q=caff%C3%A8+%26+tea&format=json');
    assert.equal(options.redirect, 'error');
    return Response.json(data, {status});
  };
  return provider.execute({query: 'caffè & tea'});
};
const hit = {url: 'https://example.org/', title: 'Result', content: 'Text'};
assert.deepEqual(await search({results: [null, {url: 'file:///tmp/test'}, hit]}), [{...hit, time: {}}]);
assert.deepEqual(await search({results: []}), []);
await assert.rejects(search({results: [], unresponsive_engines: [['test', 'timeout']]}), /no usable results/);
await assert.rejects(search({results: [null]}), /no usable results/);
for (const value of [null, {}, {results: 'invalid'}]) {
  await assert.rejects(search(value), /Expected JSON/);
}
for (const status of [403, 429, 503]) {
  await assert.rejects(search({}, status), new RegExp('HTTP ' + status));
}
