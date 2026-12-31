// Factory runs this helper in the credential companion. Its only output containing
// secrets is an explicit host-side copy request. The workspace has no access.
import {readCredentials, updateCredentials} from '/app/credentials.mjs';
import fs from 'node:fs';

const [providers, action] = process.argv.slice(1);
const names = JSON.parse(providers);
const origins = {exa: 'https://api.exa.ai', brave: 'https://api.search.brave.com', tavily: 'https://api.tavily.com'};
const file = '/private/credentials.json';
function check(ok) {
    if (!ok) throw Error('Review the selected Hermes search providers and keys.');
}
function handle(input) {
    check(names.every(name => Object.hasOwn(origins, name)));
    const bindings = Object.fromEntries(names.map(name => [name, '']));
    if (action === '--describe-bindings') return {version: 1, expected_endpoints: true, providers: bindings};
    const updates = action === '--keys-stdin' ? JSON.parse(input) : {};
    for (const [name, key] of Object.entries(updates)) {
        check(names.includes(name) && typeof key === 'string' && key.length <= 16384 && !/[\x00-\x1f\x7f]/.test(key));
    }
    // Stage all edits before publishing a batch. Factory holds the companion's credential lock.
    if (Object.keys(updates).length) {
        const stage = file + '.' + process.pid + '.search';
        try {
            if (fs.existsSync(file)) fs.copyFileSync(file, stage, fs.constants.COPYFILE_EXCL);
            for (const [name, key] of Object.entries(updates)) {
                updateCredentials(stage, {id: 'search-' + name, origin: origins[name], remove: !key.trim(),
                    auth: name === 'tavily' ? 'bearer' : 'header', credentials: {key: key.trim()}});
            }
            fs.renameSync(stage, file);
        } finally { fs.rmSync(stage, {force: true}); }
    }
    const current = readCredentials(file);
    const result = {};
    for (const name of names) {
        const record = current['search-' + name];
        const key = record?.origin === origins[name] && record.key;
        if (action !== '--export-keys') result[name] = Boolean(key);
        else if (key) result[name] = {endpoint: '', key};
    }
    return result;
}
try {
    let input = '';
    if (action === '--keys-stdin') for await (const chunk of process.stdin) input += chunk;
    console.log(JSON.stringify(handle(input)));
} catch {
    console.error('Cannot access the Hermes search credentials. Review the selected providers and keys.');
    process.exitCode = 1;
}
