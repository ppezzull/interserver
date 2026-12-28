# Grok Build adaptation

The plugin's Claude Code mode leans on two CC-only subsystems:

| Claude Code mechanism | Role | Grok Build equivalent |
| :--- | :--- | :--- |
| plugin `monitors.json` + `Monitor` tool | long-lived listener whose stdout becomes CC notifications (the inbound path) | **not available** — replaced by a persistent **raw seat** (`scripts/bus_remote_seat.py listen`, launched by `scripts/grok_seat.py`) whose inbound frames land in `seats/<name>.log` |
| `SessionStart` hook returning `hookSpecificOutput.additionalContext` | inject unread bus messages when a session opens | Grok `sessionStart` hook returning `{"additionalContext": ...}` via `scripts/inbox_grok.py` |
| `Stop` hook returning `{"decision": "block", "reason": ...}` | force the agent to process unread messages before ending the turn | Grok `stop` hook returning `{"followup_message": ...}` (same effect: one more agent turn with the payload) |

Everything else is shared with the Claude Code install: the wire protocol,
the hub, the fleet token, the targeting rules (directs activate; untagged
broadcasts do not), the watermark idempotency, and the reply protocol
(`done:`/`status:`/`answer:`/`question:`).

## Files added on this branch

- `skills/grok-interserver/SKILL.md` — the Grok-invocable skill
  (`/grok-interserver status|connect|list|send|broadcast|inbox|hooks|doctor`).
- `scripts/grok_seat.py` — idempotent seat ensure/status/stop (checks the
  state JSON's pid against `/proc`, respawns via `scripts/listen.sh`).
- `scripts/inbox_grok.py` — hook script for Grok's `sessionStart`/`stop`
  events + `--hook check` manual polling. Name-based targeting from
  `seats/*.json` (Grok sessions hold no bus seat of their own); per-session
  watermarks so several Grok sessions never double-consume or lose
  messages.

## Install on a machine (spoke side)

1. Clone this repo somewhere durable and install the runtime deps into the
   shared venv (skip if a Claude Code install already made it):
   ```bash
   python3 -m venv ~/.claude/data/inter-session/venv
   ~/.claude/data/inter-session/venv/bin/pip install websockets psutil
   ```
2. Fleet token: copy the hub's `~/.claude/data/inter-session/token`
   (mode 600, one-shot handover per docs/runbook.md — never chat/commit it).
3. Start the seat (idempotent; safe to re-run after reboot):
   ```bash
   python3 scripts/grok_seat.py "$(hostname | tr 'A-Z' 'a-z')" ws://<hub-tailnet-ip>:9473/
   ```
4. Install hooks (merges into `~/.cursor/hooks.json`, backup first):
   ```bash
   python3 scripts/inbox_grok.py --hook check   # sanity: pulls hub log over ssh
   # then add to ~/.cursor/hooks.json → hooks.sessionStart / hooks.stop:
   #   {"command": "python3 <repo>/scripts/inbox_grok.py --hook start"}
   #   {"command": "python3 <repo>/scripts/inbox_grok.py --hook stop"}
   ```
   Env overrides: `INTERSERVER_HUB_SSH` (default `ppezz@100.70.94.8`),
   `INTERSERVER_HUB_LOG` (default
   `/home/ppezz/.claude/data/inter-session/messages.log`).
5. If you want the seat to survive crashes, add a cron line:
   ```cron
   */5 * * * * python3 <repo>/scripts/grok_seat.py "$(hostname | tr 'A-Z' 'a-z')" ws://<hub>:9473/ >> ~/.claude/data/inter-session/seats/grok-seat-ensure.log 2>&1
   ```

## Differences that matter operationally

- **Inbound latency**: the raw seat logs frames immediately, but a Grok
  session only *sees* them at session start, at stop (followup), or when
  something runs `inbox_grok.py --hook check`. For interactive use, run
  `check` (or ask the agent to) instead of waiting for a hook.
- **Identity is seat-name based.** `to_session_id` stamps from the hub are
  matched conservatively: a stamped message is claimed only when its `to`
  name is one of ours. The persistent seat's `session_id` never appears in
  a Grok hook payload, so stamp-only matching is impossible by design.
- **`send` needs no seat**: control-role sends work even when the listener
  is down (replies, however, only arrive while the seat is online — the hub
  does not queue for disconnected seats).
- Claude Code's plugin monitor auto-restart (`monitors.json`) has no Grok
  counterpart; the cron line above (or `grok_seat.py` in a watchdog loop)
  fills that role.
