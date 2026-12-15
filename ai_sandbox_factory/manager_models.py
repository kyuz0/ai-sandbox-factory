"""Reviewed model choices through the existing Pi connection owners."""
from contextlib import ExitStack
import secrets
import sys
import time

from . import hosted_models, manager_jobs, manager_lifecycle, operation_locks, primary_workspace, provider_credentials, settings_plan
from .manager_store import identifier, sandbox_instance
from .sandbox_options import options

CHOICE_FIELDS = frozenset(('source', 'provider', 'model', 'deployment', 'profile_id'))
MODEL_FIELDS = ('id', 'provider', 'name', 'api', 'contextWindow', 'maxTokens', 'reasoning', 'input')
ACTIONS = {'select': 'Select default chat model', 'approval': 'Select approval model',
           'refresh': 'Refresh model catalogue', 'test': 'Test hosted model', 'configure': 'Configure custom adapter'}


def sources(config):
    if not primary_workspace.uses_inference(primary_workspace.agent(config)):
        raise ValueError('Factory model selection applies to Pi sandboxes. Use the selected coding agent’s model controls for this sandbox.')
    result = []
    if config.get('local_model_ports'):
        result.append({'id': 'local', 'kind': 'local', 'provider': '', 'label': 'Host-local servers',
                       'ports': config['local_model_ports']})
    for name, value in config.get('hosted_connections', {}).items():
        if name in hosted_models.PROVIDERS:
            try:
                public = hosted_models.connection({'provider': name, **{key: value[key] for key in ('endpoint', 'region', 'method') if key in value}})
            except ValueError as error:
                raise ValueError(f'Cannot describe the saved {hosted_models.PROVIDERS[name]} connection: {error}. Correct that connection in Model Providers.') from error
            result.append({'id': 'hosted:' + name, 'kind': 'hosted', 'provider': name, 'label': hosted_models.PROVIDERS[name],
                           **public})
    for row in config.get('model_providers', []):
        name = row['name']
        if name != 'local' and provider_credentials.scope(name, row.get('manifest', {}).get('inference')):
            result.append({'id': 'plugin:' + name, 'kind': 'plugin', 'provider': name,
                           'label': row.get('manifest', {}).get('name') or name})
        elif name != 'local' and not row.get('manifest', {}).get('inference'):
            result.append({'id': 'plugin:' + name, 'kind': 'adapter', 'provider': name,
                           'label': row.get('manifest', {}).get('name') or name})
    return result


def source_choice(config, key):
    if key == 'approval':
        sources(config)
        return {'id': 'approval', 'kind': 'approval', 'provider': '', 'label': 'Approval reviewer'}
    selected = next((row for row in sources(config) if row['id'] == key), None)
    if selected is None:
        raise ValueError(f'Model source {key!r} is not configured for this sandbox. Refresh its connections or open Model Providers to configure it.')
    return selected


def metadata(application, name):
    with application.sandbox(name) as (state, instance, config):
        available = sources(config)
        namespace = '@models:' + name
        return {'name': name, 'instance': instance, 'sources': available,
                'approval_model': options(config.get('options'))['approval_model'],
                'drafts': [{key: row[key] for key in ('id', 'revision', 'updated', 'instance')}
                           for row in application.store.list('drafts') if row['name'] == namespace]}


def catalogue_owner(service, name, source, *, refresh=False):
    if source['kind'] == 'local':
        return service.local_models(name, refresh=refresh)
    if source['kind'] == 'plugin':
        return service.plugin_model(name, 'catalogue', provider=source['provider'], refresh=refresh)
    if source['kind'] == 'hosted':
        return service.hosted_request(name, 'catalogue', provider=source['provider'], **({'refresh': True} if refresh else {}))
    if source['kind'] == 'approval':
        return {'models': service.approval_models(name)}
    raise ValueError('This custom adapter manages its own Pi model configuration. Review Configure custom adapter, then reload Pi or FrostPi to choose its models.')


