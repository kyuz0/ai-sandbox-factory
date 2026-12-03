// Pi and the native workspace MCP service use the same fixed request helper.
import {existsSync} from 'node:fs';
import {execFileSync, spawn} from 'node:child_process';

const helper = '/opt/cli-tools/request_client.py';
const manifests = ['/opt/pi-security/config/settings-request.json', '/run/primary-runtime/settings-request.json'];

export function requestAvailable() {
  return existsSync(helper) && manifests.some(path => existsSync(path));
}

export function requestDescriptor() {
  return {
    name: 'sandbox_request',
    description: 'Request a sandbox settings change through Factory. Use schema for available changes, submit for a request, status to check its result, or cancel to withdraw a pending request.',
    inputSchema: JSON.parse(execFileSync('/usr/bin/python3', ['-I', helper, 'tool-schema'], {encoding: 'utf8'})),
  };
}

export function callRequest(args, signal) {
  return new Promise((resolve, reject) => {
    const child = spawn('/usr/bin/python3', ['-I', helper, 'tool'], {stdio: ['pipe', 'pipe', 'pipe'], signal});
    const output = [], errors = [];
    child.stdout.on('data', value => output.push(value));
    child.stderr.on('data', value => errors.push(value));
    child.on('error', error => reject(error.name === 'AbortError'
      ? new Error('The tool call was interrupted. Check request status before submitting again.') : error));
    child.stdin.on('error', error => { if (error.code !== 'EPIPE') reject(error); });
    child.on('close', code => {
      if (code !== 0) {
        reject(new Error(Buffer.concat(errors).toString().trim() || `Settings-request helper exited ${code}. Check request status in Factory.`));
      } else {
        try { resolve(JSON.parse(Buffer.concat(output).toString())); }
        catch (error) { reject(new Error(`Settings-request helper returned unreadable JSON: ${error.message}. Check request status in Factory.`)); }
      }
    });
    child.stdin.end(JSON.stringify(args));
  });
}
