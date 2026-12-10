// Run inside a disposable Factory image. Uses synthetic metadata, no inference requests.
import assert from 'node:assert/strict';
import { createServer } from 'node:http';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { mkdir, writeFile, readFile, mkdtemp, rm } from 'node:fs/promises';
import { initializeModels } from '/opt/pi-local-model-manager/scripts/initialize-models.mjs';
const root = await mkdtemp('/tmp/factory-radiance-discovery-');
const agentDir = root + '/agent';
const cwd = root + '/workspace';
await mkdir(agentDir, { recursive:true });
await mkdir(cwd, { recursive:true });
process.env.PI_CODING_AGENT_DIR = agentDir;
const id = 'Qwen3.8-Flash-Next IQ4R';
const advertised = { id, owned_by:'radiance', max_model_len:262144,
  capabilities:{ chat:true, image:true, reasoning:true, reasoning_efforts:['none','minimal','low','medium','xhigh'] } };
const server = createServer((req,res) => {
  const body = req.url === '/v1/models' ? {data:[advertised]} : req.url === '/server_info' ?
    {server:{model:id},engine:{arch:'qwen4exp',quant:'bf16',n_ctx_train:262144}} : req.url === '/props' ?
    {default_generation_settings:{n_ctx:262144},modalities:{vision:true},chat_template:'fixture',chat_template_caps:{supports_thinking:true}} : null;
  res.writeHead(body ? 200 : 404, {'Content-Type':'application/json'});
  res.end(JSON.stringify(body));
});
await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
try {
  await writeFile(agentDir+'/local-pi-models.json',JSON.stringify({host:'127.0.0.1',ports:String(server.address().port)}));
  await writeFile(agentDir+'/settings.json',JSON.stringify({extensions:['/opt/pi-local-model-manager/extensions/local-models.js'],skills:[]}));
  await initializeModels(agentDir);
  const catalogue = JSON.parse(await readFile(agentDir+'/models.json','utf8'));
  const provider = Object.keys(catalogue.providers)[0];
  const model = catalogue.providers[provider].models[0];
  assert.equal(model.name,id);
  assert.deepEqual(model.input,['text','image']);
  assert.deepEqual(model.thinkingLevelMap,{off:'none',minimal:null,low:'low',medium:'medium',high:null,xhigh:'xhigh',max:null});
  const cli = await promisify(execFile)('pi',['--list-models'], {cwd,env:process.env});
  assert(cli.stdout.includes(id),'Pi CLI did not load discovered model');
  console.log('PASS shipped Pi CLI: fresh Radiance catalogue, model identity, vision and thinking map');
} finally {
  await new Promise(resolve => server.close(resolve));
  await rm(root, {recursive: true, force: true});
}
