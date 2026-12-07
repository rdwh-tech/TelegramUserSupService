# Panel WebSocket contract

Connect to `GET /ws?token=<access_token>&companyId=<uuid>` with a valid user access token. Non-browser clients may send `Authorization: Bearer <access_token>` instead of the `token` query parameter. A user without a company may omit `companyId` to receive personal invitation events. A company user must use their own company ID if the parameter is present. Use `wss://` outside local development and exclude the token query parameter from reverse-proxy access logs.

The server returns `401` for an invalid or expired token and `403` for an incompatible company or role. It rechecks the session and role every 30 seconds and before each notification. Blocked users and revoked sessions lose the connection. A reassigned operator stops receiving messages for that ticket immediately.

Each text frame is a JSON object with `type` and `payload` fields. The payload uses the public API's camelCase names:

| `type` | `payload` fields | Audience |
| --- | --- | --- |
| `ticket.created` | `ticket` (queue card including nullable `slaStatus`) | L1 queue and company admins |
| `ticket.assigned` | `ticketId`, `assignedTo` | Current line and company admins |
| `ticket.status_changed` | `ticketId`, `status`, `previousStatus` | Current line, previous line on escalation, and company admins |
| `chat.message_received` | `ticketId`, `message` | Assigned operator and company admins |
| `chat.delivery_updated` | `ticketId`, `messageId`, `deliveryStatus` | Assigned operator and company admins |
| `sla.metrics_updated` | `ticketId`, `slaStatus`, `calculatedAt` | Assigned operator or current queue, and company admins |
| `sla.breached` | `ticketId`, `metric`, `breachedAt` | Assigned operator or current queue, and company admins |
| `operator.invited` | `companyId`, `operatorId` | Invited user only |

Delivery is a prompt to refresh the relevant REST resource. Frames are not a durable history or an acknowledgement channel; after reconnect, reload queue, ticket and messages over REST. The API consumes durable `api.sla.#` events from analytics and broadcasts them through `realtime.sla.#` so every live API instance can notify its own connections. Other notifications come from existing transactional outbox events. An absent `ticket_sla_metrics` row is returned as `slaStatus: null` and is sorted after computed SLA states in the queue.
