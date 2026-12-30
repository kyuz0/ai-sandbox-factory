"""Near-real-time external activity aggregation from owned gateways and companions."""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import suppress
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import signal
import subprocess
from urllib.parse import urlsplit

SOURCES = (
    'gateway',
    'profile-gateway',
    'advisor-gateway',
    'agent-gateway',
    'inference',
    'connector',
    'repository',
    'auth',
    'ssh',
    'aws',
    'request',
)
SOURCE_LABELS = {
    'gateway': 'Egress gateway',
    'profile-gateway': 'Profile gateway',
    'advisor-gateway': 'Advisor gateway',
    'agent-gateway': 'Agent gateway',
    'inference': 'Inference',
    'connector': 'HTTPS connector',
    'repository': 'Repository',
    'auth': 'Subscription auth',
    'ssh': 'SSH relay',
    'aws': 'AWS signer',
    'request': 'Settings request',
}
OUTCOMES = ('allowed', 'denied', 'error', 'info')

MAX_EVENTS = 2000
MAX_LINE_BYTES = 8192
MAX_SEEN_PER_CONTAINER = 256
INITIAL_TAIL = 100
HEARTBEAT_SECONDS = 15
DISCOVERY_SECONDS = 5
RESTART_SECONDS = 3

_RFC3339_PREFIX = re.compile(r'^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\s+(.*)$')
_SQUID_LINE = re.compile(
    r'^(?P<ts>\d+(?:\.\d+)?)\s+'
    r'(?P<duration>\d+)\s+'
    r'(?P<client>\S+)\s+'
    r'(?P<action>[A-Z0-9_]+)/(?P<status>\d+)\s+'
    r'(?P<bytes>\d+)\s+'
    r'(?P<method>[A-Z]+)\s+'
    r'(?P<url>\S+)\s+'
    r'(?P<user>\S+)\s+'
    r'(?P<hier>\S+)\s*'
    r'(?P<mime>\S*)'
)
_AUTH_WARN = re.compile(
    r'(?:WARNING|ERROR)[:\s]+(?:root:)?(?P<agent>Antigravity|Claude|Codex)\s+'
    r'upstream HTTP\s+(?P<status>\d+):\s+(?P<method>[A-Z]+)\s+(?P<target>\S+);\s+request\s+(?P<req>\S+)'
)
_AUTH_ERROR = re.compile(
    r'(?:ERROR)[:\s]+(?:root:)?(?P<agent>Antigravity|Claude|Codex)\s+'
    r'transport failure:\s+(?P<method>[A-Z]+)\s+(?P<target>\S+);\s+request\s+(?P<req>\S+):\s*(?P<detail>.*)'
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _diagnostic(text: str) -> str:
    try:
        from . import manager_lifecycle
        return manager_lifecycle.diagnostic(text)
    except ImportError:
        try:
            from . import cli_support
            text = cli_support.redact(text)
        except ImportError:
            pass
        text = re.sub(r'(?i)((?:proxy-)?authorization\s*[:=]\s*)(?:(?:bearer|basic)\s+)?[^\s,"\'}]+', r'\1[redacted]', text)
        return re.sub(r'(#pair=)[A-Za-z0-9_-]+', r'\1[redacted]', text)


def _safe_text(value: object, limit: int = 240) -> str:
    if value is None:
        return ''
    text = str(value).strip()
    if not text:
        return ''
    text = _diagnostic(text)
    if len(text) > limit:
        text = text[:limit - 1] + '…'
    return text


def _safe_destination(raw: str) -> str:
    """Strip query strings, fragments, and userinfo from destinations."""
    if not raw:
        return ''
    raw = raw.strip()
    if '://' in raw:
        try:
            parsed = urlsplit(raw)
        except ValueError:
            return _safe_text(raw.split('?', 1)[0].split('#', 1)[0], 200)
        host = parsed.hostname or ''
        if ':' in host and not host.startswith('['):
            host = f'[{host}]'
        netloc = f'{host}:{parsed.port}' if parsed.port else host
        path = parsed.path if parsed.path and parsed.path != '/' else ''
        return _safe_text(netloc + path, 200)
    # CONNECT host:port or host/path
    return _safe_text(raw.split('?', 1)[0].split('#', 1)[0], 200)


def _safe_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, (float, str)):
        try:
            parsed = int(float(value))
        except (ValueError, OverflowError):
            return None
        return parsed if parsed >= 0 else None
    return None


