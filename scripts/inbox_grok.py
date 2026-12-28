#!/usr/bin/env python3
"""inbox_grok.py — guaranteed-delivery inbox for the inter-session bus,
adapted for Grok Build hooks (no Claude Code monitor subsystem).

Differences from scripts/inbox.py (Claude Code version):
  - Hook contract: Grok's `stop` event takes {"followup_message": ...} to
    force one more agent turn; `sessionStart` takes
    {"additionalContext": ...}. Claude's {"decision": "block"} is not
    understood by Grok.
  - Identity: Grok sessions have no `claude` main process, so we match
    messages by SEAT NAME(S) registered on this machine (seats/*.json state
    files written by bus_remote_seat.py) instead of walking process ancestry
    to `claude`. A --session <id> only selects the watermark file; targeting
    is always name-based. Because several Grok sessions can share one seat,
    watermarks are per-session-id: each session hand-overs its own unread
    set. Messages are never lost: a session that never runs stop/start still
    leaves the watermark untouched for the next one.
  - Check mode (`--hook check`) is the manual polling path (Grok has no
    monitor stdout): prints unreads without advancing the watermark.

stdin: Grok hook JSON ({"session_id": "..."} — same key as Claude Code).
"""
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path(os.environ.get("INTER_SESSION_DATA",
                           os.path.expanduser("~/.claude/data/inter-session")))
LOG = DATA / "messages.log"
SEATS_DIR = DATA / "seats"
# The bus server (hub) is the only writer of messages.log. This adaptation is
# spoke-side by design: pull the authoritative tail from the hub over ssh.
HUB_SSH = os.environ.get("INTERSERVER_HUB_SSH", "ppezz@100.70.94.8")
HUB_LOG = os.environ.get(
    "INTERSERVER_HUB_LOG",
    "/home/ppezz/.claude/data/inter-session/messages.log")
SSH_LINES = 500
DEFAULT_LOOKBACK_HOURS = 6
DEFAULT_LOOKBACK_DAYS = 30
MAX_FEED = 20  # cap messages per handover to keep the payload bounded


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def lookback_floor(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)) \
        .strftime("%Y-%m-%dT%H:%M:%S")


def session_id_from_stdin() -> str:
    try:
        raw = sys.stdin.read()
        if raw.strip():
            sid = (json.loads(raw) or {}).get("session_id")
            if sid:
                return re.sub(r"[^A-Za-z0-9_-]", "_", str(sid))
    except Exception:
        pass
    return "manual"


def session_id_from_args(args: list) -> str:
    if "--session" in args:
        sid = args[args.index("--session") + 1]
        return re.sub(r"[^A-Za-z0-9_-]", "_", str(sid))
    return ""


def my_identity() -> set:
    """Seat names this machine holds (seats/<name>.json written by
    bus_remote_seat.py listen). Name-based targeting: the hub stamps
    to_session_id, but Grok sessions do not own bus seats directly — the
    persistent seat does — so messages for our seats belong to whichever
    Grok session is polling."""
    names = set()
    if SEATS_DIR.is_dir():
        for f in SEATS_DIR.glob("*.json"):
            try:
                d = json.loads(f.read_text())
            except Exception:
                continue
            if d.get("name"):
                names.add(d["name"])
    return names


def watermark_path(session_id: str) -> Path:
    return DATA / "seats" / f"inbox-{session_id}.watermark"


def read_watermark(session_id: str, floor: str) -> str:
    p = watermark_path(session_id)
    try:
        ts = p.read_text().strip()
        if ts:
            return ts
    except OSError:
        pass
    return floor  # first run: only recent history