def projected_catalogue(result, source):
    rows = []
    for model in result.get('models', []):
        row = {key: model[key] for key in MODEL_FIELDS if key in model}
        row.setdefault('provider', source['provider'])
        if not isinstance(row.get('id'), str) or not row['id'] or not isinstance(row.get('provider'), str) or not row['provider']:
            raise ValueError('The model catalogue returned an entry without a model and provider ID. Refresh that source and inspect its diagnostic before selecting a model.')
        rows.append(row)
    return {'models': rows, **({'warning': manager_lifecycle.diagnostic(result['warning'])} if result.get('warning') else {})}


def catalogue(application, name, body):
    if set(body) != {'instance', 'source'} or not isinstance(body['source'], str):
        raise ValueError('Read a model catalogue using the current sandbox instance and a listed source.')
    identifier(body['instance'])
    with application.sandbox(name, body['instance']) as (_, _, config):
        source = source_choice(config, body['source'])
        result = projected_catalogue(catalogue_owner(application.service, name, source), source)
        return {**result, 'source': source['id']}


def safe_values(values):
    if not isinstance(values, dict) or set(values) - CHOICE_FIELDS or any(not isinstance(value, str) for value in values.values()):
        raise ValueError('Model choice drafts contain only source, provider, model, deployment and profile ID text. Credentials and inference-test flags are not accepted.')
    return dict(values)


def save_draft(application, name, body):
    if set(body) != {'id', 'instance', 'revision', 'values'}:
        raise ValueError('Save the model choice using its draft ID, sandbox instance, saved revision and displayed values.')
    values = safe_values(body['values'])
    application.draft_target(name, body['instance'])
    # Draft storage has no runtime effects. Catalogue reads and native operations
    # must not block saving typed input. A later replacement leaves this draft
    # bound to its original generation; review rechecks under lifecycle ownership.
    return application.store.save_draft(body['id'], name='@models:' + name, instance=body['instance'],
        revision=body['revision'], sections=[{'section': 'model-choice', 'values': values}])


def validate_choice(application, name, config, values, action):
    values = safe_values(values)
    source = source_choice(config, values.get('source'))
    if action == 'configure':
        if source['kind'] != 'adapter' or any(values.get(key) for key in CHOICE_FIELDS - {'source'}):
            raise ValueError('Configure custom adapter accepts only an enabled custom adapter source, without a model selection or credentials.')
        return source, None
    if source['kind'] == 'adapter':
        raise ValueError('This custom adapter supports Configure custom adapter. Choose its models inside Pi or FrostPi after reloading the session.')
    if action == 'test' and source['kind'] != 'hosted':
        raise ValueError('The hosted-model test applies to a configured hosted connection. Choose one of this sandbox’s hosted providers; no inference request was sent.')
    if action == 'refresh':
        if source['kind'] == 'approval' or any(values.get(key) for key in CHOICE_FIELDS - {'source'}):
            raise ValueError('Refresh the selected chat-model source without a model selection or provider-specific changes.')
        return source, None
    if action == 'approval' and values.get('model') == 'current' and source['kind'] == 'approval':
        if any(values.get(key) for key in ('provider', 'deployment', 'profile_id')):
            raise ValueError('Use current chat model without a separate provider, deployment or inference profile.')
        return source, {'provider': '', 'id': 'current', 'name': 'Use current chat model'}
    if (source['kind'] == 'approval') != (action == 'approval'):
        raise ValueError('Choose an approval model from the reviewer catalogue, or a chat model from a configured connection.')
    if source['kind'] in ('hosted', 'plugin') and values.get('provider') != source['provider']:
        raise ValueError('Choose a model from the selected connection; its provider cannot be replaced by another provider ID.')
    model = next((row for row in projected_catalogue(catalogue_owner(application.service, name, source), source)['models']
                  if row['id'] == values.get('model') and row['provider'] == values.get('provider')), None)
    if model is None:
        raise ValueError('The selected model is no longer in this source’s catalogue. Refresh the list and review a current choice.')
    azure = source['kind'] == 'hosted' and source['provider'] == 'azure'
    bedrock = source['kind'] == 'hosted' and source['provider'] == 'amazon-bedrock'
    if values.get('deployment') and not azure or values.get('profile_id') and not bedrock:
        raise ValueError('Deployment names apply only to Azure; inference profile IDs apply only to AWS Bedrock. Clear those fields for this source.')
    if azure and not values.get('deployment'):
        raise ValueError('Enter the Azure deployment name for the selected model before reviewing it.')
    return source, model


