#!/bin/sh
set -eu
case "${1:-}" in journal|board) ;; *) echo 'Usage: examples/build.sh journal|board NEW_DIRECTORY [--database=postgresql|libpq]' >&2; exit 2 ;; esac
case "$#" in
  2) ;;
  3) case "$3" in --database=postgresql|--database=libpq) ;; *) exit 2 ;; esac ;;
  *) exit 2 ;;
esac
root=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
src=$root/examples/$1
export PATH=$root:$PATH
if [ "$#" -eq 3 ]; then
  leaves new "$2" "$3"
else
  leaves new "$2"
fi
cd "$2"
case "$1" in
  journal)
    leaves g scaffold Post title:string:unique body:rich_text
    leaves g scaffold Comment post:references author:string body:text
    leaves g mailbox comments Comment post_id:route author:sender body:body --receipt
    leaves g scaffold Location post:references:unique place:string
    leaves g scaffold Masthead title:string --singleton
    leaves g routes Masthead --singular
    leaves g routes Post Location --singular
    leaves g nested Post Location --update-only --allow-destroy
    leaves g routes Post Comment
    leaves g routes Post Comment --prefix=/review --host=localhost --as=review_comments --only=index,show
    leaves g routes Post Comment --prefix=/review --host=desk.localhost --as=desk_comments
    leaves g nested Post Comment
    leaves g scaffold Label name:string subject:polymorphic:Post,Comment
    leaves g routes Post Label --via=subject
    leaves g routes Comment Label --via=subject
    leaves g routes Post Comment Label --via=subject
    leaves g nested Post Label --via=subject --allow-destroy
    leaves g nested Comment Label --via=subject
    leaves g scaffold Clipping body:text post:references:optional:nullify source:polymorphic:Comment,Location:optional:nullify
    leaves g routes Post Clipping
    leaves g nested Post Clipping
    leaves g routes Comment Clipping --via=source
    leaves g routes Location Clipping --via=source
    leaves g nested Comment Clipping --via=source
    leaves g nested Location Clipping --via=source
    leaves g scaffold Credit byline:string owner:polymorphic:Post,Clipping:unique:optional:nullify
    leaves g routes Post Credit --via=owner --singular
    leaves g routes Clipping Credit --via=owner --singular
    leaves g nested Post Credit --via=owner --update-only --allow-destroy
    leaves g nested Clipping Credit --via=owner --replace=explicit --allow-destroy
    leaves g scaffold Topic name:string:unique
    leaves g scaffold Tagging post:references topic:references --join
    leaves g routes Post Tagging
    leaves g routes Topic Tagging
    leaves g nested Post Tagging --ids=topic --label=name
    leaves g nested Topic Tagging --ids=post --label=title
    leaves g scaffold Visit visited_on:date cost:money:TRY post:references --lock
    leaves g routes Post Visit
    leaves g nested Post Visit --allow-destroy
    leaves g join_fields Tagging post:references topic:references context:string:default=Related
    leaves g through Topic Tagging Post Comment
    leaves g scaffold Observation observed_at:datetime description:string post:references --lock
    leaves g routes Post Observation
    leaves g nested Post Observation --allow-destroy
    leaves g scaffold Reading site:string elevation:decimal:24:6 post:references --lock
    leaves g routes Post Reading
    leaves g nested Post Reading --allow-destroy
    leaves g scaffold Outing trail:string minutes:integer distance:decimal:18:3 post:references --lock
    leaves g routes Post Outing
    leaves g channel JournalChannel Post Location Masthead Label Clipping Credit Topic Tagging Visit Observation Reading Outing
    leaves g channel CommentsChannel Comment --record
    cp "$src/actions.in" app/channels/comments_channel.blood
    leaves g action CommentsChannel reply post_id body
    leaves g channel ReviewChannel --editor-only
    leaves g controller Read
    model=comments
    cp "$src/read.in" app/controllers/read_page.blood
    ;;
  board)
    leaves g scaffold Project name:string:unique
    leaves g scaffold Task title:string project:references done:boolean
    leaves g mailbox tasks Task project_id:route title:subject done:false --receipt
    leaves g scaffold Brief project:references:unique summary:rich_text
    leaves g routes Project Brief --singular
    leaves g routes Project Brief --singular --prefix=/api/v1 --only=show
    leaves g nested Project Brief --allow-destroy --replace=explicit
    leaves g routes Project Task
    leaves g routes Project Task --prefix=/review --host=localhost --as=review_tasks --only=index,show
    leaves g routes Project Task --prefix=/review --host=desk.localhost --as=desk_tasks
    leaves g routes Task --prefix=/api/v1 --only=index,show
    leaves g nested Project Task --allow-destroy
    leaves g scaffold Note body:text subject:polymorphic:Project,Task
    leaves g routes Project Note --via=subject
    leaves g routes Task Note --via=subject
    leaves g routes Project Task Note --via=subject
    leaves g nested Project Note --via=subject --allow-destroy
    leaves g nested Task Note --via=subject
    leaves g job CloseProject 'UPDATE tasks SET done=TRUE WHERE project_id=CAST(? AS BIGINT)'
    cp "$src/close_project.in" app/jobs/close_project_job.blood
    leaves g scaffold Idea title:string project:references:optional:nullify source:polymorphic:Task,Brief:optional:nullify
    leaves g routes Project Idea
    leaves g nested Project Idea
    leaves g routes Task Idea --via=source
    leaves g routes Brief Idea --via=source
    leaves g nested Task Idea --via=source
    leaves g nested Brief Idea --via=source
    leaves g scaffold Contact person:string owner:polymorphic:Project,Idea:unique
    leaves g routes Project Contact --via=owner --singular
    leaves g routes Idea Contact --via=owner --singular
    leaves g nested Project Contact --via=owner --update-only --allow-destroy
    leaves g nested Idea Contact --via=owner --replace=explicit --allow-destroy
    leaves g scaffold Member name:string:unique
    leaves g scaffold Membership project:references member:references --join
    leaves g routes Project Membership
    leaves g routes Member Membership
    leaves g nested Project Membership --ids=member --label=name
    leaves g nested Member Membership --ids=project --label=name
    leaves g scaffold Expense spent_on:date amount:money:USD description:string project:references --lock
    leaves g routes Project Expense
    leaves g nested Project Expense --allow-destroy
    leaves g join_fields Membership project:references member:references role:string:default=Contributor
    leaves g through Member Membership Project Task
    leaves g scaffold Milestone due_at:datetime title:string project:references --lock
    leaves g routes Project Milestone
    leaves g nested Project Milestone --allow-destroy
    leaves g scaffold Estimate activity:string hours:decimal:8:3 project:references --lock
    leaves g routes Project Estimate
    leaves g nested Project Estimate --allow-destroy
    leaves g scaffold Shift activity:string minutes:integer cost:money:USD project:references --lock
    leaves g routes Project Shift
    leaves g channel BoardChannel Project Brief Note Idea Contact Member Membership Expense Milestone Estimate Shift
    leaves g channel TasksChannel Task --record
    cp "$src/actions.in" app/channels/tasks_channel.blood
    leaves g action TasksChannel move_task task_id done
    leaves g action TasksChannel set_done done --record
    leaves g channel ReviewChannel --editor-only
    leaves g controller Board
    model=tasks
    cp "$src/board.in" app/controllers/board_page.blood
    ;;
