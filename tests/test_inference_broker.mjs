import {test} from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import net from 'node:net';
import {once} from 'node:events';
import {createHash} from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {compileRoutes,createBroker,isChatCandidate,prepareSpeech} from '../ai_sandbox_factory/containers/inference/broker.mjs';
import {checkCredential,readCredentials,updateCredentials} from '../ai_sandbox_factory/containers/inference/credentials.mjs';

const listen = server => new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
const close = server => {server.closeAllConnections();return new Promise(resolve=>server.close(resolve));};
const secret = 'fixture-secret-that-must-stay-private';
const operation = {method:'POST',path:'/v1/chat/completions'};

test('Brave credentials are limited to the fixed search endpoint', () => {
  const search = {method:'POST', path:'/res/v1/web/search'};
  const route = {origin:'https://api.search.brave.com', auth:{type:'header',header:'x-subscription-token'},
    operations:[search]};
  const compile = changes => compileRoutes({'search-brave':{...route,...changes}});
  assert(compile({}).has('search-brave'));
  for (const change of [{origin:'https://example.test'}, {operations:[operation]}, {operations:[search, operation]},
    {operations:[{...search, method:'GET'}]}, {operations:[{...search, upstreamPath:'/other'}]}]) {
    assert.throws(() => compile(change), /Invalid authentication header/);
  }
  assert.throws(() => compileRoutes({unrelated:route}), /Invalid authentication header/);
});

test('transcription uses the existing credential boundary and preserves multipart audio', async t => {
  let received;
  const upstream=http.createServer((req,res)=>{
    const chunks=[];req.on('data',chunk=>chunks.push(chunk));req.on('end',()=>{
      received={path:req.url,headers:req.headers,body:Buffer.concat(chunks)};
      res.writeHead(200,{'content-type':'application/json'});res.end(JSON.stringify({text:'Synthetic transcript'}));
    });
  });
  await listen(upstream);
  const origin='http://127.0.0.1:'+upstream.address().port;
  const routes=compileRoutes({speech:{origin,basePath:'/v1',auth:{type:'bearer'},
    operations:[{method:'POST',path:'/v1/audio/transcriptions',streamUpload:true}]}},{allowHttpFixture:true});
  const broker=createBroker(routes,()=>({key:secret,origin,scope:{basePath:'/v1',auth:'bearer',header:null}}));
  await listen(broker);t.after(async()=>{await close(broker);await close(upstream);});
  const base='http://127.0.0.1:'+broker.address().port;
  const audio=Buffer.from([0,255,1,128,13,10,0,31]);
  const form=new FormData();form.set('model','synthetic-asr');form.set('file',new Blob([audio],{type:'audio/webm'}),'recording.webm');
  const response=await fetch(base+'/r/speech/v1/audio/transcriptions',{method:'POST',headers:{authorization:'Bearer not-needed'},body:form});
  assert.equal(response.status,200);assert.deepEqual(await response.json(),{text:'Synthetic transcript'});
  assert.equal(received.path,'/v1/audio/transcriptions');assert.equal(received.headers.authorization,'Bearer '+secret);
  assert.match(received.headers['content-type'],/^multipart\/form-data; boundary=/);
  assert(received.body.includes(audio));assert(received.body.includes(Buffer.from('synthetic-asr')));
  assert(!received.body.includes(Buffer.from(secret)));assert.equal(response.headers.get('authorization'),null);
  for(const path of ['/r/speech/v1/chat/completions','/r/speech/v1/audio/translations','/r/other/v1/audio/transcriptions']) {
    assert.equal((await fetch(base+path,{method:'POST',body:'{}'})).status,404);
  }
});

test('HTTP model routes are limited to a matching local gateway port', () => {
  const route = { local:true, origin:'http://local-model.internal:8000', auth:{type:'bearer'}, operations:[operation] };
  assert.equal(compileRoutes({'local-8000':route}).size, 1);
  assert.throws(() => compileRoutes({'local-8001':route}), /local model route/);
  assert.throws(() => compileRoutes({'local-8000':{...route,origin:'http://192.0.2.80:8000'}}), /local model route/);
  assert.throws(() => compileRoutes({'local-8000':{...route,local:false}}), /Invalid upstream origin/);
});
async function setup(t, handler, options={}) {
  const received=[];
  const source=http.createServer((req,res)=>{let body='';req.on('data',b=>body+=b);req.on('end',()=>{received.push({path:req.url,headers:req.headers,body});handler(req,res,body);});});
  await listen(source);
  const route={origin:'http://127.0.0.1:'+source.address().port,auth:{type:'bearer'},operations:[operation]};
  const compiled=compileRoutes({sample:route,...options.routes},{allowHttpFixture:true});
  const server=createBroker(compiled,()=>options.secret||{key:secret,origin:route.origin},options);
  await listen(server);
  t.after(async()=>{await close(server);await close(source);});
  const base='http://127.0.0.1:'+server.address().port;
  return {server,source,received,base,send:async(body='{}',headers={})=>fetch(base+'/r/sample/v1/chat/completions',{method:'POST',body,headers})};
}

