#!/usr/bin/env bash
# Live process-group check for scripts/watchdog.sh.
# A desktop seat whose key pid has exited must survive while the bundled
# CLI is still in that group. A seat with neither must be reaped.
set -uo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
DATA=$(mktemp -d)
WORK=$(mktemp -d)
export INTER_SESSION_DATA_DIR="$DATA"
mkdir -p "$DATA/clients"

CLI_BIN="$WORK/claude.app/Contents/MacOS"
mkdir -p "$CLI_BIN"
cat > "$CLI_BIN/claude" << 'EOF'
#!/bin/sh
sleep 120
EOF
chmod +x "$CLI_BIN/claude"

# shellcheck disable=SC1091
source "$ROOT/scripts/watchdog.sh"

LEADER="" LISTENER="" CLI="" STALE=""
cleanup() {
  [ -n "$LISTENER" ] && kill "$LISTENER" 2>/dev/null || true
  [ -n "$CLI" ] && kill "$CLI" 2>/dev/null || true
  [ -n "$STALE" ] && kill "$STALE" 2>/dev/null || true
  rm -rf "$DATA" "$WORK"
}
trap cleanup EXIT

pids=$(python3 - "$CLI_BIN/claude" << 'PY'
import os, sys
cli = sys.argv[1]

def silence():
    fd = os.open("/dev/null", os.O_RDWR)
    os.dup2(fd, 0)
    os.dup2(fd, 1)
    os.dup2(fd, 2)
    os.close(fd)

os.setsid()
leader = os.getpid()
listener = os.fork()
if listener == 0:
    silence()
    os.execv("/bin/sleep", ["sleep", "120"])
child = os.fork()
if child == 0:
    silence()
    os.execv(cli, [cli])
sys.stdout.write(f"{leader} {listener} {child}\n")
sys.stdout.flush()
os._exit(0)
PY
)
# The python process above is the leader and has already exited: the
# shell's command substitution waits for it. Children keep its pgid.
read -r LEADER LISTENER CLI <<< "$pids"
sleep 0.3

STALE=$(python3 -c 'import subprocess; p=subprocess.Popen(["sleep","120"], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); print(p.pid)')
STALE_KEY=99999991
while kill -0 "$STALE_KEY" 2>/dev/null; do STALE_KEY=$((STALE_KEY+1)); done

python3 - "$DATA/clients/$LEADER.session" "$LISTENER" << 'PY'
import json, sys
json.dump({"listener_pid": int(sys.argv[2]), "name": "desktop-check"}, open(sys.argv[1], "w"))
PY
python3 - "$DATA/clients/$STALE_KEY.session" "$STALE" << 'PY'
import json, sys
json.dump({"listener_pid": int(sys.argv[2]), "name": "stale-check"}, open(sys.argv[1], "w"))
PY

if ! claude_pids | awk -v p="$CLI" '$1==p { found=1 } END { exit found?0:1 }'; then
  echo "desktop CLI pid $CLI not recognised by claude_pids" >&2
  exit 1
fi

reap_stale_seats

fail=0
if [ ! -f "$DATA/clients/$LEADER.session" ] || ! kill -0 "$LISTENER" 2>/dev/null; then
  echo "desktop seat was reaped (leader $LEADER listener $LISTENER)" >&2
  fail=1
else
  echo "desktop-kept"
fi
if [ -f "$DATA/clients/$STALE_KEY.session" ] || kill -0 "$STALE" 2>/dev/null; then
  echo "stale seat survived (key $STALE_KEY listener $STALE)" >&2
  fail=1
else
  echo "stale-reaped"
fi
exit "$fail"