def advance(session_id: str, ts: str) -> None:
    """Monotonic advance under an exclusive flock. Two hook runs can
    interleave (Grok may fire stop hooks concurrently, e.g. on followup
    turns): without max()+lock the older run regresses the watermark and
    the next run re-delivers already-processed messages (observed
    2026-12-28: a broadcast was handed over twice)."""
    p = watermark_path(session_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a+") as f:
        try:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
            f.seek(0)
            current = f.read().strip()
            newest = max(ts, current) if current else ts
            f.seek(0)
            f.truncate()
            f.write(newest)
            f.flush()
            os.fsync(f.fileno())
            fcntl.flock(f, fcntl.LOCK_UN)
        except (ImportError, OSError):
            f.seek(0)
            f.truncate()
            f.write(max(ts, f.read().strip() if f.seek(0) == 0 else "") or ts)


def parse_lines(text: str) -> list:
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def fetch_entries() -> list:
    """Authoritative source = the hub's messages.log. Fallback: local log
    (stale island-era data on a spoke, but better than nothing when ssh is
    unreachable)."""
    try:
        r = subprocess.run(
            ["ssh", "-o", "ConnectTimeout=4", "-o", "BatchMode=yes",
             HUB_SSH, "tail -n %d %s" % (SSH_LINES, HUB_LOG)],
            capture_output=True, text=True, timeout=8)
        if r.returncode == 0 and r.stdout.strip():
            return parse_lines(r.stdout)
    except (subprocess.SubprocessError, OSError):
        pass
    try:
        return parse_lines(LOG.read_text(errors="replace"))
    except OSError:
        return []


def broadcast_targets_me(entry: dict, names: set) -> bool:
    """A broadcast concerns me ONLY if its text explicitly calls me
    (@<seat>, to:<seat>) or is for everyone (@all). Untagged broadcasts are
    informational — they must not hijack every agent's end-of-turn.
    Fails-open when identity is unknown (no seat yet)."""
    if not names:
        return True
    text = entry.get("text") or ""
    if re.search(r"(?:^|\W)@all\b", text, re.IGNORECASE):
        return True
    for n in names:
        if re.search(r"(?:^|\W)@%s\b" % re.escape(n), text, re.IGNORECASE):
            return True
        if re.search(r"(?:^|\W)to:%s\b" % re.escape(n), text, re.IGNORECASE):
            return True
    return False


def unread(entries: list, names: set, since: str) -> list:
    hits = []
    for e in entries:
        ts = (e.get("ts") or "")[:19]
        if not ts or ts <= since:
            continue
        frm = e.get("from_name") or ""
        kind = e.get("kind") or ""
        # Skip our own seat's broadcast echoes (the gateway pattern sends
        # through a local seat, so our own broadcasts carry our name).
        # Explicit direct messages are never echoes: the hub refuses
        # same-seat sends ("cannot send to self"), so a direct carrying our
        # name was sent by a DIFFERENT seat/gateway on purpose.
        if kind == "broadcast" and frm in names:
            continue
        if not frm and not kind:
            continue
        to_name = e.get("to") or ""
        sid = e.get("to_session_id") or ""
        if sid:
            # Deterministic routing: the hub stamps the recipient seat's
            # session_id at delivery time. We do not know that id from a
            # Grok session, so claim the message if it was addressed to one
            # of OUR seat names (the stamp only ever carries our seat's id
            # when the seat name is ours).
            if to_name in names:
                hits.append(e)
        elif to_name in names:
            hits.append(e)
        elif kind == "broadcast" and broadcast_targets_me(e, names):
            hits.append(e)
    return hits


def fmt(e: dict) -> str:
    frm = e.get("from_name") or "?"
    kind = "broadcast" if e.get("kind") == "broadcast" else "direct"
    text = (e.get("text") or "").replace("\n", " ")[:400]
    return f"- [{frm} {kind}] {text}"


def main() -> int:
    args = sys.argv[1:]
    mode = "check"
    if "--hook" in args:
        mode = args[args.index("--hook") + 1]
    lookback = DEFAULT_LOOKBACK_HOURS
    if "--lookback" in args:
        try:
            lookback = float(args[args.index("--lookback") + 1])
        except (ValueError, IndexError):
            pass
    if "--lookback-days" in args:
        try:
            lookback = float(args[args.index("--lookback-days") + 1])
        except (ValueError, IndexError):
            pass

    if mode in ("stop", "start"):
        session_id = session_id_from_stdin()
    else:
        session_id = "manual"
    arg_sid = session_id_from_args(args)
    if arg_sid:
        session_id = arg_sid

    names = my_identity()
    if "--since" in args:
        since = args[args.index("--since") + 1]
    else:
        floor = lookback_floor(lookback)
        since = read_watermark(session_id, floor)
    msgs = unread(fetch_entries(), names, since)

    if not msgs:
        if mode == "check":  # report even when empty; hooks stay silent
            label = ",".join(sorted(names)) or session_id
            print(f"unread for {label}: 0 (since {since})")
        return 0  # nothing to hand over: hooks exit silently

    # full ts (microseconds + tz): messages.log is hub-written in one uniform
    # format; truncating to [:19] made same-second records compare as unread
    newest = max(e.get("ts") or since for e in msgs)
    feed = msgs[-MAX_FEED:]
    body = "\n".join(fmt(e) for e in feed)
    n = len(msgs)

    if mode == "check":
        label = ",".join(sorted(names)) or session_id
        print(f"unread for {label}: {n}")
        print(body)
        print(f"(watermark not advanced in check mode: {since})")
        return 0

    advance(session_id, newest)  # hand over => mark processed (idempotent replay)

    if mode == "stop":
        print(json.dumps({
            "followup_message": (
                f"{n} unread inter-session bus message(s) — process them now "
                f"(reply per protocol: done:/answer:/status:), then finish "
                f"your previous task:\n{body}"),
        }))
    elif mode == "start":
        print(json.dumps({
            "additionalContext": (
                f"{n} unread inter-session bus message(s) arrived while this "
                f"session was closed:\n{body}"),
        }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
