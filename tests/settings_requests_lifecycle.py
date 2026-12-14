"""Apply real settings requests while an authenticated editor remains open.

Uses an owned sandbox, synthetic HTTP/model/search service and exact-name engine
fault injection. No host sign-ins or external model requests are used.
"""
import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from threading import Thread
import time
from urllib.parse import urlencode, urlsplit
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect
from ai_sandbox_factory import browser_editor, browser_shell, operations, request_access, sandbox, settings_requests
from browser_editor_lifecycle import request
from browser_toolbar import _run
from settings_requests_loopback import run as run_loopback


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        self.server.events.append(self.path)
        if self.path.startswith(('/v1/models','/models')):
            body=json.dumps({'object':'list','data':[{'id':'fixture','object':'model','owned_by':'factory','context_length':8192}]}).encode()
            self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        body = json.dumps({'results':[{'title':'Factory search fixture','url':'https://docs.example.test/result',
                                      'content':'FACTORY_SEARCH_RESULT'}]}).encode() if self.path.startswith('/search') else b'FACTORY_NETWORK_RESULT'
        self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.events.append(self.path)
        complete = any(message.get('role') == 'tool' for message in body['messages'])
        if complete:
            assert 'FACTORY_SEARCH_RESULT' in json.dumps(body), body
            delta = {'content':'FACTORY_SEARCH_DONE'}
        elif not body.get('tools'):
            # Pi's managed naming hook can also use the synthetic model.
            delta = {'content':'Factory search fixture'}
        else:
            assert any(tool.get('function',{}).get('name') == 'web_search' for tool in body['tools']), body
            delta = {'tool_calls':[{'index':0,'id':'search-fixture','type':'function','function':{
                'name':'web_search','arguments':json.dumps({'query':'Factory search fixture','includeContent':False,'workflow':'none'})}}]}
        payload = {'id':'fixture','object':'chat.completion.chunk','created':1,'model':'fixture',
                   'choices':[{'index':0,'delta':delta,'finish_reason':None}]}
        text = 'data: '+json.dumps(payload)+'\n\n'
        text += 'data: '+json.dumps({**payload,'choices':[{'index':0,'delta':{},'finish_reason':'tool_calls' if 'tool_calls' in delta else 'stop'}]})+'\n\ndata: [DONE]\n\n'
        self.send_response(200); self.send_header('Content-Type','text/event-stream'); self.send_header('Content-Length',str(len(text.encode()))); self.end_headers(); self.wfile.write(text.encode())


