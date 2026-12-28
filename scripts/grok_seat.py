#!/usr/bin/env python3
"""grok_seat.sh equivalent in Python (portable, no bash dependency) —
ensure / inspect the persistent raw seat this machine holds on the fleet
inter-session hub.

Usage:
  python3 grok_seat.py <name> [hub-endpoint] [python-interpreter]
      Ensure a seat called <name> is running (spawn via listen.sh if dead).
  python3 grok_seat.py --status <name>
      Print seat state: pid alive?, won name, last inbound lines.
  python3 grok_seat.py --stop <name>
      Kill the seat process (state file kept for reconnect-replace).

Defaults:
  hub     ws://127.0.0.1:9473/  (override arg 2 or BUS_HUB env)
  python  ~/.claude/data/inter-session/venv/bin/python if present, else python3
"""
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
DATA = Path(os.environ.get(
    "INTER_SESSION_DATA", str(HOME / ".claude/data/inter-session")))
SEATS_DIR = DATA / "seats"
REPO = Path(__file__).resolve().parent.parent  # this file lives in <repo>/scripts
LISTEN = REPO / "scripts" / "listen.sh"


def default_python() -> str:
    venv_py = DATA / "venv" / "bin" / "python"
    return str(venv_py) if venv_py.exists() else "python3"


def state_path(name: str) -> Path:
    return SEATS_DIR / f"{name}.json"


def read_state(name: str) -> dict:
    try:
        return json.loads(state_path(name).read_text())
    except (OSError, ValueError):
        return {}


def pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def seat_proc_alive(state: dict) -> bool:
    """bus_remote_seat.py does not stamp its pid into the state JSON, so
    detect our listener by matching BOTH the script and this state's log
    path (the env BUS_LOG value appears in /proc/<pid>/environ). Matching
    on the script alone would say "alive" when ANY seat runs, including a
    different one."""
    pid = state.get("pid") or state.get("listener_pid")
    if pid and pid_alive(pid):
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode(
                errors="replace")
            if "bus_remote_seat" in cmdline:
                return True
        except OSError:
            pass
    # The state file to match is the one REQUESTED (state_path(name)), not
    # the won name inside it: after the fallback ladder writes name
    # "nebula-3" into nebula.json, the ensure command still says "nebula" —
    # matching the won name would never find the listener (field-tested by
    # grok-nebula, 2026-12-28: ensure spawned duplicates).
    state_file = state_path(state.get("requested") or "")
    try:
        out = subprocess.run(["pgrep", "-f", "bus_remote_seat.py listen"],
                             capture_output=True, text=True, timeout=5)
        for pid_s in out.stdout.split():
            try:
                env = Path(f"/proc/{pid_s}/environ").read_bytes().decode(
                    errors="replace")
            except OSError:
                continue
            if f"BUS_STATE={state_file}" in env:
                return True
    except (subprocess.SubprocessError, OSError):
        pass
    return False


def spawn(name: str, hub: str, py: str) -> int:
    SEATS_DIR.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["BUS_HUB"] = hub
    env["BUS_NAME"] = name
    cmd = ["bash", str(LISTEN), name, hub]
    if py != "python3":
        env["_GROK_SEAT_PY"] = py
        cmd = ["bash", str(LISTEN), name, hub]
    # listen.sh already picks the venv python when present; pass through env
    r = subprocess.run(cmd, env=env, capture_output=True, text=True,
                       timeout=10)
    print(r.stdout, end="")
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr)
        return r.returncode
    # wait briefly for the state file (hello handshake) and report the won name
    for _ in range(20):
        time.sleep(0.5)
        st = read_state(name)
        if st.get("name"):
            # remember which state FILE this seat was requested under, so
            # seat_proc_alive() can match /proc/<pid>/environ even after the
            # name ladder won a different name (nebula -> nebula-3)
            if not st.get("requested"):
                st["requested"] = name
                state_path(name).write_text(json.dumps(st))
            print(f"seat live: name='{st.get('name')}' pid={st.get('pid')}")
            return 0
    print("seat spawned; state file not written yet (check the log)")
    return 0


def status(name: str) -> int:
    st = read_state(name)
    if not st:
        print(f"no state for seat '{name}' (never started?)")
        return 1
    alive = seat_proc_alive(st)
    print(f"seat '{name}': "
          f"live_name='{st.get('name')}' pid={st.get('pid')} "
          f"alive={alive}")
    log = SEATS_DIR / f"{name}.log"
    if log.exists():
        lines = log.read_text(errors="replace").strip().splitlines()
        for ln in lines[-5:]:
            print(f"  | {ln[:200]}")
    return 0 if alive else 2


def stop(name: str) -> int:
    st = read_state(name)
    pid = st.get("pid") or st.get("listener_pid")
    if not (pid and pid_alive(pid)):
        # find the listener whose BUS_STATE matches this seat
        state_file = state_path(name)
        try:
            out = subprocess.run(
                ["pgrep", "-f", "bus_remote_seat.py listen"],
                capture_output=True, text=True, timeout=5)
            for pid_s in out.stdout.split():
                try:
                    env = Path(f"/proc/{pid_s}/environ").read_bytes().decode(
                        errors="replace")
                except OSError:
                    continue
                if f"BUS_STATE={state_file}" in env:
                    pid = int(pid_s)
                    break
        except (subprocess.SubprocessError, OSError):
            pass
    if pid and pid_alive(pid):
        os.kill(int(pid), signal.SIGTERM)
        print(f"sent SIGTERM to seat pid {pid}")
        return 0
    print("seat not running")
    return 1


def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    if args[0] == "--status":
        return status(args[1])
    if args[0] == "--stop":
        return stop(args[1])
    name = args[0]
    hub = args[1] if len(args) > 1 else os.environ.get(
        "BUS_HUB", "ws://127.0.0.1:9473/")
    py = args[2] if len(args) > 2 else os.environ.get(
        "BUS_PYTHON", default_python())
    st = read_state(name)
    if seat_proc_alive(st):
        print(f"seat already live: name='{st.get('name')}' "
              f"pid={st.get('pid')} (nothing to do)")
        return 0
    return spawn(name, hub, py)


if __name__ == "__main__":
    sys.exit(main())