def _split_timestamp(line: str) -> tuple[str | None, str]:
    match = _RFC3339_PREFIX.match(line)
    if match:
        return match.group(1), match.group(2)
    return None, line


def _epoch_to_iso(value: object, fallback: str | None = None) -> str:
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
        except (OSError, OverflowError, ValueError):
            pass
    if isinstance(value, str) and value:
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
        except (OSError, OverflowError, ValueError):
            return value
    return fallback or _now_iso()


def _http_outcome(status: int | None, action: str = '') -> str:
    upper = action.upper()
    if 'DENIED' in upper or status == 403 or status == 407:
        return 'denied'
    if status is None:
        return 'info'
    if status == 0 or status >= 500 or upper.startswith('ERR_') or upper == 'NONE_ABORTED':
        return 'error'
    if status >= 400:
        return 'error'
    return 'allowed'


def _event(
    *,
    sandbox_name: str,
    agent: str,
    container: str,
    source: str,
    outcome: str,
    timestamp: str,
    method: str = '',
    destination: str = '',
    status: int | None = None,
    duration_ms: int | None = None,
    byte_count: int | None = None,
    request_id: str = '',
    detail: str = '',
    network_mode: str = '',
) -> dict:
    return {
        'time': timestamp,
        'sandbox': sandbox_name,
        'agent': agent,
        'container': container,
        'source': source,
        'outcome': outcome if outcome in OUTCOMES else 'info',
        'method': _safe_text(method, 16).upper(),
        'destination': _safe_destination(destination),
        'status': status,
        'duration_ms': duration_ms,
        'bytes': byte_count,
        'request_id': _safe_text(request_id, 64),
        'detail': _safe_text(detail, 240),
        'network_mode': network_mode,
    }


def classify_container(config: dict, root, container_name: str) -> str | None:
    """Map an owned container name to its external-activity source role."""
    from . import aws_access, inference, primary_agents, profile_services, repository_access, request_access, sandbox, sandbox_advisors, sandbox_ssh

    _, proxy, _, _ = sandbox.names(config)
    if container_name == proxy:
        return 'gateway'
    if profile_services.selected(config) and container_name == profile_services.prefix(config) + '-gateway':
        return 'profile-gateway'
    if container_name == inference.names(config)[0]:
        return 'inference'
    if container_name == sandbox_ssh.names(config)[0]:
        return 'ssh'
    if container_name == aws_access.worker_name(config):
        return 'aws'
    if container_name == repository_access.names(config)[0]:
        return 'repository'
    if root is not None:
        try:
            if container_name == request_access.names(config, root)[0]:
                return 'request'
        except (OSError, ValueError, KeyError):
            pass
    advisor_worker, advisor_proxy = sandbox_advisors.names(config)[:2]
    if container_name == advisor_proxy:
        return 'advisor-gateway'
    if container_name == advisor_worker:
        return 'auth'
    agent_worker, agent_proxy = primary_agents.names(config)[:2]
    if container_name == agent_proxy:
        return 'agent-gateway'
    if container_name == agent_worker:
        return 'auth'
    if container_name.startswith('pi-sandbox-factory-connector-'):
        return 'connector'
    return None


