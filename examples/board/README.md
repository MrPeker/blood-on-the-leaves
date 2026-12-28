# Project board

An example application for [Blood on the Leaves](https://leaves.mrpeker.com/). Install [Blood 0.0.26](https://blood-lang.org/) and build the [Leaves CLI](https://github.com/MrPeker/blood-on-the-leaves). Add both commands to PATH.

Run these commands from this directory. Seed a new database once.

```sh
leaves test
leaves db:seed
leaves server
```

Open [the board](http://127.0.0.1:3000/board). Select a task, change Done to Yes, and save it. Return to the board to see the task in its new column. Select Add task under a project. The form already contains its project ID.

To close all the tasks for project 1, run these commands from another terminal in the same directory.

```sh
leaves jobs:enqueue close_project 1
leaves jobs:work
```

Refresh the board. Edit `app/controllers/board_page.blood` to change the columns. Edit `app/jobs/close_project_job.blood` to change the job.

Use local test data only in development. The server listens on loopback. The default configuration lets any local client change data.

## Create a project with tasks

Select **New project** on the board. Enter a project name. Select **Add task** for each task. Use **Remove** to discard an unsaved task. Select **Save** and return to the board.

To do the same in a second terminal, run this command.

```sh
curl http://127.0.0.1:3000/projects \
  -H 'Content-Type: application/json' \
  -d '{"name":"Next issue","tasks_attributes":[{"title":"Write","done":false},{"title":"Edit","done":false}]}'
```

The board enables `leaves g nested Project Task --allow-destroy`. The JSON API can update and delete tasks that belong to the selected project. See [Nested writes](https://leaves.mrpeker.com/docs#nested) for the request format.

## PostgreSQL development

Generate a separate copy from the framework checkout with `sh examples/build.sh board ../board-pg --database=postgresql`. Set `LEAVES_DATABASE_URL` to a new database before seeding. See the [PostgreSQL guide](https://leaves.mrpeker.com/docs#postgresql).

## HTTPS and live updates

The following instructions apply to SQLite builds.

The board fetches projects and tasks in two queries. Each column lists tasks in title order. The open count changes when you move tasks.

The board refreshes after committed record changes when served through the Leaves 0.6 gateway. Readers can view records. Editors can change all records. Run one gateway instance per application.

Follow the [deployment guide](https://leaves.mrpeker.com/docs#deployment). Build the gateway from the framework repository. Build this app with `leaves build`. The service launcher and backup utility are in `scripts/`. Use the [recovery guide](https://leaves.mrpeker.com/docs#recovery) before upgrading.

## Contribute

See the [contribution guide](https://github.com/MrPeker/leaves-board/blob/main/CONTRIBUTING.md) for the source templates and test commands. Report reproducible problems in [GitHub issues](https://github.com/MrPeker/leaves-board/issues).

## License

The example uses the [MIT + No Capture License, version 1.1](https://leaves.mrpeker.com/license.txt). See Section 2 for exclusions.