test('credential storage replaces atomically, reports names only, and removes connections',()=>{
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'factory-keys-'));const file=path.join(dir,'credentials.json');
 try{
  updateCredentials(file,{id:'sample',origin:'https://provider.example',credentials:{key:secret}});
  assert.equal(fs.statSync(file).mode&0o777,0o600);assert.equal(readCredentials(file).sample.key,secret);
  assert.throws(()=>updateCredentials(file,{id:'../escape',credentials:{key:'x'}}));
  assert.throws(()=>updateCredentials(file,{id:'sample',credentials:{key:'x\r\ny'}}));
  assert.equal(readCredentials(file).sample.key,secret);
  updateCredentials(file,{id:'sample',origin:'https://provider.example',auth:'sigv4',credentials:{accessKeyId:'fixture-id',secretAccessKey:'fixture-secret'}});
  assert.equal(readCredentials(file).sample.key,undefined);
  updateCredentials(file,{id:'sample',remove:true});assert.deepEqual(readCredentials(file),{});
  const id = 'a'.repeat(255);
  const label = 'Long saved key name '.repeat(5).trim();
  const assignment = {ref:'a'.repeat(32), label};
  updateCredentials(file,{id,origin:'https://provider.example',credentials:{key:secret},assignment});
  assert.deepEqual(readCredentials(file)[id].assignment, assignment);
  assert.throws(() => updateCredentials(file,{id:id+'a',credentials:{key:secret}}), /Invalid connection name/);
 }finally{fs.rmSync(dir,{recursive:true,force:true});}
});

test('candidate verification uses its fixed route without following a redirect', async t => {
  let redirected = 0;
  const target = http.createServer((_req, res) => { redirected++; res.end(); });
  await listen(target);
  const seen = [];
  const upstream = http.createServer((req, res) => {
    seen.push([req.method, req.url, req.headers.authorization]);
    if (req.headers.authorization === 'Bearer redirect') {
      res.writeHead(302, { location: 'http://127.0.0.1:' + target.address().port }).end();
    } else {
      res.writeHead(req.headers.authorization === 'Bearer accepted' ? 200 : 401).end();
    }
  });
  await listen(upstream);
  t.after(async () => { await close(upstream); await close(target); });
  const route = {origin:'http://127.0.0.1:' + upstream.address().port, auth:{type:'bearer'},
    operations:[{method:'GET',path:'/api/v1/models',query:{model_type:['ALL_TEXT']}}]};
  assert.equal(await checkCredential(route, 'accepted'), 'accepted');
  assert.equal(await checkCredential(route, 'bad-key'), 'rejected');
  assert.equal(await checkCredential(route, 'redirect'), 'unavailable');
  assert(seen.every(([method, url]) => method === 'GET' && url === '/api/v1/models?model_type=ALL_TEXT'));
  assert.equal(redirected, 0);
});

test('installed connection check returns only status and stays bound to the saved route', async t => {
  const id = 'a'.repeat(64);
  const provider = 'p'.repeat(255);
  const seen = [];
  let upstreamStatus = 200;
  const upstream = http.createServer((req, res) => {
    seen.push([req.method, req.url, req.headers.authorization, req.headers.cookie]);
    res.writeHead(upstreamStatus, {location: '/redirected', 'x-echo': secret}).end(secret);
  });
  await listen(upstream);
  const origin = 'http://127.0.0.1:' + upstream.address().port;
  const route = {origin, basePath: '/v1', auth: {type: 'bearer'}, operations: [operation],
    credentialCheck: {path:'/v1/key'}, credentialCheckId:id};
  const routes = compileRoutes({[provider]:route, unsupported:{origin,auth:{type:'bearer'},operations:[operation]}}, {allowHttpFixture:true});
  let stored = {key:secret, origin, scope:{basePath:'/v1',auth:'bearer',header:null}};
  const broker = createBroker(routes, () => stored);
  await listen(broker);
  t.after(async () => { await close(broker); await close(upstream); });
  const base = 'http://127.0.0.1:' + broker.address().port;
  const url = base + '/check/' + provider + '/' + id;
  for (const [code, status] of [[200,'accepted'], [401,'rejected'], [403,'rejected'], [302,'unavailable'], [500,'unavailable']]) {
    upstreamStatus = code;
    const response = await fetch(url, {headers:{authorization:'Bearer caller', cookie:'caller-cookie'}});
    assert.equal(response.headers.get('x-echo'), null);
    assert.equal(response.headers.get('location'), null);
    assert.deepEqual(await response.json(), {status});
  }
  assert.deepEqual(seen, Array.from({length:5}, () => ['GET','/v1/key','Bearer '+secret,undefined]));
  for (const [target, options] of [[url + '?host=other', {}], [base+'/check/'+provider+'/'+'b'.repeat(64), {}],
    [base+'/check/unsupported/'+id, {}], [url, {method:'POST', body:'{}'}]]) {
    const response = await fetch(target, options);
    assert(response.status >= 400);
    assert(!(await response.text()).includes(secret));
  }
  stored = {...stored, scope:{...stored.scope, basePath:'/changed'}};
  assert.deepEqual(await (await fetch(url)).json(), {status:'not_configured'});
  stored = undefined;
  assert.deepEqual(await (await fetch(url)).json(), {status:'not_configured'});
  assert.equal(seen.length, 5);
});

test('the next request uses the new assignment and a different path cannot reuse it', async t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'factory-keys-'));
  t.after(() => fs.rmSync(dir, {recursive:true, force:true}));
  const file = path.join(dir, 'credentials.json');
  const seen = [];
  const upstream = http.createServer((req, res) => {
    seen.push(req.headers.authorization);
    req.resume();
    res.end('ok');
  });
  await listen(upstream);
  const origin = 'http://127.0.0.1:' + upstream.address().port;
  const route = {origin, basePath:'/v1', auth:{type:'bearer'}, operations:[operation]};
  const routes = compileRoutes({sample:route, other:{...route, basePath:'/other'}}, {allowHttpFixture:true});
  const proxy = createBroker(routes, () => readCredentials(file).sample);
  await listen(proxy);
  t.after(async () => { await close(proxy); await close(upstream); });
  const request = {id:'sample', origin, basePath:'/v1', auth:'bearer', authHeader:null};
  const send = id => fetch('http://127.0.0.1:' + proxy.address().port + '/r/' + id + '/v1/chat/completions',
    {method:'POST', body:'{}'});
  const work = {ref:'a'.repeat(32),label:'Work'};
  const test = {ref:'b'.repeat(32),label:'Test'};
  updateCredentials(file, {...request, credentials:{key:'work-key'}, assignment:work});
  await (await send('sample')).text();
  updateCredentials(file, {...request, credentials:{key:'test-key'}, assignment:test});
  await (await send('sample')).text();
  assert.deepEqual(readCredentials(file).sample.assignment, test);
  assert.equal((await send('other')).status, 503);
  assert.deepEqual(seen, ['Bearer work-key', 'Bearer test-key']);
});

