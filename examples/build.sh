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
    leaves g scaffold Location post:references:unique place:string
    leaves g scaffold Masthead title:string --singleton
    leaves g routes Masthead --singular
    leaves g routes Post Location --singular
    leaves g nested Post Location --update-only --allow-destroy
    leaves g routes Post Comment
    leaves g nested Post Comment
    leaves g controller Read
    model=comments
    cp "$src/read.in" app/controllers/read_page.blood
    ;;
  board)
    leaves g scaffold Project name:string:unique
    leaves g scaffold Task title:string project:references done:boolean
    leaves g scaffold Brief project:references:unique summary:text
    leaves g routes Project Brief --singular
    leaves g routes Project Brief --singular --prefix=/api/v1 --only=show
    leaves g nested Project Brief --allow-destroy
    leaves g routes Project Task
    leaves g routes Task --prefix=/api/v1 --only=index,show
    leaves g nested Project Task --allow-destroy
    leaves g job CloseProject 'UPDATE tasks SET done=TRUE WHERE project_id=CAST(? AS BIGINT)'
    leaves g controller Board
    model=tasks
    cp "$src/board.in" app/controllers/board_page.blood
    ;;
esac
# Keep a short-lived shortcut to a record only after its entire request commits.
python3 - "$model" "$root/examples/import.in" <<'PYTHON'
from pathlib import Path
import sys

name = sys.argv[1]
parent, fields = ("posts", '"title", "body"') if name == "comments" else ("projects", '"name"')
one = "location" if name == "comments" else "brief"
template = Path(sys.argv[2]).read_text().replace("@one", one)
controller = template.replace("@parent", parent).replace("@child", name).replace("@fields", fields)
Path("app/controllers/imports.blood").write_text(controller)

config = Path("config/custom.blood")
custom = config.read_text()
line = '        Endpoint { method: .Get, path: "/up", id: CUSTOM_BASE },'
if custom.count(line) != 1 or custom.count("    fail .NotFound") != 1:
    raise SystemExit("Expected the generated custom route table and handler")
config.write_text(
    custom.replace(line, line + '\n        Endpoint { method: .Post, path: "/imports/' + parent + '", id: CUSTOM_BASE + 1 },')
    .replace("fails { sql.Error }", "fails { sql.Error, http.Answered }")
    .replace("    fail .NotFound", "    if req.route_id == CUSTOM_BASE + 1 { return import_rows(req)? }\n    fail .NotFound")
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
cat "$src/style.css" >> app/assets/stylesheets/application.css
leaves assets:precompile
leaves check
