#!/bin/bash
# Full end-to-end plugin connection test
# Run: bash tests/test_e2e_plugin_connect.sh

JWT=$(curl -s -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"sunilbkunkekar@gmail.com","password":"Apple@19"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))")
USER_ID="d7130f25-5ba9-4e25-8be6-fc9054c1f292"
INTERNAL_SECRET="change-me-internal-secret"
BASE="http://localhost:8006/api/integrations-svc"

echo "=== 1. Uninstall gmail (set is_active=false) ==="
curl -s -X PUT "$BASE/connections/email" \
  -H "Content-Type: application/json" \
  -H "X-User-Id: $USER_ID" \
  -H "X-Internal-Secret: $INTERNAL_SECRET" \
  -d '{"is_active":false}'
echo ""

echo "=== 2. Status after uninstall ==="
curl -s "$BASE/status" \
  -H "X-User-Id: $USER_ID" \
  -H "X-Internal-Secret: $INTERNAL_SECRET"
echo ""

echo "=== 3. Gmail auth URL (start OAuth) ==="
AUTH_URL=$(curl -s -o /dev/null -w "%{redirect_url}" "$BASE/gmail/auth?token=$JWT")
echo "  -> ${AUTH_URL:0:100}..."

echo ""
echo "=== 4. Simulate callback: store token via RabbitMQ ==="
docker exec integrations /opt/app/.venv/bin/python3 -c "
import asyncio, os
os.environ.setdefault('RABBIT_URL', 'amqp://guest:guest@rabbit:5672/?frameMax=131072')
async def run():
    from sharedlib.communication.call_service import acall_service
    r = await acall_service(
        request_data={'method':'oauth_token_upsert','request':{
            'user_id':'$USER_ID','provider':'gmail',
            'access_token':'simulated_access_token',
            'refresh_token':'simulated_refresh_token',
            'expires_at':'2026-12-01T00:00:00+00:00',
            'scopes':'https://mail.google.com/',
        }},
        destination='wl_user_exchange', source='wl_integrations_exchange',
    )
    print('  STORE:', r.get('code'), r.get('response'))
asyncio.run(run())
"

echo ""
echo "=== 5. Re-activate plugin_connection ==="
curl -s -X PUT "$BASE/connections/email" \
  -H "Content-Type: application/json" \
  -H "X-User-Id: $USER_ID" \
  -H "X-Internal-Secret: $INTERNAL_SECRET" \
  -d '{"is_active":true}'
echo ""

echo "=== 6. Status after reconnect ==="
curl -s "$BASE/status" \
  -H "X-User-Id: $USER_ID" \
  -H "X-Internal-Secret: $INTERNAL_SECRET"
echo ""

echo "=== 7. Retrieve token via RabbitMQ ==="
docker exec integrations /opt/app/.venv/bin/python3 -c "
import asyncio, os
os.environ.setdefault('RABBIT_URL', 'amqp://guest:guest@rabbit:5672/?frameMax=131072')
async def run():
    from sharedlib.communication.call_service import acall_service
    r = await acall_service(
        request_data={'method':'oauth_token_get_raw','request':{'user_id':'$USER_ID','provider':'gmail'}},
        destination='wl_user_exchange', source='wl_integrations_exchange',
    )
    resp = r.get('response',{})
    print('  GET gmail: code=', r.get('code'), 'access=', str(resp.get('access_token',''))[:30])
asyncio.run(run())
"

echo ""
echo "=== 8. Integrations logs (last 10) ==="
docker logs integrations --tail=10 2>&1
