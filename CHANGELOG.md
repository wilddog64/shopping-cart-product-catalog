# Changelog

## [Unreleased]

### Changed
- Creating, changing and deleting products and changing their inventory needs a signed-in user with the `catalog-admin` or `platform-admin` role, as `docs/api/README.md` describes. With `OAUTH2_ENABLED=false` these four routes answer 403. Reading products is unchanged.

### Removed
- `product-catalog-nodeport` Service removed (security).

### Added
- `.github/workflows/dependabot-automerge.yml`: auto-merge Dependabot minor/patch version updates and all security updates (any semver, via `alert-lookup`) with `gh pr merge --auto --squash` once required CI checks pass; **non-security** major bumps stay open for review (`dependabot/fetch-metadata` pinned to v2.3.0; `pull_request_target` scoped to `main`, job-level least-privilege permissions, gated on the PR author, no PR-head checkout)
- `.github/dependabot.yml`: Dependabot scheduled version updates for Python dependencies, Docker base images, and GitHub Actions (weekly; minor/patch grouped, majors separate). Repository-level Dependabot security updates (immediate advisory-triggered PRs) are enabled separately as a repo setting — together they close the first-mile CVE gap so a flagged app dependency opens an update PR that CI builds into a clean image
- `.githooks/pre-push`: pre-push hook to block accidental direct pushes from feature branches to main; bypass with `ALLOW_MAIN_PUSH=1`
- ExternalSecret resource (`k8s/base/externalsecret.yaml`) provisioning `product-catalog-secrets` from Vault — pulls DB credentials from `secret/data/postgres/products` and RabbitMQ credentials from `secret/data/rabbitmq/default`; fixes `CreateContainerConfigError` on fresh cluster deploys with ESO+Vault
- Python-based seed Job generating 1,000 products across 4 categories × 20 subcategories (50 each with deterministic UUIDs)
- GIN full-text search index on `name || description || category`; wired `?q=` query param to `GET /api/products` for search results
- Product image URLs point to MinIO via nginx proxy (`/minio/product-images/<subcategory>.jpg`); deterministic prices and quantities
- CI integration test job with real PostgreSQL service container to catch schema regressions on every PR; runs `make test-integration` with `ENVIRONMENT=sandbox`

### Fixed
- **Dependabot auto-merges now build an image.** Auto-merge was enabled with `GITHUB_TOKEN`, so the merge
  was made as `github-actions`, and GitHub starts no workflow for that push: dependency and base-image fixes
  reached `main` but no image. Auto-merge is now enabled with a GitHub App installation token
  (`AUTOMERGE_APP_CLIENT_ID` / `AUTOMERGE_APP_PRIVATE_KEY`), whose merge push runs the normal build.