test('route configuration requires a fixed HTTPS origin and declared authentication',()=>{
 const valid={origin:'https://provider.example',auth:{type:'bearer'},operations:[operation]};
 assert.equal(compileRoutes({sample:valid}).size,1);
 for(const origin of ['http://provider.example','https://user:pass@provider.example','https://provider.example/path','https://provider.example?next=evil'])assert.throws(()=>compileRoutes({sample:{...valid,origin}}));
 assert.throws(()=>compileRoutes({sample:{...valid,auth:{type:'header',header:'host'}}}));
});

test('fixed destination, replaced auth, and exact streamed bytes',async t=>{
 const body=Buffer.from([0,1,255,13,10,0,200,65]);
 const f=await setup(t,(_req,res)=>{res.writeHead(200,{'content-type':'application/vnd.amazon.eventstream','x-private':secret});res.write(body.subarray(0,3));setTimeout(()=>res.end(body.subarray(3)),20);});
 const response=await f.send('{}',{authorization:'Bearer attacker','api-key':'attacker','x-api-key':'attacker',cookie:'attacker',host:'attacker.invalid','x-amz-security-token':'attacker','x-forwarded-host':'attacker.invalid'});
 assert.deepEqual(Buffer.from(await response.arrayBuffer()),body);assert.equal(response.headers.get('x-private'),null);
 const headers=f.received[0].headers;assert.equal(headers.authorization,'Bearer '+secret);assert.equal(headers['accept-encoding'],'identity');
 for(const key of ['api-key','x-api-key','cookie','x-amz-security-token','x-forwarded-host'])assert.equal(headers[key],undefined);
 assert(!headers.host.includes('attacker'));
});

test('unlisted routes, queries, methods, traversal and raw absolute URLs never reach upstream',async t=>{
 const f=await setup(t,(_req,res)=>res.end('unexpected'));
 for(const [method,url]of [['GET','/r/sample/v1/chat/completions'],['POST','/r/other/v1/chat/completions'],['POST','/admin'],['POST','/r/sample/v1/chat/completions?url=https://attacker.invalid']]){
  const r=await fetch(f.base+url,{method});assert(r.status>=400);await r.text();
 }
 async function raw(target,extra=''){
  return new Promise((resolve,reject)=>{let output='';const s=net.connect(f.server.address().port,'127.0.0.1',()=>s.end(`POST ${target} HTTP/1.1\r\nHost: local\r\nContent-Length: 0\r\nConnection: close\r\n${extra}\r\n`));s.on('data',b=>output+=b);s.on('end',()=>resolve(output));s.on('error',reject);});
 }
 for(const url of ['https://attacker.invalid/r/sample/v1/chat/completions','//attacker.invalid','/r/sample/v1/%2e%2e/keys','/r/sample/v1/%252e%252e/keys','/r/sample/v1/./chat/completions','/r/sample/v1/chat%00/completions'])assert.match(await raw(url),/HTTP\/1.1 40[04]/);
 assert.match(await raw('/r/sample/v1/chat/completions','Transfer-Encoding: chunked\r\n'),/HTTP\/1.1 400/);
 assert.equal(f.received.length,0);
});

test('redirects are not followed and provider error bodies do not expose keys',async t=>{
 const f=await setup(t,(_req,res,body)=>{res.writeHead(body==='redirect'?302:401,{location:'http://attacker.invalid','retry-after':'9'});res.end(secret);});
 for(const [body,status]of [['redirect',302],['auth',401]]){
  const r=await f.send(body);assert.equal(r.status,status);assert.equal(r.headers.get('location'),null);assert(!(await r.text()).includes(secret));
 }
});

test('disconnect cancels an upstream stream',async t=>{
 let cancelled;
 const stopped=new Promise(r=>cancelled=r);
 const f=await setup(t,(_req,res)=>{res.writeHead(200,{'content-type':'text/event-stream'});res.write('data: first\n\n');res.on('close',cancelled);});
 const controller=new AbortController();const r=await fetch(f.base+'/r/sample/v1/chat/completions',{method:'POST',body:'{}',signal:controller.signal});await r.body.getReader().read();controller.abort();
 await Promise.race([stopped,new Promise((_,reject)=>{const timer=setTimeout(()=>reject(Error('Upstream not cancelled')),1000);timer.unref();})]);
});

test('body limits and upstream timeouts return bounded failures',async t=>{
 const f=await setup(t,()=>{},{maxBody:4,idleMs:40,totalMs:300});
 let r=await f.send('12345');assert.equal(r.status,413);await r.text();assert.equal(f.received.length,0);
 r=await f.send('{}');assert.equal(r.status,504);await r.text();
});

