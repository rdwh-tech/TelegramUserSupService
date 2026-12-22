#!/usr/bin/env bash
# Run after docker compose up --wait proxy. Does not need Telegram credentials.
set -euo pipefail
base="http://127.0.0.1:${PUBLIC_PORT:-8080}"
id=00000000-0000-4000-8000-000000000001
html=$(curl -fsS "$base/mini/$id?ticket=$id")
grep -q 'telegram-web-app.js' <<< "$html"
bundle=$(grep -oE '/mini/assets/[-A-Za-z0-9_]+\.js' <<< "$html" | head -1)
curl -fsS "$base$bundle" -o /dev/null
status() {
    curl -sS -o /dev/null -w '%{http_code}' "$base$1"
}
[[ $(status /mini/assets/not-found.js) == 404 ]]
[[ $(status /api/miniapp/v1/home) == 401 ]]
[[ $(status /internal/bot/v1/config) == 404 ]]
[[ $(status /login) == 200 ]]
echo 'Mini App routing, web login and API isolation passed'
