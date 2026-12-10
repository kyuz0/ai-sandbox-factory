"""Shared host controls for the existing Pi advisor companion settings."""
import hashlib
import json
from . import primary_workspace, sandbox_advisors, settings_catalog

LABELS = {'codex':'Codex','claude':'Claude','agy':'Antigravity'}
FIELDS = {
    'providers': ('Enabled advisors','multi',[]),
    'claude_model': ('Preferred Claude model','text',''),
    'claude_effort': ('Claude thinking effort','select','medium'),
    'agy_model': ('Antigravity model restriction','text',''),
    'agy_quota_group': ('Antigravity quota group','text',''),
    'max_calls': ('Advisor calls per chat','text',''),
    'extra_hosts': ('Additional advisor destinations','textarea',''),
}


def revision(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()


def describe(config):
    if primary_workspace.agent(config) != 'pi':
        return None
    settings=sandbox_advisors.validate(config.get('advisors') or {})
    fields=[]
    for key,(label,kind,default) in FIELDS.items():
        value=settings.get(key,default)
        if key=='max_calls':
            value=str(value) if value is not None else ''
        field={'key':key,'label':label,'type':kind,'value':value}
        if key=='providers':
            field.update(choices=[(label,provider) for provider,label in LABELS.items()],
                         groups=[{'id':'advisor-providers','label':'Available advisors','values':list(LABELS)}],
                         help='The current default stays first while it remains enabled. New sign-ins are configured separately after Apply; no host sign-in is copied by this form.')
        elif key.startswith('claude_'):
            field['group']='claude-options'
            if key=='claude_effort':
                field['choices']=[(item.title(),item) for item in ('low','medium','high','xhigh','max')]
            else:
                field['help']='Optional model ID from /advisor status. This preference is kept for when Claude is enabled.'
        elif key.startswith('agy_'):
            field['group']='agy-options'
            field['help']='Optional value from /advisor status or Antigravity /usage. These preferences are kept for when Antigravity is enabled.'
        else:
            field['group']='advisor-limits'
            field['help']=('Leave empty for no call limit, or enter a positive whole number.' if key=='max_calls' else
                           'One hostname:port per line. All enabled advisors may use these destinations; the sandbox gateway rules are separate.')
        fields.append(field)
    return {'id':'advisors','label':'Advisor permissions','fields':fields,
            'settings_revision':revision(config.get('advisors') or {}),
            'description':'Choose which advisors Pi may consult. Sign-ins stay in a separate companion; changing these permissions restarts sandbox processes.',
            'groups':[{'id':'claude-options','label':'Claude model preferences','collapsed':True},
                      {'id':'agy-options','label':'Antigravity model preferences','collapsed':True},
                      {'id':'advisor-limits','label':'Usage and network','collapsed':True}],
            'help':'Apply first, then set up or check the selected advisor’s sign-in separately. Enabling an advisor does not establish that its account can authenticate.'}


def prepare(config,values):
    descriptor=describe(config)
    if descriptor is None:
        raise ValueError('Advisor permissions are available only for Pi sandboxes. Choose a Pi sandbox; no settings were changed.')
    if not isinstance(values,dict) or values.keys() - (FIELDS.keys() | {'settings_revision'}):
        raise ValueError('Advisor settings accept only the displayed providers, model preferences, call limit and destinations.')
    if values.get('settings_revision') != descriptor['settings_revision']:
        raise ValueError('Advisor permissions changed after this form was opened. Review their current values before applying; your draft is kept.')
    before=sandbox_advisors.validate(config.get('advisors') or {})
    target=dict(before)
    fields={field['key']:field for field in descriptor['fields']}
    for key,value in values.items():
        if key=='settings_revision':
            continue
        field=fields[key]
        if key=='providers':
            if not isinstance(value,list) or any(not isinstance(provider,str) or provider not in LABELS for provider in value) or len(set(value))!=len(value):
                raise ValueError('Select Codex, Claude or Antigravity once each in Enabled advisors.')
            value=[provider for provider in dict.fromkeys([*before['providers'],*LABELS]) if provider in value]
        elif not isinstance(value,str):
            raise ValueError(f'{field["label"]} must be text. Correct that field and review again.')
        elif key=='max_calls':
            try:
                value=int(value.strip()) if value.strip() else None
                if value is not None and value < 1:
                    raise ValueError('A call limit must be positive')
            except ValueError:
                raise ValueError(f'Advisor calls per chat {value!r} must be a positive whole number or empty for no limit.') from None
        elif key in ('claude_model','agy_model') and not sandbox_advisors.valid_model_id(value):
            raise ValueError(f'{field["label"]} {value!r}: {sandbox_advisors.MODEL_ID_HELP}')
        elif key=='claude_effort' and value not in dict((key,label) for label,key in field['choices']):
            raise ValueError(f'Claude thinking effort {value!r} must be low, medium, high, xhigh or max.')
        default=None if key=='max_calls' else FIELDS[key][2]
        if value != before.get(key,default):
            target[key]=value
    target=sandbox_advisors.validate(target)
    summary=[]
    for key,field in fields.items():
        old,new=before.get(key,None if key=='max_calls' else FIELDS[key][2]),target.get(key,None if key=='max_calls' else FIELDS[key][2])
        if old==new:
            continue
        if key=='providers':
            old=', '.join(LABELS[item] for item in old) or 'Off'
            new=', '.join(LABELS[item] for item in new) or 'Off'
        summary.append({'label':field['label'],'type':'textarea' if key=='extra_hosts' else 'text',
                        'before':('No limit' if old is None else str(old)) if key=='max_calls' else old,
                        'after':('No limit' if new is None else str(new)) if key=='max_calls' else new})
    return {'operation':'update','title':settings_catalog.ADVISORS_LABEL,'changes':{'advisors':target} if target!=before else {},'summary':summary}
