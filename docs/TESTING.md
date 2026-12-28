# Testing

## Quick Reference

```bash
pytest                                              # Local (SQLite, fast)
pytest --ds=chatbot_server.test_settings_postgres   # Local (PostgreSQL)
```

## Strategy

- **Local development**: SQLite in-memory (fast, no setup)
- **CI**: PostgreSQL (matches production, catches DB-specific issues)

## Local PostgreSQL Setup (Optional)

```bash
createdb ai_chatbot_test
pytest --ds=chatbot_server.test_settings_postgres
```

## Git Hooks

- **pre-commit**: Runs ruff linting on staged Python files

## Widget and Browser Tests

```bash
node --test tests/*.test.js            # widget logic
npx playwright test --project=chrome   # behaviour tests; the servers are mocked
```

`e2e/research-live-server.spec.js` is the exception: it runs the real Django server and research
worker with a scripted model and no outside service. It needs `server/requirements.txt`
installed (`server/venv` is used when there) and Postgres at `DB_HOST`/`DB_PORT` (default
127.0.0.1:55442, `DB_USER`/`DB_PASSWORD` test/test), with a user that may create databases. It
makes and drops its own database. Without Postgres it is skipped; `RESEARCH_LIVE=required`
(set in CI) makes that a failure.
