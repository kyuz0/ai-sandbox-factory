"""Exercise reviewed helper and workspace updates with an authenticated Pi editor."""
import argparse
from contextlib import nullcontext
import copy
import hashlib
import json
import os
import shutil
import signal
import sys
from pathlib import Path
import subprocess
import tempfile
from unittest.mock import patch
from urllib.parse import urlencode
from uuid import uuid4

from ai_sandbox_factory import (browser_editor, container_update_apply, container_updates,
                                editor_settings, image_builds, image_sources, operation_locks, operations, profile_replacement, profile_runtime, request_access, sandbox, settings_requests)
from browser_editor_lifecycle import request
from browser_editor_updates import workspace_config


def enrollment_details(value):
    """Keep live request tokens out of fixture assertion failures."""
    return {key: value.get(key) for key in ('instance', 'capabilities', 'committed', 'disabled')} if value else value


def check(root, fresh_image=None, *, previous_request_source=None, previous_image=None, previous_common=None):
    name = 'update-containers-' + uuid4().hex[:12]
    repository = 'localhost/' + name
    state = root / 'state' / name
    project = root / 'project'
    state.mkdir(parents=True)
    project.mkdir()
    (project / 'marker').write_text('workspace data')
    if previous_request_source:
        inputs=root/'context/previous-request'
        inputs.mkdir()
        for filename in ('request_client.py','request_contract.py','network_rules.py'):
            shutil.copyfile(previous_request_source/filename,inputs/filename)
    config = {**workspace_config(), 'name': name, 'workspace': str(project),
              'network': 'allowlist', 'image_source': 'prebuilt'}
    if previous_common:
        config['common']={**config['common'],'path':str(previous_common),'digest':sandbox.tree_digest(previous_common)}
    for key in ('profile', 'common'):
        config[key] = sandbox.snapshot_profile(config[key], state)
    tags = set()

    def stage(image, suffix=''):
        tag = repository + ':' + hashlib.sha256((image + suffix).encode()).hexdigest()[:16]
        tags.add(tag)
        return tag

    def saved():
        return json.loads((state / 'config.json').read_text())

    def apply(role, *, fault=None):
        cfg = saved()
        reviewed = container_updates.plan(cfg, state)
        assert reviewed['status'] == 'available' and reviewed['roles'] == [role], reviewed
        if fault:
            with fault:
                try:
                    container_update_apply.apply(cfg, state, reviewed)
                except ValueError as error:
                    assert 'fixture fault after readiness' in str(error), str(error)
                else:
                    raise AssertionError('The update ignored the injected failure')
        else:
            container_update_apply.apply(cfg, state, reviewed)

    factory_recipe = image_sources.recipe
    artifacts = []
    refs = {}
    old_recipes = {}
    engine = sandbox.run
    def isolated_build_tags(argv, **options):
        # Building a local fallback must not retag a developer's shared images.
        def private(argument):
            if not isinstance(argument, str):
                return argument
            prefix = 'BASE_IMAGE=' if argument.startswith('BASE_IMAGE=') else ''
            ref = argument.removeprefix(prefix)
            if ref == 'localhost/pi-sandbox-factory-proxy:1' or ref.startswith('localhost/pi-sandbox-factory-base:'):
                return prefix + stage(ref)
            return argument
        return engine([private(arg) for arg in argv], **options)

    platform = image_sources._platform('podman', None)
    with operation_locks.sandbox(name, 'test reviewed container updates for'), \
            patch.object(sandbox, 'stage_image', stage), patch.object(sandbox, 'run', isolated_build_tags):
        try:
            # A labeled child of each published image gives the prior runtime a
            # different immutable ID with the same fully functional applications.
            catalog = image_sources.index()
            stock = catalog.get(factory_recipe(config, 'pi-stock'), {}).get(platform)
            base_role = 'pi-stock' if stock or previous_image else 'pi-common'
            workspace_source = stock or fresh_image
            if not workspace_source:
                preparation = copy.deepcopy(config)
                sandbox.build(preparation)
                workspace_source = preparation['image_refs']['workspace']
            gateway_source = catalog.get(factory_recipe(config, 'gateway'), {}).get(platform)
            if not gateway_source:
                preparation = copy.deepcopy(config)
                with operation_locks.proxy_image(config['engine']):
                    image_builds.gateway(preparation)
                gateway_source = preparation['image_refs']['gateway']
            for role, ref in ((base_role, workspace_source), ('gateway', gateway_source)):
                if not ref.startswith(('docker.io/', 'localhost/')):
                    alias = repository + ':source-' + role
                    subprocess.run(['podman', 'tag', ref, alias], check=True)
                    tags.add(alias)
                    ref = alias
                old_recipes[role] = (factory_recipe(config,role) if previous_image and role=='gateway' else
                                     hashlib.sha256(('fixture prior ' + role).encode()).hexdigest())
                tag = repository + ':prior-' + role
                tags.add(tag)
                recipe = root / 'Dockerfile'
                source=previous_image if role==base_role and previous_image else ref
                helper='COPY previous-request/ /opt/cli-tools/\n' if role==base_role and previous_request_source else ''
                recipe.write_text(f'FROM {source}\n{helper}LABEL factory-test-prior={name}\n')
                subprocess.run(['podman', 'build', '--pull=missing', '-t', tag, '-f', str(recipe), str(root / 'context')], check=True)
                image_id = image_sources._inspect(config, tag)['Id']
                refs[role] = image_id
                artifacts.append(dict(role=role, source='local', recipe=old_recipes[role],
                                      reference=image_id, image_id=image_id, platform=platform))
            config.update(image_refs={**refs, 'workspace': refs[base_role]}, image_artifacts=artifacts)
            (state / 'allowlist.txt').write_text('')
            (state / 'squid.conf').write_text(sandbox.network_policy(config, []))
            with profile_runtime.recording(config, state):
                pass
            sandbox.write_json(state / 'config.json', config)
            sandbox.up(config, state)
            workspace, gateway = sandbox.names(config)[:2]
            sandbox.run(['podman', 'exec', workspace, 'sh', '-c', 'echo private > /home/node/update-marker'])
            password = 'disposable-update-test'
            editor_settings.save(state, {'mode': 'browser', 'password_hash': editor_settings.password_hash(password)})
            browser_editor.open_browser_editor(config, state, background=True, open_tab=False)
            connection = browser_editor.runtime(state)
            status, headers, _ = request(connection['url'], '/login', method='POST',
                                         body=urlencode({'password': password}),
                                         headers={'Content-Type': 'application/x-www-form-urlencoded'})
            assert status == 302
            cookie = headers['Set-Cookie'].split(';')[0]

            def verify_editor():
                sandbox.wait_gateway(saved())
                active = browser_editor.runtime(state)
                assert active['url'] == connection['url'] and active['preferences'] == connection['preferences']
                assert active['container'] == sandbox.inspect(saved(), workspace)['Id']
                assert request(active['url'], headers={'Cookie': cookie})[0] == 200
                assert request(active['url'])[0] == 302
                assert (project / 'marker').read_text() == 'workspace data'
                assert sandbox.run(['podman', 'exec', workspace, 'cat', '/home/node/update-marker'],
                                   capture=True).stdout.strip() == 'private'

            def older_gateway():
                # Simulate a prior Factory recipe on an actual new container;
                # immutable creation labels cannot be changed by editing receipts.
                cfg = saved()
                artifact = next(item for item in cfg['image_artifacts'] if item['role'] == 'gateway')
                artifact['recipe'] = old_recipes['gateway']
                sandbox.run(['podman', 'rm', '-f', gateway])
                sandbox.create_gateway(cfg, state, sandbox.parse_rules((state / 'allowlist.txt').read_text()))
                sandbox.write_json(state / 'config.json', cfg)
                container_updates.record_applied(cfg, state, roles_updated=['gateway'])

            workspace_info = sandbox.inspect(config, workspace)
            workspace_id = workspace_info['Id']
            original_start = workspace_info['State']['StartedAt']
            gateway_id = sandbox.inspect(config, gateway)['Id']
            pending_request=None
            older_capabilities=None
            older_helper=previous_request_source or (previous_image and sandbox.run(['podman','exec',workspace,'test','-f','/opt/cli-tools/request_client.py'],check=False).returncode==0)
            if older_helper:
                schema=json.loads(sandbox.run(['podman','exec',workspace,'sandbox-request','schema'],capture=True).stdout)
                older_capabilities=schema['capabilities']
                if previous_request_source:
                    assert older_capabilities==['add_destinations','set_web_search_enabled'],schema
                payload={'version':1,'intent':{'type':'add_destinations','destinations':[{'host':'docs.example.test','port':443}]},
                         'reason':'Synthetic pending request retained across container updates.'}
                pending_request=json.loads(subprocess.check_output(['podman','exec','-i',workspace,'sandbox-request','submit','--stdin'],
                                          input=json.dumps(payload),text=True))['id']
                instance=request_access.enrollment(config,state)['instance']
            def verify_previous_requests(stopped=False):
                if older_helper:
                    enrolled=request_access.enrollment(saved(),state)
                    assert enrolled['instance']==instance and sorted(enrolled['capabilities'])==sorted(older_capabilities),enrollment_details(enrolled)
                    if stopped:
                        info=sandbox.inspect(saved(),workspace)
                        arguments=['podman','run','--rm','--pull=never','--network=none','--http-proxy=false',
                            '--cap-drop=ALL','--security-opt=no-new-privileges','--userns=keep-id:uid=1000,gid=1000','--user=1000:1000',
                            '-v',request_access.names(saved(),state.parent)[1]+':/run/settings-requests:ro,z',
                            '-v',str(request_access.runtime(state,saved()))+':/opt/pi-security/config:ro,z',
                            '--entrypoint=/usr/bin/python3',info['Image'],'-I','/opt/cli-tools/request_client.py','schema']
                    else:
                        arguments=['podman','exec',workspace,'sandbox-request','schema']
                    schema=json.loads(sandbox.run(arguments,capture=True).stdout)
                    assert sorted(schema['capabilities'])==sorted(older_capabilities),schema
                    current=settings_requests.Requests(operations.Service(state.parent)).show(config['name'])
                    assert current['id']==pending_request and current['state']=='pending',current
                elif previous_image:
                    assert not (request_access.runtime(state,saved())/'settings-request.json').exists()
                    value=request_access.enrollment(saved(),state)
                    if value:
                        assert value.get('disabled') and not value['committed'],enrollment_details(value)
                        from settings_requests_receiver import CLIENT
                        probe={'version':1,'token':value['token'],'action':'status','body':{}}
                        result=json.loads(sandbox.run(['podman','run','--rm','--network=none','--http-proxy=false',
                            '--userns=keep-id:uid=1000,gid=1000','--user=1000:1000',
                            '-v',request_access.names(saved(),state.parent)[1]+':/socket:ro,z',
                            '--entrypoint=python3',fresh_image,'-c',CLIENT,json.dumps(probe)],capture=True).stdout)
                        assert not result['ok'],result
            if previous_image:
                # A released snapshot has a real common-input change as well
                # as image changes. Apply its honest plan, without simulating
                # gateway-only releases or hiding the workspace role.
                original_apply=profile_replacement.apply
                def fail_released_after_registration(*arguments,**keywords):
                    original_apply(*arguments,**keywords)
                    value=request_access.enrollment(saved(),state)
                    assert value and 'install_system_packages' in value['capabilities'],enrollment_details(value)
                    raise ValueError('fixture released post-registration failure')
                reviewed=container_updates.plan(saved(),state)
                assert reviewed['workspace'] and 'gateway' not in reviewed['roles'],reviewed
                with patch.object(profile_replacement,'apply',side_effect=fail_released_after_registration), \
                        (patch.object(request_access,'disable',side_effect=OSError('fixture receiver disable acknowledgment lost'))
                         if not older_helper else nullcontext()):
                    try:
                        container_update_apply.apply(saved(),state,reviewed)
                    except ValueError as error:
                        assert 'fixture released post-registration failure' in str(error),error
                    else:
                        raise AssertionError('Released-image update ignored its post-registration failure')
                assert sandbox.inspect(saved(),workspace)['Id']==workspace_id
                assert sandbox.inspect(saved(),gateway)['Id']==gateway_id
                if not older_helper:
                    assert (state/'profile-preparation/record.json').exists()
                    value=request_access.enrollment(saved(),state)
                    assert not value['committed'] and not value.get('disabled'),enrollment_details(value)
                    profile_replacement.recover_preparation(saved(),state)
                    assert not (state/'profile-preparation').exists()
                verify_editor(); verify_previous_requests()
                browser_editor.stop(state)
                sandbox.down(saved())
                with patch.object(profile_replacement,'apply',side_effect=fail_released_after_registration):
                    try:
                        container_update_apply.apply(saved(),state,container_updates.plan(saved(),state))
                    except ValueError as error:
                        assert 'fixture released post-registration failure' in str(error),error
                    else:
                        raise AssertionError('Stopped released-image update ignored its post-registration failure')
                assert not sandbox.inspect(saved(),workspace)['State']['Running']
                assert sandbox.inspect(saved(),workspace)['Id']==workspace_id
                verify_previous_requests(stopped=True)
                container_update_apply.apply(saved(),state,container_updates.plan(saved(),state))
                assert not sandbox.inspect(saved(),workspace)['State']['Running']
                assert sandbox.inspect(saved(),gateway)['Id']==gateway_id
                sandbox.up(saved(),state)
                browser_editor.open_browser_editor(saved(),state,background=True,open_tab=False)
                verify_editor()
                schema=json.loads(sandbox.run(['podman','exec',workspace,'sandbox-request','schema'],capture=True).stdout)
                assert 'install_system_packages' in schema['capabilities'],schema
                print('PASS released-image migration: actual reviewed plan, running/stopped post-registration rollback, disabled candidate token, unchanged gateway, original editor and data, stopped apply and explicit restart.',flush=True)
                return
            def gateway_release(cfg, role):
                return old_recipes[role] if role == base_role else factory_recipe(cfg, role)
            # Two successive Factory releases: first the gateway, then the workspace.
            with patch.object(image_sources, 'recipe', gateway_release):
                apply('gateway', fault=patch.object(container_update_apply, '_verify',
                                                    side_effect=ValueError('fixture fault after readiness')))
                assert sandbox.inspect(config, gateway)['Id'] == gateway_id
                assert sandbox.inspect(config, workspace)['Id'] == workspace_id
                assert sandbox.inspect(config, workspace)['State']['StartedAt'] == original_start
                verify_editor()
                print('PASS gateway rollback retained both IDs and the authenticated editor', flush=True)
                apply('gateway')
                assert sandbox.inspect(saved(), gateway)['Id'] != gateway_id
                assert sandbox.inspect(saved(), workspace)['Id'] == workspace_id
                assert sandbox.inspect(saved(), workspace)['State']['StartedAt'] == original_start
                verify_editor()
                assert container_updates.plan(saved(), state)['status'] == 'current'
                print('PASS gateway update preserved workspace ID, data and authenticated editor', flush=True)
                receipt = state / 'container-updates/applied.json'
                for malformed in (False, True):
                    if malformed:
                        sandbox.write_json(receipt, [])
                    else:
                        receipt.unlink()
                    sandbox.up(saved(), state)
                    assert container_updates.plan(saved(), state)['status'] == 'current'
                    assert sandbox.inspect(saved(), workspace)['State']['StartedAt'] == original_start
                    verify_editor()
                print('PASS helper-only receipt repair preserves the running workspace and current helper version', flush=True)

            gateway_id = sandbox.inspect(saved(), gateway)['Id']
            resume = browser_editor.resume_connection
            def fail_once(cfg, directory, snapshot):
                if sandbox.inspect(cfg, workspace)['Id'] != workspace_id:
                    raise ValueError('fixture fault after readiness')
                return resume(cfg, directory, snapshot)

            # A later workspace failure must also undo helpers already cut over.
            receipt = state / 'container-updates/applied.json'
            older_gateway()
            gateway_id = sandbox.inspect(saved(), gateway)['Id']
            mixed = container_updates.plan(saved(), state)
            assert set(mixed['roles']) == {base_role, 'gateway'}, mixed
            with patch.object(browser_editor, 'resume_connection', side_effect=fail_once):
                try:
                    container_update_apply.apply(saved(), state, mixed)
                except ValueError as error:
                    assert 'fixture fault after readiness' in str(error), error
                else:
                    raise AssertionError('Mixed update ignored the workspace fault')
            assert sandbox.inspect(saved(), workspace)['Id'] == workspace_id
            assert sandbox.inspect(saved(), gateway)['Id'] == gateway_id
            verify_editor()
            assert set(container_updates.plan(saved(), state)['roles']) == {base_role, 'gateway'}
            print('PASS mixed rollback restored both original IDs, editor and pending update flags', flush=True)
            verify_previous_requests()
            with patch.object(image_sources, 'recipe', gateway_release):
                apply('gateway')
            gateway_id = sandbox.inspect(saved(), gateway)['Id']
            apply(base_role, fault=patch.object(browser_editor, 'resume_connection', side_effect=fail_once))
            assert sandbox.inspect(saved(), workspace)['Id'] == workspace_id
            assert sandbox.inspect(saved(), gateway)['Id'] == gateway_id
            verify_editor()
            print('PASS workspace rollback restored the previous ID and authenticated editor', flush=True)
            verify_previous_requests()
            apply(base_role)
            assert sandbox.inspect(saved(), workspace)['Id'] != workspace_id
            assert sandbox.inspect(saved(), gateway)['Id'] == gateway_id
            verify_editor()
            assert container_updates.plan(saved(), state)['status'] == 'current'
            print('PASS workspace update kept the gateway ID, data and authenticated editor', flush=True)
            if previous_request_source or previous_image:
                schema=json.loads(sandbox.run(['podman','exec',workspace,'sandbox-request','schema'],capture=True).stdout)
                assert 'install_system_packages' in schema['capabilities'],schema
                manager=settings_requests.Requests(operations.Service(state.parent))
                if pending_request:
                    current=manager.show(config['name'])
                    assert current['id']==pending_request and current['state']=='pending',current
                    assert request_access.enrollment(saved(),state)['instance']==instance
                    manager.reject(config['name'],pending_request)
                    print('PASS helper upgrade preserves the pending request, instance, data and authenticated editor while adding package requests.',flush=True)
                else:
                    print('PASS released workspace gains package requests through reviewed update; data and authenticated editor survive.',flush=True)

            workspace_id = sandbox.inspect(saved(), workspace)['Id']
            receipt = state / 'container-updates/applied.json'
            sandbox.write_json(receipt, [])
            sandbox.up(saved(), state)
            assert container_updates.plan(saved(), state)['status'] == 'current'
            assert sandbox.inspect(saved(), workspace)['Id'] == workspace_id
            verify_editor()
            print('PASS ordinary startup repaired the receipt with the workspace and editor connected', flush=True)

            older_gateway()
            gateway_id = sandbox.inspect(saved(), gateway)['Id']
            cli_dir = sandbox.ROOT.parent
            if image_sources.INDEX.read_bytes() != (sandbox.ROOT / 'images.lock.json').read_bytes():
                cli_dir = root / 'candidate-cli'
                shutil.copytree(sandbox.ROOT, cli_dir / 'ai_sandbox_factory', ignore=shutil.ignore_patterns('__pycache__'))
                shutil.copyfile(image_sources.INDEX, cli_dir / 'ai_sandbox_factory/images.lock.json')
            handoff = operation_locks.factory_child(config['name'])
            if not catalog.get(factory_recipe(config, 'gateway'), {}).get(platform):
                # A local-mode child must use the same private mutable build tag
                # as the in-process stages, while invoking the real Podman engine.
                tools = root / 'bin'
                tools.mkdir()
                wrapper = tools / 'podman'
                podman = shutil.which('podman')
                alias = stage('localhost/pi-sandbox-factory-proxy:1')
                wrapper.write_text('#!' + sys.executable + '\nimport os, sys\n'
                                   + f'engine = {podman!r}\n'
                                   + f'args = [{alias!r} if arg == "localhost/pi-sandbox-factory-proxy:1" else arg for arg in sys.argv[1:]]\n'
                                   + 'os.execv(engine, [engine, *args])\n')
                wrapper.chmod(0o755)
                handoff['env']['PATH'] = str(tools) + os.pathsep + handoff['env']['PATH']
            command = [sys.executable, '-m', 'ai_sandbox_factory', '--state-dir', str(state.parent),
                       'update-containers', config['name']]
            def cli(*args):
                result = subprocess.run([*command, *args, '--json'], cwd=cli_dir, **handoff,
                                        text=True, capture_output=True)
                assert result.returncode == 0, result.stderr + result.stdout
                return json.loads(result.stdout)
            plan = cli('--preview')
            assert plan['roles'] == ['gateway'] and plan['status'] == 'available', plan
            assert cli('--revision', plan['revision'])['status'] == 'complete'
            assert cli('--preview')['status'] == 'current'
            assert sandbox.inspect(saved(), gateway)['Id'] != gateway_id
            assert sandbox.inspect(saved(), workspace)['Id'] == workspace_id
            verify_editor()
            print('PASS CLI preview and supervised update replaced only the gateway and cleared the update', flush=True)


            # Kill a real worker after helper cutover. A later recovery has only
            # the on-disk journal, not the worker's in-memory context.
            older_gateway()
            before_crash = {name: sandbox.inspect(saved(), name) for name in (workspace, gateway)}
            crash_program = """import json, os, signal, sys
from pathlib import Path
from ai_sandbox_factory import container_update_apply as apply, container_updates, operation_locks
state = Path(sys.argv[1])
config = json.loads((state / 'config.json').read_text())
def crash(*args):
    os.kill(os.getpid(), signal.SIGKILL)
apply._verify = crash
with operation_locks.sandbox(config['name'], 'test interrupted container update'):
    apply.apply(config, state, container_updates.plan(config, state))
"""
            crashed = subprocess.run([sys.executable, '-c', crash_program, str(state)], cwd=cli_dir,
                                     **handoff, capture_output=True, text=True)
            assert crashed.returncode == -signal.SIGKILL, crashed.stdout + crashed.stderr
            assert (state / 'profile-preparation/record.json').is_file()
            profile_replacement.recover_preparation(saved(), state)
            for container_name, info in before_crash.items():
                assert sandbox.inspect(saved(), container_name)['Id'] == info['Id'], container_name
            assert sandbox.inspect(saved(), workspace)['State']['StartedAt'] == before_crash[workspace]['State']['StartedAt']
            verify_editor()
            assert container_updates.plan(saved(), state)['roles'] == ['gateway']
            recovered = cli('--preview')
            assert cli('--revision', recovered['revision'])['status'] == 'complete'
            print('PASS interrupted helper update recovers exact IDs and editor without restarting the workspace', flush=True)

            # Reopen the fixture's original versions, then exercise the same
            # mixed-role update while its editor and both containers are stopped.
            browser_editor.stop(state)
            sandbox.down(saved(), remove=True)
            sandbox.write_json(state / 'config.json', config)
            sandbox.up(config, state)
            sandbox.down(config)
            stopped = {name: sandbox.inspect(config, name) for name in (workspace, gateway)}
            assert all(not info['State']['Running'] for info in stopped.values())
            if older_helper:
                # The first request was rejected after the successful update.
                # Retain a fresh one while testing the stopped rollback.
                enrolled=request_access.enrollment(config,state)
                token=enrolled['token']
                from settings_requests_receiver import CLIENT
                value={'version':1,'token':token,'action':'submit','body':payload}
                pending_request=json.loads(sandbox.run(['podman','run','--rm','--network=none','--http-proxy=false',
                    '--userns=keep-id:uid=1000,gid=1000','--user=1000:1000',
                    '-v',request_access.names(config,state.parent)[1]+':/socket:ro,z',
                    '--entrypoint=python3',stopped[workspace]['Image'],'-c',CLIENT,json.dumps(value)],capture=True).stdout)['result']['id']
            reviewed = container_updates.plan(config, state)
            assert reviewed['status'] == 'available' and set(reviewed['roles']) == {base_role, 'gateway'}, reviewed

            with patch.object(container_update_apply, '_verify', side_effect=ValueError('fixture stopped readiness fault')):
                try:
                    container_update_apply.apply(config, state, reviewed)
                except ValueError as error:
                    assert 'fixture stopped readiness fault' in str(error), error
                else:
                    raise AssertionError('Stopped update ignored the readiness fault')
            for container_name, previous in stopped.items():
                after = sandbox.inspect(saved(), container_name)
                assert after['Id'] == previous['Id'] and not after['State']['Running'], container_name
            assert browser_editor.runtime(state) is None
            assert set(container_updates.plan(saved(), state)['roles']) == {base_role, 'gateway'}
            print('PASS stopped rollback preserves exact original IDs, stopped state and pending updates', flush=True)
            verify_previous_requests(stopped=True)
            original_apply=profile_replacement.apply
            def fail_after_registration(*arguments,**keywords):
                result=original_apply(*arguments,**keywords)
                value=request_access.enrollment(saved(),state)
                assert value and 'install_system_packages' in value['capabilities'],enrollment_details(value)
                raise ValueError('fixture failure after request registration')
            with patch.object(profile_replacement,'apply',side_effect=fail_after_registration):
                try:
                    container_update_apply.apply(saved(),state,container_updates.plan(saved(),state))
                except ValueError as error:
                    assert 'fixture failure after request registration' in str(error),error
                else:
                    raise AssertionError('Stopped update ignored the post-registration failure')
            assert all(not sandbox.inspect(saved(),name)['State']['Running'] for name in (workspace,gateway))
            verify_previous_requests(stopped=True)
            print('PASS stopped post-registration rollback restores the previous request capabilities without starting the workspace.',flush=True)
            container_update_apply.apply(saved(), state, container_updates.plan(saved(), state))
            for container_name, previous in stopped.items():
                after = sandbox.inspect(saved(), container_name)
                assert after['Id'] != previous['Id'] and not after['State']['Running'], container_name
            assert browser_editor.runtime(state) is None
            assert container_updates.plan(saved(), state)['status'] == 'current'
            print('PASS mixed update kept the workspace, gateway and editor stopped', flush=True)
        finally:
            browser_editor.stop(state)
            if (state / 'config.json').exists():
                sandbox.delete(saved(), state)
            for tag in tags:
                found = subprocess.run(['podman', 'image', 'exists', tag])
                if found.returncode == 0:
                    subprocess.run(['podman', 'rmi', '--no-prune', tag], check=True)
                else:
                    assert found.returncode == 1, found.returncode


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', help='Workspace image from the successful fresh startup check')
    parser.add_argument('--candidate-index', type=Path, help='Exact tested image catalog for this run')
    previous=parser.add_mutually_exclusive_group()
    previous.add_argument('--previous-request-source',type=Path,help='Actual older CLI helper source to test a two-intent workspace update')
    previous.add_argument('--previous-image',help='Published previous workspace image without request support')
    parser.add_argument('--previous-common',type=Path,help='Previous release common snapshot for the published-image upgrade fixture')
    args = parser.parse_args()
    if args.candidate_index:
        image_sources.INDEX = args.candidate_index.resolve()
    with tempfile.TemporaryDirectory(prefix='factory-reviewed-updates-') as temporary:
        root = Path(temporary)
        (root / 'context').mkdir()
        check(root, args.image,previous_request_source=args.previous_request_source,previous_image=args.previous_image,previous_common=args.previous_common)
