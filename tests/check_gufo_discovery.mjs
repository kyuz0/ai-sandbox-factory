// Run inside a disposable Factory image. Synthetic metadata and replies; no GPU or credentials.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { createServer } from 'node:http';
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { initializeModels } from '/opt/pi-local-model-manager/scripts/initialize-models.mjs';

await verify('NemoChonk-Nano-95B-A7B-Preview', 500000, {
  off: null, minimal: null, low: 'low', medium: null, high: 'high', xhigh: null, max: 'max',
});
await verify('Inkling-2-Mini', 262144, {
  off: 'none', minimal: 'minimal', low: 'low', medium: 'medium', high: 'high', xhigh: 'xhigh', max: 'max',
});
await verify('deepseek-v4.1-flash-gufo', 1048576, {
  off: 'none', minimal: null, low: 'low', medium: null, high: 'high', xhigh: null, max: 'max',
});

async function verify(id, context, levels) {
  const root = await mkdtemp('/tmp/factory-gufo-discovery-');
  const agent = root + '/agent', workspace = root + '/workspace';
  await mkdir(agent); await mkdir(workspace);
  const requests = [], events = [];
  const server = createServer((request, response) => {
    if (request.method === 'POST' && request.url === '/v1/chat/completions') {
      let input = '';
      request.on('data', chunk => input += chunk);
      request.on('end', () => {
        requests.push(JSON.parse(input));
        response.writeHead(200, { 'Content-Type': 'text/event-stream' });
        for (const choice of [{ delta: { role: 'assistant', reasoning_content: 'Synthetic thought.' }, finish_reason: null },
                              { delta: { content: 'Synthetic answer.' }, finish_reason: 'stop' }]) {
          response.write('data: ' + JSON.stringify({ id: 'fixture', object: 'chat.completion.chunk', created: 1, model: id, choices: [{ index: 0, ...choice }] }) + '\n\n');
        }
        response.end('data: [DONE]\n\n');
      });
      return;
    }
    const body = request.url === '/v1/models' ? { data: [{ id, owned_by: 'gufo', context_length: context,
      architecture: { input_modalities: ['text', 'image'] } }] } : request.url === '/props' ?
      { default_generation_settings: { n_ctx: context }, modalities: { vision: true } } : null;
    response.writeHead(body ? 200 : 404, { 'Content-Type': 'application/json' });
    response.end(JSON.stringify(body));
  });
  let client, errors = '', buffer = '', sequence = 0;
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    await writeFile(agent + '/local-pi-models.json', JSON.stringify({ host: '127.0.0.1', ports: String(server.address().port) }));
    await writeFile(agent + '/settings.json', JSON.stringify({ extensions: ['/opt/pi-local-model-manager/extensions/local-models.js'] }));
    await initializeModels(agent);
    const catalogue = JSON.parse(await readFile(agent + '/models.json', 'utf8'));
    const provider = Object.keys(catalogue.providers)[0], model = catalogue.providers[provider].models[0];
    assert.equal(model.reasoning, true);
    assert.deepEqual(model.thinkingLevelMap, levels);
    assert.equal(model.contextWindow, context);
    assert.equal(model.maxTokens, 32768);
    assert.deepEqual(model.input, ['text', 'image']);
    client = spawn('pi', ['--mode', 'rpc', '--provider', provider, '--model', id, '--no-session'], {
      cwd: workspace, env: { ...process.env, PI_CODING_AGENT_DIR: agent }, stdio: ['pipe', 'pipe', 'pipe'],
    });
    const waiting = new Set();
    client.stderr.on('data', chunk => errors += chunk);
    client.stdout.on('data', chunk => {
      buffer += chunk;
      let end;
      while ((end = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, end); buffer = buffer.slice(end + 1);
        let event; try { event = JSON.parse(line); } catch { continue; }
        events.push(event);
        for (const check of waiting) check();
      }
    });
    function until(predicate, start = 0) {
      return new Promise((resolve, reject) => {
        const check = () => {
          const found = events.slice(start).find(predicate);
          if (found) { clearTimeout(timer); waiting.delete(check); resolve(found); }
        };
        const timer = setTimeout(() => {
          waiting.delete(check);
          reject(new Error('Pi discovery request timed out: ' + errors + ' ' + JSON.stringify(events.slice(-8))));
        }, 60000);
        waiting.add(check); check();
      });
    }
    async function command(type, fields = {}) {
      const requestId = 'gufo-' + ++sequence, start = events.length;
      client.stdin.write(JSON.stringify({ type, id: requestId, ...fields }) + '\n');
      const response = await until(event => event.type === 'response' && event.id === requestId, start);
      assert.notEqual(response.success, false, JSON.stringify(response));
      return response;
    }
    const commands = await command('get_commands');
    assert(commands.data.commands.some(command => command.name === 'local-models'), 'Installed local provider did not register /local-models');
    const inventory = await command('get_available_models');
    assert(JSON.stringify(inventory).includes(id), JSON.stringify(inventory));
    for (const [level, effort] of Object.entries(levels)) {
      if (effort === null) continue;
      await command('set_thinking_level', { level });
      const state = await command('get_state');
      assert.equal(state.data.thinkingLevel, level);
      const first = events.length, before = requests.length;
      await command('prompt', { message: 'Reply to this synthetic test.' });
      await until(event => event.type === 'agent_settled', first);
      assert.equal(requests.length, before + 1);
      assert.equal(requests.at(-1).reasoning_effort, effort);
      const transcript = JSON.stringify(events.slice(first));
      assert(transcript.includes('Synthetic thought.'));
      assert(transcript.includes('Synthetic answer.'));
      console.log('PASS shipped Pi: Gufo ' + id + ' ' + level + ' sends ' + effort + '; thought and answer observed');
    }
  } finally {
    if (client && client.exitCode === null && client.signalCode === null) {
      const stopped = new Promise(resolve => client.once('exit', resolve));
      client.kill(); await stopped;
    }
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    await rm(root, { recursive: true, force: true });
  }
}