esac
leaves g mailer ActivityMailer report
# Keep a short-lived shortcut to a record only after its entire request commits.
python3 - "$model" "$root/examples/import.in" "$root/examples/review.in" "$root/examples/report.in" <<'PYTHON'
from pathlib import Path
import sys

name = sys.argv[1]
report = Path(sys.argv[4]).read_text().replace("@model", name).replace("@singular", name[:-1])
Path("app/views/mailers/activity_mailer/report.blood").write_text(report)
mailboxes = Path("config/mailboxes.blood")
registration = 'path: "activity_mailer/report"'
if mailboxes.read_text().count(registration) != 1:
    raise SystemExit("Expected a report mailer")
mailboxes.write_text(mailboxes.read_text().replace(registration, registration + ', label: "Record IDs", sample: "1,2,3"'))
layout = Path("app/views/mailers/layout.blood")
accent, paper, ink = ("#a84226", "#f9f6ee", "#322d23") if name == "comments" else ("#075e4a", "#f3f5f4", "#173c32")
layout.write_text(layout.read_text().replace("#ae160f", accent).replace("#f6f5f3", paper).replace("#211f1c", ink))
parent, fields = ("posts", '"title", "body"') if name == "comments" else ("projects", '"name"')
one = "location" if name == "comments" else "brief"
poly = "labels" if name == "comments" else "notes"
optional, key, label = ("clippings", "post_id", "Post") if name == "comments" else ("ideas", "project_id", "Project")
single, person = ("credit", "byline") if name == "comments" else ("contact", "person")
target, join = ("topic", "taggings") if name == "comments" else ("member", "memberships")
template = (Path(sys.argv[2]).read_text().replace("@one", one).replace("@poly", poly)
            .replace("@optional", optional).replace("@single", single).replace("@target", target))
