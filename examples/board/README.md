# Project board

An example application for [Blood on the Leaves](https://leaves.mrpeker.com/). Install [Blood 0.0.26](https://blood-lang.org/) and build the [Leaves CLI](https://github.com/MrPeker/blood-on-the-leaves). Add both commands to PATH.

Run these commands from this directory. Seed a new database once.

```sh
leaves test
leaves db:seed
leaves server
```

Open [the board](http://127.0.0.1:3000/board). Select a task, change Done to Yes, and save it. Return to the board to see the task in its new column. Use the project number shown on the board when adding a task.

To close all the tasks for project 1, run these commands from another terminal in the same directory.

```sh
leaves jobs:enqueue close_project 1
leaves jobs:work
```

Refresh the board. Edit `app/controllers/board_page.blood` to change the columns. Edit `app/jobs/close_project_job.blood` to change the job.

Use local test data only. The server listens on loopback. The default configuration lets any local client change data.