def parse_squid_line(
    line: str,
    *,
    sandbox_name: str,
    agent: str,
    container: str,
    source: str,
    network_mode: str = 'allowlist',
    fallback_time: str | None = None,
) -> dict | None:
    """Parse a standard Squid stdio access log entry."""
    match = _SQUID_LINE.match(line.strip())
    if not match:
        return None
    action = match.group('action')
    status = _safe_int(match.group('status'))
    outcome = _http_outcome(status, action)
    detail_parts = [action]
    mime = match.group('mime')
    if mime and mime != '-':
        detail_parts.append(mime)
    return _event(
        sandbox_name=sandbox_name,
        agent=agent,
        container=container,
        source=source,
        outcome=outcome,
        timestamp=_epoch_to_iso(match.group('ts'), fallback_time),
        method=match.group('method'),
        destination=match.group('url'),
        status=status,
        duration_ms=_safe_int(match.group('duration')),
        byte_count=_safe_int(match.group('bytes')),
        detail=' · '.join(detail_parts),
        network_mode=network_mode,
    )


def parse_json_event(
    payload: dict,
    *,
    sandbox_name: str,
    agent: str,
    container: str,
    source: str,
    network_mode: str = '',
    fallback_time: str | None = None,
) -> dict | None:
    """Normalize structured JSON records from Phase 2 companions and existing brokers."""
    if not isinstance(payload, dict):
        return None
    timestamp = str(payload.get('time') or payload.get('timestamp') or fallback_time or _now_iso())
    event_kind = payload.get('event')
    if event_kind == 'activity':
        reported_source = payload.get('source')
        final_source = reported_source if reported_source in SOURCES else source
        status = _safe_int(payload.get('status'))
        outcome = str(payload.get('outcome') or '')
        if outcome not in OUTCOMES:
            outcome = _http_outcome(status)
        method = str(payload.get('method') or '')
        destination = ''
        if payload.get('destination'):
            destination = str(payload['destination'])
        elif payload.get('host'):
            port = payload.get('port')
            host = str(payload['host'])
            path = str(payload.get('path') or '')
            destination = f'{host}:{port}' if port else host + path
        elif payload.get('route'):
            route = str(payload['route'])
            path = str(payload.get('path') or '')
            destination = route + (path if path else '')
        elif payload.get('alias'):
            destination = str(payload['alias'])
        elif payload.get('service'):
            destination = str(payload['service'])
        byte_count = _safe_int(payload.get('bytes'))
        if byte_count is None:
            up = _safe_int(payload.get('bytes_up'))
            down = _safe_int(payload.get('bytes_down'))
            inn = _safe_int(payload.get('bytes_in'))
            out = _safe_int(payload.get('bytes_out'))
            if up is not None or down is not None:
                byte_count = (up or 0) + (down or 0)
            elif inn is not None or out is not None:
                byte_count = (inn or 0) + (out or 0)
        detail_bits = []
        for field in ('stage', 'service', 'region', 'alias', 'route', 'message'):
            val = payload.get(field)
            if val:
                detail_bits.append(f'{field}={val}' if field in ('region', 'alias') else str(val))
        return _event(
            sandbox_name=sandbox_name,
            agent=agent,
            container=container,
            source=final_source,
            outcome=outcome,
            timestamp=timestamp,
            method=method,
            destination=destination,
            status=status,
            duration_ms=_safe_int(payload.get('duration_ms')),
            byte_count=byte_count,
            request_id=str(payload.get('request_id') or ''),
            detail=' · '.join(dict.fromkeys(detail_bits)),
            network_mode=network_mode,
        )

    # Existing inference stderr error records (broker.mjs)
    if source == 'inference' and ('stage' in payload or 'error' in payload):
        status = _safe_int(payload.get('status'))
        error_obj = payload.get('error')
        error_msg = ''
        if isinstance(error_obj, dict):
            code = error_obj.get('code') or ''
            msg = error_obj.get('message') or ''
            error_msg = f'[{code}] {msg}'.strip() if code else str(msg)
        elif error_obj:
            error_msg = str(error_obj)
        detail = ' · '.join(bit for bit in (str(payload.get('stage') or ''), str(payload.get('message') or ''), error_msg) if bit)
        return _event(
            sandbox_name=sandbox_name,
            agent=agent,
            container=container,
            source='inference',
            outcome='denied' if status in (401, 403) else 'error',
            timestamp=timestamp,
            method=str(payload.get('method') or ''),
            destination=str(payload.get('route') or ''),
            status=status,
            request_id=str(payload.get('request_id') or ''),
            detail=detail,
            network_mode=network_mode,
        )

    # Existing repository_broker.py JSON logs
    if source == 'repository' and ('stage' in payload or 'message' in payload):
        status = _safe_int(payload.get('status'))
        outcome = _http_outcome(status) if status is not None else 'info'
        detail = ' · '.join(bit for bit in (str(payload.get('stage') or ''), str(payload.get('message') or '')) if bit)
        return _event(
            sandbox_name=sandbox_name,
            agent=agent,
            container=container,
            source='repository',
            outcome=outcome,
            timestamp=timestamp,
            method=str(payload.get('method') or ''),
            destination=str(payload.get('repository') or payload.get('host') or 'repository'),
            status=status,
            request_id=str(payload.get('request_id') or ''),
            detail=detail,
            network_mode=network_mode,
        )

    # Existing request_broker.py JSON logs
    if source == 'request' and ('channel' in payload or 'error' in payload):
        detail = ' · '.join(bit for bit in (str(payload.get('stage') or ''), str(payload.get('error') or '')) if bit)
        return _event(
            sandbox_name=sandbox_name,
            agent=agent,
            container=container,
            source='request',
            outcome='error' if payload.get('error') else 'info',
            timestamp=timestamp,
            destination=str(payload.get('channel') or 'settings-request'),
            request_id=str(payload.get('request_id') or ''),
            detail=detail,
            network_mode=network_mode,
        )

    return None