def exercise(state, output, model, server, retry, fault, launcher):
    def saved(): return json.loads((state/'config.json').read_text())
    def engine(*args, input=None):
        return subprocess.check_output(['podman',*args],text=True,input=input)
    def inside(*args,input=None): return engine('exec','-i',sandbox.names(saved())[0],*args,input=input)
    def cli(*args):
        return json.loads(subprocess.check_output([sys.executable,'-m','ai_sandbox_factory','--state-dir',str(state.parent),'requests',*args,'--json'],text=True))
    manager = settings_requests.Requests(operations.Service(state.parent))
    results = []
    def passed(text): results.append(text); print('PASS '+text,flush=True)
    editor = browser_editor.runtime(state)['url']
    _, headers, _ = request(editor,'/login',method='POST',body=urlencode({'password':'synthetic-toolbar-test-password'}),headers={'Content-Type':'application/x-www-form-urlencoded'})
    cookie = headers['Set-Cookie'].split(';')[0]
    original = sandbox.inspect(saved(),sandbox.names(saved())[0])['Id']
    enrollment = json.loads((request_access.directory(state)/'enrollment.json').read_text())
    gateway = sandbox.names(saved())[1]
    def endpoint(key):
        if key == 'request-target.test': return 'local-model.internal',server.server_port
        if key == 'request-retry.test': return 'local-model.internal',retry.server_port
        return key,server.server_port
    def probe(key):
        host,port=endpoint(key)
        return inside('curl','--max-time','15','--noproxy','','--proxy','http://127.0.0.1:3128','-sS','-w','\n%{http_code}',f'http://{host}:{port}/probe')
    def submit(intent):
        payload = ({'version':2, 'changes':intent} if isinstance(intent,list) else {'version':1, 'intent':intent})
        value=json.loads(inside('sandbox-request','submit','--stdin',input=json.dumps({**payload,'reason':'Synthetic settings-request lifecycle test.'})))
        return value
    def terminal(identifier):
        deadline = time.monotonic()+300
        while time.monotonic()<deadline:
            current = manager.show(state.name,identifier)
            if current['state'] not in ('pending','applying'): return current
            time.sleep(.2)
        raise AssertionError((current,(state/'browser-shell/job.log').read_text()))
    def unchanged():
        assert browser_editor.runtime(state)['url'] == editor
        assert request(editor,headers={'Cookie':cookie})[0] == 200
    def destination(key):
        host,port=endpoint(key)
        return {'type':'add_destinations','destinations':[{'host':host,'port':port}]}
    def remove_rule(key):
        # Model a saved port whose policy entry is missing. The existing
        # mapping must stay live while the request restores just that rule.
        config = saved()
        path = state / 'allowlist.txt'
        rules = sandbox.parse_rules(path.read_text())
        rules.remove(endpoint(key))
        path.write_text(''.join(f'{host}:{port}\n' for host, port in rules))
        (state / 'squid.conf').write_text(sandbox.network_policy(config, rules))
        sandbox.restart_existing(config, gateway)
        sandbox.ensure_gateway(config)
        assert probe(key).endswith('403')
    with sync_playwright() as p:
        browser = p.chromium.launch()
        timeline=[]
        page=None
        try:
            page = browser.new_page(viewport={'width':1440,'height':900})
            def record(event, **value):
                timeline.append({'time':time.monotonic(),'event':event,**value})
            def snapshot(response):
                if urlsplit(response.url).path == '/state' and response.ok:
                    try:
                        value=response.json(); job=value.get('job') or {}
                        record('state',revision=value.get('editor_revision'),job=job.get('id'),status=job.get('status'))
                    except Exception as error:
                        record('state-capture-error',message=str(error))
            page.on('response',snapshot)
            page.on('framenavigated',lambda child:record('navigation',path=urlsplit(child.url).path))
            page.on('framedetached',lambda child:record('detach',path=urlsplit(child.url).path))
            page.on('pageerror',lambda error:record('page-error',message=str(error)))
            page.goto(browser_shell.control(state,'pair'))
            frame=page.frame_locator('#editor')
            frame.locator('input[name=password]').fill('synthetic-toolbar-test-password'); frame.get_by_role('button',name='Submit').click()
            frame.locator('.monaco-workbench').wait_for(timeout=120000)
            remove_rule('request-target.test')
            current=submit(destination('request-target.test'))
            expect(page.locator('#request-alert')).to_be_visible(timeout=30000)
            page.locator('#handle').click(); page.locator('#request-open').click()
            expect(page.locator('#request-approve')).to_be_enabled()
            page.locator('#request-approve').click()
            assert terminal(current['id'])['state'] == 'applied'
            expect(page.locator('#request-state')).to_contain_text('Applied',timeout=30000)
            observed = probe('request-target.test'); assert 'FACTORY_NETWORK_RESULT' in observed, observed
            assert probe('request-other.test').endswith('403')
            assert sandbox.inspect(saved(),sandbox.names(saved())[0])['Id'] == original
            unchanged(); page.screenshot(path=str(output/'network-request-applied.png'))
            passed('browser approval applies only the requested destination through the real worker; open editor and workspace container are preserved')
            # A one-shot failure affects this owned gateway only; rollback uses
            # the real engine after the wrapper consumes its marker.
            remove_rule('request-retry.test')
            current=submit(destination('request-retry.test'))
            review=cli('review',state.name,current['id'])
            fault.write_text(gateway)
            cli('approve',state.name,'--review',review['review_id'])
            failed=terminal(current['id'])
            assert failed['state']=='failed',failed
            assert '125' in json.dumps(failed),failed
            observed = probe('request-target.test'); assert 'FACTORY_NETWORK_RESULT' in observed, observed
            assert probe('request-retry.test').endswith('403')
            unchanged()
            current=submit(destination('request-retry.test')); review=cli('review',state.name,current['id'])
            cli('approve',state.name,'--review',review['review_id'])
            assert terminal(current['id'])['state']=='applied'
            observed = probe('request-retry.test'); assert 'FACTORY_NETWORK_RESULT' in observed, observed
            unchanged(); passed('failed gateway application preserves prior access and the authenticated editor; a fresh request succeeds on retry')
            prior_document=page.frames[1].evaluate('performance.timeOrigin')
            prior_revision=hashlib.sha256(browser_editor.runtime(state)['token'].encode()).hexdigest()
            current=submit([{'type':'add_destinations','destinations':[{'host':'bundle.example.test','port':443}]},
                            {'type':'set_web_search_enabled','enabled':True}])
            review=cli('review',state.name,current['id'])
            assert [group['label'] for group in review['groups']]==['Allowed destinations','Web Search'],review
            cli('approve',state.name,'--review',review['review_id'])
            assert terminal(current['id'])['state']=='applied'
            assert saved()['options']['web_access']['enabled']
            assert 'bundle.example.test:443' in (state/'allowlist.txt').read_text()
            assert sandbox.inspect(saved(),sandbox.names(saved())[0])['Id'] != original
            unchanged()
            revision=hashlib.sha256(browser_editor.runtime(state)['token'].encode()).hexdigest()
            record('host-completed',revision=revision,request=current['id'])
            if revision != prior_revision:
                # Host completion precedes the paired shell's next state poll.
                # The outgoing document can still have a usable workbench.
                page.frames[1].wait_for_function('previous => performance.timeOrigin !== previous',arg=prior_document,timeout=120000)
            frame.locator('.monaco-workbench').wait_for(timeout=120000)
            # Verify an actual save through the reconnected editor at its
            # original address, including when no process replacement occurred.
            if page.locator('#drawer').is_visible(): page.locator('#close').click()
            frame.get_by_role('treeitem',name='README.md',exact=True).dblclick()
            line=frame.locator('.monaco-editor .view-line').filter(has_text='Disposable workspace.')
            expect(line).to_be_visible()
            record('file-opened',document=page.frames[1].evaluate('performance.timeOrigin'))
            line.click()
            page.keyboard.press('Control+End');page.keyboard.press('Enter')
            page.keyboard.insert_text('FACTORY_REQUEST_EDITOR_SAVED');page.keyboard.press('Control+s')
            deadline=time.monotonic()+30
            document=Path(saved()['workspace'])/'README.md'
            while 'FACTORY_REQUEST_EDITOR_SAVED' not in document.read_text() and time.monotonic()<deadline: time.sleep(.1)
            assert 'FACTORY_REQUEST_EDITOR_SAVED' in document.read_text(),document.read_text()
            assert json.loads((request_access.directory(state)/'enrollment.json').read_text())['instance']==enrollment['instance']
            # Use the installed Pi with its ordinary managed hooks and a local
            # synthetic model. Its web_search must reach the configured service.
            model_settings={'providers':{'request-fixture':{'baseUrl':f'http://local-model.internal:{model.server_port}/v1','api':'openai-completions',
                'apiKey':'synthetic-fixture-key','models':[{'id':'fixture','name':'Fixture','reasoning':False,'input':['text'],
                'cost':{'input':0,'output':0,'cacheRead':0,'cacheWrite':0},'contextWindow':8192,'maxTokens':1024}]}}}
            inside('tee','/home/node/.pi/agent/models.json',input=json.dumps(model_settings))
            output_text=inside('pi','--no-session','--mode','json','--provider','request-fixture','--model','fixture','Use web_search once for the fixture.')
            assert 'FACTORY_SEARCH_DONE' in output_text,output_text
            assert any(path.startswith('/search') for path in server.events),server.events
            unchanged(); passed('one grouped approval applies destinations and Web Search together; the reconnected editor saves a file and installed Pi observes the synthetic search result')
            launcher.send_signal(signal.SIGINT)
            assert launcher.wait(timeout=30) == 0
            assert browser_editor.runtime(state) is None
            current=submit(destination('request-other.test')); review=cli('review',state.name,current['id'])
            cli('approve',state.name,'--review',review['review_id']); assert terminal(current['id'])['state']=='applied'
            assert browser_editor.runtime(state) is None
            passed('CLI approval also applies without an open editor')
            current=submit({'type':'set_web_search_enabled','enabled':False})
            sandbox.down(saved())
            assert not sandbox.inspect(saved(),sandbox.names(saved())[0])['State']['Running']
            review=cli('review',state.name,current['id']); cli('approve',state.name,'--review',review['review_id'])
            assert terminal(current['id'])['state']=='applied'
            assert not sandbox.inspect(saved(),sandbox.names(saved())[0])['State']['Running']
            passed('approval for a stopped sandbox applies the setting and preserves its stopped state')
        except BaseException:
            if page is not None:
                try: page.screenshot(path=str(output/'failure.png'))
                except Exception as error: record('screenshot-error',message=str(error))
                for index,child in enumerate(page.frames):
                    try:
                        (output/f'failure-frame-{index}.txt').write_text(urlsplit(child.url).path+'\n'+child.locator('body').inner_text(timeout=5000))
                    except Exception as error: record('frame-capture-error',index=index,message=str(error))
            raise
        finally:
            (output/'editor-events.json').write_text(json.dumps(timeline,indent=2)+'\n')
            try:
                from ai_sandbox_factory import settings_jobs
                job=settings_jobs.job_status(state)
                (output/'last-job.json').write_text(json.dumps(job,indent=2)+'\n')
                log=settings_jobs.directory(state)/'job.log'
                if log.exists(): (output/'last-job.log').write_bytes(log.read_bytes())
            finally: browser.close()
    return results


