#!/usr/bin/env bash
# One-minute start: generate tokens if needed, optionally seed a team
# template, print the dashboard address, and run the gateway.
#   ./run.sh                 # just run
#   ./run.sh --seed video    # also seed the video team template
#   GW_DEMO=1 ./run.sh       # read-only demo with sample data
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
PORT="${GW_PORT:-8787}"
BIND="${GW_BIND:-127.0.0.1}"

if [ ! -f tokens.json ]; then
  python3 - <<'PY'
import json, secrets
tokens = {a: secrets.token_urlsafe(32) for a in ("owner", "coordinator")}
with open("tokens.json", "w") as f:
    json.dump(tokens, f, indent=2)
print("토큰 생성 완료: tokens.json (권한 600)")
PY
  chmod 600 tokens.json
fi

SEED=""
if [ "${1:-}" = "--seed" ]; then SEED="${2:-video}"; fi

echo "──────────────────────────────────────────────"
echo "  PocketCrew — 에이전트 그룹웨어"
echo "  대시보드:  http://127.0.0.1:$PORT/dashboard"
echo "  데모 체험: GW_DEMO=1 ./run.sh"
echo "  휴대폰·PC 어디서나: README의 '어디서나 제어' 참고"
echo "──────────────────────────────────────────────"

if [ -n "$SEED" ]; then
  GW_BIND="$BIND" GW_PORT="$PORT" python3 gateway.py &
  GW_PID=$!
  trap 'kill $GW_PID 2>/dev/null || true' EXIT
  for _ in $(seq 1 30); do
    curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && break
    sleep 0.3
  done
  python3 - "$SEED" "$PORT" <<'PY'
import json, sys, urllib.request
seed, port = sys.argv[1], sys.argv[2]
token = json.load(open("tokens.json"))["owner"]
req = urllib.request.Request(
    f"http://127.0.0.1:{port}/templates/{seed}/apply", method="POST",
    data=b"{}", headers={"Authorization": f"Bearer {token}",
                         "Content-Type": "application/json"})
r = json.loads(urllib.request.urlopen(req).read())
print(f"팀 템플릿 '{seed}' 적용 완료: 목표 #{r['goal_id']}, "
      f"에이전트 {len(r['agents'])}명")
print("대시보드 '새 일감' 탭에서 각 에이전트 연결 프롬프트를 복사하세요.")
PY
  wait $GW_PID
else
  exec env GW_BIND="$BIND" GW_PORT="$PORT" python3 gateway.py
fi
