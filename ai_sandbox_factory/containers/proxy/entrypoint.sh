#!/bin/bash
set -euo pipefail

# A relay failure must not terminate the editor or other active work.
# Retry only this fixed route; no direct-network fallback is introduced.
relay() {
    exec python3 - "$@" <<'PYTHON'
import signal
import subprocess
import sys
import time

child = None
def stop(*_):
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
try:
    while True:
        try:
            child = subprocess.Popen(['socat', *sys.argv[1:]])
            child.wait()
        except OSError as exc:
            print(f'Relay restart waiting: {exc}', file=sys.stderr, flush=True)
        time.sleep(1)
finally:
    if child is not None and child.poll() is None:
        child.terminate()
        child.wait()
PYTHON
}
# Podman Machine resolves this name through its host networking service.
if [[ "${SANDBOX_MODEL_HOST:-}" == host.containers.internal ]]; then
    model_address=$(getent ahostsv4 host.containers.internal | awk 'NR==1 {print $1}') || model_address=
    if [[ ! "$model_address" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo 'Cannot resolve host.containers.internal; check Podman Machine host networking.' >&2
        exit 1
    fi
    printf '%s local-model.internal\n' "$model_address" >> /etc/hosts
fi
pids=()
if [[ -d /run/aws-access ]]; then
    relay TCP-LISTEN:19432,bind=127.0.0.1,reuseaddr,fork UNIX-CONNECT:/run/aws-access/request.sock &
    pids+=("$!")
fi
# Only this container can change the socket directory. Clients mount it read-only.
chmod 755 /run/egress
rm -f /run/egress/proxy.sock
# Squid reopens stdout and stderr after dropping privileges. Some rootless
# container log descriptors permit inherited writes but reject reopening.
# Give Squid its own pipes and forward both streams to the original descriptors.
for stream in stdout stderr; do
    pipe=/run/squid-$stream
    rm -f "$pipe"
    mkfifo -m 600 "$pipe"
    chown proxy:proxy "$pipe"
done
cat < /run/squid-stdout &
pids+=("$!")
cat < /run/squid-stderr >&2 &
pids+=("$!")
policy=/etc/squid/sandbox.conf
activity_pid=
if [[ -d /run/factory-activity ]]; then
    if python3 -B /usr/local/lib/network_events.py prepare; then
        policy=/run/factory-squid.conf
        # Restart only the recorder if it exits. Keep it out of fatal supervision.
        (
            trap 'kill -KILL "$writer" 2>/dev/null || true; exit 0' TERM INT
            flags=()
            while true; do
                python3 -B /usr/local/lib/network_events.py "${flags[@]}" &
                writer=$!
                wait "$writer" || true
                flags=(--restarted)
                sleep 1
            done
        ) &
        activity_pid=$!
    else
        echo 'Gateway activity is unavailable for this configuration.' >&2
    fi
fi
squid -N -f "$policy" > /run/squid-stdout 2> /run/squid-stderr &
squid_pid=$!
relay UNIX-LISTEN:/run/egress/proxy.sock,fork,unlink-early,mode=0666 TCP:127.0.0.1:3128 &
relay_pid=$!
pids+=("$squid_pid" "$relay_pid")
# An optional writer exiting must never shut down the gateway.
trap 'if [[ -n "$activity_pid" ]]; then kill "$activity_pid" 2>/dev/null || true; fi; kill "${pids[@]}" 2>/dev/null || true; wait || true' EXIT
trap 'exit 0' TERM INT
# Squid failure stops the gateway; relay failures retry the same fixed route.
wait -n "${pids[@]}"
exit 1