- `.github/workflows/ci.yml`: forward `PROMOTER_SSH_KEY` to the reusable `shopping-cart-infra/.github/workflows/build-push-deploy.yml`. The publish job passed `PACKAGES_TOKEN`, `COSIGN_KEY` and `COSIGN_PASSWORD` but not the promoter key, so the promote step wrote an empty key file and died at `Load key "~/.ssh/promoter_key": error in libcrypto`. The image built, pushed and was attested correctly every time — only the git promotion of `newTag:` in `k8s/base/kustomization.yaml` failed, and because that step is `continue-on-error: true` and the publish job is skipped on pull requests, no PR could reveal it. Broken for six consecutive pushes to `main` from 2026-08-12: this repo was never onboarded in the 2026-08-09 SSH-promoter rollout, which enumerated no repo list, and a Dependabot pin bump then imported the breaking change green on 2026-08-12. Requires the `sc-image-promoter` write deploy key and the `PROMOTER_SSH_KEY` secret, both added 2026-09-21; deploy keys are per-repo and are not interchangeable between the sibling services.
- Recreate products table on schema mismatch in non-production environments — `init_db()` now detects old schema (INTEGER PK, `inventory_count`, no `currency`) and drops/recreates the table; logs warning and skips DROP when `ENVIRONMENT=production` to prevent accidental data loss
- Bump product-catalog image tag to sha-6ca5e88d to deploy init_db fix (products_search_vector function); unblocks ArgoCD sync by ensuring function exists at startup
- Move `products_search_vector` IMMUTABLE SQL function creation into `init_db()` in `database.py` so it is always present at app startup; removes function creation from PostSync job (only `CREATE INDEX IF NOT EXISTS` remains in fts-index-job.yaml); fixes 500 errors on `GET /api/products?q=...` during the ArgoCD sync window
- `src/product_catalog/routers/products.py`: add `ORDER BY id` to list query — without it, PostgreSQL returns rows in heap order (all laptops on page 1 because they were inserted first by the seed job)
- `.github/workflows/ci.yml`: bump pinned `shopping-cart-infra` SHA from `999f8d7` to `dd7496b` — old SHA referenced `trivy-action@0.30.0` which no longer resolves, blocking all image builds since PR #23 merged
- `k8s/base/service.yaml`: set ClusterIP `port` to 8082 to match frontend nginx upstream config at `/api/products → product-catalog.shopping-cart-apps.svc.cluster.local:8082`; port was 80, causing kube-proxy to drop requests and produce 504 on every API call
- `k8s/base/namespace.yaml` (deleted), `k8s/base/kustomization.yaml`: remove duplicate `Namespace/shopping-cart-apps` definition — namespace is now owned by the dedicated `shopping-cart-namespace` ArgoCD Application in k3d-manager; resolves `SharedResourceWarning` that kept this app `OutOfSync`
- Align k8s manifests with data-layer: correct DATABASE_USER, DATABASE_PASSWORD, RABBITMQ_USER, RABBITMQ_PASSWORD, fix DATABASE_HOST to postgresql-products.shopping-cart-data.svc.cluster.local, fix readiness probe path /health/ready→/health
- CI workflow: bump the `build-push-deploy.yml` reusable workflow from `af4b053d` to `98b10f05` (shopping-cart-infra #107). The old promote step fell back to `git pull --rebase` when the image-tag commit-back raced another promotion; two promotions always rewrite the same `newTag:` line, so the rebase conflicted every time and a rerun could never recover. The new step re-fetches the tip, resets onto it and reapplies the tag in a bounded retry loop, and skips when the pinned tag already belongs to a newer commit, so an older build can never move `newTag` backwards. First live run: shopping-cart-payment #83 (main run 37088705440 promoted on attempt 1)
- `src/product_catalog/config.py`: build the database URL as `postgresql+psycopg2://` instead of a bare `postgresql://`. `pyproject.toml` leaves `sqlalchemy` unbounded above, and SQLAlchemy 2.1 changed the default DBAPI for a bare `postgresql://` URL from psycopg2 to psycopg (v3), which this project does not install, so CI moved from 2.0.54 to 2.1.3 and every unit test importing `product_catalog.database` plus the schema self-heal integration job failed with `No module named 'psycopg'` (first seen on Dependabot #56, 2026-09-28). Naming the driver is correct on both 2.0 and 2.1; `tests/unit/test_config.py` asserts the engine resolves to psycopg2

### Changed
- Reduce deployment replicas from 2 to 1 for dev/test environment; delete HPA (`minReplicas: 2` was scaling pods back up on single-node cluster); will reintroduce in v1.1.0 EKS
- `k8s/base/deployment.yaml`: set rolling update to `maxSurge: 0` / `maxUnavailable: 1` (recreate-style) so rollouts complete on the single-node Hostinger cluster instead of wedging with an unschedulable surge pod

## [0.1.0] - 2026-03-14

### Added
- FastAPI product catalog service with SQLAlchemy ORM
- Product CRUD endpoints (list, get, create, update, delete)
- OAuth2/OIDC JWT validation via Keycloak JWKS
- Security middleware: rate limiting, security headers
- RabbitMQ event publisher (InventoryUpdatedEvent)
- Prometheus metrics, health/readiness/liveness probes
- Dockerfile (multi-stage, python:3.11-slim with security upgrades)
- Kubernetes manifests (Deployment, Service, ConfigMap)
- GitHub Actions CI: ruff + mypy lint gate + build/test + Trivy + ghcr.io push
- Branch protection (1 required review + CI status check)
