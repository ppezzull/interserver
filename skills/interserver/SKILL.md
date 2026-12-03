---
name: interserver
description: Federate the inter-session agent bus (bundled in this plugin) across tailnet machines. Use for "/interserver" commands: setup a hub or spoke, doctor a broken lane, rearm after /compact, enroll a new machine. Triggers on fleet/bus/inter-session federation problems across machines.
---

# interserver

Multi-machine federation for the `inter-session` plugin: one bus across the
tailnet instead of one island per machine.

```
HUB (binds tailnet IP :9473)  ←—— spoke lanes (forwarder) ←—— spoke machines
```

This plugin bundles the bus itself (`skills/inter-session`) and the fleet tooling\n(`scripts/`): one install per machine, nothing else to patch.

## Subcommands

| User input | Action |
| :--- | :--- |
| `/interserver list` | List seats on the federated bus (via the lane — you see ALL machines) |
| `/interserver connect <name>` | Connect this session as a seat (same as upstream connect; the lane does federation) |
| `/interserver help` | Show this command overview |
| `/interserver setup hub` | Make THIS machine the hub |
| `/interserver setup spoke --hub <ip>` | Make THIS machine a spoke of that hub |
| `/interserver setup hooks` | Install the guaranteed-delivery inbox hooks (Stop + SessionStart) |
| `/interserver setup watchdog` | Install the auto-rearm watchdog (monitors never stay dead) |
| `/interserver notify <text> --to <seat>\|--all` | Send a bus message from ANY process (cron, git hooks, CI) — activates an agent |
| `/interserver sync <seat> [text]` | Synchronous in-turn exchange with ONE agent: sends `request:sync`, waits (≤120s), prints the reply. Also invocable as `/intersession sync` |
| `/interserver doctor` | Diagnose + auto-repair the local lane |
| `/interserver rearm` | Clean stale seats + respawn clients (after `/compact`) |

## list — federated seat list

Run the upstream list through the lane:

```
Bash("python3 <upstream-bin>/list.py")
```

`<upstream-bin>` = the inter-session plugin's `skills/inter-session/bin`
directory. On a healthy spoke this returns seats from ALL machines (hub side
included) — that's the federation working. Only local seats = lane problem →
suggest `/interserver doctor`.

## connect — seat on the federated bus

Identical to upstream `/inter-session connect <name>`, but on a spoke it lands
on the global bus automatically (lane or `INTER_SESSION_HOST` does it):

```
Monitor(command="python3 <upstream-bin>/client.py --name <name>",
        description="inter-session messages", persistent=true, timeout_ms=3600000)
```

Validate the name (`^[a-z0-9][a-z0-9-]{0,39}$`); on "another monitor already
running" surface the existing name and stop.

## help

Reply with the subcommand table above, plus one line on architecture:
hub binds the tailnet IP; spokes forward `127.0.0.1:9473` to it; seats are the
agents. Point to `setup` for new machines and `doctor` when messages don't flow.

## setup hub

The hub is the plugin's real `server.py` bound to the **tailnet IP**, never idle,
supervised by systemd (no cron/nohup restarters: they died silently on 2026-12-02).

