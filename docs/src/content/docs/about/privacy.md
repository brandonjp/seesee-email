---
title: Privacy & Compliance
description: What SeeSee stores, retention policies, and GDPR considerations.
---

SeeSee is self-hosted — your email data stays on your server. This page covers what data is stored, how to control it, and how SeeSee supports GDPR compliance.

## What SeeSee stores

SeeSee logs **metadata and content of sent emails**. For each email:

| Data | Stored | Notes |
|------|--------|-------|
| Recipient addresses (to, cc, bcc) | Yes | Stored as JSON arrays |
| Sender address | Yes | |
| Subject line | Yes | Indexed for full-text search |
| Email body (HTML and/or text) | Configurable | Depends on body storage mode |
| Body preview (first 500 chars) | Yes | Always generated |
| Email status | Yes | sent, failed, queued, bounced, etc. |
| Provider name | Yes | e.g., resend, sendgrid, smtp |
| Provider message ID | Yes | For cross-referencing with provider |
| Error messages | Yes | For failed deliveries |
| Custom metadata | Yes | Arbitrary key-value pairs |
| Tags | Yes | User-defined categorization |
| Timestamps | Yes | When logged and when created |
| Ingest method | Yes | `api` or `smtp` |

If you add [users](/reference/configuration/#users-and-roles), SeeSee also stores each username, a bcrypt hash of the password, the role, and the time of the last sign-in.

## What SeeSee does NOT store

- **Attachments** — MIME attachments are not stored (SMTP ingest skips them)
- **Original raw email** — only parsed fields are stored
- **Recipient inbox data** — SeeSee is log-only, it doesn't access inboxes
- **Tracking data, unless you turn it on** — see [Open and click records](#open-and-click-records)

## Redaction before storage

Off by default. `SEESEE_REDACT` turns it on for every app, and each app can add to it in its
settings. It runs before the database, the search index, and the preview see the email, so the
removed values are never stored.

| Kind | What it removes |
|------|-----------------|
| `email` | Email addresses in the subject, bodies, links, error message, metadata, and tags |
| `phone` | Phone numbers written with separators or a leading `+` |
| `ip` | IPv4 and IPv6 addresses |
| `card` | Card numbers (13 to 19 digits that pass the card checksum) |
| `recipients` | To, Cc, Bcc, and Reply-To addresses, there and wherever else they appear. Each becomes a code such as `r3f…@redacted.invalid` |

- **This does not make an email anonymous.** Names, street addresses, a phone number without
  separators, and anything written in an unusual way stay. Use the `preview` storage mode, or do
  not log the email, if the content must not be kept.
- The same recipient always gets the same code, so data export, exact-address search, and
  bulk delete by address still find that person's email. The key for the codes is in SeeSee's
  database: somebody with a copy of the database can check whether a guessed address is in it.
- The From address and the provider's message id are kept.
- It applies to new email only. There is no way to get a removed value back.

## Open and click records

Off by default, and set per app. SeeSee itself never adds a tracking pixel, rewrites a link, or
redirects anybody, so an email is the same whether this is on or off. If your provider (Resend or
SendGrid) already tracks opens and clicks and sends them to SeeSee's webhook, you can tick
**Record opens and clicks** in the app's settings.

| Recorded | Never recorded |
|----------|----------------|
| Number of opens and clicks | IP address |
| First and last time of each | Device, browser, or mail program |
| Opens the provider marks as automatic (counted apart) | Location |
| Up to 20 clicked links: scheme, host, and path | Query strings, fragments, and path parts that look like a token or an address |

- Only a webhook with a configured secret is used. Without `SEESEE_WEBHOOK_SECRET_RESEND` or
  `SEESEE_WEBHOOK_SECRET_SENDGRID` nothing is recorded.
- An open is a hint, not proof. Some mail programs load images by themselves, others block them.
- Records are deleted with their email. **Delete open and click records** on the app page, or
  `DELETE /api/v1/apps/{id}/tracking`, removes them and keeps the emails.
- They are part of a recipient's data export.
- Whether you need consent or a notice depends on where your recipients live. The provider's own
  tracking is a separate switch in the provider's dashboard.

## Body storage modes

Each app can be configured with a body storage mode that controls how much email content is retained:

| Mode | What's stored | Typical size | Use case |
|------|---------------|-------------|----------|
| `full` | Complete HTML + text body | 10–100 KB/email | Full audit trail, debug HTML rendering |
| `text_only` | Text body only, no HTML | 1–5 KB/email | Reduced storage, text content sufficient |
| `preview` | First 500 characters only | <1 KB/email | Minimal storage, just enough to identify emails |

Set the mode per app:

```bash
# On creation
curl -X POST http://localhost:8080/api/v1/apps \
  -u admin:password \
  -H "Content-Type: application/json" \
  -d '{"name": "Sensitive App", "body_storage_mode": "preview"}'

# Update existing app
curl -X PATCH http://localhost:8080/api/v1/apps/1 \
  -u admin:password \
  -H "Content-Type: application/json" \
  -d '{"body_storage_mode": "text_only"}'
```

## Retention policies

SeeSee automatically deletes old data based on configurable retention rules:

| Rule | Variable | Default | Scope |
|------|----------|---------|-------|
| **Max count** | `SEESEE_RETENTION_MAX_COUNT` | 1000 per app | Per-app |
| **Max age** | `SEESEE_RETENTION_MAX_AGE_DAYS` | 90 days | Per-app |
| **Storage cap** | `SEESEE_RETENTION_MAX_STORAGE_MB` | 500 MB | Global |

- The **most restrictive rule wins** — if an email exceeds any limit, it's deleted
- Deletion is **oldest-first**
- The cleanup scheduler runs every 60 minutes by default (configurable via `SEESEE_RETENTION_CLEANUP_INTERVAL_MINUTES`)
- Per-app overrides can set stricter limits than the global defaults

## Data location

All data is stored locally on your server:

- **Database:** Single SQLite file at the configured `SEESEE_DB_PATH` (default `/data/seesee.db`)
- **No cloud services** — SeeSee makes no outbound connections, except two you ask for: a DNS lookup when you press the button on an app's **Check sending domain** page, and a POST to `SEESEE_ALERT_WEBHOOK_URL` if you set it (app name and time, never an address or a subject)
- **No telemetry** — no usage data is sent anywhere
- **No CDN in the admin UI** — its scripts and styles ship with SeeSee. Two exceptions: the API docs page at `/docs` loads Swagger UI from a public CDN, and an email preview loads the remote images that email contains

## GDPR considerations

Since SeeSee is self-hosted, **you are the data controller**. Here's how SeeSee supports GDPR compliance:

### Storage limitation (Article 5(1)(e))

- Configurable retention policies automatically delete old data
- Per-app storage modes let you minimize data for sensitive applications
- Set aggressive retention for apps that process personal data

### Data minimization (Article 5(1)(c))

- Use `text_only` or `preview` body storage modes to reduce stored data
- Use [redaction](#redaction-before-storage) to remove addresses, phone numbers, IP addresses, and card numbers before they are stored
- Only log the fields you need — all fields except `to`, `from`, and `subject` are optional

### Right to erasure (Article 17)

- `DELETE /api/v1/emails` — bulk delete emails matching search criteria (by app, status, provider, date range, or full-text query)
- `DELETE /api/v1/emails/{id}` — delete individual emails
- Automatic retention policies continuously delete old data

### Right of access / Data portability (Articles 15 & 20)

- `GET /api/v1/export?recipient=user@example.com` — export all emails associated with a recipient address
- Searches across to, cc, and bcc fields for the exact address (case-insensitive), also when recipients were redacted
- Supports JSON and CSV output formats
- Includes email metadata and body content

### Security (Article 32)

- Every page and API route needs a sign-in or a key
- After 10 wrong passwords in 5 minutes, further attempts from that address are refused
- Pages send a strict Content-Security-Policy, and the email preview runs in a sandbox without scripts
- API keys are hashed with bcrypt (plaintext never stored)
- Session cookies are cryptographically signed
- Database is a local file — standard filesystem security applies
- Docker image runs as non-root user

## Recommendations for production

1. **Set appropriate retention** — don't keep emails longer than necessary
2. **Use `text_only` or `preview`** for apps handling sensitive content
3. **Secure access** — use a strong admin password and HTTPS (via reverse proxy)
4. **Back up the database** — and secure backups with the same care as the live data
5. **Document your use** — if required by your privacy policy, note that sent email logs are retained
6. **Network isolation** — run SeeSee on an internal network if possible; SMTP port 2525 should not be publicly exposed without authentication
