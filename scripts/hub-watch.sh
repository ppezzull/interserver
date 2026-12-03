#!/usr/bin/env bash
# Notifica (una volta per cambio di stato) se l'hub 100.70.94.8:9473 non risponde o il lane locale non parla il protocollo.
S=$HOME/.claude/data/inter-session/hub-watch.state
state=ok
nc -z -G 3 100.70.94.8 9473 2>/dev/null || state=hub-down
[ "$state" = ok ] && ! nc -z -G 3 127.0.0.1 9473 2>/dev/null && state=lane-down
prev=$(cat "$S" 2>/dev/null || echo ok)
[ "$state" = "$prev" ] && exit 0
echo "$state" > "$S"
osascript -e "display notification \"bus: $state\" with title \"inter-session hub-watch\"" >/dev/null 2>&1
