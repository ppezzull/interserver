#!/bin/bash
# Forced-command wrapper per crafthost (key restricted, from 100.114.143.23):
#  - cat/tail del solo log hub del bus (inbox hooks)
#  - store-secret <nome>: stdin -> ~/.config/nebula-secrets/<nome> (600, max 4k)
#    canale per trasferire segreti SENZA farli passare dal bus/chat.
# Ogni altro comando rifiutato.
LOG=/home/ppezz/.claude/data/inter-session/messages.log
SECDIR=/home/ppezz/.config/nebula-secrets
cmd="${SSH_ORIGINAL_COMMAND:-}"

if [[ "$cmd" =~ ^cat[[:space:]]+${LOG}$ ]] || [[ "$cmd" =~ ^tail[[:space:]]+(-n[[:space:]]+\+?[0-9]+[[:space:]]+)?${LOG}$ ]]; then
  exec bash -c "$cmd"
fi

if [[ "$cmd" =~ ^store-secret[[:space:]]+([A-Za-z0-9][A-Za-z0-9._-]*)$ ]]; then
  name="${BASH_REMATCH[1]}"
  dest="$SECDIR/$name"
  umask 177
  tmp=$(mktemp "$SECDIR/.incoming-XXXXXX") || exit 1
  head -c 4097 > "$tmp"
  if [ "$(wc -c < "$tmp")" -gt 4096 ]; then
    rm -f "$tmp"
    echo "denied: payload > 4096 bytes" >&2
    exit 1
  fi
  chmod 600 "$tmp" && mv "$tmp" "$dest"
  echo "stored: $name ($(wc -c < "$dest") bytes)"
  exit 0
fi

# get-secret <nome>: legge SOLO i nomi listati in .get-secret-allowlist
# (una riga per nome). Consenso ppezz 2026-11-07 per redis.nc.new (rotazione
# worker preview). Aggiungere un nome = editare l'allowlist, non il wrapper.
if [[ "$cmd" =~ ^get-secret[[:space:]]+([A-Za-z0-9][A-Za-z0-9._-]*)$ ]]; then
  name="${BASH_REMATCH[1]}"
  allow="$SECDIR/.get-secret-allowlist"
  if [ -f "$allow" ] && grep -qx "$name" "$allow" && [ -f "$SECDIR/$name" ]; then
    cat "$SECDIR/$name"
    exit 0
  fi
  echo "denied: secret '$name' is not get-secret-allowlisted" >&2
  exit 1
fi

echo "denied: only tail/cat of messages.log, store-secret <name> or get-secret <name> is allowed here" >&2
exit 1