1. Copy the server out of the plugin cache, so plugin updates never touch the hub:
   ```bash
   mkdir -p ~/.claude/data/inter-session/hub/bin
   cp -a <plugin-root>/skills/inter-session/bin/. ~/.claude/data/inter-session/hub/bin/
   ```
   The path must end in `bin/server.py` (remote clients' anti-squatting check).
2. Install `scripts/hub/inter-session-hub.service` (edit `User=`, paths and the
   IP), then `systemctl daemon-reload && systemctl enable --now inter-session-hub`.
   `Restart=always` brings it back within 3 s.
3. Firewall: 9473 must be reachable only inside the tailnet — never bind 0.0.0.0
   on a machine with a public interface.
4. Optional, for spokes whose inbox hook reads the hub log over ssh with a
   restricted key: `scripts/hub/hublog-ssh-wrapper.sh` as the key's forced command.

## setup spoke --hub <ip>

Federation is built into this plugin's `server.py`: on an enrolled machine any
localhost server it would start (election, respawn, self-healing) becomes a TCP
lane to the hub (`bin/forwarder.py`) instead of an island bus. No wrapper, no
copies over the plugin, nothing to re-apply after updates.

1. **Enroll** (this is the whole switch):
   ```bash
   echo <HUB_IP> > ~/.claude/data/inter-session/hub-endpoint
   ```
   (or `INTERSERVER_HUB=<HUB_IP>` in the environment).
2. **Start the lane now** (otherwise the next client spawn does it):
   ```bash
   nohup python3 <plugin-root>/skills/inter-session/bin/server.py 127.0.0.1 9473 <HUB_IP> 9473 \
     >> ~/.inter-session/forwarder.log 2>&1 & disown
   ```
   The flag-form spawn writes the pidfile itself; for the positional form above
   `doctor` aligns the pidfile to the listener.
3. **Enroll the token** (one shared fleet token): copy the hub's
   `~/.claude/data/inter-session/token` via ssh+scp (mode 600). Compare hashes
   (`md5sum`/`md5 -q`), never print the value.

## setup hooks — guaranteed-delivery inbox

Turns "message that maybe wakes the agent" into "message that definitely
activates the agent". Two Claude Code hooks + one script:

1. **Install the script** to a plugin-update-proof path:
   ```bash
   cp <plugin-root>/scripts/inbox.py ~/.claude/data/inter-session/inbox.py
   ```
2. **Merge the hooks** into `~/.claude/settings.json` (backup first; merge,
   never overwrite existing hook groups):
   ```json
   {"hooks": {
     "Stop":        [{"matcher":"","hooks":[{"type":"command",
        "command":"python3 $HOME/.claude/data/inter-session/inbox.py --hook stop"}]}],
     "SessionStart":[{"matcher":"","hooks":[{"type":"command",
        "command":"python3 $HOME/.claude/data/inter-session/inbox.py --hook start"}]}]
   }}
   ```
3. **Env** (where to read the authoritative log — the HUB writes messages.log,
   spokes' local copy is stale island-era data):
   - `INTERSERVER_HUB_SSH` (default `nebula`) — ssh target of the hub
   - `INTERSERVER_HUB_LOG` (default `/home/ppezz/.claude/data/inter-session/messages.log`)
   - On the hub machine itself: set `INTERSERVER_HUB_SSH=none` (ssh fails fast → falls back to the local, authoritative log)

**How it works:** `inbox.py` keeps a per-session watermark
(`~/.claude/data/inter-session/inbox-<session_id>.watermark`), pulls the hub's
`messages.log` tail over ssh (this also covers messages missed while a monitor
was dead — message loss becomes impossible), and:
- **Stop hook**: unread at end of turn → `{"decision":"block","reason":<msgs>}`
  → the agent does NOT stop, it processes them and then finishes
- **SessionStart hook**: unread accumulated while closed → injected as
  `additionalContext` on open
- **`--hook check`**: manual CLI debugging (`unread for <sid>: N ...`)

Idempotent: the watermark advances on handover, so replays never re-trigger.
Reactions follow the standard protocol (`request:`/`done:`/`question:`).
**Targeting** (since 2026-10-13): untagged broadcasts do NOT block the
Stop hook — only broadcasts whose text contains `@<this seat>` / `to:<this
seat>` / `@all`, plus direct messages, activate an agent. Direct messages
always block. This stops fleet-wide end-of-turn hijacks by non-addressed
broadcasts.

## setup watchdog — monitors never stay dead

Monitors die (kill, crash, session churn). The watchdog re-seats every Claude
session on this machine within one scheduling interval:

1. Install to a stable path:
   ```bash
   cp <plugin-root>/scripts/watchdog.sh ~/.claude/data/inter-session/watchdog.sh
   ```
2. Schedule it (health-check — cron is legitimate here, unlike collaboration):
   - cron (macOS/Linux): `*/5 * * * * bash ~/.claude/data/inter-session/watchdog.sh`
   - or self-daemonize: `nohup bash ~/.claude/data/inter-session/watchdog.sh --loop 30 >> ~/.inter-session/watchdog-loop.log 2>&1 &`
3. What it does, every run: for each running `claude` main process, if its
   monitor state (`clients/<ppid>.session`) is missing or its listener is
   dead → respawn a monitor keyed to that session via
   `INTER_SESSION_PPID_OVERRIDE`, reusing the previous seat name when known.
   Log: `~/.inter-session/watchdog.log`.

Field-tested 2026-10-10: monitor killed by hand → watchdog re-armed the seat
in ~8s. Combined with the inbox hooks (which pull from the hub and cover the
death window), message loss is impossible and dead time is bounded by the
scheduling interval.

## notify — activate an agent from ANY process

`scripts/notify.sh "<text>" --to <seat> | --all` sends a bus message from
non-Claude processes (cron briefs, git post-receive hooks, CI, file watchers).
Gateway pattern: it borrows the credentials of the first healthy seat on this
machine (message shows that seat as sender — say who you really are in the
text, e.g. `"from git-hook: push on repo X"`). Pin a specific gateway with
`INTERSERVER_GATEWAY_SEAT=<ppid-key>`. Exit 0 silent = delivered.

Install beside the other scripts: `cp scripts/notify.sh ~/.claude/data/inter-session/`.

Examples:
```bash
# cron: morning brief to an orchestrator seat
15 8 * * * bash ~/.claude/data/inter-session/notify.sh "morning brief: list today's fleet tasks" --to craftbrain

# git post-receive: activate the agent of that repo
bash ~/.claude/data/inter-session/notify.sh "from git-hook: push su $(basename $PWD) — review?" --to maintainer-seat
```

Note: `cannot send to self` means the borrowed gateway IS the target — pick
another gateway seat.

**Broadcast targeting rule**: untagged broadcasts are informational only —
the inbox hooks do NOT block an agent's end-of-turn for them. To actually
ACTIVATE agents, target explicitly: prefix the text with `@<seat>` (one or
more) or `@all` (everyone). Direct sends (`--to`) are always activating.

## sync — synchronous agent exchange

`scripts/sync.py <seat> [opener text] [--timeout <s>]` opens a synchronous,
in-turn exchange with one agent — the formalized version of the manual
`send → wait → grep` pattern:

1. Verifies `<seat>` is on the bus (clear error + seat list if not)
2. Sends `request:sync` (+ your opener) via the gateway pattern
3. Polls the hub's `messages.log` every 5s for a reply from that seat
   (`answer:`/`status:`/`done:`/`question:`), up to `--timeout` (default 120s)
4. Prints the reply to stdout → the calling session processes it in the
   same turn

```bash
python3 ~/.claude/data/inter-session/sync.py nebula "status migrazione?"
# [nebula] status: migrazione — drive 75 file, token morto, ...
```

Timeout diagnostics distinguish a busy seat (alive but mid-turn) from a dead
monitor (suggest `/interserver doctor` on its machine). Compatible with the
upstream `inter-session` skill: invoking `/intersession sync <seat>` routes
here — no upstream changes needed.

## doctor

Run `bash <plugin-root>/scripts/doctor.sh` — checks: listener on 9473, pidfile
coherent (non-empty, alive, is the listener), cmdline contains `bin/server.py`
and the endpoint args, upstream lane actually speaks the bus protocol (detects
the "non-inter-session service" stale-lane failure), hub reachable, spoke
enrolled (`hub-endpoint`) and plugin `server.py` with lane mode. Auto-repairs what
it can (restart lane, rewrite pidfile). On the hub machine (systemd unit
`inter-session-hub` present, or `INTERSERVER_ROLE=hub`) it checks the unit and the
tailnet listener instead, and restarts the unit if it is down.

`scripts/hub-watch.sh` (cron on a spoke, e.g. every 2 min) sends a desktop
notification once per state change when the hub or the local lane stops answering.

If `send.py`/`list.py` say **"not connected; run /inter-session first"** from a
plain ssh shell: use the state of an existing session —
`INTER_SESSION_PPID_OVERRIDE=<ppid> python3 .../send.py ...` (valid ppids in
`~/.claude/data/inter-session/clients/*.session`).

## rearm

Run `bash <plugin-root>/scripts/rearm.sh` (or the repo's `scripts/rearm.sh`):
cleans stale seat registrations and respawns clients — needed after `/compact`
on a remote session, and after lane restarts (monitors back off exponentially;
rearm accelerates reconnection).

## Known failure modes (field-tested 2026-10-08/09)

- **Island resurrection**: killing the local server makes the plugin respawn an
  island hub within ~1s. Fixed by design: on an enrolled spoke every respawn of
  `server.py` is a lane (setup spoke, step 1).
- **Stale lane**: forwarder accepts TCP but upstream is dead → clients see
  "connected to a non-inter-session service". Fix: restart the forwarder.
- **Empty pidfile** after crash churn → identity check fails closed. Rewrite it.
- **Messages >400 chars** arrive truncated; full text in the hub's
  `messages.log` (on the HUB machine, not the spoke).
- **Lane IP typos**: verify with `tailscale status` before believing any recipe.
