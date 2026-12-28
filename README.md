# Blood on the Leaves

Leaves generates editable Blood web applications. A scaffold serves HTML and JSON through the same controllers and persists records in SQLite.

[Guides](https://leaves.mrpeker.com/docs) · [HTTP reference](https://leaves.mrpeker.com/docs#api) · [Download 0.3.0](https://leaves.mrpeker.com/leaves-0.3.0.zip)

## Run a blog

Use [Blood 0.0.26](https://github.com/anomalyco/blood/releases/tag/v0.0.26) with the platform prerequisites in the [Blood guide](https://blood-lang.org/). Run the following from the Leaves source directory in a POSIX shell.

```sh
blood build -o leaves
export PATH="$PWD:$PATH"
leaves new ../blog
cd ../blog
leaves generate scaffold Post title:string body:text
leaves generate scaffold Comment post:references body:text
leaves db:migrate
leaves routes
leaves server
```

Open <http://127.0.0.1:3000/posts> and create a post. Run `curl http://127.0.0.1:3000/posts` in another terminal to see the same data. Stop the server with Ctrl+C. Restart after editing source files. Commit the generated package.lock file with your app.

## Try the example projects

The [field journal](https://github.com/MrPeker/leaves-journal) displays the latest posts and their comments. The [project board](https://github.com/MrPeker/leaves-board) groups tasks by project. A job closes the tasks for a project.

To generate both from this checkout, build the CLI and set PATH as above. Run these commands in the framework source directory.

```sh
sh examples/build.sh journal ../journal
sh examples/build.sh board ../board
(cd ../journal && leaves db:seed && leaves server -p 3100)
```

Visit [the journal](http://127.0.0.1:3100/read). Start the board in a second terminal with `(cd ../board && leaves db:seed && leaves server -p 3200)`. Open [the board](http://127.0.0.1:3200/board). Seed each new database once.

## Where to edit

| Path in the generated project | Purpose |
| --- | --- |
| app/models | Typed records, query functions, validation and references |
| app/controllers | Request handling and response selection |
| app/views | Layout, forms and record pages |
| app/assets/stylesheets | CSS embedded at a content-based URL by the CLI |
| app/jobs | Persistent queue and job handlers |
| config/custom.blood | Custom routes and their handlers, including the database health check |
| config/routes.blood | Generated route, job and migration index. Keep it unchanged. |
| db/migrate | Ordered schema changes. Keep applied versions unchanged. |
| db/seeds.sql | SQL for `leaves db:seed` |
| test | HTTP tests with an isolated database |

See the [guides and HTTP reference](site/docs.html) for commands, examples and configuration. Run `make site` to build a source archive and serve the documentation at <http://127.0.0.1:8000>. The static site does not need a JavaScript build tool.

## Development

- `make check` checks the CLI, runs the linter and executes unit tests.
- `make test` also uses Python 3 to generate a project, compile the server and test it over HTTP. The first run needs network access to fetch Blood packages.
- Run `make test-examples` to generate, build and test both applications over HTTP.
- `make dist` rebuilds the downloadable source archive from the project. No local databases, executables or credentials are packaged.
- Run `leaves test` and `leaves build` inside a generated application. The executable is named `app-server`.

The CLI renders application files from the templates in models.blood, controllers.blood, views.blood, jobs.blood, services.blood, delivery.blood and server.blood. The original 0.1 generator remains available to existing projects through `leaves generate RESOURCE FIELD:TYPE ...`. Back up existing data before migrating manually. New applications reject blank text fields.

## Publish the documentation

The site contains static files only. For your own deployment, set your Worker name and domain in `cloudflare.config.ts`. Run `make dist` and check the contents of `site/`. From this repository, run `cf deploy site --dry-run` with the Cloudflare CLI. Review the domain before running `cf deploy site` with your account. The local application server is a separate executable.

## Upgrading

Install 0.3 in a new directory. The CLI does not rewrite earlier application templates. Back up the database and port custom changes. Rehearse migrations on a copy. See the [upgrade notes](https://leaves.mrpeker.com/docs#changes) for queued jobs.

## Scope and limits

Leaves 0.3 targets local development. The server binds to loopback. HTTP Basic authentication is optional and unencrypted. Do not use real passwords. Back up data before rollback. A table rollback drops the table. Use only trusted project code, migrations and jobs.

The design draws on the [Rails guides](https://guides.rubyonrails.org/). Leaves does not implement the Rails API or run Ruby applications.

| Area | Available now | Remaining work |
| --- | --- | --- |
| Models | Typed CRUD, literal search, ordered queries, pagination, required fields, uniqueness and foreign keys | Lazy query chains, rich associations, callbacks, polymorphism, multiple databases |
| Controllers and views | Resource routes, standalone pages, HTML forms, JSON, PATCH, custom routes, local sessions, origin checks | Routing DSL, flash messages, localization, hot reload |
| Operations | SQLite migrations, seed scripts, schema dump, test generation, delayed jobs and retries | Recurring jobs, application deployment tooling, production hardening |
| Other Rails components | Shared layout, fingerprinted CSS, binary attachments, outgoing mail queue, sendmail adapter and cache | General asset pipeline, inbound mail, rich text, WebSockets, full authentication and authorization |

Only the tested compiler version is supported. The Blood project describes its runtime as pre-alpha. See the [upstream notes](https://github.com/anomalyco/blood/tree/v0.0.26) before using it.
