# session — Session Service

Manages chat sessions and message history, scoped per user.

**Port:** `8002`

## Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/session-svc/ping` | Health check |
| `POST` | `/api/session-svc/session` | Create new session |
| `GET` | `/api/session-svc/session/{id}` | Get session metadata |
| `GET` | `/api/session-svc/sessions` | List user's sessions |
| `DELETE` | `/api/session-svc/session/{id}` | Delete session + messages |
| `GET` | `/api/session-svc/history/{id}` | Get message history |

## Development

```bash
make env
make run        # hot reload on :8002
make test
make lint
make migrate
make migrations message="add title column"
```

## Key files

```
package/app/
├── handlers/
│   ├── session_handlers.py      # Router (all endpoints wired)
│   ├── session_create.py        # POST /session
│   ├── session_get_single.py    # GET /session/{id}
│   ├── session_get_all.py       # GET /sessions
│   ├── session_delete.py        # DELETE /session/{id}
│   └── session_get_history.py   # GET /history/{id}
└── settings.py
```

## Database migration ordering (shared database)

The `user` and `session` services own separate Alembic chains even though they share a database.
The session chain must not require the `users` table to exist when its plugin-data tables are created.
For a new installation, run both chains and then complete the tenant backfill:

```bash
cd user && make migrate
cd ../session && make migrate
make backfill-plugin-tenants
```

Running the session chain before the user chain is also supported. In that order, revision `0014`
skips owner-to-tenant backfill when `users` is absent, leaves existing rows in the `default` tenant,
and emits a warning. After the user chain has run, execute `make backfill-plugin-tenants` from this
service directory. The backfill is idempotent and does not print the database URL. Do not expose
`default`-tenant rows to users as a substitute for completing a deferred backfill.

## Notes

- Sessions are scoped by `X-User-Id` header (injected by gateway)
- Messages cascade-delete when session is deleted
- `updated_at` is bumped on every new assistant message
