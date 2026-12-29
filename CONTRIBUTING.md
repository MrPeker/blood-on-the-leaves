# Contribute to Blood on the Leaves

Use [Getting started](https://leaves.mrpeker.com/docs#start) to build Leaves. Use Blood 0.0.26 and Python 3. The optional HTTPS gateway needs Go 1.26.12 and a C compiler. The production mail tests also need OpenSSL 3 on PATH.

## Reproduce a problem

Start with an empty directory. Record the generator commands, the request and the expected and actual results. Include the operating system and tool versions in a [bug report](https://github.com/MrPeker/blood-on-the-leaves/issues/new/choose). Use disposable sample data. Report security problems directly to the maintainer.

## Find the file to change

| Behavior | Source | Check |
| --- | --- | --- |
| Commands and file generation | `main.blood`, `scaffold.blood` | `make check` |
| Development server and browser refresh | `development.blood`, `dev_client.blood`, `server.blood`, `libpq.blood` | `make test-reload` and `make test-libpq` |
| Rich text rendering, editing and forms | `rich_text.blood`, `rich_editor.blood`, `rich_files.blood`, `services.blood`, `variants.blood`, `views.blood`, `live.blood`, `models.blood`, `nested.blood`, `i18n.blood` | `make test`, `make test-examples`, `make test-postgres` and the browser test below |
| Browser assets and caching | `assets.blood`, `asset_*.blood`, `gateway/main.go`, `tests/asset_pipeline.py` | `make test` and `make test-production` |
| Database setup and migration commands | `main.blood`, `server.blood`, `live.blood`, `tests/integration.py`, `tests/postgres.py` | `make test`, `make test-postgres`, `make test-libpq` and `make test-clusters` |
| Model and form validation | `validation.blood`, `models.blood`, `scoped.blood`, `nested.blood`, `i18n.blood` | `make test`, `make test-postgres`, `make test-examples` and the browser test below |
| Models, HTML, HTTP, migrations and jobs | Root Blood templates | `make test` |
| Bulk inserts and conflict handling | `inserts.blood`, `models.blood`, `examples/import_links.in`, `tests/through.in`, `tests/examples.py`, `tests/libpq.py` | `make test`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| Scoped writes and assignments | `bulk.blood`, `models.blood`, `examples/assign_selected.in`, `tests/locking.in`, `tests/through.in` | `make test`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| Batch reads and list navigation | `batches.blood`, `models.blood`, `scoped.blood`, `examples/build.sh`, `tests/through.in` | `make test`, `make test-examples`, `make test-postgres`, `make test-libpq` and `make test-replica` |
| Field selection and scoped reads | `projections.blood`, `models.blood`, `scoped.blood`, `examples/review.in`, `examples/assignment.in`, `examples/source.in` | `make test`, `make test-examples`, `make test-postgres`, `make test-libpq` and `make test-replica` |
| Grouped calculations | `groups.blood`, `models.blood`, `scoped.blood`, `examples/review.in`, `examples/spending.in`, `tests/locales.in`, `tests/examples.py` | `make test`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| Exact decimals | `decimal.blood`, `decimal_math.blood`, `scoped.blood`, `models.blood`, `formats.blood`, `nested.blood`, `tests/locales.in` | `make test`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| Personal time zones | `time_preferences.blood`, `server.blood`, `libpq.blood`, `gateway/main.go`, `scoped.blood` | `make test-production`, `make test-libpq` and `make test-replica` |
| Application time zone, datetime fields and clock changes | `zones.blood`, `models.blood`, `scoped.blood`, `nested.blood`, `tests/locales.in`, `tests/examples.py` | `make test`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| Join models, ID lists and association chains | `through.blood`, `chains.blood`, `join_fields.blood`, `models.blood`, `nested.blood`, `server.blood`, `examples/build.sh` | `make check`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| Savepoints and transaction callbacks | `transactions.blood`, `models.blood`, `tests/savepoints.in` | `make test`, `make test-postgres` and `make test-libpq` |
| Host and subdomain rules | `hosts.blood`, `routing.blood`, `server.blood`, `libpq.blood`, `gateway/main.go` | `make test`, `make test-production` and `make test-libpq` |
| Resource routing and parent checks | `routing.blood`, `scoped.blood`, `route_helpers.blood`, `server.blood`, `tests/libpq.py` | `make test`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| Record links, form redirects and full URLs | `route_helpers.blood`, `models.blood`, `scoped.blood`, `tests/route_helpers.in`, `examples/*/subject.in` | `make test` and `make test-examples` |
| Polymorphic collections and single records | `polymorphic.blood`, `scaffold.blood`, `models.blood`, `routing.blood`, `nested.blood`, `server.blood`, `live.blood`, `examples/source.in` | `make test`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| Optional references, deletion rules and parent selection | `models.blood`, `routing.blood`, `nested.blood`, `examples/assignment.in` | `make test`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| Nested writes and replacement | `nested.blood`, `models.blood`, `scaffold.blood`, `views.blood`, `live.blood` | `make test`, `make test-examples`, `make test-postgres` and `make test-libpq` |
| PostgreSQL, including both examples | Database templates and `tests/postgres.py` | `make test-postgres` |
| PostgreSQL read replicas and fallback | `libpq.blood`, `routing.blood`, `gateway/access.go`, `gateway/metrics.go`, `tests/replica.py` | `make test-replica` and `make test-production` |
| Independent PostgreSQL clusters and system identity | `shards.blood`, `libpq.blood`, `scripts/serve.py`, `tests/clusters.py` | `make test-clusters` and `make test-shards` |
| PostgreSQL shards and gateway selection | `shards.blood`, `libpq.blood`, `scripts/serve.py`, `gateway/`, `tests/shards.py` | `make test-shards`, `make test-libpq` and `make test-replica` |
| Native PostgreSQL, TLS and recovery | `libpq.blood`, `scripts/serve.py`, `tests/libpq.py` | `make test-libpq` |
| Access logs, health checks and queue metrics | `monitoring.blood`, `server.blood`, `gateway/access.go`, `gateway/metrics.go`, `gateway/live.go` | `make test-production` and `make test-libpq` |
| Named mailers, previews, HTML layouts and downloads | `mailers.blood`, `mail_previews.blood`, `mailbox.blood`, `delivery.blood`, `server.blood`, `examples/report.in` | `make test-reload`, `make test-production` and `make test-libpq` |
| Mailer action callbacks | `mailers.blood`, `mailbox.blood`, `examples/mail_actions.in`, `tests/mail_actions.in` | `make test`, `make test-reload`, `make test-production`, `make test-postgres` and `make test-libpq` |
| Mail interceptors and observers | `mail_interception.blood`, `delivery.blood`, `mailers.blood`, `mail_previews.blood`, `examples/mail_hooks.in`, `tests/mail_hooks.in` | `make test`, `make test-reload`, `make test-production`, `make test-postgres` and `make test-libpq` |
| Delivery callbacks and recovery | `delivery.blood`, `mailers.blood`, `examples/mail_callbacks.in`, `tests/mail_callbacks.in`, `tests/outgoing.py` | `make test`, `make test-production`, `make test-postgres` and `make test-libpq` |
| Group recipients and blind copies | `mail_recipients.blood`, `delivery.blood`, `gateway/smtp.go`, `tests/outgoing.py` | `make test`, `make test-production`, `make test-postgres` and `make test-libpq` |
| Outgoing mail, receipts, retries and delivery monitoring | `delivery.blood`, `mail_parts.blood`, `mailbox.blood`, `monitoring.blood`, `gateway/smtp.go`, `gateway/mail_parts.go`, `scripts/serve.py`, `tests/outgoing.py` | `make test-production`, `make test-libpq` and `make test-shards` |
| Inbound mail, routing, retry and retention | `mailbox.blood`, `gateway/mailbox.go`, `gateway/relay.go`, `scripts/serve.py` | `make test-production`, `make test-postgres` and `make test-libpq` |
| Journal, board and batch imports | `examples/`, `examples/import.in`, `tests/examples.py` | `make test-examples` |
| JSON broadcasts, reconnects and subscription filters | `messages.blood`, `gateway/messages.go`, `gateway/cursor.go`, `gateway/live.go`, `live.blood` | `make test`, `make test-libpq` and `make test-production` |
| Action registration, dispatch and rollback | `actions.blood`, `gateway/actions.go`, `gateway/live.go`, `examples/*/actions.in` | `make test`, `make test-libpq` and `make test-production` |
| Channel registration, triggers and browser updates | `channels.blood`, `records.blood`, `live.blood`, `server.blood`, `gateway/live.go`, `gateway/records.go` | `make test`, `make test-postgres`, `make test-libpq` and `make test-production` |
| HTTPS, shared sessions, access control and live updates | `gateway/`, `gateway_sessions.blood`, `scripts/` | `make test-production` and `make test-libpq` |
| Guides and landing page | `site/` | `make site` |

To check the [visual editor](https://leaves.mrpeker.com/docs#rich-text), build the CLI with `make leaves`. Use a development checkout with Playwright and its Chromium browser installed. Run `npx playwright test tests/rich_editor.spec.cjs --workers=1`. The test generates an application in a temporary directory. It checks keyboard selection, file uploads, image previews, downloads, removal, link editing, address rejection, formatting, nested fields, form errors, Turkish labels and the plain form.

The PostgreSQL test requires a non-root account and PostgreSQL 15 server and client programs on PATH. It creates a temporary cluster with separate databases for each application. The native test also requires PostgreSQL client headers, libpq, OpenSSL 3 and the gateway build tools. It creates its own certificates and password file. The replica and shard tests also need `pg_basebackup`. Each starts a primary and a standby on separate loopback ports. The cluster test uses the same tools and starts two primary servers and two standbys.

Edit the template when a change applies to every new application. Generate a fresh application to check the result. The CLI leaves existing applications unchanged. Add a regression test that runs the affected path.

To test the site with Playwright, run `make site`. In a second terminal, run `npx playwright test tests/site.spec.cjs --workers=1`. Check the displayed version and star count against GitHub.

For a documentation change, check the links, guide search and code samples on a narrow and a wide screen. The site serves only static files. Keep archives in `dist/`. Run `make dist` and check the extracted files before a release.

## Submit a change

Create a branch from `main`. Keep the change focused. Include the checks you ran and any migration steps. Explain failures and missing checks. Do not include databases, credentials, backups or compiled binaries.

Contribute only material you can share under [MITNC-1.1](LICENSE). Preserve applicable third-party notices. The CLI writes the framework notice to `LICENSE.leaves` in new applications. Keep the embedded notice in `license.blood` and the website copy in `site/license.txt` identical to `LICENSE`.
