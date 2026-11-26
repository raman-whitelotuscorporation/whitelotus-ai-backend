#!/bin/bash
# Generates a fresh Google Calendar OAuth URL and opens it in the browser.
# Run: bash tests/connect_google_cal.sh

JWT=$(curl -s -X POST http://localhost:8000/api/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email":"sunilbkunkekar@gmail.com","password":"Apple@19"}' \
  | python3 -c "import sys,json; print(json.load(sys.stdin).get('access_token',''))")

if [ -z "$JWT" ]; then echo "ERROR: Could not get JWT"; exit 1; fi

AUTH_URL=$(curl -s -o /dev/null -w "%{redirect_url}" \
  "http://localhost:8006/api/integrations-svc/google_cal/auth?token=$JWT")

echo "Open this URL in your browser to connect Google Calendar:"
echo ""
echo "$AUTH_URL"
echo ""

# Auto-open on macOS
open "$AUTH_URL" 2>/dev/null || true