def run(output):
    run_loopback()
    model=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    retry=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threads=[]
    for item in (model,server,retry):
        item.events=[]
        thread=Thread(target=item.serve_forever,daemon=True);thread.start();threads.append(thread)
    try:
        with tempfile.TemporaryDirectory(prefix='factory-request-lifecycle-') as temporary:
            root=Path(temporary); bin_dir=root/'bin'; bin_dir.mkdir(); fault=root/'fail-start'
            real=shutil.which('podman')
            (bin_dir/'podman').write_text('#!'+sys.executable+'\nimport os,sys\nfrom pathlib import Path\n'+
                'flag=Path('+repr(str(fault))+')\n'+
                'if flag.exists() and sys.argv[1:]==["start",flag.read_text()]:\n flag.unlink(); print("Synthetic owned gateway start failed (exit 125)",file=sys.stderr); sys.exit(125)\n'+
                'os.execv('+repr(real)+',["podman",*sys.argv[1:]])\n')
            (bin_dir/'podman').chmod(0o700)
            with patch.dict(os.environ,{'PATH':str(bin_dir)+os.pathsep+os.environ['PATH'],'SANDBOX_REGISTRY_DIR':str(root/'library')}):
                ports = [str(item.server_port) for item in (model, server, retry)]
                _run(output,exercise_check=lambda state,out,launcher:exercise(state,out,model,server,retry,fault,launcher),expect_editor=False,
                    create_configuration={'model_providers':{'local':{}},'local_model_ports':','.join(ports),
                                          'allowlist':'\n'.join('local-model.internal:' + port for port in ports)},
                    create_options={'web_access':{'enabled':False,'mode':'searxng','providers':{'searxng':{'endpoint':f'http://local-model.internal:{server.server_port}'}}}})
    finally:
        for item in (model,server,retry): item.shutdown();item.server_close()
        for thread in threads: thread.join()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True)
    run(parser.parse_args().output)
