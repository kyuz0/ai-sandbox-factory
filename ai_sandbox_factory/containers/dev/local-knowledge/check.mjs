import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const Database = require('better-sqlite3');
// Opening the database loads the native addon; importing its wrapper does not.
const database = new Database(':memory:');
try {
  assert.equal(database.prepare('SELECT 1 AS result').get().result, 1);
  console.log('PASS Knowledge native SQLite database');
} finally {
  database.close();
}