test('encoded Bedrock profile path is preserved and re-signed with companion credentials',async t=>{
 let seen;
 const source=http.createServer((req,res)=>{seen={url:req.url,headers:req.headers};req.resume();req.on('end',()=>res.end('ok'));});await listen(source);
 const origin='http://127.0.0.1:'+source.address().port;
 const route={origin,auth:{type:'sigv4',region:'eu-west-1'},operations:[{method:'POST',path:'/model/{model}/converse-stream'}]};
 const server=createBroker(compileRoutes({bedrock:route},{allowHttpFixture:true}),()=>({origin,accessKeyId:'COMPANION_ID',secretAccessKey:secret,sessionToken:'companion-session'}));await listen(server);
 t.after(async()=>{await close(server);await close(source);});
 const model=encodeURIComponent('arn:aws:bedrock:eu-west-1:123456789012:application-inference-profile/fixture');
 const r=await fetch('http://127.0.0.1:'+server.address().port+'/r/bedrock/model/'+model+'/converse-stream',{method:'POST',body:'{}',headers:{authorization:'dummy-client-signature','x-amz-security-token':'dummy-client-session'}});
 assert.equal(await r.text(),'ok');assert.equal(seen.url,'/model/'+model+'/converse-stream');
 assert.match(seen.headers.authorization,/AWS4-HMAC-SHA256 Credential=COMPANION_ID\/.+\/eu-west-1\/bedrock\/aws4_request/);
 assert(!seen.headers.authorization.includes(secret));assert.equal(seen.headers['x-amz-security-token'],'companion-session');
});


test('changing an upstream cannot reuse a credential saved for another origin',async t=>{
 const f=await setup(t,(_req,res)=>res.end('unexpected'),{secret:{origin:'https://old-provider.example',key:secret}});
 const r=await f.send();assert.equal(r.status,503);await r.text();assert.equal(f.received.length,0);
});

test('chunked body limits are enforced while reading the stream',async t=>{
 const f=await setup(t,(_req,res)=>res.end('unexpected'),{maxBody:4});
 const status=await new Promise((resolve,reject)=>{
  const req=http.request(f.base+'/r/sample/v1/chat/completions',{method:'POST'},res=>{res.resume();res.on('end',()=>resolve(res.statusCode));});
  req.on('error',reject);req.write('123');req.end('456');
 });
 assert.equal(status,413);assert.equal(f.received.length,0);
});

test('an explicitly configured total deadline stops a stream even while chunks keep arriving',async t=>{
 let closed;
 const stopped=new Promise(r=>closed=r);
 const f=await setup(t,(_req,res)=>{
  res.writeHead(200,{'content-type':'text/event-stream'});
  const interval=setInterval(()=>res.write('data: live\n\n'),5);
  res.on('close',()=>{clearInterval(interval);closed();});
 },{totalMs:45,idleMs:200});
 const response=await f.send();await assert.rejects(response.text());await stopped;
});

test('timed-out uploads release their shared buffer allowance',async t=>{
 const f=await setup(t,(_req,res)=>res.end('ok'),{totalMs:40,maxBuffered:32});
 for(let attempt=0;attempt<3;attempt++){
  await new Promise((resolve,reject)=>{
   const req=http.request(f.base+'/r/sample/v1/chat/completions',{method:'POST'},res=>{
    res.resume();res.on('end',()=>{req.end('late bytes');resolve();});
   });
   req.on('error',error=>{if(error.code!=='EPIPE'&&error.code!=='ECONNRESET')reject(error);});
   req.write('partial upload');
  });
 }
 const response=await f.send('normal');assert.equal(response.status,200);assert.equal(await response.text(),'ok');
});

test('encoded traversal in a Bedrock model slot is rejected before reaching upstream',async t=>{
 let count=0;
 const source=http.createServer((req,res)=>{count++;req.resume();res.end('unexpected');});await listen(source);
 const origin='http://127.0.0.1:'+source.address().port;
 const server=createBroker(compileRoutes({bedrock:{origin,auth:{type:'bearer'},operations:[{method:'POST',path:'/model/{model}/converse-stream'}]}},{allowHttpFixture:true}),()=>({origin,key:secret}));await listen(server);
 t.after(async()=>{await close(server);await close(source);});
 for(const model of ['..%2Fx','%2e%2e%2Fx','a%2F..%2Fb','%252e%252e%252Fx']){
  const status=await new Promise((resolve,reject)=>{
   const req=http.request({hostname:'127.0.0.1',port:server.address().port,path:'/r/bedrock/model/'+model+'/converse-stream',method:'POST'},res=>{res.resume();res.on('end',()=>resolve(res.statusCode));});req.on('error',reject);req.end('{}');
  });
  assert.equal(status,400);
 }
 assert.equal(count,0);
});

test('native context-limit errors survive with credentials redacted and AWS error type preserved',async t=>{
 const f=await setup(t,(_req,res)=>{
  res.writeHead(400,{'content-type':'application/json','x-amzn-errortype':'ValidationException'});
  res.end(JSON.stringify({error:{code:'context_length_exceeded',message:'prompt is too long '+secret}}));
 });
 const r=await f.send();assert.equal(r.status,400);assert.equal(r.headers.get('x-amzn-errortype'),'ValidationException');
 const value=await r.json();assert.equal(value.error.code,'context_length_exceeded');
 assert(value.error.message.includes('prompt is too long'));assert(!value.error.message.includes(secret));
});

test('oversized upstream errors return a marked prefix and retain their status',async t=>{
 const f=await setup(t,(_req,res)=>{res.writeHead(400);res.end(JSON.stringify({message:'x'.repeat(70000)}));});
 const r=await f.send();assert.equal(r.status,400);const body=await r.json();
 assert.equal(body.error.truncated,true);assert(body.error.message.includes('x'.repeat(100)));
 assert(body.error.message.length<=65536);
});

test('upstream resets return their exact code and message with a matching stored diagnostic',async t=>{
 const logs=[];
 const f=await setup(t,req=>req.socket.destroy(),{logError:record=>logs.push(record)});
 const r=await f.send();assert.equal(r.status,502);const body=await r.json();
 assert.equal(body.error.details.code,'ECONNRESET');assert.equal(body.error.details.message,'socket hang up');
 assert.match(body.error.message,/ECONNRESET.*socket hang up/);
 assert.equal(r.headers.get('x-factory-request-id'),body.error.request_id);
 assert.equal(logs.length,1);assert.equal(logs[0].request_id,body.error.request_id);
 assert.equal(logs[0].route,'sample');assert.equal(logs[0].stage,'upstream_connection');
 assert.equal(logs[0].error.code,'ECONNRESET');assert(logs[0].error.stack);
});

