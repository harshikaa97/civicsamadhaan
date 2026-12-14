# Local smoke-test data

Rows created in the local development database (`civicsamadhaan`) while checking
the Milestone 1 status history over HTTP. They are not production data. Delete
them before any real data is loaded or imported.

| What | Identifier | Notes |
| --- | --- | --- |
| Citizen | `smoke-1797255858@example.com` (`59c9f862-3060-4c36-8604-96f241202a2b`) | made by `POST /auth/register` |
| Officer | `officer.smoke@example.com` (`bd4e47b7-fbea-4ee9-89a5-b0f3e93be98e`) | made with `app.scripts.create_user`; local password is in `%TEMP%\civicsamadhaan-officer-credentials.txt` |
| Complaint | `15031d4b-86b0-42fc-8fe4-fdfe7eab0820`, "Broken streetlight near the market" | filed by the citizen, moved `submitted` → `under_review` → `resolved` by the officer |
| History | 3 rows for the complaint above | one filing row, two status changes |

There were no rows in `login_attempts` (every login succeeded).

## Cleanup

Delete the history first, then the complaint, then the users. The history table
cascades from `grievances`, but the statement is explicit so the intent is clear.
`grievances.reporter_id` is RESTRICT, so the users cannot go before the complaint.

```sql
BEGIN;

DELETE FROM grievance_status_history
WHERE grievance_id = '15031d4b-86b0-42fc-8fe4-fdfe7eab0820';

DELETE FROM grievances
WHERE id = '15031d4b-86b0-42fc-8fe4-fdfe7eab0820';

DELETE FROM users
WHERE id IN (
    '59c9f862-3060-4c36-8604-96f241202a2b',
    'bd4e47b7-fbea-4ee9-89a5-b0f3e93be98e'
);

COMMIT;
```

Run it with:

```bash
docker exec civicsamadhaan-db-1 psql -U civic -d civicsamadhaan
```

Delete `%TEMP%\civicsamadhaan-officer-credentials.txt` at the same time.

The automated suite is not affected: it runs against a throwaway
testcontainers database, never this one.
