// Use the same nested shell and filesystem policy as Factory's Pi workspace.
import {createJiti} from 'jiti';
import {readFileSync} from 'node:fs';

const {runSandboxedCommand} = await createJiti(import.meta.url, {tryNative: false})
    .import('./packages/pi-sandbox/src/runner.ts');
const command = readFileSync(0, 'utf8');
let output = '';
const result = await runSandboxedCommand({
    command, cwd: process.cwd(),
    onData: data => { output = (output + data.toString()).slice(-48000); },
    review: async () => 'deny',
    reviewDomain: async () => 'deny',
});
process.stdout.write(JSON.stringify({output, exit_code: result.exitCode}));
