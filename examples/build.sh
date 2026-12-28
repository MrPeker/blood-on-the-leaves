#!/bin/sh
set -eu
case "${1:-}" in journal|board) ;; *) echo 'Usage: examples/build.sh journal|board NEW_DIRECTORY' >&2; exit 2 ;; esac
[ "$#" -eq 2 ] || exit 2
root=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
src=$root/examples/$1
export PATH=$root:$PATH
leaves new "$2"
cd "$2"
case "$1" in
  journal)
    leaves g scaffold Post title:string:unique body:rich_text
    leaves g scaffold Comment post:references author:string body:text
    leaves g controller Read
    cp "$src/read.in" app/controllers/read_page.blood
    ;;
  board)
    leaves g scaffold Project name:string:unique
    leaves g scaffold Task title:string project:references done:boolean
    leaves g job CloseProject 'UPDATE tasks SET done=1 WHERE project_id=?'
    leaves g controller Board
    cp "$src/board.in" app/controllers/board_page.blood
    ;;
esac
cp "$src/seeds.sql" db/seeds.sql
cp "$src/README.md" README.md
mv LICENSE.leaves LICENSE
cp "$root/examples/CONTRIBUTING.md" CONTRIBUTING.md
mkdir -p .github/ISSUE_TEMPLATE
cp "$root"/.github/ISSUE_TEMPLATE/*.md .github/ISSUE_TEMPLATE/
cp "$root/.github/PULL_REQUEST_TEMPLATE.md" .github/
mkdir -p scripts
cp "$root/scripts/database.py" "$root/scripts/serve.py" scripts/
cat "$src/style.css" >> app/assets/stylesheets/application.css
leaves assets:precompile
leaves check
