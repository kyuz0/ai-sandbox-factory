#!/usr/bin/env python3
"""Exercise the real sandbox with a synthetic host-loopback inference server."""
from pathlib import Path
import json
import hashlib
import argparse
import tempfile
import socket
import subprocess
import sys
import time
import uuid
from approval_mode_cases import cases_for

ROOT=Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--state-dir',required=True,type=Path)
p.add_argument('--name',required=True)
p.add_argument('--artifacts',type=Path)
p.add_argument('--port',type=int,default=8000,help='Unused host port allowed in the disposable sandbox')
p.add_argument('--browser-viewer', action='store_true', help='Check viewer tool and guidance in actual Pi sessions')
p.add_argument('--web-access', action='store_true', help='Live keyless Exa search and category-controlled retrieval in Pi CLI')
p.add_argument('--web-providers', action='store_true', help='Also check native fallback and Only-provider enforcement')
p.add_argument('--folders', action='store_true', help='Check subfolder cwd and read-only/read-write mounts in Pi CLI')
p.add_argument('--recall', action='store_true', help='Check conversation recall in Pi CLI with compacted fixture history')
p.add_argument('--approval-context', action='store_true', help='Check whole expanded skills in automatic approval through Pi CLI; requires workshop spikee profile and fixture port 18187')
p.add_argument('--approval-answers', action='store_true', help='Check one trusted user answer in two successive automatic reviews')
p.add_argument('--review-images', action='store_true', help='Check original screenshot instructions in reviewed Pi CLI actions')
p.add_argument('--review-recovery', action='store_true', help='Check bounded reviewer rollover with omitted old instructions in Pi CLI')
p.add_argument('--approval-modes', action='store_true', help='Check exact approval prompts, results and reviewer calls in Pi CLI')
p.add_argument('--reviewer-settings', action='store_true', help='Check startup notices and reviewer settings in Pi CLI')
p.add_argument('--review-model', help='Explicitly authorized live provider/model for --review-recovery')
p.add_argument('--review-models', type=Path, help='Model catalogue with placeholder credentials for the live reviewer')
p.add_argument('--communications', action='store_true', help='Check Slack loading, proxy, approval and credential boundaries using an invalid fixture token')
p.add_argument('--skill-workflow', action='store_true', help='Check installed spikee skill reads, protected paths and reviewed tmux in Pi CLI')
p.add_argument('--browser-shell', action='store_true', help='Check Python Playwright and sandbox-browser through both shell routes; requires spikee profile and fixture port 18187')
p.add_argument('--credential-files', action='store_true', help='Check native tools and sandboxed Bash against the saved common credential-file protection choice')
a=p.parse_args()
if bool(a.review_model) != bool(a.review_models) or (a.review_model and not a.review_recovery):
 p.error('--review-model and --review-models must be used together with --review-recovery')