controller = template.replace("@parent", parent).replace("@child", name).replace("@fields", fields)
Path("app/controllers/imports.blood").write_text(controller)
links = Path(sys.argv[2]).with_name("import_links.in").read_text()
links = (links.replace("@links", join).replace("@owners", parent).replace("@owner_id", key)
         .replace("@targets", target + "s").replace("@target_id", target + "_id")
         .replace("@field", "context" if name == "comments" else "role")
         .replace("@label", "title" if name == "comments" else "name")
         .replace("@feed", "/read" if name == "comments" else "/board"))
Path("app/controllers/import_links.blood").write_text(links)

# Return from a label or note to the record it describes.
view = Path(f"app/views/{poly}.blood")
handler = Path(f"app/controllers/{poly}_controller.blood")
signature = "priv fn detail(row: Record, links: app.Links, live: str) -> http.Response"
footer = '    body.push("</dl><footer>")'
show = "return detail(row, links, live)"
source = view.read_text()
actions = handler.read_text()
if source.count(signature) != 1 or source.count(footer) != 1 or actions.count(show) != 1:
    raise SystemExit("Expected one generated detail view and action")
main_field, child_field = ("title", "author") if name == "comments" else ("name", "title")
link = """
    let subject = parent_subject(row)?
    let path_to_owner = if links.ancestor_ids.is_empty() {
        app.polymorphic_path(subject)?
    } else {
        app.route_@base_@child(links.ancestor_ids[0]).member(links.parent_id)
    }
    let label = match subject {
        .Row_@parent { row: owner } => html.escape_text(owner.@main_field),
        .Row_@child { row: owner } => html.escape_text(owner.@child_field),
    }
    body.push("<a href='$path_to_owner'>$label</a>")"""
link = link.replace("@main_field", main_field).replace("@child_field", child_field).replace("@base", parent[:-1])
view.write_text(source.replace(signature, signature + " needs { sql.Db } fails { sql.Error }")
                .replace(footer, footer + link.replace("@parent", parent).replace("@child", name)))
handler.write_text(actions.replace(show, show + "?"))

# Choose a parent by name in the standalone editor. Nested routes supply it.
view = Path(f"app/views/{optional}.blood")
handler = Path(f"app/controllers/{optional}_controller.blood")
source = view.read_text()
actions = handler.read_text()
editor = "priv fn editor(id: i64, pairs: [(str, str)], message: str, links: app.Links, errors: app.Errors = app.Errors {}) -> http.Response needs { sql.Db }"
control = '        if !links.route.supplies(field.0) { body.push(app.checked_control(field.0, field.1, pairs, "", locale, links.zone, errors)) }'
for marker in (signature, footer, editor, control):
    if source.count(marker) != 1:
        raise SystemExit("Expected an editable child view")
form = "    let pairs = app.form_data(req)?"
if actions.count(show) != 1 or actions.count(form) != 1:
    raise SystemExit("Expected a detail action and a form")