def parse_line(
    raw_line: str,
    *,
    sandbox_name: str,
    agent: str,
    container: str,
    source: str,
    network_mode: str = '',
) -> dict | None:
    """Parse one container log line from an owned gateway or companion container."""
    if not raw_line:
        return None
    if len(raw_line) > MAX_LINE_BYTES:
        raw_line = raw_line[:MAX_LINE_BYTES]
    timestamp, body = _split_timestamp(raw_line.strip())
    if not body:
        return None

    if source in ('gateway', 'profile-gateway', 'advisor-gateway', 'agent-gateway'):
        return parse_squid_line(
            body,
            sandbox_name=sandbox_name,
            agent=agent,
            container=container,
            source=source,
            network_mode=network_mode,
            fallback_time=timestamp,
        )

    if body.startswith('{'):
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            return parse_json_event(
                payload,
                sandbox_name=sandbox_name,
                agent=agent,
                container=container,
                source=source,
                network_mode=network_mode,
                fallback_time=timestamp,
            )

    if source == 'auth':
        match = _AUTH_WARN.search(body)
        if match:
            status = _safe_int(match.group('status'))
            return _event(
                sandbox_name=sandbox_name,
                agent=agent,
                container=container,
                source='auth',
                outcome='denied' if status in (401, 403) else 'error',
                timestamp=timestamp or _now_iso(),
                method=match.group('method'),
                destination=match.group('target'),
                status=status,
                request_id=match.group('req'),
                detail=f"{match.group('agent')} upstream HTTP {status}",
                network_mode=network_mode,
            )
        match = _AUTH_ERROR.search(body)
        if match:
            return _event(
                sandbox_name=sandbox_name,
                agent=agent,
                container=container,
                source='auth',
                outcome='error',
                timestamp=timestamp or _now_iso(),
                method=match.group('method'),
                destination=match.group('target'),
                request_id=match.group('req'),
                detail=match.group('detail') or 'Transport failure',
                network_mode=network_mode,
            )

    return None


def filter_events(
    events: list[dict],
    *,
    after: int = 0,
    sandbox_name: str = '',
    source: str = '',
    outcome: str = '',
    query: str = '',
    limit: int = 500,
) -> list[dict]:
    needle = query.strip().casefold()
    matched = []
    for event in events:
        if event['id'] <= after:
            continue
        if sandbox_name and event['sandbox'] != sandbox_name:
            continue
        if source and event['source'] != source:
            continue
        if outcome and event['outcome'] != outcome:
            continue
        if needle:
            haystack = ' '.join((
                event['sandbox'],
                event['agent'],
                event['source'],
                event['outcome'],
                event['method'],
                event['destination'],
                str(event['status'] or ''),
                event['request_id'],
                event['detail'],
            )).casefold()
            if needle not in haystack:
                continue
        matched.append(event)
    if limit > 0 and len(matched) > limit:
        matched = matched[-limit:]
    return matched


