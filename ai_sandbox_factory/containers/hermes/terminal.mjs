// Hermes supplies the shell argv and manages process state, file tools and approvals.
import {createJiti} from 'jiti';

import {readFileSync} from 'node:fs';

const loader = createJiti(import.meta.url, {tryNative: false});
const {runSandboxedCommand} = await loader.import('./packages/pi-sandbox/src/runner.ts');
const {createDefaultPolicy} = await loader.import('./packages/pi-sandbox/src/policy.ts');
const {filesystem} = JSON.parse(readFileSync('/opt/pi-security/config/sandbox.json', 'utf8'));
const {working_directory: cwd} = JSON.parse(readFileSync('/opt/pi-security/config/hermes.json', 'utf8'));
const [command, ...args] = process.argv.slice(2);
const controller = new AbortController();
for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, () => controller.abort());
const result = await runSandboxedCommand({
    command, directInvocation: {command, args}, cwd,
    policy: createDefaultPolicy(cwd, filesystem), signal: controller.signal,
    onStart: input => process.stdin.pipe(input),
    onData: data => process.stdout.write(data),
    review: async () => 'deny',
    reviewDomain: async () => 'deny',
});
process.stdin.pause();
process.exitCode = result.exitCode ?? 1;
