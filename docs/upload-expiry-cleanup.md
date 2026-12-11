# Upload expiry and scheduled cleanup

## Cause and unchanged API contract

An owner lock already serialized upload initiation, but the quota queries counted
expired reservations. Both B2 initiation and local multipart initiation now count
only reservations with `expires_at > now`, using one timestamp for count and bytes.
Undeleted media still counts toward physical storage usage until cleanup succeeds.
Active queued/processing sessions still count. No schema migration is required.

- `429 quota_exceeded`: active pending-session or byte quota is full. This is not
  the authentication/rate-limiter error; FE must preserve the response `code`.
- `410 upload_expired` on direct-upload replay/complete: initiate again with a
  **new Idempotency-Key**, upload to the new ticket, then confirm that upload ID.
- Replaying a completed upload returns its existing session. An expired ticket
  cannot create another session, including when expiry occurs during B2 copying.

Quota errors retain the existing envelope, e.g.
`{"code":"quota_exceeded","detail":"Kuota video atau antrean latihan penuh.","requestId":"..."}`.
No FE endpoint changes are needed. Internal maintenance is omitted from OpenAPI.

## Hosting evidence and automatic cleanup

Read-only inspection on 2026-12-11 found the production Vercel project on Hobby
with `crons.definitions=[]`: no scheduled cleanup was deployed. The database had
two expired reservations (7,324,178 bytes), no queued/processing sessions, and
40 expired, undeleted media records. This explains the retention backlog.

The repository and private release generator now include:

```json
{"crons":[{"path":"/internal/cleanup","schedule":"0 20 * * *"}]}
```

This runs daily at 20:00 UTC (03:00 WIB); Hobby delivery can vary within the hour.
It uses the existing official cleanup service: batches of 100 expired
reservations/media by default, then orphan reconciliation. It preserves job
lease protection, owner locking, and evaluation/session history. Active media is
not selected. Each successful object deletion is committed independently;
storage failures leave rows retryable. Responses report `storageFailures` and
`deadlineReached`, rather than claiming the entire backlog was removed.

The cooperative 200-second budget leaves headroom under the unchanged 300-second,
2048 MB function. A storage operation already in progress may finish after that
budget; invocation termination still leaves uncommitted records retryable.
Cleanup does not execute analysis or claim jobs and needs no laptop worker.
Daily batches are not a guarantee of deletion exactly 24 hours after upload:
access expires independently, and physical deletion can lag until a successful
batch. Monitor backlog and failures; a growing backlog needs additional batches
or a more frequent scheduler supported by the hosting plan.

See [Vercel cron limits](https://vercel.com/docs/cron-jobs/usage-and-pricing)
and [cron authentication](https://vercel.com/docs/cron-jobs/manage-cron-jobs).

## Private release and rollback

1. Merge the reviewed PR only after checks pass. Keep Git production autodeploy
   disabled. No migration is needed; required schema remains `0009`.
2. Generate a long random `CRON_SECRET` privately and add it to the Vercel
   production environment. Never put its value in Git, logs, PRs, or FE variables.
   Vercel sends it as `Authorization: Bearer ...`. Missing/short configuration
   returns `503 cleanup_not_configured`; missing/wrong authentication returns 401.
3. Build with `python -m scripts.prepare_inline_release` using the existing
   privately stored pose/Coach artifacts and their checksums. The generated
   `vercel.json` must contain the cron definition above. Preserve the deployment
   overrides `UPLOAD_ANALYSIS_EXECUTION=inline`, `STORAGE_ADAPTER=b2`,
   `ANALYSIS_MODE=coach-reference`, and the established private model checksums.
   Keep pool size 1, overflow 0; the five-connection provider limit is global,
   including cron and all Vercel instances.
4. Test the private Preview package: public maintenance access must fail and
   `/health/ready` must pass. Cron scheduling itself activates on production.
   An authenticated maintenance invocation deletes eligible expired objects;
   do not run an unrestricted invocation as a read-only smoke test.
5. Coordinate FE handling of `quota_exceeded`, deploy the private package, verify
   the production project's actual cron definitions, then inspect cron logs and
   the expired-row backlog after its first run. Keep inline mode enabled.
6. Rollback by promoting the previous private production deployment. Verify its
   cron definitions too; disable the new schedule if needed. Deleted expired
   objects cannot be restored by code rollback. Evaluation history is retained.

Until step 5 happens, the scheduler is **prepared, not active in production**.

## Targeted operational recovery

Use the official CLI for exactly the reviewed expired reservation IDs:

```powershell
.\.venv\Scripts\python.exe -m scripts.cleanup_media --env-file .env.worker --once --reservations-only --reservation-id <ID-1> --reservation-id <ID-2>
```

Verify the selected environment points to B2 and the intended database privately.
The scoped mode rechecks expiry while holding the owner lock, skips active
reservations, and never scans media or orphans. It deletes unlinked expired
staging/final objects before removing a reservation. DirectUpload idempotency
records remain, so an old key continues to return expiry instead of being reused.
Take a private row snapshot beforehand and verify selected IDs, active
reservations, session/evaluation counts, and media metadata afterward. Do not
run an unscoped cleanup to recover only these two reservations.


## Recovery and validation evidence (2026-12-11)

The two reviewed production reservations were recovered through scoped
`cleanup_once`: 2 deleted, 0 storage failures. Before/after verification showed
unchanged active-reservation count and unchanged DirectUpload, media, training
session, and evaluation counts. The 40 expired media records remain for the
scheduled cleanup after release. No production deployment or schema change was
performed as part of this recovery.

Validation performed natively: full SQLite/default suite 530 passed, 25 skipped;
separate disposable MySQL suite 42 passed, including concurrent count/byte
quotas, complete idempotency, job leases, and migration checks. After the final
maintenance/deadline assertions, the targeted suite passed 11 tests (2 MySQL-only
cases skipped in that SQLite run). Ruff fatal-error checks, changed-file format
checks, OpenAPI snapshot check, and git diff whitespace checks passed. The
private Linux package was built successfully with unchanged pose/Coach checksums
and its generated configuration includes the cron definition.
