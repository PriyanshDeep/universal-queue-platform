# Universal Queue Platform

A multi-tenant queue management platform where different kinds of organizations can create their own queues.

## Phase 1: Foundation

- FastAPI application
- SQLite development database
- SQLAlchemy data models
- Basic dashboard and health endpoint

## Setup (Windows)

1. Install Python 3.11 or newer.
2. Open this folder in VS Code.
3. Open the VS Code terminal and run:

```powershell
py -m venv .venv
.venv\Scripts\activate
py -m pip install -r requirements.txt
copy .env.example .env
py -m uvicorn app.main:app --reload
```

4. Open http://127.0.0.1:8000

API documentation: http://127.0.0.1:8000/docs

The SQLite database is for local development only. Before production, configure PostgreSQL, migrations, authentication, tenant isolation tests, backups and deployment secrets.
