# user — User Service

Handles user registration, login, JWT token issuance, and profile management.

**Port:** `8005`

## Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/user-svc/ping` | Health check |
| `POST` | `/api/user-svc/register` | Register new user |
| `POST` | `/api/user-svc/login` | Login → access + refresh tokens |
| `POST` | `/api/user-svc/refresh` | Refresh access token |
| `GET` | `/api/user-svc/me` | Get own profile |
| `PUT` | `/api/user-svc/me` | Update own profile |
| `PUT` | `/api/user-svc/me/password` | Change password |
| `GET` | `/api/user-svc/users` | List all users (admin) |
| `PUT` | `/api/user-svc/users/{id}/role` | Update user role (admin) |
| `DELETE` | `/api/user-svc/users/{id}` | Deactivate user (admin) |

## Development

```bash
make env
make run        # hot reload on :8005
make test
make lint
make migrate
make migrations message="add avatar"
```

## Shared database migration order

The user and session services have separate migration chains. For a fresh install, run this
service's `make migrate`, then `session`'s `make migrate`, followed by
`make backfill-plugin-tenants` from the `session/` directory. If the session chain runs first,
run the same backfill after the user chain is applied. See `session/README.md` for details.

## Key files

```
package/app/
├── handlers/
│   ├── user_handlers.py    # Router (all endpoints wired)
│   ├── user_register.py    # POST /register
│   ├── user_login.py       # POST /login
│   ├── user_get_single.py  # GET /me
│   ├── user_update.py      # PUT /me
│   ├── user_get_all.py     # GET /users
│   └── user_delete.py      # DELETE /users/{id}
├── security.py             # bcrypt + JWT helpers
└── settings.py
```

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `JWT_SECRET_KEY` | `change-me` | JWT signing secret |
| `JWT_ALGORITHM` | `HS256` | JWT algorithm |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `60` | Access token TTL |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `7` | Refresh token TTL |
