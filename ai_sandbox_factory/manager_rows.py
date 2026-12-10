"""Public connector row drafts; native connector owners validate final grants."""
import math
from urllib.parse import urlsplit

FIELDS = {'connector:ssh': frozenset(('hosts','repositories')), 'connector:aws': frozenset(('grants',))}


def supported(section, field):
    return (field.get('type') == 'rows' and field.get('key') in FIELDS.get(section, ())
            and bool(field.get('columns')))


def draft(section, field, value):
    if not supported(section,field) or not isinstance(value,list):
        raise ValueError(f'{field["label"]} must be a list of the displayed public fields.')
    columns={column['key']:column for column in field['columns']}
    result=[]
    for index,row in enumerate(value,1):
        title=f'{field["label"]} row {index}'
        if not isinstance(row,dict) or row.keys() - columns.keys():
            raise ValueError(f'{title} accepts only its displayed fields. Credentials and hidden host keys are never saved in drafts.')
        for key,item in row.items():
            kind=columns[key]['type']
            if kind == 'checkbox':
                valid = type(item) is bool
            elif kind == 'number':
                valid = isinstance(item,str) or type(item) in (int,float) and math.isfinite(item)
            else:
                valid = kind in ('text','select') and isinstance(item,str)
            if not valid or columns[key].get('secret') or columns[key].get('private'):
                raise ValueError(f'{title}: {columns[key]["label"]} needs a public {kind} value.')
        if section == 'connector:ssh' and field['key'] == 'repositories':
            try:
                raw=row.get('url','')
                url=urlsplit(raw)
                _ = url.port
            except ValueError:
                raise ValueError(f'{title}: correct the repository URL host or port before saving. Credentials belong in separate token setup.') from None
            if (url.username is not None or url.password is not None or url.query or url.fragment
                    or '@' in raw and (url.scheme != 'https' or not url.netloc)):
                raise ValueError(f'{title}: use an HTTPS project URL without sign-in details, query or fragment. Set up its token separately; this URL was not saved.')
        result.append(dict(row))
    return result