test('plain upstream errors and authentication failures retain the actual explanation without credentials',async t=>{
 const logs=[];
 const f=await setup(t,(_req,res,body)=>{
  res.writeHead(Number(body),{'content-type':'text/html','x-private':secret});
  res.end('Provider diagnostic: account disabled; token='+secret+' encoded='+encodeURIComponent(secret));
 },{logError:record=>logs.push(record)});
 for(const status of [401,403,429,500,502,503]){
  const r=await f.send(String(status));assert.equal(r.status,status);
  const text=await r.text();assert(text.includes('account disabled'));assert(!text.includes(secret));
  assert.equal(r.headers.get('x-private'),null);assert.equal(logs.at(-1).status,status);
  assert(JSON.stringify(logs.at(-1).body).includes('account disabled'));assert(!JSON.stringify(logs).includes(secret));
 }
});

test('a failed upstream stream keeps its protocol and logs the cause under the response request ID',async t=>{
 const logs=[];
 const f=await setup(t,(_req,res)=>{
  res.writeHead(200,{'content-type':'text/event-stream'});res.write('data: first\n\n');
  setTimeout(()=>res.destroy(),30);
 },{logError:record=>logs.push(record)});
 const r=await f.send();const id=r.headers.get('x-factory-request-id');
 await assert.rejects(r.text());
 await new Promise(setImmediate);
 assert.equal(logs.length,1);assert.equal(logs[0].request_id,id);
 assert.equal(logs[0].stage,'upstream_stream');assert.equal(logs[0].error.code,'ECONNRESET');
});

test('all credential fields are redacted in JSON bodies, logs and truncated error boundaries',async t=>{
 const stored={key:'quoted-"credential',accessKeyId:'ACCESS_ID_FIXTURE',secretAccessKey:'sensitive/secret+fixture',sessionToken:'token-fixture-long-value'};
 const credential={...stored};
 const logs=[];
 const f=await setup(t,(_req,res,body)=>{
  res.writeHead(400,{'content-type':'application/json'});
  if(body==='large')res.end('x'.repeat(65530)+stored.sessionToken+'x'.repeat(100));
  else res.end(JSON.stringify({error:{message:Object.values(stored).flatMap(v=>[v,encodeURIComponent(v)]).join(' ')}}));
 },{secret:credential,logError:record=>logs.push(record)});
 credential.origin='http://127.0.0.1:'+f.source.address().port;
 for(const input of ['json','large']){
  const r=await f.send(input);assert.equal(r.status,400);const value=await r.json();
  const visible=JSON.stringify(value)+JSON.stringify(logs);
  for(const secret of Object.values(stored)){
   assert(!visible.includes(secret));assert(!visible.includes(JSON.stringify(secret).slice(1,-1)));
   assert(!visible.includes(encodeURIComponent(secret)));
  }
  if(input==='large')assert(!value.error.message.endsWith('token-'));
 }
});

test('eighty live inference streams release uploaded bodies and complete independently', async t => {
 const streams=[];
 const f=await setup(t,(_req,res,body)=>{
  res.writeHead(200,{'content-type':'text/event-stream'});
  res.write('data: ready\n\n');
  streams.push({res,id:JSON.parse(body).id});
 });
 const responses=await Promise.all(Array.from({length:80},async(_,id)=>{
  const response=await f.send(JSON.stringify({id,padding:'x'.repeat(1024*1024)}));
  assert.equal(response.status,200,`stream ${id}`);
  return response;
 }));
 assert.equal(streams.length,80);
 for(const {res,id} of streams)res.end(`data: ${id}\n\n`);
 for(let id=0;id<80;id++)assert.equal(await responses[id].text(),`data: ready\n\ndata: ${id}\n\n`);
});

test('default inference stream survives thirty minutes of continuing progress', async t => {
 t.mock.timers.enable({apis:['setTimeout']});
 let upstream;
 const f=await setup(t,(_req,res)=>{upstream=res;res.writeHead(200);res.write('start');});
 const completed=new Promise((resolve,reject)=>{
  const req=http.request(f.base+'/r/sample/v1/chat/completions',{method:'POST'},res=>{
   let body='';res.on('data',chunk=>body+=chunk);res.on('error',reject);res.on('end',()=>resolve(body));
  });
  req.on('error',reject);req.end('{}');
 });
 // Install a handler immediately so an unexpected disconnect is captured.
 completed.catch(()=>{});
 while(!upstream)await new Promise(setImmediate);
 for(let minute=0;minute<32;minute++){
  upstream.write('.');
  await new Promise(setImmediate);
  t.mock.timers.tick(60000);
  await new Promise(setImmediate);
 }
 upstream.end('end');
 assert.equal(await completed,'start'+'.'.repeat(32)+'end');
});

test('aggregate upload pressure queues and cancelled uploads release space',async t=>{
 const f=await setup(t,(_req,res)=>res.end('ok'),{maxBuffered:4});
 let first;
 const waiting=new Promise(resolve=>{
  first=http.request(f.base+'/r/sample/v1/chat/completions',{method:'POST'},res=>res.resume());
  first.on('error',()=>{});first.write('123',resolve);
 });
 await waiting;
 // The first body stays incomplete while the second competes for buffer space.
 await new Promise(resolve=>setTimeout(resolve,20));
 try{
  let settled=false;
  const pending=f.send('456').then(response=>{settled=true;return response;});
  await new Promise(resolve=>setTimeout(resolve,20));
  assert.equal(settled,false);
  first.destroy();
  const response=await pending;
  assert.equal(response.status,200);assert.equal(await response.text(),'ok');
 }finally{first.destroy();}
});