def preview(application, name, body, session):
    if (set(body) != {'instance', 'draft', 'revision', 'action'} or not isinstance(body['action'], str)
            or body['action'] not in ACTIONS or type(body['revision']) is not int or body['revision'] < 1):
        raise ValueError('Review a saved model choice for select, approval, refresh, configure or an explicit hosted-model test; extra operation flags are not accepted.')
    identifier(body['instance'])
    with application.sandbox(name, body['instance']) as (state, instance, config):
        manager_lifecycle.check_recovery(state)
        row = application.store.get('drafts', identifier(body['draft']))
        if not row or row['name'] != '@models:' + name or row['instance'] != instance or row['revision'] != body['revision']:
            raise ValueError('This model draft changed or belongs to another sandbox instance. Resume its current saved revision; the previous edits are kept.')
        sections = row.get('sections')
        if not isinstance(sections, list) or len(sections) != 1 or not isinstance(sections[0], dict) or sections[0].get('section') != 'model-choice' or 'values' not in sections[0]:
            raise ValueError(f'Saved model draft {row["id"]} does not contain one model-choice form. Its contents are kept; open another draft or save the current choice separately.')
        values = safe_values(sections[0]['values'])
        if body['action'] in ('refresh', 'configure'):
            values = {'source': values.get('source', '')}
        else:
            selected = source_choice(config, values.get('source'))
            # Keep other sources' typed values in the draft, while reviewing
            # only the routing fields used by this selected connection.
            if selected['kind'] != 'hosted' or selected['provider'] != 'azure':
                values['deployment'] = ''
            if selected['kind'] != 'hosted' or selected['provider'] != 'amazon-bedrock':
                values['profile_id'] = ''
        source, model = validate_choice(application, name, config, values, body['action'])
        expected = application.service.current_model(name) if body['action'] == 'select' else None
        key = secrets.token_hex(16)
        plan = {'action': body['action'], 'source': source, 'values': values, 'model': model,
                'expected_selection': expected, 'title': ACTIONS[body['action']],
                'completion': 'The model choice was saved. Existing chats keep their current model; project overrides remain in effect.' if body['action'] == 'select' else
                'The approval model was saved.' if body['action'] == 'approval' else
                'The hosted model responded to the test. Your default model and saved drafts were kept.' if body['action'] == 'test' else
                'The custom adapter reported ready. Reload Pi or FrostPi to choose its models; saved chats and drafts are kept.' if body['action'] == 'configure' else 'The selected model catalogue was refreshed.'}
        saved = {'id': key, 'kind': 'models', 'root': application.store.identity, 'name': name,
                 'instance': instance, 'revision': settings_plan.revision(state), 'plan': plan,
                 'session': manager_jobs.session_identity(session), 'operation_digest': manager_jobs.digest(plan),
                 'created': time.time()}
        application.store.put('reviews', key, saved)
        before = (expected['provider'] + '/' + expected['model']).strip('/') if expected else options(config.get('options'))['approval_model'] if body['action'] == 'approval' else 'No test request sent' if body['action'] == 'test' else 'Applied adapter and settings' if body['action'] == 'configure' else 'Saved catalogue'
        after = ((values.get('provider', '') + '/' + values.get('model', '')).strip('/') if model else
                 'Run the applied adapter’s refresh operation' if body['action'] == 'configure' else 'Fetch current catalogue')
        return {'id': key, 'instance': instance, 'name': name, 'title': plan['title'], 'action': plan['action'], 'source': source['label'],
                'before': before or 'Not selected', 'after': after, 'model': model,
                'deployment': values.get('deployment', ''), 'profile_id': values.get('profile_id', ''),
                'notes': (['Tests this hosted model with “Reply with OK.”, requesting at most 64 output tokens and a 45-second response deadline.',
                           'The provider may charge for this request. Your chats, default model and saved drafts are kept.',
                           'The provider client may retry transient errors. Factory keeps an uncertain job and does not submit another test automatically.']
                          if plan['action'] == 'test' else
                          ['Runs this sandbox’s applied adapter with its saved settings. It can contact its configured service and update Pi’s model configuration.',
                           'The running sandbox, saved chats and drafts are kept. Reload Pi or FrostPi after setup to select its models.',
                           'A failed or interrupted adapter may have changed model files. Inspect its diagnostic before another attempt; setup is not repeated automatically.']
                          if plan['action'] == 'configure' else
                          ['No inference request is sent.', 'The existing sandbox and your saved drafts are kept.',
                           'The chat default applies to new conversations unless the project overrides it.'])}