class _Follower:
    def __init__(self, target: dict):
        self.target = target
        self.task: asyncio.Task | None = None
        self.process: asyncio.subprocess.Process | None = None
        self.last_ts: str | None = None
        self.seen: deque[str] = deque(maxlen=MAX_SEEN_PER_CONTAINER)
        self.seen_set: set[str] = set()

    def remember(self, line: str) -> bool:
        digest = hashlib.sha256(line.encode(errors='replace')).hexdigest()[:16]
        if digest in self.seen_set:
            return False
        if len(self.seen) == self.seen.maxlen:
            oldest = self.seen.popleft()
            self.seen_set.discard(oldest)
        self.seen.append(digest)
        self.seen_set.add(digest)
        return True


class ActivityCollector:
    """Host-owned, bounded ring buffer tailing owned gateway and companion logs."""

    def __init__(self, application, *, max_events: int = MAX_EVENTS):
        self.application = application
        self._events: deque[dict] = deque(maxlen=max_events)
        self._seq = 0
        self._subscribers: set[asyncio.Queue] = set()
        self._followers: dict[str, _Follower] = {}
        self._discovery_task: asyncio.Task | None = None
        self._stopping = False
        self._sandboxes: list[dict] = []
        self._unrestricted: list[str] = []
        self._errors: list[str] = []

    @property
    def seq(self) -> int:
        return self._seq

    def _publish(self, event: dict) -> None:
        self._seq += 1
        item = {**event, 'id': self._seq}
        self._events.append(item)
        for queue in tuple(self._subscribers):
            if queue.full():
                with suppress(asyncio.QueueEmpty):
                    queue.get_nowait()
            with suppress(asyncio.QueueFull):
                queue.put_nowait(item)

    def ingest_line(self, target: dict, raw_line: str) -> dict | None:
        event = parse_line(
            raw_line,
            sandbox_name=target['sandbox'],
            agent=target['agent'],
            container=target['container'],
            source=target['source'],
            network_mode=target.get('network_mode', ''),
        )
        if event is None:
            return None
        self._publish(event)
        return event

    def snapshot(
        self,
        *,
        after: int = 0,
        sandbox_name: str = '',
        source: str = '',
        outcome: str = '',
        query: str = '',
        limit: int = 500,
    ) -> dict:
        events = filter_events(
            list(self._events),
            after=after,
            sandbox_name=sandbox_name,
            source=source,
            outcome=outcome,
            query=query,
            limit=limit,
        )
        return {
            'events': events,
            'seq': self._seq,
            'max_events': self._events.maxlen,
            'sandboxes': list(self._sandboxes),
            'unrestricted': list(self._unrestricted),
            'sources': [{'id': key, 'label': SOURCE_LABELS[key]} for key in SOURCES],
            'errors': list(self._errors),
            'active_streams': len(self._followers),
        }

    def subscribe(self) -> asyncio.Queue:
        self.ensure_started()
        queue: asyncio.Queue = asyncio.Queue(maxsize=500)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def ensure_started(self) -> None:
        if self._stopping:
            return
        if self._discovery_task is None or self._discovery_task.done():
            self._discovery_task = asyncio.create_task(self._discover_loop())

    def _discover_targets(self) -> tuple[dict[str, dict], list[dict], list[str], list[str]]:
        from . import host_platform, manager_lifecycle, primary_workspace, sandbox
        targets: dict[str, dict] = {}
        sandboxes: list[dict] = []
        unrestricted: list[str] = []
        errors: list[str] = []
        root = self.application.store.root
        try:
            records = self.application.service.inventory(recover_requests=False)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            return targets, sandboxes, unrestricted, [_diagnostic(str(error))]
        for record in records:
            name = record.get('name')
            if not name:
                continue
            status = record.get('dev') or record.get('status') or 'unknown'
            proxy_status = record.get('proxy') or ''
            try:
                with self.application.sandbox(name) as (_, _, config):
                    mode = sandbox.network_mode(config)
                    agent = primary_workspace.agent(config)
                    sandboxes.append({'name': name, 'agent': agent, 'status': status, 'network_mode': mode})
                    if mode != 'allowlist':
                        unrestricted.append(name)
                    if status != 'running' and proxy_status != 'running':
                        continue
                    manager_lifecycle.validate_config(config, name)
                    host_platform.check_engine(config['engine'], config.get('podman_connection'), full=False)
                    for container_id, container_name, state in manager_lifecycle.containers(config):
                        if state != 'running':
                            continue
                        role = classify_container(config, root, container_name)
                        if role is None:
                            continue
                        targets[container_id] = {
                            'container_id': container_id,
                            'container': container_name,
                            'engine': config['engine'],
                            'sandbox': name,
                            'agent': agent,
                            'source': role,
                            'network_mode': mode,
                        }
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                errors.append(f'{name}: {_diagnostic(str(error))}')
        return targets, sorted(sandboxes, key=lambda row: row['name']), sorted(unrestricted), errors

    async def _discover_loop(self) -> None:
        while not self._stopping:
            targets, sandboxes, unrestricted, errors = await asyncio.to_thread(self._discover_targets)
            self._sandboxes = sandboxes
            self._unrestricted = unrestricted
            self._errors = errors[:8]
            for container_id in tuple(self._followers):
                if container_id not in targets:
                    await self._stop_follower(container_id)
            for container_id, target in targets.items():
                if container_id not in self._followers:
                    follower = _Follower(target)
                    follower.task = asyncio.create_task(self._follow(container_id, follower))
                    self._followers[container_id] = follower
            try:
                await asyncio.sleep(DISCOVERY_SECONDS)
            except asyncio.CancelledError:
                return

    async def _stop_follower(self, container_id: str) -> None:
        follower = self._followers.pop(container_id, None)
        if follower is None:
            return
        if follower.task and not follower.task.done():
            follower.task.cancel()
            with suppress(asyncio.CancelledError):
                await follower.task

    async def _terminate(self, process: asyncio.subprocess.Process | None) -> None:
        if process is None or process.returncode is not None:
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, sig)
            try:
                await asyncio.wait_for(process.wait(), timeout=2)
                return
            except asyncio.TimeoutError:
                continue

    async def _follow(self, container_id: str, follower: _Follower) -> None:
        target = follower.target
        first = True
        while not self._stopping:
            command = [target['engine'], 'logs', '--timestamps', '--follow']
            if follower.last_ts:
                command += ['--since', follower.last_ts]
            elif first:
                command += ['--tail', str(INITIAL_TAIL)]
            command.append(container_id)
            first = False
            process = None
            try:
                process = await asyncio.create_subprocess_exec(
                    *command,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    start_new_session=True,
                )
                follower.process = process
                assert process.stdout is not None
                while not self._stopping:
                    raw = await process.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode('utf-8', errors='replace').rstrip('\r\n')
                    if not line:
                        continue
                    ts, _ = _split_timestamp(line)
                    if ts:
                        follower.last_ts = ts
                    if not follower.remember(line):
                        continue
                    self.ingest_line(target, line)
                await process.wait()
            except asyncio.CancelledError:
                await self._terminate(process)
                raise
            except (OSError, ValueError):
                await self._terminate(process)
            finally:
                follower.process = None
            if self._stopping:
                return
            try:
                await asyncio.sleep(RESTART_SECONDS)
            except asyncio.CancelledError:
                return

    async def close(self) -> None:
        self._stopping = True
        if self._discovery_task and not self._discovery_task.done():
            self._discovery_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._discovery_task
        for container_id in tuple(self._followers):
            await self._stop_follower(container_id)