test('cancelling a waiting upload does not consume the next request budget',async t=>{
 const f=await setup(t,(_req,res)=>res.end('ok'),{maxBuffered:4});
 const open=()=>{
  const req=http.request(f.base+'/r/sample/v1/chat/completions',
   {method:'POST',headers:{'content-length':'4'}},res=>res.resume());
  req.on('error',()=>{});req.flushHeaders();return req;
 };
 const first=open();
 await new Promise(resolve=>setTimeout(resolve,20));
 const queued=open();
 await new Promise(resolve=>setTimeout(resolve,20));
 queued.destroy();
 await new Promise(resolve=>setTimeout(resolve,20));
 try{
  let settled=false;
  const pending=f.send('1234').then(res=>{settled=true;return res;});
  await new Promise(resolve=>setTimeout(resolve,20));
  assert.equal(settled,false);
  first.destroy();
  const response=await pending;
  assert.equal(response.status,200);assert.equal(await response.text(),'ok');
  assert.equal(f.received.length,1);
 }finally{first.destroy();queued.destroy();}
});

async function streamingSpeech(t, handler, options={}) {
 const source=http.createServer(handler);await listen(source);
 const origin='http://127.0.0.1:'+source.address().port;
 const routes=compileRoutes({speech:{origin,auth:{type:'bearer'},operations:[{method:'POST',path:'/v1/audio/transcriptions',streamUpload:true}]}},{allowHttpFixture:true});
 const logs=[];
 const server=createBroker(routes,()=>({key:secret,origin}),{logError:entry=>logs.push(entry),...options});await listen(server);
 t.after(async()=>{await close(server);await close(source);});
 return {server,source,logs,url:'http://127.0.0.1:'+server.address().port+'/r/speech/v1/audio/transcriptions'};
}

test('streaming uploads are restricted to unsigned transcription operations',()=>{
 const route={origin:'https://example.test',auth:{type:'bearer'},operations:[{method:'POST',path:'/v1/audio/transcriptions',streamUpload:true}]};
 for(const change of [{method:'GET'},{path:'/v1/chat/completions'},{upstreamPath:'/v1/chat/completions'}]) {
  assert.throws(()=>compileRoutes({speech:{...route,operations:[{...route.operations[0],...change}]}}),/Inference route speech, .*Streaming uploads require/);
 }
 assert.throws(()=>compileRoutes({speech:{...route,auth:{type:'sigv4',region:'eu-west-1'}}}),/Inference route speech, .*Streaming uploads require/);
 assert.throws(()=>compileRoutes({speech:{...route,operations:[{...route.operations[0],streamUpload:'yes'}]}}),/Inference route speech, POST \/v1\/audio\/transcriptions: streamUpload must be a boolean; received string/);
 assert.equal(compileRoutes({speech:route}).size,1);
});

test('speech streams a 96 MiB upload beyond buffered limits with unchanged bytes and authentication', async t=>{
 const bytes=96*1024*1024, chunk=Buffer.alloc(1024*1024,0xa5);
 const expected=createHash('sha256');for(let i=0;i<96;i++)expected.update(chunk);
 let received=0, authentication, contentType;
 const f=await streamingSpeech(t,(req,res)=>{
  authentication=req.headers.authorization;contentType=req.headers['content-type'];
  const hash=createHash('sha256');req.on('data',part=>{received+=part.length;hash.update(part);});
  req.on('end',()=>res.end(hash.digest('hex')));
 },{maxBody:4,maxBuffered:4});
 const completed=new Promise((resolve,reject)=>{
  const request=http.request(f.url,{method:'POST',headers:{'content-length':String(bytes),'content-type':'multipart/form-data; boundary=synthetic-audio'}},res=>{
   let body='';res.on('data',part=>body+=part);res.on('end',()=>resolve({status:res.statusCode,body}));res.on('error',reject);
  });
  request.on('error',reject);
  void (async()=>{for(let i=0;i<96;i++)if(!request.write(chunk))await once(request,'drain');request.end();})().catch(reject);
 });
 assert.deepEqual(await completed,{status:200,body:expected.digest('hex')});
 assert.equal(received,bytes);assert.equal(authentication,'Bearer '+secret);
 assert.equal(contentType,'multipart/form-data; boundary=synthetic-audio');
});

test('an early ASR rejection keeps its complete diagnostic before upload EOF',async t=>{
 let rejectionStarted;const started=new Promise(resolve=>{rejectionStarted=resolve;});
 let finishError;const finish=new Promise(resolve=>{finishError=resolve;});
 const f=await streamingSpeech(t,(req,res)=>{
  req.once('data',()=>{
   res.writeHead(413,{'content-type':'application/json'});
   res.write('{"error":{"message":"Service upload constraint '+secret);rejectionStarted();
   void finish.then(()=>res.end('"}}'));
  });
 });
 let upload;
 const completed=new Promise((resolve,reject)=>{
  upload=http.request(f.url,{method:'POST'},res=>{
   let body='';res.on('data',part=>body+=part);res.on('end',()=>resolve({status:res.statusCode,headers:res.headers,body}));res.on('error',reject);
  });
  upload.on('error',reject);upload.write('first audio bytes');
 });
 t.after(()=>upload.destroy());
 // Finish the split rejection while the client deliberately never ends its upload.
 await started;finishError();const result=await completed;
 assert.equal(upload.writableEnded,false);assert.equal(result.status,413);
 assert.equal(result.headers.connection,'close');assert(result.headers['x-factory-request-id']);
 assert.equal(JSON.parse(result.body).error.message,'Service upload constraint [redacted]');
 assert.equal(f.logs[0].request_id,result.headers['x-factory-request-id']);
 assert(!JSON.stringify(f.logs).includes(secret));
});

