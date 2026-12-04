import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';

const expected = JSON.parse(readFileSync(new URL('./package.json', import.meta.url), 'utf8')).dependencies.bun;
const actual = execFileSync('bun', ['--version'], { encoding: 'utf8' }).trim();
assert.equal(actual, expected, `Installed Bun ${actual} does not match the selected version ${expected}`);
console.log(`PASS Bun ${actual}`);