first, second, text, summary = ("Comment", "Location", "body", "place") if name == "comments" else ("Task", "Brief", "title", "summary")
second_table = one + "s"
link = """
    if parent_@key(row)? is .Some(owner) {
        body.push("<a href='${app.polymorphic_path(owner)?}'>${html.escape_text(owner.@field)}</a>")
    }
    if parent_source(row)? is .Some(origin) {
        let title = match origin {
            .Row_@first_table { row: item } => "${locale.text("types.@first")} · ${html.escape_text(item.@text)}",
            .Row_@second_table { row: item } => "${locale.text("types.@second")} · ${html.escape_text(item.@summary)}",
        }
        body.push("<a href='${app.polymorphic_path(origin)?}'>$title</a>")
    }
    if app.resource_@singles.one_for_via_owner_@base_id(row.id)? is .Some(entry) {
        body.push("<a href='${app.polymorphic_path(entry, app.under(row))?}'>${locale.text("@single.title")} · ${html.escape_text(entry.@person)}</a>")
    } else {
        body.push("<a href='${app.new_polymorphic_path(app.resource_@singles.collection(), app.under(row))?}'>${locale.text("@single.add")}</a>")
    }"""
link = (link.replace("@single", single).replace("@person", person).replace("@base", optional[:-1]))
picker = """
        if links.route.supplies(field.0) || field.0 == "source_id" { continue }
        if field.0 == "@key" || field.0 == "source_type" {
            let select = try {
                if field.0 == "@key" { assignment(pairs, locale)? } else { source_select(pairs, locale)? }
            } catch {
                err => return http.Response.status_json(app.error_status(err)),
            }
            if field.0 == "@key" { body.push(app.field_feedback(select, field.0, locale, errors)) }
            else { body.push(app.field_feedback(select, "source", locale, errors, ["source_type", "source_id"])) }
        } else { body.push(app.checked_control(field.0, field.1, pairs, "", locale, links.zone, errors)) }"""
defaults = """
    let pairs: Vec<(str, str)> = []
    if id == 0 && message.is_empty() && links.route.via == "source" {
        pairs = source_defaults(links) catch {
            err => return http.Response.status_json(app.error_status(err)),
        }
    } else {
        for pair in data { pairs.push(pair.clone()) }
    }"""
assign = Path(sys.argv[2]).with_name("assign_selected.in").read_text()
Path("app/controllers/assign_selected.blood").write_text(
    assign.replace("@items", optional).replace("@owner", parent[:-1]).replace("@key", key)
          .replace("@text", text).replace("@home", "/read" if name == "comments" else "/board"))
assignment = Path(sys.argv[2]).with_name("assignment.in").read_text()
sources = Path(sys.argv[2]).with_name("source.in").read_text()
source = (source.replace(editor + " {", editor.replace("pairs:", "data:") + " {" + defaults)
          .replace(control, picker.strip("\n"))
          .replace(signature, signature + " needs { sql.Db } fails { sql.Error }")
          .replace(footer, footer + link))
view.write_text((source + "\n" + assignment + "\n" + sources).replace("@parent", parent).replace("@field", main_field)
                .replace("@first_table", name).replace("@second_table", second_table)
                .replace("@first", first).replace("@second", second).replace("@text", text).replace("@summary", summary)
                .replace("@key", key).replace("@label", label))
handler.write_text(actions.replace(show, show + "?").replace(form, "    let pairs = source_pairs(app.form_data(req)?)?"))

# A credit can outlive its owner. A contact always has one.
view = Path(f"app/views/{single}s.blood")
handler = Path(f"app/controllers/{single}s_controller.blood")
source = view.read_text()
actions = handler.read_text()
if source.count(signature) != 1 or source.count(footer) != 1 or actions.count(show) != 1:
    raise SystemExit("Expected a singular detail action")
owner = """
    let label = match origin {
        .Row_@parent { row: item } => html.escape_text(item.@field),
        .Row_@optional { row: item } => html.escape_text(item.@text),
    }
    body.push("<a href='${app.polymorphic_path(origin)?}'>$label</a>")"""
