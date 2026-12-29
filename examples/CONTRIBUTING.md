# Contribute to an example

Follow the [example setup instructions](https://leaves.mrpeker.com/docs#examples). Open the generated application directory. Run `leaves test`. Start the app with sample data. Check your change in a browser and through the related JSON route. Restart the app and check the saved record.

Run `leaves server` during development. Enter text in a form, then save a stylesheet change. Check that the style changes and the text stays in the field. Stop the server before you run generators or change the schema.

## Keep the example reproducible

Run `leaves db:prepare` twice on a new development database. Check that each sample record appears once. Edit a record. Stop the server, prepare the database again and check the edit after restart.

For validation changes, enter zero minutes and a negative amount for an outing or shift. Check both errors in English and Turkish. Repeat with JSON and check the field names and codes. Confirm that the totals stay the same. Correct the inputs and save.

For changes to shared records, link two owners to the same record. Clear one selection and check the other owner. Try an old form after another edit.

The [framework repository](https://github.com/MrPeker/blood-on-the-leaves/tree/main/examples) contains the files that generate this project.

- For the journal, edit `examples/journal/read.in`, the stylesheet, seed data or README.
- For the board, edit `examples/board/board.in`, the stylesheet, seed data or README.
- Check the [visual editor](https://leaves.mrpeker.com/docs#rich-text) in a Journal post and a Board brief. Add a link to a record. Edit its address and remove it. Test an unsupported address, undo, source editing and a page reload. Attach a 960 × 480 image and a text file. Check the 160 × 80 thumbnail and the 720 × 360 preview. Download the image and compare it with the original. Test a failed save, retry, download and removal. Check the saved text with JavaScript disabled.
- Edit `examples/import_links.in` for topic contexts and member roles. Import the same pair twice. Check the ID and saved value. Try a missing reference in the last row and check that the first row stays unchanged. Repeat the [import](https://leaves.mrpeker.com/docs#bulk) with the pair index name. Import an explicit ID and verify the next automatic ID after restart. Check that a different pair cannot use the existing ID.
- Edit `examples/assign_selected.in` for [group assignments](https://leaves.mrpeker.com/docs#bulk). Assign one record in a second browser before you submit. Check that the conflict leaves the other records unchanged.
- Check [batch reads](https://leaves.mrpeker.com/docs#batches) with `batch=1`. Delete the last record on a page. Follow the next link and check the search and parent record.
- Edit `examples/review.in` to change the review list. Compare the order and fields with the [query guide](https://leaves.mrpeker.com/docs#projections). Try a page with no records.
- Edit `examples/assignment.in` to change the parent selector. Check assignment, clearing, deletion of the parent and the unassigned list after a restart.
- Edit `examples/source.in` for the source selector and form defaults. Check both types with the same ID. Delete a source and verify the saved text and assignment.
- Change styles or the browser icon in the example directory. Check the exported manifest, the rendered page and the cache headers.
- Edit the handler in the example’s `actions.in` file. Keep its registration in `examples/build.sh` consistent with the form. Test the signed-in editor, a reader and an invalid request. Verify the saved record after a restart.
- Edit `examples/mail_actions.in` for shared report and receipt rules. Compare the subject, layout and CSV in previews, exports and delivered messages. Include repeated and invalid IDs.
- Edit `examples/mail_hooks.in` for report review. Test an empty preview and a report with blind copies. Check the review address, CSV and final recipient count.
- Edit `examples/mail_callbacks.in` for shared delivery rules. Run the pause and release commands in both READMEs. Verify that only the released report creates a file.
- Register mail handlers in `examples/build.sh`. Use disposable test addresses. Check duplicate delivery, invalid references and the saved record after a restart. Use `mail:export` to inspect both receipt formats. Check the record ID and exclude incoming message content. Verify that a rollback, duplicate or automatic reply creates no extra receipt. Compare preview downloads with the exported queued message. Test the CSV against selected IDs. Check that the exported report shows To and Cc addresses and omits blind copies. Keep message files out of Git.
- Update channel registrations in `examples/build.sh`. Test committed writes, rollback, access by role and browser refresh over HTTPS. Edit two records. Check that each detail page follows only its own ID.
- Test the [monitoring port](https://leaves.mrpeker.com/docs#monitoring) over loopback. Check that the HTTPS gateway keeps it private. Verify queue counts before and after a job.
- Edit `examples/spending.in` for the [daily report](https://leaves.mrpeker.com/docs#group-totals). Check a refund, a tie and a second page with both filters active.
- Use the outing and shift reports to test sums across fields. Compare the duration filter with the grouped API. Include a tie, a second page and an invalid time.
- Check [grouped queries](https://leaves.mrpeker.com/docs#groups) with two parents. Compare the review counts before and after an edit. Check that a page includes every record in its selected groups.
- Check [exact decimal fields](https://leaves.mrpeker.com/docs#decimals) in both languages. Save a value in a parent form. Verify numeric ordering and the stored JSON string after a restart. Check [summaries](https://leaves.mrpeker.com/docs#calculations) for each parent and for an empty page.
- Test [personal time zones](https://leaves.mrpeker.com/docs#personal-zones) with a reader and an editor. Change zones in another tab. Verify that the old form cannot change the record. Check the selection after a restart.
- Test [time zones](https://leaves.mrpeker.com/docs#time-zones) on both the child and parent forms. Check a skipped time and both occurrences of a repeated time. Restart in UTC and compare the JSON timestamps.
- Check the parent edit forms. An update keeps the location ID. A brief replacement changes the ID. Submit the old form again and verify that the new brief stays intact.
- Test both session stores. With database sessions, sign out on another gateway. Check that the first gateway closes the socket and rejects the old cookie.
- Test [reconnection](https://leaves.mrpeker.com/docs#reconnect) with a second process. Publish before, during and after an interruption. Check message order, draft text and isolation between detail pages. A fresh page must skip earlier notices.
- Check the singular paths in `leaves routes`. Test creation, editing and deletion with the same URL. Check the read-only API separately.
- For labels and notes, test both parent types with the same ID. Check the links from each detail page and reject a link under the wrong parent. See `subject.in` and the route declarations in `examples/build.sh`.
- For credits and contacts, test two owner types with the same ID. Check each singular URL, the parent form, explicit replacement, and deletion. Confirm that a second insert fails.
- To change a unique reference or its nested update policy, edit `examples/build.sh`. Check the parent form, JSON updates and imports.
- Edit `examples/import.in` for the batch import handler. Both examples use this template.
- To change how each example saves the recent record ID, edit the callback in `examples/build.sh`.
- For generated models, controllers or views, change the framework template and add a regression test.

Run `make test-examples` in the framework checkout. For PostgreSQL read routing, run `make test-replica` with PostgreSQL 15 and `pg_basebackup`. Use `make test-shards` to check both examples with two HTTPS origins, separate databases and a standby. Run `make test-clusters` to check identical database names on two independent servers. Use a new directory for each build. Include the related framework change in your pull request. Keep databases, backups and local credentials out of commits.

## Report a problem

Open an [issue](https://github.com/MrPeker/blood-on-the-leaves/issues) and specify the example. Give the reproduction steps and the expected and actual results. Use sample records. Send security reports directly to the maintainer.

Submit only changes you can share under [MITNC-1.1](https://github.com/MrPeker/blood-on-the-leaves/blob/main/LICENSE). Preserve third-party notices.
