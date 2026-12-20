#!/usr/bin/env bash
# PocketCrew gateway installer: generate tokens, optionally register a
# systemd user service. Safe to re-run; existing tokens are kept.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

if [ ! -f tokens.json ]; then
  python3 - <<'PY'
import json, secrets
agents = ["owner", "coordinator"]
tokens = {a: secrets.token_urlsafe(32) for a in agents}
with open("tokens.json", "w") as f:
    json.dump(tokens, f, indent=2)
print("generated tokens.json (owner + coordinator)")
PY
  chmod 600 tokens.json
fi

PORT="${GW_PORT:-8787}"
BIND="${GW_BIND:-127.0.0.1}"

if [ "${1:-}" = "--service" ]; then
  mkdir -p ~/.config/systemd/user
  cat > ~/.config/systemd/user/pocketcrew.service <<EOF
[Unit]
Description=PocketCrew agent groupware gateway
After=network-online.target

[Service]
WorkingDirectory=$DIR
Environment=GW_BIND=$BIND
Environment=GW_PORT=$PORT
ExecStart=/usr/bin/python3 $DIR/gateway.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now pocketcrew.service
  sleep 1
  curl -fsS "http://127.0.0.1:$PORT/health"
  echo
  echo "service: pocketcrew (systemctl --user status pocketcrew)"
else
  echo "run it with:  GW_BIND=$BIND GW_PORT=$PORT python3 gateway.py"
  echo "or install a systemd user service:  ./install.sh --service"
fi
echo "dashboard: http://127.0.0.1:$PORT/dashboard"
echo "tokens: $DIR/tokens.json (chmod 600; distribute per-agent tokens from there)"
