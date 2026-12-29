// Betterwright 2.10.0 measures inactivity by tool calls. A user in the live
// viewer can be working in the last tab when the worker closes it. Keep tabs
// until explicit close or session shutdown. Zero selects the upstream default.
import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';

const root = new URL('./node_modules/betterwright/', import.meta.url);
const { version } = JSON.parse(readFileSync(new URL('package.json', root), 'utf8'));
assert.equal(version, '2.10.0', 'Check Betterwright for a supported idle cleanup setting before updating');
const worker = new URL('dist/src/worker.js', root);
const source = readFileSync(worker, 'utf8');
const start = source.indexOf('const idleReaper = setInterval(() => {');
const end = source.indexOf('idleReaper.unref();');
assert(start >= 0 && end > start && source.slice(start, end).includes('launchConfig?.pageIdleTimeoutMs'),
  'Expected the pinned Betterwright idle cleanup task');
writeFileSync(worker, source.slice(0, start) + source.slice(end + 'idleReaper.unref();'.length));