owner = (owner.replace("@parent", parent).replace("@field", main_field)
         .replace("@optional", optional).replace("@text", text))
if single == "credit":
    owner = "\n    if parent_owner(row)? is .Some(origin) {" + owner.replace("\n", "\n    ") + "\n    }"
else:
    owner = "\n    let origin = parent_owner(row)?" + owner
view.write_text(source.replace(signature, signature + " needs { sql.Db } fails { sql.Error }")
                .replace(footer, footer + owner))
handler.write_text(actions.replace(show, show + "?"))

# Follow each shared record back to all its owners.
view = Path(f"app/views/{target}s.blood")
handler = Path(f"app/controllers/{target}s_controller.blood")
source = view.read_text()
actions = handler.read_text()
if source.count(signature) != 1 or source.count(footer) != 1 or actions.count(show) != 1:
    raise SystemExit("Expected a shared record detail action")
owners = """
    body.push("</dl><h2>${locale.text("owners.title")}</h2>")
    let owners = app.resource_@join.@parent_for_@target(row.id)?
    let by_owner = Map.new<i64, app.resource_@join.Record>()
    for item in app.resource_@join.for_@target_id(row.id)? {
        by_owner.insert(item.@owner_id, item.clone())
    }
    if owners.is_empty() { body.push("<p>${locale.text("owners.empty")}</p>") }
    for item in owners {
        let link = by_owner.remove(item.id) ?? continue
        let link_path = app.polymorphic_path(link, app.under(row))?
        body.push("<p><a href='${app.polymorphic_path(item)?}'>${html.escape_text(item.@field)}</a> · <a href='$link_path'>${html.escape_text(link.@attribute)}</a></p>")
    }
    let total = app.through_@targets_@children.count(row.id)?
    if total > 0 || offset > 0 {
        body.push("<h2 id='related'>${locale.text("related.title")} ($total)</h2>")
        for entry in app.through_@targets_@children.load(row.id, 10, offset, true)? {
            body.push("<p><a href='${app.polymorphic_path(entry)?}'>${html.escape_text(entry.@summary)}</a></p>")
        }
        if offset > 0 {
            let previous = if offset > 10 { offset - 10 } else { 0 }
            body.push("<a rel='prev' href='$path?offset=$previous#related'>${locale.text("related.previous")}</a> ")
        }
        if total - offset > 10 {
            body.push("<a rel='next' href='$path?offset=${offset + 10}#related'>${locale.text("related.next")}</a>")
        }
    }
    body.push("<footer>")"""
owners = (owners.replace("@join", join).replace("@parent", parent).replace("@target", target)
          .replace("@owner_id", parent[:-1] + "_id").replace("@field", main_field)
          .replace("@children", name).replace("@summary", "body" if name == "comments" else "title")
          .replace("@attribute", "context" if name == "comments" else "role"))
detail = signature.replace("live: str", "live: str, offset: i64")
listing = 'priv fn listing(rows: Vec<Record>, term: str, links: app.Links, controls: str = "", footer: str = "") -> http.Response'
render = '        body.push("<article>$label<span>${html.escape_text(first)}</span></article>")'
calls = ("return listing(rows, term, links)", "return listing(rows, term, links, request.controls(), footer)")
if source.count(listing) != 1 or source.count(render) != 1 or any(actions.count(call) != 1 for call in calls):
    raise SystemExit("Expected a shared record listing")
preload = f"    let latest = app.through_{target}s_{name}.preload(rows.view_of(), true)?"
source = source.replace(listing + " {", listing + " needs { sql.Db } fails { sql.Error } {\n" + preload)
source = source.replace(render, """        body.push("<article>$label<span>${html.escape_text(first)}</span>")
        for entry in latest.remove(row.id) ?? [] {
            body.push("<a href='${app.polymorphic_path(entry)?}'>${locale.text("related.latest")}</a>")
        }
        body.push("</article>")""")
for call in calls:
    actions = actions.replace(call, call + "?")
view.write_text(source.replace(signature, detail + " needs { sql.Db } fails { sql.Error }")
                .replace(footer, owners.strip("\n")))