test('cancelling a backpressured speech upload frees the next request',async t=>{
 let admitted, closed, paused;const started=new Promise(resolve=>{admitted=resolve;});const stopped=new Promise(resolve=>{closed=resolve;});
 let count=0;
 const f=await streamingSpeech(t,(req,res)=>{
  if(++count===1){paused=req;req.pause();req.socket.once('close',closed);admitted();}
  else{req.resume();req.on('end',()=>res.end('next transcript'));}
 },{concurrency:1});
 let cancelled;const cancellation=new Promise(resolve=>{cancelled=resolve;});
 f.server.once('request',req=>req.once('aborted',cancelled));
 const first=http.request(f.url,{method:'POST'},res=>res.resume());first.on('error',()=>{});first.write(Buffer.alloc(1024*1024));
 await started;first.destroy();await cancellation;
 // A paused upstream must read its queued bytes before Node observes peer EOF.
 paused.resume();await stopped;
 const response=await fetch(f.url,{method:'POST',body:'next recording'});
 assert.equal(response.status,200);assert.equal(await response.text(),'next transcript');
});

test('streaming transport failures flush diagnostics and close unfinished uploads',async t=>{
 for(const failure of ['connection','idle','total'])await t.test(failure,async t=>{
  const f=await streamingSpeech(t,req=>req.resume(),failure==='idle'?{idleMs:40}:failure==='total'?{totalMs:40}:{});
  if(failure==='connection')await close(f.source);
  let upload;
  const completed=new Promise((resolve,reject)=>{
   upload=http.request(f.url,{method:'POST'},res=>{
    let body='';res.on('data',part=>body+=part);res.on('end',()=>resolve({status:res.statusCode,headers:res.headers,body}));res.on('error',reject);
   });upload.on('error',reject);upload.write('incomplete audio');
  });
  t.after(()=>upload.destroy());
  const result=await completed;
  assert.equal(upload.writableEnded,false);
  assert.equal(result.status,failure==='connection'?502:504);
  assert.equal(result.headers.connection,'close');
  const error=JSON.parse(result.body).error;
  assert.equal(error.request_id,result.headers['x-factory-request-id']);
  assert.match(error.message,failure==='connection'?/ECONNREFUSED|connect/:/timeout|deadline/);
 });
});

test('manual speech endpoints never borrow credentials and reject non-HTTP schemes or extra authority', async t => {
  let authenticated = true;
  const upstream=http.createServer((req,res)=>{
    authenticated=Boolean(req.headers.authorization);req.resume();res.end('{"text":"manual speech"}');
  });
  await listen(upstream);t.after(()=>close(upstream));
  const origin='http://127.0.0.1:'+upstream.address().port;
  const route={origin,auth:{type:'none'},operations:[{method:'POST',path:'/api/v1/audio/transcriptions',streamUpload:true}]};
  const compiled=compileRoutes({'voice-custom':route});
  // Even an existing key under this ID must never be consulted or attached.
  const broker=createBroker(compiled,()=>{throw Error('Credential lookup is forbidden for custom speech');});
  await listen(broker);t.after(()=>close(broker));
  const res=await fetch('http://127.0.0.1:'+broker.address().port+'/r/voice-custom/api/v1/audio/transcriptions',
    {method:'POST',body:'synthetic audio',headers:{authorization:'Bearer hostile-client-key'}});
  assert.equal(res.status,200);assert.deepEqual(await res.json(),{text:'manual speech'});assert.equal(authenticated,false);
  for(const scheme of ['ftp:','file:','ws:']) assert.throws(()=>compileRoutes({'voice-custom':{...route,origin:scheme+'//example.test'}}),/upstream origin/);
  assert.throws(()=>compileRoutes({arbitrary:route}),/upstream origin|authentication/);
  assert.throws(()=>compileRoutes({'voice-custom':{...route,operations:[...route.operations,operation]}}),/upstream origin|authentication/);
  assert.equal(compileRoutes({'voice-custom':{...route,origin:'http://local-model.internal:8081',local:true}}).get('voice-custom').local,true);
});

test('hosted transcription preserves the OpenRouter API prefix and rejects unselected operations', async t => {
  let path='';
  const upstream=http.createServer((req,res)=>{path=req.url;req.resume();res.end('{"text":"prefixed speech"}');});
  await listen(upstream);t.after(()=>close(upstream));
  const origin='http://127.0.0.1:'+upstream.address().port;
  const routes=compileRoutes({openrouter:{origin,basePath:'/api/v1',auth:{type:'bearer'},operations:[{method:'POST',path:'/api/v1/audio/transcriptions',streamUpload:true}]},
    unselected:{origin,auth:{type:'bearer'},operations:[operation]}},{allowHttpFixture:true});
  const broker=createBroker(routes,()=>({key:secret,origin,scope:{basePath:'/api/v1',auth:'bearer',header:null}}));
  await listen(broker);t.after(()=>close(broker));
  const base='http://127.0.0.1:'+broker.address().port;
  assert.equal((await fetch(base+'/r/openrouter/api/v1/audio/transcriptions',{method:'POST',body:'synthetic audio'})).status,200);
  assert.equal(path,'/api/v1/audio/transcriptions');
  assert.equal((await fetch(base+'/r/unselected/api/v1/audio/transcriptions',{method:'POST',body:'synthetic audio'})).status,404);
});

