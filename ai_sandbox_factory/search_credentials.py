"""Private Web Search key input for a reviewed manager settings operation."""
import hmac

from . import manager_connections, web_access


def private(value):
    if not isinstance(value, dict) or set(value) - web_access.SERVICES.keys():
        raise ValueError('Enter Web Search API keys only for the displayed providers.')
    keys = {name: web_access.validate_key(name, key) for name, key in value.items()}
    if not all(keys.values()):
        raise ValueError('Enter a nonempty Web Search key, or select Remove saved API key.')
    try:
        for key in keys.values():
            key.encode('utf-8')
    except UnicodeError:
        raise ValueError('A Web Search key contains invalid Unicode. Reenter its literal value.') from None
    return keys


def record(application, saved, effective, entered):
    # prepare_search also emits empty values for removal, including when an
    # endpoint changes. Retain those actions without retaining key material.
    if {name: key for name, key in effective.items() if key} != entered:
        raise ValueError('A Web Search key needs its own included provider in the review.')
    if effective:
        saved['search_key_actions'] = {name: 'replace' if key else 'remove' for name, key in effective.items()}
        verifier = manager_connections.verifier(application, saved['id'])
        saved['search_commitment'] = manager_connections.commitment(verifier, saved['operation_digest'], effective)


def checked_keys(saved, entered, verifier):
    actions = saved.get('search_key_actions', {})
    replacements = {name for name, action in actions.items() if action == 'replace'}
    if replacements != entered.keys():
        raise ValueError('The entered Web Search keys do not match the reviewed providers. Review the current form again.')
    effective = {name: entered.get(name, '') for name in actions}
    if actions or 'search_commitment' in saved or verifier:
        if (not actions or len(verifier) != 32 or not hmac.compare_digest(
                manager_connections.commitment(verifier, saved['operation_digest'], effective), saved.get('search_commitment', ''))):
            raise ValueError('The Web Search key changed or Factory restarted after review. Reenter the key and review again.')
    return effective


def worker_keys(store, job_id, envelope):
    # Each worker calls this only after independently verifying its admitted
    # public plan. Nothing in the private stdin can select a review or job.
    job = store.get('jobs', job_id)
    saved = store.get('reviews', job['review']) if job else None
    if (not saved or saved.get('id') != job['review']
            or any(job[key] != saved.get(key) for key in ('root', 'instance', 'name', 'revision', 'operation_digest'))):
        raise ValueError('The Web Search worker has no matching admitted settings review.')
    if not isinstance(envelope, dict) or (bool(envelope) != bool(saved.get('search_commitment'))):
        raise ValueError('The Web Search worker received invalid private input.')
    try:
        verifier = bytes.fromhex(envelope.get('verifier', ''))
    except (ValueError, TypeError):
        raise ValueError('The Web Search worker received an invalid review verifier.') from None
    entered = private({name: key for name, key in envelope.items() if name != 'verifier'})
    return checked_keys(saved, entered, verifier)