detail_action = "if app.wants_html(req) { " + show + " }"
if actions.count(detail_action) != 1:
    raise SystemExit("Expected a shared record HTML response")
handler.write_text(actions.replace(detail_action, '''if app.wants_html(req) {
            let params = app.query(req)?
            return detail(row, links, live, app.page_number(params, "offset", 0)?)?
        }'''))

for table in (name, second_table):
    path = Path(f"app/views/{table}.blood")
    details = path.read_text()
    if details.count(footer) != 1:
        raise SystemExit("Expected a source detail footer")
    action = '    if links.allows(.Update) { body.push("<a href=\'${app.route_@base_@child(row.id).new_path()}\'>${locale.text("source.save")}</a>") }'
    action = action.replace("@base", table[:-1]).replace("@child", optional)
    if table == name:
        collection = """
    let related = if links.parent_id > 0 {
        app.route_@base_@child_@items(links.parent_id, row.id)
    } else {
        app.route_@child_@items(row.id)
    }
    body.push("<a href='${related.base}'>${locale.text("@caption")}</a>")"""
        action += (collection.replace("@base", parent[:-1]).replace("@child", name[:-1])
                   .replace("@items", poly).replace("@caption", "labels.list" if name == "comments" else "board.notes"))
    path.write_text(details.replace(footer, footer + "\n" + action))

if name == "tasks":
    task = Path("app/views/tasks.blood")
    details = task.read_text()
    if details.count(footer) != 1:
        raise SystemExit("Expected a task detail footer")
    task.write_text(details.replace(footer, footer + """
    if links.allows(.Update) { body.push(app.tasks_channel.control(row, true, locale)) }"""))

config = Path("config/custom.blood")
custom = config.read_text()
line = '        Endpoint { method: .Get, path: "/up", id: CUSTOM_BASE },'
if custom.count(line) != 1 or custom.count("    fail .NotFound") != 1:
    raise SystemExit("Expected the generated custom route table and handler")
review = Path(sys.argv[3]).read_text()
Path("app/controllers/review.blood").write_text(
    review.replace("@parent", parent).replace("@child", name).replace("@field", main_field).replace("@owner", key)
)
spending = Path(sys.argv[2]).with_name("spending.in").read_text()
report = (("visits", "visited_on", "cost", "TRY", "/read", "journal") if name == "comments"
          else ("expenses", "spent_on", "amount", "USD", "/board", "board"))
logs, category, metric, totals = (
    ("outings", "trail", "distance", "/outing-totals") if name == "comments"
    else ("shifts", "activity", "cost", "/shift-totals")
)
log_model = Path(f"app/models/{logs}.blood")
source = log_model.read_text()
negative = '.starts_with("-")' if metric == "distance" else ' < 0'
signature = "pub fn validate_patch(input: Patch) -> app.Errors {\n    let errors = app.Errors {}"
if source.count(signature) != 1:
    raise SystemExit("Expected the shared model validator")
rules = (
    '\n    if input.r#minutes is .Set(n) && n <= 0 { errors.add("minutes", "positive") }'
    f'\n    if input.r#{metric} is .Set(v) && v{negative} {{ errors.add("{metric}", "nonnegative") }}'
)
log_model.write_text(source.replace(signature, signature + rules))
display = "report_money(row.stats.sum, locale)?"
if metric == "distance":
    display = 'if duration { "${locale.decimal(row.stats.sum)} km" } else { ' + display + ' }'
slots = ("resource", "date", "amount", "currency", "feed", "home", "logs", "category", "metric", "totals", "display")
for slot, value in zip(slots, report + (logs, category, metric, totals, display)):
    spending = spending.replace("@" + slot, value)
