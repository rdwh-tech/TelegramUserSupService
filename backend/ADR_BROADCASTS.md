# ADR 0001: Broadcast campaign snapshot and progress

Status: accepted for API-08.

Starting a campaign creates its row, copies the company's client IDs and current Telegram chat IDs into `broadcast_recipients`, stores the count, and enqueues `broadcast.requested` in one PostgreSQL transaction. New clients and later chat changes therefore do not alter an active campaign. A company-scoped unique request key makes retries of the admin request return the same campaign without a second event.

The bot reads the immutable snapshot in UUID order through a cursor containing the campaign and last client IDs. The cursor is an opaque paging token, not an authorization credential; the service token and tenant-scoped repository check every request. Pages are limited to 500 recipients.

Progress callbacks contain cumulative `sent` and `failed` counts. A row lock serializes updates; older lower counts cannot reduce stored values. Counts cannot exceed the snapshot total, and `finished=true` completes the campaign only when all recipients are accounted for. A repeated callback after completion leaves the completion time unchanged.
