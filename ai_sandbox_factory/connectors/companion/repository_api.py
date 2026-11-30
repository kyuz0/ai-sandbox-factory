"""The finite project REST surface exposed by a repository connection.

Paths, queries and JSON fields use the hosting service's own API names. The
companion supplies the project prefix; callers cannot select another project.
"""
from dataclasses import dataclass
import json
import re
from urllib.parse import parse_qsl, urlencode, urlsplit


PAGES = ('page', 'per_page')


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    query: tuple = ()
    fields: tuple = ()
    required: tuple = ()
    issues: bool = False
    log: bool = False
    pr_comment: bool = False

    def matches(self, method, path):
        pattern = re.escape(self.path).replace(r'\{number\}', r'[1-9][0-9]*')
        # Commit IDs, including abbreviations, cannot introduce URL separators.
        pattern = pattern.replace(r'\{sha\}', r'[a-fA-F0-9]+')
        return method == self.method and re.fullmatch(pattern, path) is not None


GITHUB = (
    Route('GET', ''),
    Route('GET', 'pulls', PAGES + ('state', 'head', 'base', 'sort', 'direction')),
    Route('GET', 'pulls/{number}'),
    Route('GET', 'pulls/{number}/commits', PAGES),
    Route('GET', 'pulls/{number}/files', PAGES),
    Route('GET', 'pulls/{number}/reviews', PAGES),
    Route('POST', 'pulls', fields=('title', 'head', 'base', 'body', 'draft'), required=('title', 'head', 'base')),
    Route('PATCH', 'pulls/{number}', fields=('title', 'body', 'state', 'base')),
    Route('GET', 'issues/{number}/comments', PAGES),
    Route('POST', 'issues/{number}/comments', fields=('body',), required=('body',), pr_comment=True),
    Route('GET', 'actions/runs', PAGES + ('branch', 'event', 'status', 'head_sha')),
    Route('GET', 'actions/runs/{number}'),
    Route('GET', 'actions/runs/{number}/jobs', PAGES + ('filter',)),
    Route('GET', 'actions/jobs/{number}'),
    Route('GET', 'actions/jobs/{number}/logs', log=True),
    Route('GET', 'commits/{sha}/status', PAGES),
    Route('GET', 'commits/{sha}/check-runs', PAGES + ('status', 'filter', 'check_name')),
    Route('GET', 'issues', PAGES + ('state', 'labels', 'assignee', 'creator', 'sort', 'direction')),
    Route('GET', 'issues/{number}'),
    Route('GET', 'labels', PAGES),
    Route('POST', 'issues', fields=('title', 'body', 'labels', 'assignees'), required=('title',), issues=True),
    Route('PATCH', 'issues/{number}', fields=('title', 'body', 'state', 'state_reason', 'labels', 'assignees'), issues=True),
)

GITLAB = (
    Route('GET', ''),
    Route('GET', 'merge_requests', PAGES + ('state', 'scope', 'source_branch', 'target_branch', 'order_by', 'sort')),
    Route('GET', 'merge_requests/{number}'),
    Route('GET', 'merge_requests/{number}/commits', PAGES),
    Route('GET', 'merge_requests/{number}/diffs', PAGES),
    Route('GET', 'merge_requests/{number}/pipelines', PAGES),
    Route('GET', 'merge_requests/{number}/notes', PAGES + ('sort', 'order_by')),
    Route('POST', 'merge_requests', fields=('title', 'source_branch', 'target_branch', 'description'),
          required=('title', 'source_branch', 'target_branch')),
    Route('PUT', 'merge_requests/{number}', fields=('title', 'description', 'target_branch', 'state_event')),
    Route('POST', 'merge_requests/{number}/notes', fields=('body',), required=('body',)),
    Route('GET', 'pipelines', PAGES + ('ref', 'sha', 'status', 'source', 'order_by', 'sort')),
    Route('GET', 'pipelines/{number}'),
    Route('GET', 'pipelines/{number}/jobs', PAGES + ('include_retried',)),
    Route('GET', 'jobs/{number}'),
    Route('GET', 'jobs/{number}/trace', log=True),
    Route('GET', 'repository/commits/{sha}/statuses', PAGES + ('all', 'ref', 'stage', 'name')),
    Route('GET', 'issues', PAGES + ('state', 'labels', 'scope', 'order_by', 'sort')),
    Route('GET', 'issues/{number}'),
    Route('GET', 'issues/{number}/notes', PAGES + ('sort', 'order_by')),
    Route('GET', 'labels', PAGES + ('search',)),
    Route('POST', 'issues', fields=('title', 'description', 'labels', 'assignee_ids'), required=('title',), issues=True),
    Route('PUT', 'issues/{number}', fields=('title', 'description', 'labels', 'assignee_ids', 'state_event'), issues=True),
    Route('POST', 'issues/{number}/notes', fields=('body',), required=('body',), issues=True),
)

