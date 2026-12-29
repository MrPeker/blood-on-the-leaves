# Project board

An example application for [Blood on the Leaves](https://leaves.mrpeker.com/). Install [Blood 0.0.26](https://blood-lang.org/) and build the [Leaves 0.65 CLI](https://github.com/MrPeker/blood-on-the-leaves). Add both commands to PATH.

If you have the Leaves source, generate the board from the framework directory.

```sh
sh examples/build.sh board ../board
cd ../board
```

Run these commands from the generated application directory.

```sh
leaves test
leaves db:prepare
leaves server
```

[Database preparation](https://leaves.mrpeker.com/docs#migrations) loads the first project and its two tasks on a new development database. Repeat `leaves db:prepare` to apply later migrations. It keeps your edits and skips the seed script. Run `leaves db:version` to see the current version.

Open [the board](http://127.0.0.1:3000/board). Select a task, change Done to Yes, and save it. Return to the board to see the task in its new column. Select Add task under a project. The URL identifies the project. Enter the task details and save.

To close all the tasks for project 1, run these commands from another terminal in the same directory.

```sh
leaves jobs:enqueue close_project 1
leaves jobs:work
```

Refresh the board. The job changes only open tasks for the selected project. It runs inside the worker transaction. Edit `app/controllers/board_page.blood` to change the columns. Edit `app/jobs/close_project_job.blood` to change the job.

Select **Open recent task** to view a task that someone recently saved. The link is shared by all users. It appears for up to one hour if the task is on this page.

The [model callback](https://leaves.mrpeker.com/docs#callbacks) in `app/models/tasks.blood` stores the ID after the transaction commits. A rejected edit keeps the previous link. Direct SQL and seed data skip the callback.

Use local test data only in development. The server listens on loopback. The default configuration lets any local client change data.

## Format a project brief

Open the [first record](http://127.0.0.1:3000/projects/1/edit). Select a word in the brief summary. Choose **Bold**. Start another line and select **Bulleted list**. Enter two items. Press Enter twice to end the list. Save the form and return to the home page.

Select a word and press Ctrl+K (Command+K on a Mac). Enter `/board` and choose **Apply**. Save and follow the link to Board. To remove it, edit the record. Put the cursor inside the link and choose **Link**, then **Remove link**.

In the brief editor, choose **Attach files**. Select a small PNG image and a text file. Save and open the home page. Check the image and download the text file. Edit the brief again. Remove one file and choose **Undo** to restore it before saving.

Try a 960 × 480 image. The editor shows a 160 × 80 thumbnail. The saved page shows a 720 × 360 preview. Select the preview to download the original. Keep the original URL in **Source**. Use the [image variants](https://leaves.mrpeker.com/docs#attachments) only for display.

Use PNG, JPEG, GIF or WebP with at most 4,194,304 pixels and 8,192 pixels per side. Each file can use up to 512 KiB. A failed save keeps the draft files for a retry within 24 hours. A successful save deletes files you removed from the brief. The [upload API](https://leaves.mrpeker.com/docs#rich-text) uses `POST /_leaves/embeds/briefs?name=notes.txt`.

Open [the saved record](http://127.0.0.1:3000/projects/1/brief). Check the formatting. Edit it again and choose **Source** to see the stored text. Use **Source** again to return to the [visual editor](https://leaves.mrpeker.com/docs#rich-text).

```sh
curl -H 'Accept: application/json' http://127.0.0.1:3000/projects/1/brief
```

The JSON field contains the original markup, such as `[Board](/board)`. The editor pastes plain text. The page displays HTML tags as text. Without JavaScript, enter markup in the text area.

## Set member roles

Open [the home page](http://127.0.0.1:3000/board). Select **Set member roles** for the first project. Select both members, enter a role and select **Apply role**. Open the form again to check the saved values. Unselected members keep their values.

Use [bulk writes](https://leaves.mrpeker.com/docs#bulk) to set a different role for each member. Run this command twice.

```sh
curl -H 'Content-Type: application/json' -d '[{"project_id":1,"member_id":1,"role":"Lead"},{"project_id":1,"member_id":2,"role":"Reviewer"}]' 'http://127.0.0.1:3000/imports/memberships?on_duplicate=update'
```

Both responses contain the same two IDs. The server updates only the role of an existing link. Omit the query to skip existing links. Use `?on_duplicate=raise` to reject the entire request on a conflict (HTTP 409).

Send 1 to 100 distinct pairs with positive IDs. Each role must contain text and have at most 120 characters. Invalid rows return HTTP 422. A missing project or member returns HTTP 409. A failed import leaves all links unchanged.

To use a known membership ID, check `GET /memberships` first. The following command updates the first link in a freshly seeded database.

```sh
curl -H 'Content-Type: application/json' -d '[{"id":1,"project_id":1,"member_id":1,"role":"Editor"}]' 'http://127.0.0.1:3000/imports/memberships?on_duplicate=update&unique_by=id'
```

Include a distinct integer `id` in every row. Use values from 1 to 9007199254740991. A new ID inserts the pair. An existing ID must refer to the same pair. A mismatch returns HTTP 409 and cancels the import. Omit `id` in the standard request.

To select the pair index by name, append `&unique_by=sqlite_autoindex_memberships_1` to the first command's URL on SQLite. Use `&unique_by=memberships_project_id_member_id_key` on PostgreSQL. A missing or unsuitable index returns HTTP 400. See [bulk imports](https://leaves.mrpeker.com/docs#bulk) for sequence permissions and restrictions.

## Assign ideas

Open [the home page](http://127.0.0.1:3000/board). Select **Assign ideas**. Choose up to 100 unassigned ideas and a project. Select **Assign selected** to open the destination list. Each record keeps its source.

To try the [same operation](https://leaves.mrpeker.com/docs#bulk) with JSON, run this command once on a fresh database.

```sh
curl -H 'Content-Type: application/json' -d '{"project_id":1,"ids":[1]}' http://127.0.0.1:3000/assign-ideas
```

The response shows `{"assigned":1}`. Check [the destination list](http://127.0.0.1:3000/projects/1/ideas). A repeated request returns HTTP 409. If another user assigned one record first, no other record in the request changes.

## Read records in batches

Open [the home page](http://127.0.0.1:3000/board) and select **Browse tasks**. The list shows 20 records per page in reverse ID order. Use **Next page** to continue.

Try these [batch requests](https://leaves.mrpeker.com/docs#batches) with fresh sample data.

```sh
curl 'http://127.0.0.1:3000/projects/1/shifts?batch=1&direction=desc&q=Printing'
curl 'http://127.0.0.1:3000/projects/1/shifts?batch=1&after=2&direction=desc&q=Printing'
```

The first response contains shift 2. The second response contains shift 1. Use the `next` path from the response when the IDs differ. A null path marks the last page.

## Read selected fields

Run these requests with fresh sample data.

```sh
curl 'http://127.0.0.1:3000/projects/1/tasks?pluck=title,done'
curl 'http://127.0.0.1:3000/projects/1/tasks?pick=title&q=index'
curl 'http://127.0.0.1:3000/projects/1/tasks?result=ids&direction=desc'
curl 'http://127.0.0.1:3000/projects/1/tasks?result=last&limit=1'
```

The first request returns two pairs. Draw the cover is complete. Proofread the index is open. The next requests return the second title and the IDs in descending order. The last request returns the first task because the page has one record.

The review page reads only the IDs and titles or names it needs. The assignment and source selectors in `app/views/ideas.blood` use the same [field selection methods](https://leaves.mrpeker.com/docs#projections). Open the new record form and check the two lists.

## Shift costs

Open [Shift costs](http://127.0.0.1:3000/shift-totals). Enter 60 for the minimum total minutes and 75 for the maximum. Select **Filter**.

The two Printing records total 75 minutes. The report shows 53.75 USD. The Binding record takes 50 minutes and falls outside this range.

```sh
curl 'http://127.0.0.1:3000/shift-totals?min=60&max=75'
curl -g 'http://127.0.0.1:3000/projects/1/shifts?group=activity&stats=cost&min_sum[minutes]=60&max_sum[minutes]=75&sort=_sum&direction=desc'
curl -g 'http://127.0.0.1:3000/projects/1/shifts?group=activity&min_sum[minutes]=60&sort=sum[minutes]&direction=desc'
```

The report covers all projects. The next two requests use project 1. The first two responses show a sum of `5375` in cents. The third returns the count. The `-g` option keeps the brackets in the URL.

From the [home page](http://127.0.0.1:3000/board), select **Log a shift** under a project. Enter an activity, positive whole minutes and a nonnegative cost. Save the record. Return to the report to check the new totals. Select **Shifts** on the report page to see individual records.

Enter a blank activity, zero minutes and a negative cost. The form keeps your entries and marks all three fields. Correct the entries before you save. Send the same request as JSON to check the errors without adding a record.

```sh
curl -i -H 'Content-Type: application/json' -H 'Accept-Language: tr' \
  -d '{"activity":" ","minutes":0,"cost":-1}' http://127.0.0.1:3000/projects/1/shifts
```

Expect HTTP 422. The [field errors](https://leaves.mrpeker.com/docs#models) have the codes `blank`, `positive` and `nonnegative`. The totals stay the same. Edit `validate_patch` in `app/models/shifts.blood` to change the rules.

The report sorts by cost and shows 20 groups per page. See [Filter and sort by different fields](https://leaves.mrpeker.com/docs#group-fields) for combined limits.

## Daily spending

Open [Daily spending](http://127.0.0.1:3000/spending) to see totals for all projects. The report adds the expenses for each day. Refunds reduce the total. Days with equal totals appear in date order.

Enter `1234.50` in both fields to find the sample day. Use dollars (USD). You can use a point or comma for the decimal separator. Select **Clear** to remove both filters. Add a second entry on that date and reload the report.

```sh
curl 'http://127.0.0.1:3000/spending?min=1234.50&max=1234.50'
curl 'http://127.0.0.1:3000/expenses?group=spent_on&stats=amount&min_sum=123450&max_sum=123450&sort=_sum&direction=desc'
```

The report accepts major units and returns JSON statistics in minor units. It shows 20 days per page. Use `offset=20` for the second page. The collection accepts bounds in minor units. See [Group totals](https://leaves.mrpeker.com/docs#group-totals) and `app/controllers/spending.blood`.

## Review tasks on two hosts

Open [the review index](http://localhost:3000/review). Choose a list, or open [the first list](http://localhost:3000/review/projects/1/tasks). Select a task. This route permits only the list and detail views.

The index displays the number of tasks for each project. The JSON response includes a `count` for each list. An empty list has a count of zero.

Use [grouped queries](https://leaves.mrpeker.com/docs#groups) to count tasks by completion status. The second request calculates a summary for each activity.

```sh
curl 'http://localhost:3000/review/projects/1/tasks?group=done&sort=_count&direction=desc'
curl 'http://127.0.0.1:3000/projects/1/estimates?group=activity&stats=hours'
```

Open [the desk](http://desk.localhost:3000/review) or [the first list](http://desk.localhost:3000/review/projects/1/tasks) in a browser that resolves `*.localhost` to loopback. Select the same task. Edit it and save. Reload the review page to see the change.

Compare the responses in a terminal. The first request returns 200. The second returns 404. The third opens the form.

```sh
curl -i -H 'Host: localhost:3000' http://127.0.0.1:3000/review/projects/1/tasks
curl -i -H 'Host: localhost:3000' http://127.0.0.1:3000/review/projects/1/tasks/new
curl -i -H 'Host: desk.localhost:3000' http://127.0.0.1:3000/review/projects/1/tasks/new
```

The [host rules](https://leaves.mrpeker.com/docs#hosts) in `config/resources.blood` and `config/custom.blood` apply to these paths. Other routes remain available. Keep role checks in place. Each HTTPS gateway accepts one configured origin.

## Estimate work

Select **Add an estimate** under a project. Enter an activity and the number of hours. Use up to three decimal places. The form accepts `2.75` or `2,75`. Save and reopen the record. Check the value in JSON.

```sh
curl -i -H 'Content-Type: application/json' -d '{"activity":"Proofreading","hours":"2.75"}' http://127.0.0.1:3000/projects/1/estimates
curl 'http://127.0.0.1:3000/projects/1/estimates?sort=hours&direction=asc'
```

The server returns `"2.750"`. Send `"0.1234"` to check that excess decimal places return HTTP 422. The parent form also accepts records through `estimates_attributes`. Include `lock_version` when you change or delete an existing record. See [Exact decimals](https://leaves.mrpeker.com/docs#decimals).

Open the board. With the original estimate and the value above, **Field guide** shows 15.125 h (907.500 min). The summary appears when the same parent has at least two records.

```sh
curl 'http://127.0.0.1:3000/projects/1/estimates?stats=hours'
```

The [summary](https://leaves.mrpeker.com/docs#calculations) uses the same search and page limits as the list. The average rounds ties to even.

## Use a personal time zone

Follow the [HTTPS deployment guide](https://leaves.mrpeker.com/docs#deployment). Set this variable before you start the application server.

```sh
export LEAVES_TIME_ZONES=America/New_York,Asia/Kathmandu
```

Sign in as an editor. Open **Home** and select **Time zone**. Save **America/New_York**. Use a second browser profile to sign in as a reader. Save **Asia/Kathmandu**.

Check the seeded entry for the field guide. The editor sees `21:15:30 UTC-05:00`. The reader sees `08:00:30 UTC+05:45` the next day. The JSON timestamp stays the same.

As the editor, select **Add milestone**. Change your zone in another tab. The old form returns HTTP 409 when you save. Reopen the form and check the time. See [Personal time zones](https://leaves.mrpeker.com/docs#personal-zones).

## Set a milestone deadline

Stop the server. Start it again with a [time zone](https://leaves.mrpeker.com/docs#time-zones) installed on the host.

```sh
LEAVES_TIME_ZONE=America/New_York leaves server
```

Select **Add milestone** under a project. Enter November 3, 2024 at 01:30. Save the form. This time occurs twice. Choose **Second** and save again. The link shows `01:30:00 UTC-05:00`. Restart in UTC to see `06:30:00 UTC+00:00`.

Use UTC with whole seconds in JSON. For example, send this request to a new development database.

```sh
curl -i -H 'Content-Type: application/json' \
  -d '{"due_at":"2024-11-03T06:30:00Z","title":"Send proofs"}' \
  http://127.0.0.1:3000/projects/1/milestones
```

You can also add records from the project form. For JSON, use `milestones_attributes` on the project. Include the current `lock_version` when you update an existing record.

## Record an expense

Select **Add expense** under a project. Choose a date and enter `12.50` in USD. The form also accepts `12,50`. Save the record. Open the dated link to edit or delete it.

Send integer minor units in JSON. The next request adds a record for the first project in the sample database.

```sh
curl -i -H 'Content-Type: application/json' -d '{"spent_on":"2024-02-29","amount":1250,"description":"Paper"}' http://127.0.0.1:3000/projects/1/expenses
```

You can also add expenses when editing a project. For a JSON update, send an array of records in `expenses_attributes`. An invalid date or amount cancels the entire update. Remove related expenses before deleting the project. See [Dates and currency](https://leaves.mrpeker.com/docs#formats).

## Handle a concurrent edit

Open the same expense in two tabs. Save a change in the first tab. Save a different change in the second tab. The second form keeps your draft. Copy it before you select **Load current record**.

On a fresh seed database, read the first expense. Use the returned `lock_version` in the update. The example assumes version zero.

```sh
curl -i http://127.0.0.1:3000/projects/1/expenses/1
curl -i -X PATCH -H 'Content-Type: application/json' -d '{"amount":1250,"lock_version":0}' http://127.0.0.1:3000/projects/1/expenses/1
curl -i -X DELETE 'http://127.0.0.1:3000/projects/1/expenses/1?lock_version=0'
```

The update increments the version. The stale delete returns 409. Read the record again before you decide to delete it. For a nested update or delete in `expenses_attributes`, include each existing item's `id` and `lock_version`. Use `"_destroy":true` for deletion. A conflict cancels the entire transaction. See [Optimistic locking](https://leaves.mrpeker.com/docs#locking).

To upgrade from 0.31, back up the database and stop all writers. Run `leaves db:migrate` and `leaves db:verify`. Existing expenses start at version zero. Skip the seed script. Update clients before you restart. Rolling back removes the version column. If you start from 0.30, the first migration creates the expenses table. Rolling back that earlier migration deletes its records.

## Change the page language

Set Turkish as your first browser language and reload `/board`. Look for **Proje panosu**. Open the same URL in an English browser. The controls change language. Saved text stays the same.

```sh
curl -i -H 'Accept: text/html' -H 'Accept-Language: tr-TR' http://127.0.0.1:3000/board
```

Edit `board.title` in `config/translations.blood`. Edit the default language in `config/locales.blood`. See [Languages and translations](https://leaves.mrpeker.com/docs#localization) for message lookup and escaping.

## Share members across projects

Open [the board](http://127.0.0.1:3000/board). Select **Ece Yilmaz** to see the linked projects. Select **Edit** to change the list.

Select **Edit members** on a project. Select **Lina Park** and save. Open the project again to check the saved selection. Use **New member** to add another choice.

A member is a project record. Adding a member gives no sign-in access or permissions.

The following requests use the IDs from a new seeded database.

```sh
curl -X PATCH http://127.0.0.1:3000/projects/1 -H 'Content-Type: application/json' \
  -d '{"member_ids":[1,2]}'
curl http://127.0.0.1:3000/projects/1/memberships
curl http://127.0.0.1:3000/members/2/memberships
```

Omit `member_ids` to keep the current links. Send an empty array to clear them. The members remain available. Remove all links before deleting a linked record. See [Shared records](https://leaves.mrpeker.com/docs#through).

## Find tasks by member

Open [Ece Yilmaz](http://127.0.0.1:3000/members/1) in the seeded board. Select a task to open it. Remove Ece from the project. Reload the member to see the list change. The list includes all tasks in the member’s projects. Membership does not assign a task.

Open [the list](http://127.0.0.1:3000/members) to select **Latest task**. The detail page shows ten records at a time, highest ID first. Use the links below the list to change pages.

The [association generator](https://leaves.mrpeker.com/docs#chains) created this query with `leaves g through Member Membership Project Task`. The generated file is in `app/associations`. This upgrade from 0.33 needs no migration.

## Set a project role

Select the role next to a member on the board. Select **Edit** to change the role. A role describes project work. It gives no access permissions.

On a freshly seeded database, run the following requests.

```sh
curl http://127.0.0.1:3000/projects/1/memberships
curl -X PATCH http://127.0.0.1:3000/projects/1/memberships/1 -H 'Content-Type: application/json' -d '{"role":"Illustrator"}'
curl http://127.0.0.1:3000/members/1/memberships
```

Check the returned link ID before updating an existing database. A retained link keeps its role when you change the selection. A new link receives `Contributor`. Reload an older checkbox form if another editor changes the role.

To upgrade from 0.32, stop writers and back up the database. Run `leaves db:migrate` and `leaves db:verify`. The migration adds one column to `memberships`. It preserves existing links. A rollback discards the role values.

The upgrade from 0.28 adds the members table, the memberships table and a reverse index. Existing projects start without links. Skip seeds on an existing database.

## Manage a contact for a project or an idea

Open [the board](http://127.0.0.1:3000/board). Select **Contact · Mira Tan** on the first project. Follow the owner link to return to the project.

Open the [first idea](http://127.0.0.1:3000/ideas/1). Select **Contact · Cem Kaya**. Both owners have ID 1. Each has its own contact.

On a new project, select **Add contact**. Enter a name and save. Edit the project to change the name in the same form.

```sh
curl http://127.0.0.1:3000/projects/1/contact
curl http://127.0.0.1:3000/ideas/1/contact
curl -X PATCH http://127.0.0.1:3000/projects/1 \
  -H 'Content-Type: application/json' -d '{"contact_attributes":{"person":"Deniz Kaya"}}'
```

The request updates the existing contact. The idea form also supports explicit replacement. Select **Replace contact and delete the old record** to create a new contact with a new ID. A stale form cannot change the replacement.

Remove the contact before deleting its project or idea. A linked contact prevents deletion. See [One record per owner](https://leaves.mrpeker.com/docs#one-owner).

## Assign an idea

Open [/board](http://127.0.0.1:3000/board). Select **New idea**. Enter **Review paper weights**. Leave **Project** set to **Unassigned**. Save the record.

Select **Edit**, choose **Field guide (#1)** and save again. Return to the page and check the project. To remove the link, edit the idea and choose **Unassigned**.

You can also use the JSON API. Replace `2` with the ID from the create response.

```sh
curl -H 'Content-Type: application/json' -d '{"title":"Review paper weights"}' http://127.0.0.1:3000/ideas
curl -X PATCH -H 'Content-Type: application/json' -d '{"project_id":1}' http://127.0.0.1:3000/ideas/2
curl -X PATCH -H 'Content-Type: application/json' -d '{"project_id":null}' http://127.0.0.1:3000/ideas/2
```

A successful project deletion returns its ideas to the unassigned list. Other required records can prevent deletion. A nested request to `/projects/1/ideas` sets the owner from the URL. Use the standalone route to change the owner.

For an upgrade, back up the database. Run `leaves db:migrate` and `leaves db:verify` before restarting. Skip the seed command on an existing database. See [Optional references](https://leaves.mrpeker.com/docs#optional).

## Save an idea from a task or brief

Open the [first task](http://127.0.0.1:3000/tasks/1). Select **Save idea**. The form copies the text and selects the same project. Edit the copy and save it.

Follow the source link on the saved record. The original text stays the same. You can also start from the [first brief](http://127.0.0.1:3000/briefs/1).

Open the idea from [the full list](http://127.0.0.1:3000/ideas). Select **Edit**. Change **Source** or select **Unassigned**. The project selection is independent.

Use both [source fields](https://leaves.mrpeker.com/docs#sources) in one request. Replace the example ID with the ID of your saved idea.

```sh
curl -X PATCH http://127.0.0.1:3000/ideas/2 -H 'Content-Type: application/json' \
  -d '{"source_type":"Brief","source_id":1}'
curl -X PATCH http://127.0.0.1:3000/ideas/2 -H 'Content-Type: application/json' \
  -d '{"source_type":null,"source_id":null}'
```

Deleting a source clears its link. The idea keeps its title and `project_id`. The upgrade adds empty source fields to existing records.

## Add a task by email

Build the framework with `make gateway`. Put `leaves-gateway` on PATH. Use the seeded local database. Stop the development server before the build.

```sh
blood build --dev -o app-server
./app-server db:migrate
export LEAVES_MAILBOX_DOMAIN=inbox.example.invalid
export LEAVES_MAILBOX_SENDERS=ada@example.invalid
export LEAVES_ENVELOPE_FROM=ada@example.invalid
export LEAVES_ENVELOPE_TO=tasks+1@inbox.example.invalid
leaves-gateway receive <<'MAIL'
From: ada@example.invalid
Subject: Review cover
Message-ID: <board-1@example.invalid>

Please check the title.
MAIL
./app-server mailbox:work
./app-server mailbox:status
./app-server
```

Open [/board](http://127.0.0.1:3000/board). Check project 1. The subject becomes the task title. The new task starts in the open column. The command processes the message locally. It sends no mail.

Send the same input twice. The second command reports `Duplicate` while the first message remains in the database. Change the Message-ID for a new message. Edit `app/mailboxes/tasks.blood` to change how the handler creates records.

The local command trusts the process that sets the envelope. In production, use a trusted relay that verifies the sender. Each approved sender can write to every registered address. See [Inbound mail](https://leaves.mrpeker.com/docs#mailboxes) for access rules, retries and retention.

### Inspect a task receipt

Stop the server. Keep the envelope settings from the previous example. Use a test database with no outgoing worker.

```sh
LEAVES_MAILBOX_RECEIPTS=1 leaves-gateway receive <<'MAIL'
From: ada@example.invalid
Subject: Check the footbridge
Message-ID: <board-receipt-1@example.invalid>

Check the east end of the bridge.
MAIL
./app-server mailbox:work
./app-server mail:status
./app-server mail:export
```

Open the exported message under `tmp/mail` in a mail client. Check the sender’s address in `To` and the new task number in both plain text and HTML. Repeat the commands with the same Message-ID. The second run must create no new task or receipt.

The receipt omits the original message. Edit `app/mailers/tasks_receipt.blood` to change both versions. Rebuild the application before testing a new message.

The handler in `app/mailboxes/tasks.blood` queues the receipt in the transaction that creates the task. By default the gateway leaves replies off. Set `LEAVES_MAILBOX_RECEIPTS=1` on a trusted receiving gateway to enable them for new messages. Configure [outgoing mail](https://leaves.mrpeker.com/docs#smtp) separately. Keep test mail out of the production queue.

### Preview a receipt or report

Run `leaves dev`. Open [Mail previews](http://127.0.0.1:3000/_leaves/mailers). Select `tasks_receipt/saved` and enter a positive record ID. Compare the plain text and HTML versions. The preview uses a sample sender. It creates no records and queues no mail.

Select `activity_mailer/report`. Enter `11,23`. Select **Preview** and download `tasks.csv`. Verify that the file contains those two IDs. Edit `app/views/mailers/activity_mailer/report.blood` to change the report. Change the shared HTML layout in `app/views/mailers/layout.blood`. See [Mailers and previews](https://leaves.mrpeker.com/docs#mailers).

### Check the report before delivery

Enter `23, 11, 23` in the report preview. Check the subject and HTML heading for `Saved tasks (2)`. The CSV keeps 23 and 11 in that order. Enter `23,0` to check rejection. In the receipt preview, enter `29`. The subject reads `Record saved #29`.

Stop the development server. Build the SQLite example with `blood build --dev -o app-server`. Run this check from the application directory.

```sh
(
  set -e
  umask 077
  work=$(mktemp -d)
  export LEAVES_ENV=development
  export LEAVES_DATABASE="$work/example.sqlite3"
  ./app-server mail:preview activity_mailer/report "23, 11, 23" > "$work/report.eml"
  ./app-server mail:status
  echo "$work/report.eml"
)
```

Check for an empty queue. Open the file at the printed path. Compare it with the browser preview.

Edit `config/mail_actions.blood` to change the [mailer action callbacks](https://leaves.mrpeker.com/docs#mailer-actions). The report checks up to 1,000 input IDs before removing duplicates. The HTML layout uses the final subject. The worker does not repeat these steps on a retry.

### Export a task report with an attachment

Stop the development server. Use a separate SQLite database without a delivery worker. Run the seed step first. The command selects up to 1,000 task IDs from the database.

```sh
ids=$(sqlite3 "${LEAVES_DATABASE:-development.sqlite3}" 'SELECT group_concat(id) FROM (SELECT id FROM tasks ORDER BY id LIMIT 1000)') || exit 1
./app-server mail:enqueue activity_mailer/report \
  'ada@example.invalid,eli@example.invalid' "$ids" \
  --cc=editor@example.invalid --bcc=archive@example.invalid
./app-server mail:export
```

Open the new message under `tmp/mail`. Check `tasks.csv` against the database. Each line after the header contains one ID. This message stays in the queue. Keep test mail separate from production.

Check the [recipients](https://leaves.mrpeker.com/docs#recipients). Ada and Eli share the report with the editor. Only the delivery envelope contains the archive address. Confirm that the exported message has two To addresses, one Cc address and no Bcc header. Use test addresses because shell history can keep command arguments.

### Send a report to one reviewer

Build the SQLite application with `blood build --dev -o app-server`. Run these commands from the application directory. They save the message in a temporary directory and send no network mail.

```sh
(
  set -e
  umask 077
  unset LEAVES_SMTP_GATEWAY
  export LEAVES_REPORT_REVIEW_TO=review@example.invalid
  work=$(mktemp -d)
  export LEAVES_ENV=development
  export LEAVES_DATABASE="$work/demo.sqlite3"
  export LEAVES_SENDMAIL="$work/save"
  printf '%s\n' '#!/bin/sh' 'cat > "$LEAVES_DATABASE.eml"' > "$work/save"
  chmod 700 "$work/save"
  ./app-server db:migrate
  ./app-server mail:enqueue activity_mailer/report ada@example.invalid 11,23 \
    --cc=editor@example.invalid --bcc=archive@example.invalid
  ./app-server mail:work
  ./app-server cache:read report_delivery_1
  ./app-server mail:status
  echo "$LEAVES_DATABASE.eml"
)
```

Check for `review 1` and an empty queue. Open the printed file. Check the subject for `[Review] Saved tasks (2)`. The only recipient is `review@example.invalid`. Check the CSV for 11 and 23.

Edit `config/mail_hooks.blood` to change the [mail interceptors and observers](https://leaves.mrpeker.com/docs#mail-hooks). In a preview, clear the input to see `empty CSV` in the subject. This label appears only in previews.

`LEAVES_REPORT_REVIEW_TO` replaces all report recipients on the worker, including blind copies. It affects pending reports and retries across all databases that worker serves. It leaves receipts unchanged. An invalid or empty address stops the attempt. Remove the variable to restore the original recipients. The cache keeps the mode and recipient count for one day.

### Pause and release a report

Build the SQLite application with `blood build --dev -o app-server`. Run the following commands in the application directory. They use a new temporary database and save the message to a local file.

```sh
(
  set -e
  unset LEAVES_SMTP_GATEWAY
  work=$(mktemp -d)
  export LEAVES_ENV=development
  export LEAVES_DATABASE="$work/demo.sqlite3"
  export LEAVES_SENDMAIL="$work/save"
  printf '%s\n' '#!/bin/sh' 'cat > "$LEAVES_DATABASE.eml"' > "$work/save"
  chmod 700 "$work/save"
  ./app-server db:migrate
  ./app-server cache:write pause_reports yes 600
  ./app-server mail:enqueue activity_mailer/report ada@example.invalid 11,23
  ./app-server mail:work
  ./app-server mail:status
  test ! -e "$LEAVES_DATABASE.eml"
  ./app-server cache:delete pause_reports
  ./app-server mail:retry 1
  ./app-server mail:work
  ./app-server cache:read report_attempt_1
  ./app-server cache:read last_report
  ./app-server mail:status
  echo "$LEAVES_DATABASE.eml"
)
```

Check for `1 suppressed`. The worker skips the report until you release it. After release, check for `accepted`, then `1` and an empty queue. Open the printed file. Check that the CSV contains IDs 11 and 23.

Edit `config/mail_callbacks.blood` to change the rule. The pause lasts ten minutes and leaves receipts enabled. The cache keeps attempt results and the last accepted report ID for one day. Clearing the cache removes the pause. See [Delivery callbacks](https://leaves.mrpeker.com/docs#delivery-callbacks) for recovery instructions.

## Styles and browser assets

Edit `app/assets/stylesheets/board.css` for the board. The main stylesheet imports the shared defaults first. Replace `app/assets/images/favicon.svg` to change the browser tab icon.

Keep `/board` open with the [development server](https://leaves.mrpeker.com/docs#development) running. Edit a color in `board.css` and save it. The browser replaces the stylesheet after the build. Edit a heading in `config/translations.blood`. The page refreshes if the form has no unsaved changes. Use `leaves server --no-reload` for a single build.

For deployment, run `leaves assets:precompile`. Check `public/assets/.manifest.json` for the new filenames. Run `leaves build` and restart the service. The app embeds these files in its executable. Keep the exported files out of Git. See [Assets](https://leaves.mrpeker.com/docs#assets) for the cleanup commands.

## Write a project or task note

Select **Add note** below the project name. Enter the note and save it. For a task, select **Task notes** and then **New record**.

The URL sets `subject_type` and `subject_id`. Omit both fields from the request. Compare these lists on a new database with sample records.

```sh
curl http://127.0.0.1:3000/projects/1/notes \
  -H 'Content-Type: application/json' \
  -d '{"body":"Use recycled paper"}'
curl http://127.0.0.1:3000/projects/1/notes
curl http://127.0.0.1:3000/tasks/1/notes
curl http://127.0.0.1:3000/projects/1/tasks/1/notes
```

The last two URLs show the same notes. The [nested route](https://leaves.mrpeker.com/docs#nested-routes) also checks the project. If the task moves, the old project URL returns 404. Follow the task from its new project before saving again.

Use `app.route_project_task_notes(project.id, task.id).new_path()` for the scoped form. Editing and deleting a note keep both IDs in the path.

The two parent records have the same ID. Each list contains only its own notes. Send `notes_attributes` to add notes when saving either parent. Only requests to `/projects/:id` accept `_destroy` for this association. Delete or move the notes before deleting their parent.

Open a note from each of the first two lists. Follow the parent link at the bottom. Check that the first link opens the project and the second opens the task.

The [route helper](https://leaves.mrpeker.com/docs#route-helpers) in `app/views/notes.blood` chooses a path from the saved parent type. Use these calls inside a function with database access that can return `sql.Error`.

```blood
let subject = app.resource_notes.parent_subject(note)?
let owner_path = app.polymorphic_path(subject)?
let nested_path = app.polymorphic_path(note, app.under(subject))?
```

If you upgrade from 0.13, back up the database. Run `leaves db:migrate` to add the notes table and its two indexes. Keep the existing data. Skip `db:seed`.

## Add or change a brief

Select the project name on the board. Edit the summary and save. Select **Add brief** on a project without a brief. Select **Delete brief** and save to remove it.

To work on the brief separately, select **View brief**. The [singular route](https://leaves.mrpeker.com/docs#routing) uses only the project ID. Use POST for a new brief. Use PATCH to edit an existing brief.

```sh
curl -X PATCH http://127.0.0.1:3000/projects/1/brief \
  -H 'Content-Type: application/json' \
  -d '{"summary":"Print on Friday"}'
curl http://127.0.0.1:3000/api/v1/projects/1/brief
```

The API under `/api/v1` permits only GET for this brief. A write to that path returns 405. The project route and the original brief routes remain writable for editors.

To update a brief and its project in one request, include the brief ID in the nested object. The following commands assume that both IDs are 1.

```sh
curl http://127.0.0.1:3000/briefs
curl -X PATCH http://127.0.0.1:3000/projects/1 \
  -H 'Content-Type: application/json' \
  -d '{"brief_attributes":{"id":1,"summary":"Print the guide"}}'
```

Omit the ID to create a brief. A second brief for the same project returns 409. Omit the entire object to keep the brief unchanged.

### Replace a brief

The board uses [explicit replacement](https://leaves.mrpeker.com/docs#nested). Open the project edit form. Enter the new summary. Select **Replace brief and delete the old record**, then save. This deletes the old brief and its attachments. The new brief gets a different ID. The project URL stays the same.

For JSON, get the current brief ID first. Use that ID in place of 1 below. This request deletes the previous brief.

```sh
curl http://127.0.0.1:3000/projects/1/brief
curl -X PATCH http://127.0.0.1:3000/projects/1 \
  -H 'Content-Type: application/json' \
  -d '{"brief_attributes":{"id":1,"_replace":true,"summary":"Second edition"}}'
curl http://127.0.0.1:3000/projects/1/brief
```

If another editor already replaced the brief, the old ID returns 404. Reload the project before editing again. A validation failure cancels the entire request, including changes to the project and its tasks.

## Work with one project

Open [tasks for project 1](http://127.0.0.1:3000/projects/1/tasks). New tasks use the project ID in the URL. The board builds edit links with `app.route_project_tasks(project.id).edit_path(task.id)`.

```sh
curl http://127.0.0.1:3000/projects/1/tasks \
  -H 'Content-Type: application/json' \
  -d '{"title":"Mark the trail","done":false}'
curl 'http://127.0.0.1:3000/projects/1/tasks?sort=title'
curl http://127.0.0.1:3000/api/v1/tasks
```

The `api/v1` routes permit list and detail requests only. The ordinary task routes still allow changes. See [Resource routes](https://leaves.mrpeker.com/docs#routing).

## Create a project with tasks

Select **New project** on the board. Enter a project name. Select **Add task** for each task. Use **Remove** to discard an unsaved task. Select **Save** and return to the board.

To do the same in a second terminal, run this command.

```sh
curl http://127.0.0.1:3000/projects \
  -H 'Content-Type: application/json' \
  -d '{"name":"Next issue","tasks_attributes":[{"title":"Write","done":false},{"title":"Edit","done":false}]}'
```

The board enables `leaves g nested Project Task --allow-destroy`. The JSON API can update and delete tasks that belong to the selected project. See [Nested writes](https://leaves.mrpeker.com/docs#nested) for the request format.

## PostgreSQL

Generate a separate copy from the framework checkout with `sh examples/build.sh board ../board-pg --database=postgresql`. Set `LEAVES_DATABASE_URL` to a new database before seeding. See the [PostgreSQL guide](https://leaves.mrpeker.com/docs#postgresql).

For a native PostgreSQL build, run the following command in the framework checkout.

```sh
sh examples/build.sh board ../board-native --database=libpq
```

Install the PostgreSQL client headers and library. Configure the [libpq connection](https://leaves.mrpeker.com/docs#postgresql) before running the setup commands. Use a separate database for this example. Only seed a new development database.

The native server handles up to four requests at a time by default. Set `LEAVES_DB_POOL=2` before startup to limit it to two. The server returns HTTP 503 when all workers are busy. Reserve a separate connection for each job process.

### Read from a standby

Use this option with the native build above. The default checkout uses SQLite. Follow [Read replicas](https://leaves.mrpeker.com/docs#replicas) to set up the reader. Include `leaves_live_tasks` in its read permissions.

Run `leaves db:replica:check`. Start the HTTPS service with monitoring enabled. Sign in and open `/board` and `/review`. Edit a project and reload the page. Check `leaves_database_reads_total` on the local metrics port. The primary handles writes and reads that cannot use the standby.

### Use separate databases for two hosts

Use the native build above with two new development databases on the same PostgreSQL server. Configure the connection and password file for both names. Run these commands in the native application directory.

```sh
unset PGDATABASE LEAVES_SHARD
export LEAVES_ENV=development
export LEAVES_SHARDS='north.localhost=board_north,south.localhost=board_south'
leaves build
LEAVES_SHARD=north.localhost ./app-server db:prepare
LEAVES_SHARD=south.localhost ./app-server db:prepare
PORT=3100 ./app-server
```

Open [north](http://north.localhost:3100/board) and [south](http://south.localhost:3100/board) in separate tabs. Mark the index task as done on north. Reload both tabs. Only north should show the change. Both hosts have their own record 1.

In the same shell, stop the server. Run `LEAVES_SHARD=south.localhost ./app-server jobs:enqueue close_project 1` and `LEAVES_SHARD=south.localhost ./app-server jobs:work`. Restart the server. All tasks in project 1 on south should be complete.

Use [Database shards](https://leaves.mrpeker.com/docs#shards) for HTTPS and access controls. For one database, unset `LEAVES_SHARDS` and restore `PGDATABASE`.

### Use independent PostgreSQL servers

To try the same workflow with two servers, use a fresh native build and two empty databases called `board`. Configure [named clusters](https://leaves.mrpeker.com/docs#clusters) for NORTH and SOUTH in a clean shell. Use development credentials. Run these commands in the native app.

```sh
export LEAVES_ENV=development
export LEAVES_SHARDS='north.localhost=NORTH:board,south.localhost=SOUTH:board'
leaves build
LEAVES_SHARD=north.localhost ./app-server db:prepare
LEAVES_SHARD=south.localhost ./app-server db:prepare
PORT=3100 ./app-server
```

Queue `close_project` on south as shown above. Check that the task states on north stay unchanged. For each server, you can configure a separate standby. Check each configured standby with `db:replica:check` and the corresponding `LEAVES_SHARD`.

## Import projects and tasks

Run this command on a new local database. Each array item starts a [savepoint](https://leaves.mrpeker.com/docs#callbacks). A savepoint lets the server undo one group of writes and continue with the next group.

```sh
curl http://127.0.0.1:3000/imports/projects \
  -H 'Content-Type: application/json' \
  -d '[
    {"name":"Archive","brief_attributes":{"summary":"Store the drafts"},"notes_attributes":[{"body":"Use recycled paper"}],"tasks_attributes":[{"title":"Pack","done":false}]},
    {"name":"Print","tasks_attributes":[{"title":"","done":true}]}
  ]'
```

The server returns HTTP 200 with one result per item in request order. The first item has status 201 and a new ID. The second has status 422. The blank child field cancels its parent and all children in that group. A duplicate unique value gives status 409.

Send 1 to 100 parents and up to 100 children in total. Create new projects and children. Omit child IDs and `_destroy`. Use `member_ids` for existing members. Each link counts as one child. An unknown member returns 409 for that row. If the database cannot finish the transaction, check the saved records before retrying. See `app/controllers/imports.blood` for the handler.

## HTTPS and live updates

Use a SQLite or libpq build. The Blood PostgreSQL driver supports development and tests only.

The board loads tasks and briefs in separate batches for the displayed projects. Each column lists tasks in title order. The open count changes when you move tasks.

The board uses two [live channels](https://leaves.mrpeker.com/docs#access) over one authenticated WebSocket. `BoardChannel` tracks projects, briefs and notes. `TasksChannel` tracks tasks. A committed change refreshes the page. A failed write leaves it unchanged.

Open `/projects/1/tasks/1` on your HTTPS host with a fresh sample database. The detail page subscribes to `TasksChannel` with ID 1. Change this record in a second window. Only a change to this record or its attachment refreshes the detail page. Edit forms keep unsaved input.

Run `./app-server broadcast TasksChannel 1` with the same database settings to refresh this detail page. Omit the ID to refresh the full list instead. An unknown record makes the command fail.

Sign in as an editor over HTTPS. Open `/board`. Select **Mark done** on a task. Check that the task moves to Done in a second window. Open its detail page and select **Reopen**. Readers can see the change. Only editors can use these controls.

See `app/channels/tasks_channel.blood` for both handlers. The list sends the task ID and a Boolean value to `move_task`. The detail page sends only the Boolean value to `set_done`. The subscription supplies the ID. After a connection failure, check the saved state before trying again.

Both task actions publish the task ID, the saved state and a notice. Subscribers to the task list and the matching task detail page receive separate messages. To send a notice from another process, run these commands with the same database settings. Watch the board and the task detail page in separate windows.

```sh
./app-server publish BoardChannel '{"notice":"Review the project list at noon."}'
./app-server publish TasksChannel 1 '{"notice":"Check the cover before printing."}'
```

The first notice appears on the board. The second appears only on the page for task 1.

A notice appears as plain text. Open a new page to receive future messages only. Keep sensitive data out of messages and shell arguments.

### Recover missed notices

Open the board over HTTPS. Disconnect this browser from the network. Keep the page open and the server running. Wait 20 seconds. Run the first publish command above twice from another terminal. Change the notice each time. Reconnect the browser. The last notice should appear. Check the task list and detail page separately. Reload the page. Previous notices should stay off the page.

The browser resumes the same subscription within the same session. The database keeps up to 256 messages across all channels. If any part of the interval is missing, the page requests current records after you finish any draft. See [Reconnect a subscriber](https://leaves.mrpeker.com/docs#reconnect).

### Upgrade the application

Stop workers. Back up the database. Update the application, launcher and gateway together to 0.65. Keep the 0.64 schema. Include `app/validation.blood`. Merge the models, controllers, views, nested forms, translations and editor script. Run `leaves assets:precompile` and rebuild. Test a rejected form and a corrected save.

For versions before 0.64, update `package.blood` and `package.lock` for the Blood `image` package. Include `app/variants.blood` and merge the attachment handlers, layout, translations and browser script. Run `leaves assets:precompile` and rebuild. Check existing images and downloads.

For versions before 0.63, update `app/inserts.blood`, the generated model methods and `app/controllers/import_links.blood` together. Rebuild the application. Version 0.63 keeps the 0.62 schema.

For versions before 0.62, review existing text for links. Escape the opening bracket in `\[text](/path)` to display the markup literally. Keep the original migration SQL. Include the new `rich_table` setting in the migration that creates `briefs`. Rebuild and run `./app-server db:migrate` to create `leaves_rich_briefs`. Run `./app-server db:verify` before restart.

Version 0.54 adds two migrations to create `shifts` and its lock version. Run `./app-server db:migrate` and `./app-server db:verify` on every writer. Skip the seed step. Add a record from the home page to test the new report.

Version 0.53 adds `leaves_mail.submitted`. Rebuild with `app/mail_interception.blood` and `config/mail_hooks.blood`. Review the worker environment before you release pending reports. Version 0.52 adds mailer action callbacks and keeps the 0.51 schema. Existing queued messages keep their original content. Version 0.50 adds a private envelope. Version 0.51 adds a mailer name and delivery callbacks. Run `./app-server db:migrate` and `./app-server db:verify` before restart. Older messages use `direct`. Review them before you enable delivery.

Version 0.49 adds editable mailers and previews. It uses the 0.48 schema. Version 0.48 adds multipart receipts and uses the 0.47 schema. Version 0.47 adds optional mail delivery and receipts. Review pending messages with `./app-server mail:status` before enabling delivery. Version 0.46 adds message recovery and uses the 0.45 schema. Rebuild assets before you restart. Version 0.45 adds the daily report and uses the 0.44 schema. Version 0.44 adds grouped queries and uses the 0.43 schema. Version 0.43 adds decimal calculations and uses the 0.42 schema. Version 0.42 adds two migrations for `estimates`. Version 0.41 adds an account settings table during migration. Version 0.40 adds two migrations for `milestones`. Run `leaves db:migrate`. Run `leaves db:verify` before you restart. Skip the seed script.

Open `/board` over HTTPS. Run `./app-server broadcast BoardChannel` in the same database environment to refresh connected pages. Run `./app-server broadcast ReviewChannel` to notify subscribers to the editor-only channel. The board does not subscribe to that channel.

The channel list is in `config/channels.blood`. Readers can select a project or task to view it. Editors can use the same links to edit it.

The gateway stores sessions in memory by default. To keep sessions across restarts, set `LEAVES_SESSION_STORE=database` before starting the service. Sign in and open `/board`. Restart the service with the same database, origin, gateway key and user file. Reload the page. It should keep your session.

Run `./app-server sessions:revoke NAME` with the application environment. Use the account name in place of `NAME`. Reload the page and sign in again. See [shared sessions](https://leaves.mrpeker.com/docs#shared-sessions) for multiple gateways and restore instructions.

Follow the [deployment guide](https://leaves.mrpeker.com/docs#deployment). Build the gateway from the framework repository. Build this app with `leaves build`. Use the matching `scripts/serve.py` to start the service. It waits for the app to bind its local port before starting the gateway. Use `scripts/database.py` for SQLite backups or `pg_dump` for PostgreSQL backups. Use the [recovery guide](https://leaves.mrpeker.com/docs#recovery) before upgrading.

## Contribute

See the [contribution guide](https://github.com/MrPeker/blood-on-the-leaves/blob/main/examples/CONTRIBUTING.md) for the source templates and test commands. Report reproducible problems in [GitHub issues](https://github.com/MrPeker/blood-on-the-leaves/issues).

## License

The example uses the [MIT + No Capture License, version 1.1](https://leaves.mrpeker.com/license.txt). See Section 2 for exclusions.

## Check a running service

Set these variables before you start the HTTPS gateway. Choose a free local port.

```sh
export LEAVES_MONITOR_PORT=9394
export LEAVES_ACCESS_LOG=json
```

Open a project, then change a task. Run the background worker if jobs are waiting. Check the service from the same host.

```sh
curl -fsS http://127.0.0.1:9394/ready
curl -fsS http://127.0.0.1:9394/metrics
```

Match the browser’s `X-Request-Id` header to the `request_id` in the gateway log. Check the request count and response time for each route. Keep the monitoring port private. See [Monitoring](https://leaves.mrpeker.com/docs#monitoring) for queue counts and failure checks.
