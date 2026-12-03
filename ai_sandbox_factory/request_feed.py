"""Owned event subscriptions for UI request summaries; decisions read the receiver."""
from pathlib import Path
import os
import selectors
import subprocess
from threading import Event, Lock, Thread

from . import request_access
from .containers.dev.shared import request_contract as contract


class Watch:
    def __init__(self, config, root):
        self.config = dict(config)
        self.root = Path(root)
        self.stopped = Event()
        self.guard = Lock()
        self.rows = {}
        self.error = None
        self.process = None
        self.thread = Thread(target=self.run, name='factory-request-watch', daemon=True)
        self.thread.start()

    def snapshot(self, instance):
        with self.guard:
            row = self.rows.get(instance)
            if self.error:
                return {'state': 'unavailable', 'message': self.error, 'previous': row}
            return dict(row) if row else {'state': 'none'}

    def publish(self, rows=None, error=None):
        with self.guard:
            if self.stopped.is_set():
                return
            if rows is not None:
                self.rows = rows
            self.error = error

    def run(self):
        # Reconnect with backoff after engine/receiver failures. UI refreshes read
        # this cache and never start an engine-exec command on every poll.
        delay = 1
        while not self.stopped.is_set():
            process = None
            try:
                worker = request_access.names(self.config, self.root)[0]
                process = subprocess.Popen([self.config['engine'], 'exec', '-i', worker,
                    'python3', '-B', '/app/request_receive.py', '--watch'],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, errors='replace')
                with self.guard:
                    self.process = process
                if self.stopped.is_set():
                    break
                for line in self.lines(process):
                    try:
                        value = contract.loads(line)
                    except ValueError as error:
                        raise ValueError(f'Cannot read the request watch from {worker}: {error} '
                                         f'Received: {line.strip() or "empty frame"}. Check the container engine and reopen the request.') from error
                    if value.get('ok') is not True or not isinstance(value.get('result'), list):
                        raise ValueError(value.get('error') or f'The request watch from {worker} omitted its snapshot. Reopen the request in Factory.')
                    rows = {}
                    for row in value['result']:
                        if not isinstance(row, dict):
                            raise ValueError('The request watch returned a non-object sandbox row. Update Factory and reopen the request.')
                        instance = contract.identifier(row.get('instance'))
                        rows[instance] = {key: val for key, val in row.items() if key != 'instance'}
                    self.publish(rows)
                    delay = 1
                if not self.stopped.is_set():
                    raise OSError(f'The request watch from {worker} closed. Check its container logs; Factory will reconnect automatically.')
            except (OSError, ValueError) as error:
                self.publish(error=str(error))
            finally:
                if process is not None:
                    self.close_process(process)
                with self.guard:
                    if self.process is process:
                        self.process = None
            if self.stopped.wait(delay):
                break
            delay = min(delay * 2, 60)  # Same connection budget as the request protocol.

    def lines(self, process):
        # The watch thread owns both pipe reads and disposal. Poll readiness so
        # shutdown never closes a buffered stream while another thread reads it.
        buffered = bytearray()
        with selectors.DefaultSelector() as ready:
            ready.register(process.stdout, selectors.EVENT_READ)
            while not self.stopped.is_set():
                if not ready.select(timeout=.1):
                    continue
                chunk = os.read(process.stdout.fileno(), 64 * 1024)
                if not chunk:
                    if buffered:
                        yield buffered.decode(errors='replace')
                    return
                buffered.extend(chunk)
                while b'\n' in buffered:
                    line, _, rest = buffered.partition(b'\n')
                    buffered = bytearray(rest)
                    yield line.decode(errors='replace')

    @staticmethod
    def close_process(process):
        try:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()  # EOF ends the namespace-local watch too.
        except OSError:
            pass
        try:
            # Match the existing browser IPC shutdown grace. This limits only
            # disposal of an owned listener, never a settings job's duration.
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if process.stdout:
            process.stdout.close()

    def close(self):
        self.stopped.set()
        self.thread.join()


class Feed:
    def __init__(self, root):
        self.root = Path(root)
        self.watches = {}
        self.guard = Lock()
        self.closed = False

    def snapshot(self, config, state):
        value = request_access.enrollment(config, state)
        if value is None or not value.get('committed', True):
            return {'state': 'none'}
        key = request_access.identity(config, self.root)
        with self.guard:
            if self.closed:
                return {'state': 'none'}
            watch = self.watches.get(key)
            if watch is None:
                watch = self.watches[key] = Watch(config, self.root)
        from .settings_requests import presentation
        return presentation(watch.snapshot(value['instance']))

    def close(self):
        with self.guard:
            self.closed = True
            watches = tuple(self.watches.values())
            self.watches.clear()
        for watch in watches:
            watch.close()

    def retain(self, sandboxes):
        """End subscriptions when their last saved sandbox leaves the view."""
        active = set()
        for config, state in sandboxes:
            try:
                value = request_access.enrollment(config, state)
                if value and value.get('committed', True):
                    active.add(request_access.identity(config, self.root))
            except (OSError, ValueError):
                continue
        with self.guard:
            obsolete = [self.watches.pop(key) for key in set(self.watches) - active]
        for watch in obsolete:
            watch.close()