test('speech output pins model, voice and formats, and forwards only the selected credential',async t=>{
  const received=[];
  const audio=Buffer.from([0,31,255,1,128]);
  const upstream=http.createServer(async(req,res)=>{
    const chunks=[];
    for await(const part of req)chunks.push(part);
    received.push([req.headers.authorization,JSON.parse(Buffer.concat(chunks))]);
    res.writeHead(200,{'content-type':'audio/mpeg'});res.end(audio);
  });
  await listen(upstream);
  const origin='http://127.0.0.1:'+upstream.address().port;
  const speech={model:'example/voice',voice:'one'};
  const routes=compileRoutes({openrouter:{origin,basePath:'/api/v1',auth:{type:'bearer'},
    operations:[{method:'POST',path:'/api/v1/audio/speech',speech}]}},{allowHttpFixture:true});
  const broker=createBroker(routes,()=>({key:secret,origin}));
  await listen(broker);t.after(async()=>{await close(broker);await close(upstream);});
  const url='http://127.0.0.1:'+broker.address().port+'/r/openrouter/api/v1/audio/speech';
  const data={...speech,response_format:'mp3',input:'Example.'};
  const post=body=>fetch(url,{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)});
  const ok=await post(data);
  assert.equal(ok.status,200);assert.deepEqual(Buffer.from(await ok.arrayBuffer()),audio);
  for(const change of [{model:'another'},{voice:'other'},{response_format:'wav'},{input:'a'.repeat(8193)},{raw_prompt:true},{speaker_ref_b64:'bad'},{extra:true}]){
    const denied=await post({...data,...change});assert.equal(denied.status,400);
  }
  assert.equal((await post({...data,input:'a'.repeat(66000)})).status,413);
  assert.deepEqual(received,[['Bearer '+secret,data]]);
});

test('local speech servers stay out of chat without hiding audio-capable chat',()=>{
  const models=[
    {id:'chat',architecture:{input_modalities:['text','audio'],output_modalities:['text']}},
    {id:'chat-and-asr',capabilities:{chat:true,transcription:true}},
    {id:'chat-mixed',architecture:{output_modalities:['text','audio']}},
    {id:'legacy'},
    {id:'qwen3-asr',architecture:{input_modalities:['text','audio'],output_modalities:['text']}},
    {id:'speech',architecture:{output_modalities:['audio']}},
    {id:'transcriber',capabilities:{transcription:true}}
  ];
  assert.deepEqual(models.filter(isChatCandidate).map(row=>row.id),['chat','chat-and-asr','chat-mixed','legacy']);
});

test('only the two fixed local Kokoro Italian voices require phonemes',async()=>{
  const text = {model:'kokoro',voice:'if_sara',input:'Ciao!',response_format:'pcm'};
  const convert = async input=>{assert.equal(input,'Ciao!');return 'ʧˈao!';};
  for (const voice of ['if_sara','im_nicola']) for (const response_format of ['wav','pcm']) {
    const request = {...text,voice,response_format};
    assert.deepEqual(await prepareSpeech(request,true,undefined,convert),{...request,input:'ʧˈao!',raw_prompt:true});
  }
  for (const [payload,local] of [[text,false],[{...text,voice:'af_heart'},true],[{...text,model:'other'},true]]) {
    assert.equal(await prepareSpeech(payload,local,undefined,assert.fail),payload);
  }
  await assert.rejects(prepareSpeech(text,true,undefined,async()=>{throw Error('offline');}),/offline/);
});

test('local Qwen3-TTS sends the configured language and plain text for both output formats', async()=>{
  for (const [voice, input] of [['it','Buongiorno.'],['en','Good morning.']]) {
    for (const response_format of ['wav','pcm']) {
      const speech = {model:'qwen3-tts',input,response_format};
      const payload = {...speech,voice};
      assert.deepEqual(await prepareSpeech(payload,true),{...speech,lang:voice});
      assert.deepEqual(await prepareSpeech(payload,false),payload);
      await assert.rejects(prepareSpeech({...payload,voice:'if_sara'},true),/language/);
    }
  }
});

test('Qwen speaker samples stay bound to the local sandbox, speech port and language', async t=>{
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'speech-'));
  t.after(()=>fs.rmSync(dir,{recursive:true,force:true}));
  const file = path.join(dir,'qwen3-tts-8092-it.wav');
  const data = Buffer.alloc(524);
  data.write('RIFF'); data.writeUInt32LE(data.length-8,4); data.write('WAVEfmt ',8);
  data.writeUInt32LE(16,16); data.writeUInt16LE(1,20); data.writeUInt16LE(1,22);
  data.writeUInt32LE(24000,24); data.writeUInt32LE(48000,28); data.writeUInt16LE(2,32);
  data.writeUInt16LE(16,34); data.write('data',36); data.writeUInt32LE(data.length-44,40);
  const local = (voice='it',port='8092',model='qwen3-tts')=>prepareSpeech(
    {model,voice,input:'Ciao',response_format:'pcm'},true,undefined,assert.fail,port,dir);
  assert.equal((await local()).speaker_ref_b64,undefined);
  const spoof = {model:'qwen3-tts', voice:'it', input:'Ciao', response_format:'pcm', speaker_ref_b64:'bad'};
  assert.equal((await prepareSpeech(spoof,true,undefined,assert.fail,'8092',dir)).speaker_ref_b64,undefined);
  fs.writeFileSync(file,data);
  assert.equal((await local()).speaker_ref_b64,data.toString('base64'));
  for (const other of [local('en'),local('it','8093'),local('it','8092','different')])
    assert.equal((await other).speaker_ref_b64,undefined);
  const hosted = {model:'qwen3-tts',voice:'it',input:'Ciao',response_format:'pcm'};
  assert.equal(await prepareSpeech(hosted,false,undefined,assert.fail,'8092',dir),hosted);
  fs.writeFileSync(file,Buffer.alloc(500000));
  await assert.rejects(local(),/speaker sample/);
  fs.writeFileSync(file,Buffer.alloc(500));
  await assert.rejects(local(),/PCM16/);
  fs.renameSync(file,file+'.bak');
  fs.symlinkSync(file+'.bak',file);
  await assert.rejects(local(),{code:'ELOOP'});
});