Path("app/controllers/spending.blood").write_text(spending)
routes = f"""
        Endpoint {{ method: .Post, path: "/imports/{parent}", id: CUSTOM_BASE + 1 }},
        Endpoint {{ method: .Get, path: "/review", id: CUSTOM_BASE + 2, replica: true, rule: HostRule {{ host: "localhost" }} }},
        Endpoint {{ method: .Get, path: "/review", id: CUSTOM_BASE + 3, replica: true, rule: HostRule {{ host: "desk.localhost" }} }},
        Endpoint {{ method: .Get, path: "/spending", id: CUSTOM_BASE + 4, replica: true }},
        Endpoint {{ method: .Get, path: "{totals}", id: CUSTOM_BASE + 5, replica: true }},
        Endpoint {{ method: .Get, path: "/assign-{optional}", id: CUSTOM_BASE + 6, replica: true }},
        Endpoint {{ method: .Post, path: "/assign-{optional}", id: CUSTOM_BASE + 7 }},
        Endpoint {{ method: .Get, path: "/imports/{join}", id: CUSTOM_BASE + 8, replica: true }},
        Endpoint {{ method: .Post, path: "/imports/{join}", id: CUSTOM_BASE + 9 }},"""
handlers = """    if req.route_id == CUSTOM_BASE + 1 { return import_rows(req)? }
    if req.route_id == CUSTOM_BASE + 2 { return review_index(req, false)? }
    if req.route_id == CUSTOM_BASE + 3 { return review_index(req, true)? }
    if req.route_id == CUSTOM_BASE + 4 { return report_index(req, false)? }
    if req.route_id == CUSTOM_BASE + 5 { return report_index(req, true)? }
    if req.route_id == CUSTOM_BASE + 6 { return resource_@items.assignments(req)? }
    if req.route_id == CUSTOM_BASE + 7 { return resource_@items.assign_selected(req)? }
    if req.route_id == CUSTOM_BASE + 8 { return resource_@links.edit_links(req)? }
    if req.route_id == CUSTOM_BASE + 9 { return resource_@links.import_links(req)? }
    fail .NotFound""".replace("@items", optional).replace("@links", join)
config.write_text(
    custom.replace(line, line + routes)
    .replace("fails { sql.Error }", "fails { sql.Error, http.Answered }")
    .replace("    fail .NotFound", handlers)
)

path = Path(f"app/models/{name}.blood")
source = path.read_text()
signature = "pub fn on_change(phase: Phase, row: Record)"
start = signature + " fails { sql.Error } {"
if source.count(start) != 1:
    raise SystemExit("Expected one generated model callback")
hook = """
    if phase is .AfterCommit { operation } && operation != .Destroy {
        app.cache_write("recent-@model", "${row.id}", 3600)?
    }"""
path.write_text(source.replace(start, signature + " needs { sql.Db } fails { sql.Error } {" + hook.replace("@model", name)))
PYTHON
cp "$root/examples/mail_actions.in" config/mail_actions.blood
cp "$root/examples/mail_hooks.in" config/mail_hooks.blood
cp "$root/examples/mail_callbacks.in" config/mail_callbacks.blood
cp "$src/translations.in" config/translations.blood
cp "$src/subject.in" test/subject_tests.blood
cp "$src/seeds.sql" db/seeds.sql
cp "$src/README.md" README.md
mv LICENSE.leaves LICENSE
cp "$root/examples/CONTRIBUTING.md" CONTRIBUTING.md
mkdir -p .github/ISSUE_TEMPLATE
cp "$root"/.github/ISSUE_TEMPLATE/*.md .github/ISSUE_TEMPLATE/
cp "$root/.github/PULL_REQUEST_TEMPLATE.md" .github/
if [ "$#" -eq 2 ]; then
  mkdir -p scripts
  cp "$root/scripts/database.py" "$root/scripts/serve.py" scripts/
elif [ "$3" = "--database=libpq" ]; then
  mkdir -p scripts
  cp "$root/scripts/serve.py" scripts/
fi
cp "$src/favicon.svg" app/assets/images/
styles=app/assets/stylesheets
mv "$styles/application.css" "$styles/base.css"
cp "$src/style.css" "$styles/$1.css"
cp "$root/examples/spending.css" "$root/examples/assignment.css" "$styles/"
printf '@import "base.css";\n@import "%s.css";\n@import "spending.css";\n@import "assignment.css";\n' "$1" > "$styles/application.css"
leaves assets:precompile
leaves check