def check_review(application, saved, job=None):
    if saved.get('root') != application.store.identity or saved['plan'].get('action') not in ACTIONS:
        raise ValueError('The model review does not match this Factory root or a supported operation. Review the current model choices again.')
    state = application.state(saved['name'])
    if sandbox_instance(state) != saved['instance'] or manager_jobs.digest(saved['plan']) != saved['operation_digest']:
        raise ValueError('The reviewed model operation or sandbox instance changed. Review the current model choices; no selection was applied.')
    if job and any(job[field] != saved[field] for field in ('name', 'instance', 'revision', 'operation_digest')):
        raise ValueError('The model worker does not match its admitted operation. Its previous review was not applied.')
    settings_plan.check(state, saved['revision'])
    manager_lifecycle.check_recovery(state)
    config = application.service.config(saved['name'])
    plan = saved['plan']
    source, model = validate_choice(application, saved['name'], config, plan['values'], plan['action'])
    if source != plan['source'] or model != plan['model']:
        raise ValueError('The model source or selected model metadata changed after review. Review the current catalogue before applying.')
    return plan


def apply(application, name, body, session):
    if set(body) != {'review', 'invocation', 'instance'}:
        raise ValueError('Apply the exact reviewed model operation, invocation and sandbox instance; extra flags are not accepted.')
    for item in body.values():
        identifier(item)
    fingerprint = manager_jobs.digest({'name': name, **body})
    previous = manager_jobs.existing(application.store, body['review'], body['invocation'], fingerprint)
    if previous:
        recorded = application.store.get('jobs', previous['id'])
        if recorded.get('kind') != 'models' or recorded.get('root') != application.store.identity:
            raise ValueError('This invocation belongs to another operation or Factory root. Open its original job; no model operation was repeated.')
        return manager_lifecycle.public(application.store, recorded)
    with ExitStack() as ownership:
        with manager_jobs.review_validation(application.store, body['review'], body['invocation'], fingerprint):
            ownership.enter_context(application.sandbox(name, body['instance']))
            fd = ownership.enter_context(manager_lifecycle.claim(application.store, body['review']))
            saved = application.store.get('reviews', body['review'])
            if not saved or saved.get('kind') != 'models' or saved['root'] != application.store.identity or saved['name'] != name or saved['session'] != manager_jobs.session_identity(session):
                raise ValueError('This model review belongs to another session or sandbox. Review its saved choice again.')
            check_review(application, saved)
        job, created = manager_jobs.admit(application.store, saved['id'], body['invocation'], fingerprint, saved)
        if created:
            manager_lifecycle.launch(application.store, job, fd)
        return manager_lifecycle.public(application.store, application.store.get('jobs', job['id']))


