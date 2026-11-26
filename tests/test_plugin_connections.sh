#!/bin/bash
# Test plugin connections, status, and OAuth auth URL redirects.
# Run from project root: bash tests/test_plugin_connections.sh

BASE="http://localhost:8006/api/integrations-svc"
USER_ID="d7130f25-5ba9-4e25-8be6-fc9054c1f292"
INTERNAL_SECRET="change-me-internal-secret"

echo "=== Fetching JWT ==="
JWT=$(curl -s -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"sunilbkunkekar@gmail.com","password":"Apple@19"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))")
if [ -z "$JWT" ]; then echo "ERROR: Could not get JWT"; exit 1; fi
echo "  JWT obtained"

echo ""
echo "=== set_user_connection for all plugins ==="
for plugin in gmail google_drive google_cal jira slack teams; do
  resp=$(curl -s -X PUT "$BASE/connections/$plugin" \
    -H "Content-Type: application/json" \
    -H "X-User-Id: $USER_ID" \
    -H "X-Internal-Secret: $INTERNAL_SECRET" \
    -d '{"is_active":true}')
  echo "  $plugin: $resp"
done

echo ""
echo "=== STATUS after connections set ==="
curl -s "$BASE/status" \
  -H "X-User-Id: $USER_ID" \
  -H "X-Internal-Secret: $INTERNAL_SECRET"

echo ""
echo ""
echo "=== OAuth auth URL redirects ==="
for plugin in gmail google_cal google_drive jira slack teams; do
  loc=$(curl -s -o /dev/null -w "%{redirect_url}" "$BASE/$plugin/auth?token=$JWT")
  if [ -z "$loc" ]; then
    resp=$(curl -s "$BASE/$plugin/auth?token=$JWT")
    echo "  $plugin: $resp"
  else
    echo "  $plugin: -> ${loc:0:80}..."
  fi
done
