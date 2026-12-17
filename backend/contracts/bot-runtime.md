# Local Telegram worker contract

Only the API and bot share the runtime directory. The API listens on a Unix
socket there. This endpoint must never be mounted on the TCP router or nginx.

GET /v1/bindings returns a JSON array with company_id (UUID), bot_token
(Telegram secret) and service_token (temporary internal Bearer credential).
An empty array stops all workers. The supervisor polls every five seconds.
A failed read preserves workers for at most 30 seconds. Credentials expire
after 30 seconds without refresh, on API restart or removal from the snapshot.
Do not log responses, cache secrets on disk or pass them on command lines.
