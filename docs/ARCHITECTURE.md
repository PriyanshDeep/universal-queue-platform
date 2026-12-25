# Architecture decisions

- Multi-tenant data model: organizations own businesses; memberships connect users to organizations.
- Business-neutral queues: queue fields and entry custom_data support different workflows without hardcoding professions.
- SQLite is for local development only; PostgreSQL is the intended production database.
- Phase 1 uses create_all for quick local startup. Introduce Alembic migrations before evolving shared or production databases.
- Security requirements before launch: authentication, authorization on every tenant-scoped query, validation, rate limiting, secure secrets, backups and audit review.