ROUTES = {'github': GITHUB, 'gitlab': GITLAB}


class Denied(ValueError):
    pass


def authorize(repository, method, target, data=None):
    """Return the matching route and canonical relative target, or deny it."""
    if not isinstance(target, str):
        raise Denied('The API request needs a provider-relative path.')
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.fragment:
        raise Denied('Use an API path inside this repository, not an absolute URL or fragment.')
    path = parsed.path.removeprefix('/')
    route = next((row for row in ROUTES[repository['forge']] if row.matches(method, path)), None)
    if route is None:
        raise Denied(f'This repository connection does not provide {method!r} {path!r}. '
                     'Use sandbox-repo help for its supported requests.')
    if method != 'GET' and repository['mode'] == 'read':
        raise Denied('This repository connection is Read only. Ask the user to select Contribute for review before changing it.')
    if route.issues and not repository['issues']:
        raise Denied('Create and update issues is off for this repository. Ask the user to enable it in SSH & Git.')
    pairs = parse_qsl(parsed.query, keep_blank_values=True, encoding='utf-8', errors='strict')
    if any(key not in route.query for key, _ in pairs):
        raise Denied('Unsupported query fields: ' + json.dumps(sorted({key for key, _ in pairs} - set(route.query))) + '.')
    if len({key for key, _ in pairs}) != len(pairs):
        raise Denied('Each query field takes one value. Use the hosting service’s comma-separated form where supported.')
    body = {} if data is None else data
    if not isinstance(body, dict):
        raise Denied('The API request body must be a JSON object.')
    if extra := body.keys() - set(route.fields):
        raise Denied('Unsupported JSON fields: ' + json.dumps(sorted(extra)) + '.')
    if missing := set(route.required) - body.keys():
        raise Denied('Missing JSON fields: ' + ', '.join(sorted(missing)) + '.')
    for field in set(body) - {'labels', 'assignees', 'assignee_ids', 'draft'}:
        if not isinstance(body[field], str):
            raise Denied(f'JSON field {field!r} must be text.')
    if 'draft' in body and type(body['draft']) is not bool:
        raise Denied('JSON field draft must be on or off.')
    if 'head' in body and ':' in body['head']:
        raise Denied('Use a source branch in this repository, not owner:branch or another repository.')
    if 'state' in body and body['state'] not in ('open', 'closed'):
        raise Denied('The state field accepts open or closed; merging is not an API operation of this connection.')
    if 'state_event' in body and body['state_event'] not in ('close', 'reopen'):
        raise Denied('The state_event field accepts close or reopen; merging is not an API operation of this connection.')
    query = urlencode(pairs)
    return route, path + ('?' + query if query else '')


def help_routes(repository):
    """Use the same operation table for client help and the full agent reference."""
    return [f'{row.method} /{row.path}' for row in ROUTES[repository['forge']]
            if (repository['mode'] != 'read' or row.method == 'GET') and
            (not row.issues or repository['issues'])]