def execute(root, key, fd):
    from .manager_application import Application
    application = Application(root)
    store = application.store
    try:
        job = store.get('jobs', identifier(key))
        if not job or job.get('kind') != 'models' or job['root'] != store.identity:
            raise ValueError('The model worker has no matching root admission. No model operation was started.')
        with manager_lifecycle.claim(store, key, fd), ExitStack() as ownership:
            confirmed = False
            started = False
            refresh_warning = False
            owner_returned = False
            phase = 'Validate reviewed model operation'
            steps = [{'id': 'models', 'label': job['title'], 'status': 'running'}]
            try:
                ownership.enter_context(operation_locks.sandbox(job['name'], 'apply model choices for'))
                saved = store.get('reviews', job['review'])
                if not saved or saved.get('kind') != 'models' or job['status'] != 'admitted':
                    raise ValueError('The model review or admission is no longer available. No selection was applied.')
                plan = check_review(application, saved, job)
                manager_jobs.publish(store, key, {'status': 'running', 'steps': steps})
                values, source, service = plan['values'], plan['source'], application.service
                phase = 'Apply reviewed model operation'
                started = True
                if plan['action'] == 'configure':
                    service.configure_adapter(job['name'], source['provider'],
                                              lambda line: print(manager_lifecycle.diagnostic(line), flush=True))
                elif plan['action'] == 'refresh':
                    result = catalogue_owner(service, job['name'], source, refresh=True)
                    if result.get('warning'):
                        refresh_warning = True
                        raise ValueError('The catalogue refresh did not complete: ' + result['warning'] + ' The saved catalogue is kept.')
                elif plan['action'] == 'approval':
                    service.save_approval_model(job['name'], 'current' if values['model'] == 'current' else values['provider'] + '/' + values['model'],
                                                lambda line: print(manager_lifecycle.diagnostic(line), flush=True))
                elif plan['action'] == 'test':
                    result = service.hosted_test(job['name'], values['provider'], values['model'],
                                                 deployment=values.get('deployment', ''), profile_id=values.get('profile_id', ''))
                    if not isinstance(result, dict) or result.get('ok') is not True:
                        detail = manager_lifecycle.diagnostic(str(result.get('error'))) if isinstance(result, dict) and result.get('error') else 'The helper returned no successful-response confirmation.'
                        raise ValueError('The hosted model owner did not confirm a successful response: ' + detail + ' Check this provider’s connection before sending another test; the request may have reached it.')
                elif source['kind'] == 'local':
                    service.local_select(job['name'], values['provider'], values['model'], expected_selection=plan['expected_selection'])
                elif source['kind'] == 'plugin':
                    service.plugin_model(job['name'], 'select', provider=values['provider'], model=values['model'], expected_selection=plan['expected_selection'])
                else:
                    service.hosted_select(job['name'], values['provider'], values['model'], deployment=values.get('deployment', ''),
                                          profile_id=values.get('profile_id', ''), expected_selection=plan['expected_selection'])
                owner_returned = True
                phase = 'Verify saved model choice'
                if plan['action'] == 'select':
                    expected = {'provider': values['provider'], 'model': values.get('profile_id') or values['model']}
                    if service.current_model(job['name']) != expected:
                        raise ValueError('The model owner returned, but the saved default does not match the reviewed choice. Inspect Model Providers before retrying; the current files are kept.')
                elif plan['action'] == 'approval':
                    expected = 'current' if values['model'] == 'current' else values['provider'] + '/' + values['model']
                    if options(service.config(job['name']).get('options'))['approval_model'] != expected:
                        raise ValueError('The model owner returned, but the saved reviewer does not match the reviewed choice. Inspect Approvals before retrying; the current settings are kept.')
                confirmed = True
                steps[0]['status'] = 'completed'
                phase = 'Record completed model operation'
                manager_jobs.publish(store, key, {'status': 'succeeded', 'steps': steps})
            except Exception as error:
                uncertain = started and not refresh_warning and not (isinstance(error, hosted_models.ModelSelectionRejected) and not owner_returned)
                steps[0]['status'] = 'completed' if confirmed else 'uncertain' if uncertain else 'failed'
                suffix = (' The provider may have received this test request. Its outcome is recorded as uncertain in Jobs; nothing is repeated automatically.'
                          if uncertain and saved['plan']['action'] == 'test' else
                          ' The model operation started; inspect its saved result before retrying. Nothing is repeated automatically.' if uncertain else ' No model operation was applied.')
                message = manager_lifecycle.diagnostic(f'{phase}: {error}' + suffix)
                try:
                    manager_jobs.publish(store, key, {'status': 'uncertain' if uncertain else 'failed', 'steps': steps, 'error': message})
                except Exception as recording:
                    raise ValueError(f'{message} Saving the terminal model-operation receipt also failed: {manager_lifecycle.diagnostic(str(recording))}. Inspect Jobs before retrying.') from error
                raise
    finally:
        application.close()


def main():
    try:
        root, key, fd = sys.argv[1:]
        if sys.stdin.read() != 'run\n':
            raise ValueError('The model worker did not receive its trusted startup handoff. No model operation was started.')
        execute(root, key, int(fd))
    except Exception as error:
        print(manager_lifecycle.diagnostic(str(error)), file=sys.stderr, flush=True)
        raise SystemExit(1) from None


if __name__ == '__main__':
    main()
