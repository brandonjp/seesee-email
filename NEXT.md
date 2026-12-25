# Next Steps — SeeSee

**Version:** 0.23.0-dev
**Updated:** 2026-12-25

`CHANGELOG.md` has what shipped and why. This file has what is still to do.

## 1. Update the live instance to 0.23.0-dev

> **Done 2026-12-25, 01:34 Central**, from commit `7625885`. Checked live: all 8 apps and 32 emails kept, sign-in,
> search, an email logged over REST and over SMTP, a rotated key refused on both, and script text in a subject shown
> as plain text. Backup: `/data/before-0.23.db` on the server and a copy on the Mac; delete both about 2027-01-08.
> **Left:** step 6 (docs site), and a build with the later fix `4c31c8e` (a failed key check asks the sender to
> retry), both after January 1, when GitHub Actions minutes are free again.

The live instance runs `0.22.0-dev`. It misses two security fixes (stored text could run as script in the admin UI, and a key rotated in the UI kept working). This is one step, about 15 minutes, most of it the image build.

**No image exists yet.** `main` was pushed with `[skip ci]` to save GitHub Actions minutes, so `latest` on GHCR is still `0.22.0-dev`.

1. **Build** (about 6 Actions minutes; from January 1 if the month's minutes are used up): `gh workflow run build.yml --ref main`, then `gh run watch`. It must end green. Tests run there on Linux for the first time.
2. **Back up**, in the running container's terminal:
   ```bash
   python -c "import sqlite3; a=sqlite3.connect('/data/seesee.db'); b=sqlite3.connect('/data/before-0.23.db'); a.backup(b); print(b.execute('PRAGMA integrity_check').fetchone())"
   ```
   It must print `('ok',)`. Copy the file off the server too: it holds every logged email, so keep it private.
3. **Deploy:** `coolify-deploy --no-build-wait --skip-image-check` in this folder.
4. **Check:** `/api/v1/health` reports `0.23.0-dev`; sign in; open one email; an existing app logs an email over REST and, if used, SMTP.
5. **Revoke old keys:** on each app's page, revoke `default` keys you no longer use. Look at "Last used" first. Keys rotated in the UI before this version still work until you do.

6. **Publish the docs site:** `gh workflow run docs.yml --ref main`. The pages in `docs/` changed (the privacy page above all), but the site still shows the old text. The site was not built locally after these edits.

**Way back:** set the image tag to `018528e` (the last `0.22.0-dev` image) and redeploy. No restore is needed: the database only gained tables and columns. Checked on 2026-12-25: `0.22.0-dev` starts on a migrated database, reads it, and logs new email. Restore `before-0.23.db` only if the database itself is damaged; that loses email logged since the backup.

**What is on from the first start:** the limit on wrong passwords (10 in 5 minutes per address), the security headers, and the dashboard hints. Tracking, redaction, alerts, TLS, and extra users are all off until somebody turns them on.

**Independent review, 2026-12-25:** every line since `018528e` was read by a second session, and what it found is fixed (see the changelog; tests in `tests/test_review_023.py`). A 0.22 database with data was migrated with real servers, with a crash before each step, a second start, 0.22 on the migrated database, and 0.23 again: no email, key, or session was lost, and no key got an expiry.

## 2. Questions for the owner

| Question | Recommended |
|---|---|
| Cut and tag a release? Everything since 0.20.0 is unreleased. | Yes, as `0.23.0`, after a week on the live instance. Steps are below. |
| Should the email preview load remote images by default? | Keep it on, as before. The email was sent by your own apps, and there is now a switch. |
| Turn on open and click records for any app? | No, unless you will use the numbers. If yes, only for newsletters, and say so in that app's privacy notice. |
| May a viewer see key names, settings, and use Export? Today they can, and it is documented. They never see a key itself. | Decide before adding the first viewer. Nobody is one yet. |
| Postgres support? | Drop it. Search is SQLite FTS5 and the promise is one container with no other service. |

## 3. Cut the release

1. `0.23.0` in `pyproject.toml` and `seesee/__init__.py` (a test checks that they match).
2. Turn `[Unreleased]` in `CHANGELOG.md` into `## [0.23.0] — <date>`, remove the `(v…-dev)` labels and the note about dev labels.
3. Tag `v0.23.0` and push the tag. That builds and publishes the image.

## 4. Open work

- [ ] **Try the WordPress plugin on a real site.** It was tested with stand-ins for WordPress, not inside WordPress. Install it on a test site, use **Send test entry**, and send a normal, an HTML, and a failing email.
- [ ] **Count a repeated provider event once.** A webhook that the provider sends twice adds two opens or clicks. Needs the event id (`svix-id`, `sg_event_id`) to be stored. Only matters for apps with tracking on.
- [ ] **Try STARTTLS with a real certificate and a real app.** The tests use a self-signed certificate and Python's SMTP client.
- [ ] **Compare tracking with real Resend and SendGrid webhooks.** The tests follow the providers' documented payloads.
- [ ] **Delete the legacy key columns** (`apps.api_key`, `apps.smtp_password`, and `_resolve_legacy_fallback`) once nobody can roll back to a version before 0.20.0. Not before: `revoke_key` still marks those columns, and the fallback reads them.
- [ ] **Bundle Swagger UI for `/docs`.** It is the last page that loads files from a public CDN.
- [ ] **Join the shared docs sync.** Waits on work in another repo. Until then, do not update the shared files in `.claude/commands/` by hand.

## 5. Decided against, with the reason

- **Redacting names and street addresses.** Pattern matching cannot find them reliably, and the setting would promise more than it does.
- **Checks for a postal address or a `List-Unsubscribe` header.** SeeSee does not store headers, and an address in free text cannot be recognised reliably. The link check in the body exists.
- **Tracking pixel or link rewriting in SeeSee.** SeeSee records mail, it does not send it. It only reads what the provider reports.
- **Per-app access for people.** Viewers see every app. An app's own key is the way to limit a program to one app.

## 6. UX review, 2026-12-25

Every screen in Chromium with 134 sample emails and with an empty database, at 390 px first, then 768, 1024, and 1280 px, light and dark, with the keyboard. Largest effect first. All are fixed.

| Found | Evidence | Fix |
|---|---|---|
| The email list on a phone showed subjects only | Status was past the right edge, date and recipient hidden | App, recipient, time, and status on every row |
| A failed email did not say why | The reason was in the fourth tab | Shown at the top |
| Pages were wider than a phone | Dashboard 141 px, Emails 114 px, from one long app name; counts were cut off | Names are shortened; no page overflows now |
| Revoke was out of reach on a phone | Seventh column of a table that scrolls sideways | Keys are stacked |
| Emails could not be opened with Tab or in a new tab | Rows were click targets, not links | The subject is a link |
| Dialogs ignored the keyboard | Focus stayed behind the dialog, Esc did nothing | Focus moves in, stays in, returns; Esc closes |
| The closed phone menu took eight Tab stops | Focus went to `x=-244` | Hidden when closed; "Skip to content" link |
| Destroying without a question | Revoke and Run Cleanup acted on the first click | They ask first |
| "Rotate API Key?" did not say which app | Apps page dialogs | They name the app |
| Errors were raw JSON | `/emails?page=0`, an unknown address, an expired form | A page with an explanation and a way back |
| Back to emails lost the filters | Went to page 1 of everything | Same filters, sorting, and page |
| 60 recipients or a 300-character subject filled the screen | Email page | Folded |
| Fields without a label | Seven on the app page, two in Add App, the search box | All labelled, and a test keeps it so |
| Faint or invisible parts | Date icon black on dark; text at 2.5:1 to 4.4:1 | 4.5:1 or better on the pages checked, default theme |
| Domain check said OK for "sends no email" | Real lookup of example.com: `v=spf1 -all`, empty DKIM key | Reported as problems |
| First setup offered only terminal commands | Empty dashboard | Button to create an app |

Not checked: Safari and Firefox, a real phone, a screen reader, and contrast in the 20 other themes.