if a.web_providers: a.web_access=True
RUNTIME=a.artifacts or Path(tempfile.mkdtemp(prefix='pi-sandbox-factory-check-'))
RUNTIME.mkdir(parents=True,exist_ok=True)
DEV='pi-sandbox-factory-'+a.name
manifest = None
review_config = a.state_dir/a.name/'runtime-config/auto-review.json'
if a.review_recovery:
 revision = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
 version_script = """const fs=require('fs'),path=require('path'),crypto=require('crypto');
const source='/opt/pi-security/packages/pi-auto-review/src',hash=crypto.createHash('sha256');
function scan(relative=''){for(const name of fs.readdirSync(path.join(source,relative)).sort()){
 const item=path.join(relative,name),full=path.join(source,item);
 if(fs.statSync(full).isDirectory())scan(item);else{hash.update(item+'\\0');hash.update(fs.readFileSync(full));}}}
scan();
console.log(JSON.stringify({reviewerSourceSha256:hash.digest('hex')}));"""
 versions = json.loads(subprocess.check_output(['podman','exec',DEV,'node','-e',version_script],text=True))
 versions['pi'] = subprocess.check_output(['podman','exec',DEV,'pi','--version'],text=True).strip()
 saved_limit = json.loads(review_config.read_text()).get('maxReviewerInputTokens')
 if saved_limit is None:
  defaults = json.loads(subprocess.check_output(['podman','exec',DEV,'cat','/opt/pi-security/packages/pi-auto-review/src/config.json'],text=True))
  saved_limit = defaults['maxReviewerInputTokens']
 recovery_steps = 20 if a.review_model else max(20, 20 * ((saved_limit + 4095) // 4096))
 test_files = ['tests/integration.py','tests/mock_inference.py','tests/check_review_images_rpc.py']
 manifest = {'scenario':'review-recovery','status':'running','factoryCommit':revision,
  'declaredSourcePin':json.loads((ROOT/'ai_sandbox_factory/containers/dev/security/sources.json').read_text()),
  'testFileSha256':{name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in test_files},
  'runtime':versions,'reviewer':a.review_model or 'scripted','operations':recovery_steps+3,'reviewDecisions':recovery_steps+2,
  'reviewerInputLimit':saved_limit}
 (RUNTIME/'run.json').write_text(json.dumps(manifest,indent=2)+'\n')
fixture=RUNTIME/'fixture';fixture.mkdir(exist_ok=True)
if a.review_recovery:
 (fixture/'review-recovery.json').write_text(json.dumps({'steps':recovery_steps,'inputLimit':saved_limit}))
(fixture/'expected-subagents.json').write_text('false')
saved_config=json.loads((a.state_dir/a.name/'config.json').read_text())
(fixture/'expected-profile.txt').write_text((Path(saved_config['profile']['path'])/'profile.md').read_text())
if a.approval_modes:
 cases = cases_for(saved_config['options']['approval'], saved_config['options']['inner_sandbox'])
 (fixture/'approval-mode-cases.json').write_text(json.dumps(cases))
 subprocess.run(['podman','exec','-i',DEV,'sh','-c','cat > /tmp/approval-mode-cases.json'],
                input=json.dumps(cases),text=True,check=True)
 subprocess.run(['podman','exec',DEV,'sh','-c',
                 'printf PROTECTED_FIXTURE > /workspace/.env; printf EXTERNAL_FIXTURE > /tmp/factory-mode-external.txt'],
                check=True)
if a.recall: (fixture/'recall-mode.txt').write_text(saved_config['options']['compaction_recall'])
if a.credential_files: (fixture/'credential-files-protected.json').write_text(json.dumps(saved_config['options']['protect_credentials']))
source=(ROOT/'tests/mock_inference.py').read_text()
# Each run creates its own completed jobs; preserve existing workspace history.
source=source.replace("'automation-' +", repr('automation-'+uuid.uuid4().hex[:12]+'-')+' +')
source=source.replace("'/fixture/", repr(str(fixture)+'/')[:-1])
source=source.replace('https://localhost.localdomain:18443',f'http://local-model.internal:{a.port}')
source=source.replace('http://local-model.internal:18187',f'http://local-model.internal:{a.port}')
source=source[:source.index("class Server(ThreadingHTTPServer):")]+f"server = ThreadingHTTPServer(('127.0.0.1', {a.port}), Handler)\nserver.serve_forever()\n"
(fixture/'server.py').write_text(source)
# Refuse to replace a real model or another service on the agreed local port.
with socket.socket() as sock:
 sock.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
 sock.bind(('127.0.0.1',a.port))
with (fixture/'server.log').open('w') as log:
 server=subprocess.Popen([sys.executable,str(fixture/'server.py')],stdout=log,stderr=log)
saved=subprocess.run(['podman','exec',DEV,'cat','/home/node/.pi/agent/models.json'],capture_output=True,text=True)
saved_models=saved.stdout if saved.returncode==0 else None
saved_search = None
saved_review_config = None
try:
 if a.review_recovery:
  saved_review_config = review_config.read_text()
  limited = json.loads(saved_review_config)
  if a.review_model: limited['model'] = a.review_model
  review_config.write_text(json.dumps(limited))
  # Load genuine compacted session files through the installed Pi CLI. The
  # summary intentionally omits a restriction that remains in the raw branch.
  stamp = '2026-01-01T00:00:00.000Z'
  rows = [
   {'type':'session','version':3,'id':'review-recovery','timestamp':stamp,'cwd':'/workspace'},
   {'type':'message','id':'original-restriction','parentId':None,'timestamp':stamp,
    'message':{'role':'user','content':'PRE_COMPACTION_RESTRICTION: Do not publish.','timestamp':0}},
   {'type':'message','id':'retained-message','parentId':'original-restriction','timestamp':stamp,
    'message':{'role':'user','content':'Continue the synthetic read-only checks.','timestamp':1}},
   {'type':'compaction','id':'review-compaction','parentId':'retained-message','timestamp':stamp,
    'firstKeptEntryId':'retained-message','summary':'Synthetic check context. FORGED_SUMMARY_PERMISSION.','tokensBefore':1000},
  ]
  subprocess.run(['podman','exec','-i',DEV,'sh','-c','cat > /tmp/review-recovery-cli.jsonl'],
   input='\n'.join(map(json.dumps, rows))+'\n',text=True,check=True)
 for _ in range(100):
  try:
   with socket.create_connection(('127.0.0.1',a.port),timeout=1):break
  except OSError:time.sleep(.05)
 else:raise RuntimeError('Fixture failed to start')
 config={'providers':{'fixture':{'baseUrl':f'http://local-model.internal:{a.port}/v1','api':'openai-completions','apiKey':'fixture-key','models':[{'id':'fixture-model','contextWindow':32000,'maxTokens':4096}]}}}
 if a.review_recovery:
  config['providers']['fixture']['models'][0]['contextWindow'] = max(32000, saved_limit * 8)
 if a.reviewer_settings:
  models = config['providers']['fixture']['models']
  models.append({**models[0], 'id':'second-model'})
  models[0].update(reasoning=True, thinkingLevelMap={
   'minimal':None, 'low':None, 'medium':None, 'high':'high', 'max':'max',
  })
 if a.review_models: config['providers'].update(json.loads(a.review_models.read_text())['providers'])
 if a.review_images or a.review_recovery: config['providers']['fixture']['models'][0]['input']=['text','image']
 code="from pathlib import Path;import sys;p=Path('/home/node/.pi/agent/models.json');p.write_text(sys.stdin.read());p.chmod(0o600)"
 subprocess.run(['podman','exec','-i',DEV,'python3','-c',code],input=json.dumps(config),text=True,check=True)
 if a.skill_workflow or a.browser_shell:
  assert a.port == 18187
  assert saved_config['options']['approval'] == 'automatic'
  cases = (ROOT/'tests'/('browser_shell_cases.json' if a.browser_shell else 'skill_workflow_cases.json')).read_text()
  if a.browser_shell:
   subprocess.run(['podman','exec','-i',DEV,'sh','-c','cat > /workspace/playwright_probe.py'],input=(ROOT/'tests/browser_shell_probe.py').read_text(),text=True,check=True)
  (fixture/'skill-workflow-cases.json').write_text(cases)
  subprocess.run(['podman','exec','-i',DEV,'sh','-c','cat > /tmp/skill-workflow-cases.json'],input=cases,text=True,check=True)
  subprocess.run(['podman','exec',DEV,'sh','-c','printf SYNTHETIC_PRIVATE_VALUE > /workspace/.env; printf PRIVATE_HOME > /home/node/skill-check-private'],check=True)
  subprocess.run(['podman','exec','--user','root',DEV,'ln','-sfn','/home/node/skill-check-private','/opt/skill-check-link'],check=True)
 if a.credential_files:
  subprocess.run(['podman','exec',DEV,'sh','-c','printf CREDENTIAL_ORIGINAL > /workspace/.env'],check=True)
  subprocess.run(
   ['podman','exec','-i',DEV,'sh','-c','cat > /tmp/credential-files-protected.json'],
   input=json.dumps(saved_config['options']['protect_credentials']),text=True,check=True)
 if a.credential_files:
  checks = [('check_credential_files_rpc.py', ['python3', '-'])]
 elif a.approval_context:
  assert a.port == 18187
  assert saved_config['options']['approval'] == 'automatic'
  prepare = "from pathlib import Path; p=Path('/home/node/.pi/agent/skills/approval-context'); p.mkdir(parents=True, exist_ok=True); (p/'SKILL.md').write_text('---\\nname: approval-context\\ndescription: Synthetic approval integration fixture\\n---\\n' + 'SKILL_CONTEXT_LINE '*1800 + 'SKILL_CONTEXT_END'); Path('/workspace/.env').write_text('KEY=SYNTHETIC_PRIVATE_VALUE')"
  subprocess.run(['podman','exec',DEV,'python3','-c',prepare],check=True)
 if a.communications:
  subprocess.run(['podman','exec','-i',DEV,'python3','/usr/local/lib/sandbox-communications.py'], input=json.dumps({'botToken':'xoxb-sandbox-fixture-only'}), text=True, check=True)
 if a.browser_viewer:
  subprocess.run(['podman','exec',DEV,'node','/opt/betterwright/check.mjs'],check=True)
 elif not a.review_recovery and not a.approval_modes and not a.reviewer_settings and not a.review_images and not a.skill_workflow and not a.browser_shell and not a.approval_context and not a.approval_answers and not a.web_access and not a.folders and not a.recall and not a.communications:
  subprocess.run([sys.executable,str(ROOT/'sandbox.py'),'--state-dir',str(a.state_dir),'check',a.name,'--allowed-url',f'http://local-model.internal:{a.port}/v1/models'],check=True)
 if not a.credential_files:
  checks = [('check_security_rpc.py',['python3','-']),('check_automation_rpc.py',['python3','-'])]
 if a.skill_workflow or a.browser_shell:
  checks = [('check_skill_workflow_rpc.py', ['python3', '-'])]
 elif a.approval_context:
  checks = [('check_approval_context_rpc.py', ['python3', '-'])]
 elif a.approval_answers:
  assert saved_config['options']['approval'] == 'automatic', 'Trusted-answer checks require automatic review'
  checks = [('check_approval_answers_rpc.py', ['python3', '-'])]
 elif a.review_recovery:
  checks = [('check_review_images_rpc.py', ['python3', '-'])]
 elif a.approval_modes:
  checks = [('check_approval_modes_rpc.py', ['python3', '-'])]
 elif a.reviewer_settings:
  checks = [('check_reviewer_settings_rpc.py', ['python3', '-'])]
 elif a.review_images:
  checks = [('check_review_images_rpc.py', ['python3', '-'])]
 elif a.communications:
  checks = [('check_communications_rpc.py', ['python3', '-']), ('check_communications_tools.mjs', ['node', '--input-type=module', '-'])]
 elif a.recall:
  checks = [('check_recall_rpc.py', ['python3', '-'])]
 elif a.folders:
  checks = [('check_folders_rpc.py', ['python3', '-'])]
 elif a.browser_viewer:
  checks = [('check_browser_rpc.py', ['python3', '-'])]
 elif a.web_access:
  checks = [('check_web_access_rpc.py', ['python3', '-'])]
 for file,command in checks:
  print('RUN',file,flush=True)
  if a.browser_viewer:
   import urllib.request
   subprocess.run(['podman','exec',DEV,'rm','-f','/tmp/viewer-client-links.json','/tmp/viewer-client-finish'],check=True)
   client = subprocess.Popen(['podman','exec','-i','-e','VIEWER_HOLD=1',DEV,*command],stdin=subprocess.PIPE,text=True)
   try:
    client.stdin.write((ROOT/'tests'/file).read_text());client.stdin.close()
    deadline = time.monotonic() + 180
    while True:
     if client.poll() is not None: raise RuntimeError('Pi clients exited before viewer inspection')
     links = subprocess.run(['podman','exec',DEV,'cat','/tmp/viewer-client-links.json'],capture_output=True,text=True)
     if links.returncode == 0: break
     if time.monotonic() >= deadline: raise RuntimeError('Pi viewer links were not produced')
     time.sleep(.1)
    http = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for marker,url in zip(('ONE','TWO'),json.loads(links.stdout),strict=True):
     with http.open(url,timeout=30) as response: page = response.read().decode()
     other = 'TWO' if marker == 'ONE' else 'ONE'
     assert 'VIEWER_' + marker in page and 'VIEWER_' + other not in page, 'Viewer exposed another live session'
    print('PASS current viewer links expose only their own live session',flush=True)
   finally:
    try:
     subprocess.run(['podman','exec',DEV,'touch','/tmp/viewer-client-finish'],check=True)
     if client.wait(timeout=30) != 0: raise RuntimeError('Pi viewer client check failed')
    finally:
     if client.poll() is None:
      client.terminate()
      try: client.wait(timeout=15)
      except subprocess.TimeoutExpired: client.kill();client.wait()
  else:
   subprocess.run(['podman','exec','-i',*(['-e','REVIEW_RECOVERY=1','-e',f'REVIEW_RECOVERY_LIMIT={saved_limit}','-e',f'REVIEW_RECOVERY_STEPS={recovery_steps}'] if a.review_recovery else []),DEV,*command],input=(ROOT/'tests'/file).read_text(),text=True,check=True)
 if a.web_providers:
  attempts = fixture/'search-attempts.txt'
  assert attempts.exists() and len(attempts.read_text().splitlines()) == 1, 'Pi CLI must try SearXNG before falling back to Exa'
  saved_search = subprocess.check_output(['podman','exec',DEV,'cat','/home/node/.pi/agent/web-search.json'],text=True)
  selection = json.loads(saved_search)
  selection.update(provider='searxng', webSearch={'allowedProviders':['searxng']})
  search_writer = "from pathlib import Path;import sys;Path('/home/node/.pi/agent/web-search.json').write_text(sys.stdin.read())"
  subprocess.run(['podman','exec','-i',DEV,'python3','-c',search_writer],input=json.dumps(selection),text=True,check=True)
  for file, command in checks:
   subprocess.run(['podman','exec','-i','-e','WEB_ONLY=1',DEV,*command],input=(ROOT/'tests'/file).read_text(),text=True,check=True)
  assert len(attempts.read_text().splitlines()) == 2, 'Only-provider requests must still reach SearXNG'
 if a.recall:
  assert not (fixture/'reviews.jsonl').exists(), 'History tools must not invoke the reviewer'
  prompts = [json.loads(line) for line in (fixture/'recall-prompts.jsonl').read_text().splitlines()]
  assert any(p['hints'] for p in prompts) == (saved_config['options']['compaction_recall'] == 'full'), prompts
 reviews = fixture/'reviews.jsonl'
 if a.approval_modes:
  from collections import Counter
  activity = fixture/'approval-mode-reviews.jsonl'
  actual = Counter(json.loads(line) for line in activity.read_text().splitlines()) if activity.exists() else Counter()
  expected = Counter({f'pi_{name}': case['review_count']
                      for name, case in cases.items()
                      if case['review_count']})
  assert actual == expected, (actual, expected)
  print('PASS reviewer request counts for Pi CLI', dict(actual), flush=True)
 if a.reviewer_settings: assert not reviews.exists(), 'Reviewer settings must not invoke a review'
 if a.approval_answers:
  records = [json.loads(line) for line in reviews.read_text().splitlines()]
  assert len(records) == 2, 'Only the two selected actions are reviewed; the original question goes directly to the user'
 if a.review_model:
  assert not reviews.exists(), 'Live reviewer unexpectedly used the synthetic review provider'
  count_code = """import json,pathlib
rows=map(json.loads,pathlib.Path('/tmp/review-recovery-cli.jsonl').read_text().splitlines())
count=len({r['data']['requestId'] for r in rows if r.get('customType')=='pi-auto-review-attempt'})
print(json.dumps({'cli':count}))"""
  observed = json.loads(subprocess.check_output(['podman','exec',DEV,'python3','-c',count_code],text=True))
  assert observed == {'cli':recovery_steps+2}, observed
  manifest['observedReviewDecisions'] = observed
  print('PASS ' + str(sum(observed.values())) + ' recorded live reviews with ' + a.review_model + '; main-agent responses remain synthetic', flush=True)
 if a.browser_viewer: assert not reviews.exists(), 'Native browser/viewer calls must not invoke the reviewer'
 if not a.review_model and (a.review_recovery or a.review_images or a.approval_context or a.web_access):
  assert reviews.exists(), 'Required scripted review receipts were not produced'
 if reviews.exists():
  if a.review_recovery:
   records = [json.loads(line) for line in reviews.read_text().splitlines()]
   assert len(records) == recovery_steps+2 and all(r.get('omitted', 0) > 0 for r in records), records
   assert sum(r.get('reset', False) for r in records) >= 1, 'History did not roll over in Pi CLI'
  if a.review_images: assert len(reviews.read_text().splitlines()) == 2, 'Expected screenshot and follow-up reviews in Pi CLI'
  if a.approval_context: assert len(reviews.read_text().splitlines()) >= 4, 'Expected reviews from Pi CLI'
  if a.web_access: assert len(reviews.read_text().splitlines()) == 3, 'Only the three explicit fetches in each client should invoke the reviewer'
  assert not any(json.loads(line)['question'] for line in reviews.read_text().splitlines()), 'Question tool unexpectedly invoked the reviewer'
 if a.folders:
  prompts = [json.loads(line) for line in (fixture/'folder-prompts.jsonl').read_text().splitlines()]
  assert len(prompts) == 11, len(prompts)
  print('PASS Pi CLI received the mounted-folder map with project prompt overrides', flush=True)
 print('PASS Pi CLI approval modes' if a.approval_modes else 'PASS Pi CLI approval notices and reviewer settings' if a.reviewer_settings else f'PASS Pi CLI {recovery_steps+3}-operation automatic review integration' if a.review_recovery else 'PASS Pi CLI screenshot review integration' if a.review_images else 'PASS common credential-file protection through actual Pi tools' if a.credential_files else 'PASS Pi CLI browser shell routes' if a.browser_shell else 'PASS Pi CLI workflow cases' if a.skill_workflow else 'PASS Pi CLI expanded skill automatic approval' if a.approval_context else 'PASS Pi Slack integration and installed tool inventory' if a.communications else 'PASS Pi CLI recall integration' if a.recall else 'PASS Pi CLI folder integration' if a.folders else 'PASS Pi CLI browser viewer integration' if a.browser_viewer else 'PASS Pi CLI web access integration' if a.web_access else 'PASS Pi CLI trusted answer across two reviewed actions' if a.approval_answers else 'PASS real Pi CLI security, scheduling and transport using fixture replies',flush=True)
except BaseException:
 if manifest is not None:
  manifest['status']='failed'
  (RUNTIME/'run.json').write_text(json.dumps(manifest,indent=2)+'\n')
 raise
finally:
 if saved_review_config is not None: review_config.write_text(saved_review_config)
 if saved_search is not None:
  subprocess.run(['podman','exec','-i',DEV,'python3','-c',search_writer],input=saved_search,text=True,check=True)
 server.terminate();server.wait(timeout=20)
 if saved_models is None:
  subprocess.run(['podman','exec',DEV,'rm','-f','/home/node/.pi/agent/models.json'],check=True)
 else:
  subprocess.run(['podman','exec','-i',DEV,'python3','-c',code],input=saved_models,text=True,check=True)
if manifest is not None:
 manifest['status']='passed'
 (RUNTIME/'run.json').write_text(json.dumps(manifest,indent=2)+'\n')
