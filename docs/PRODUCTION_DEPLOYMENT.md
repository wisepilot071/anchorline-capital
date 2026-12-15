# Production deployment

Vercel hosts only the Next.js frontend. Deploy the existing backend image on persistent infrastructure with PostgreSQL 17, one API process, two workers and one scheduler. The existing docker-compose.yml is the reference topology.

## Release order
1. Provision persistent PostgreSQL and backups. Configure backend secrets using .env.example, not Git or frontend variables. Keep paper-only execution.
2. Run `alembic upgrade head && python -m anchorline.bootstrap` once before starting services.
3. Start API, two workers and scheduler using the existing Compose commands. Verify API /api/ready, database connectivity and worker/scheduler heartbeats.
4. Protect the API and dashboard before exposing any family data. OPEN_DASHBOARD_ACCESS=true is not appropriate for an unrestricted public endpoint. The existing automatic session flow needs an authenticated gateway or a proper login implementation before changing that flag. Verify direct API access cannot bypass the gateway.
5. Expose the API via an authenticated/protected HTTPS architecture compatible with server-side Vercel requests. Never expose PostgreSQL. Set API_INTERNAL_URL to the actual HTTPS origin in Vercel preview and production as appropriate. Do not use localhost or a placeholder.
6. Use the repository's documented Node 24 runtime; confirm Vercel settings and frontend root. Run node --test tests/deployment-config.test.mjs, npm run typecheck, and npm run build from frontend with the real origin configured.
7. Test role/family isolation, real provider connectivity, report delivery, queue recovery, heartbeat freshness, duplicate job prevention and mandatory exit workflows in a paper-only test environment before promotion.

## Rollback and monitoring
Keep the last working deployment, review database migration compatibility before rollback, and monitor API readiness and worker/scheduler heartbeats independently of frontend traffic. Never treat a READY frontend as evidence that backend services work.

## Outstanding
Backend hosting, actual origin, credentials, authentication architecture and end-to-end verification are required; this document does not provision infrastructure.
