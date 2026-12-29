"""Build the downloadable source distribution without including local app data."""

import re
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root = Path(__file__).resolve().parents[1]
manifest = (root / "package.blood").read_text()
release = re.search(
    r'^\s*version: "([0-9]+\.[0-9]+\.[0-9]+)"\s*$', manifest, re.MULTILINE
)
if not release:
    raise SystemExit("Missing release version in package.blood.")
version = f"leaves-{release[1]}"
paths = [
    "README.md",
    "LICENSE",
    "site/license.txt",
    "CONTRIBUTING.md",
    "examples/CONTRIBUTING.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".github/ISSUE_TEMPLATE/bug_report.md",
    ".github/ISSUE_TEMPLATE/feature_request.md",
    "Makefile",
    "scripts/package.py",
    "scripts/database.py",
    "scripts/serve.py",
    "gateway/go.mod",
    "gateway/go.sum",
    "cloudflare.config.ts",
    "tests/integration.py",
    "tests/reload.py",
    "tests/rich_editor.spec.cjs",
    "tests/site.spec.cjs",
    "tests/outgoing.py",
    "tests/asset_pipeline.py",
    "tests/savepoints.in",
    "tests/through.in",
    "tests/locking.in",
    "tests/locales.in",
    "tests/route_helpers.in",
    "tests/examples.py",
    "tests/postgres.py",
    "tests/libpq.py",
    "tests/replica.py",
    "tests/shards.py",
    "tests/clusters.py",
    "examples/build.sh",
    "examples/import.in",
    "examples/import_links.in",
    "examples/review.in",
    "examples/report.in",
    "examples/mail_callbacks.in",
    "examples/mail_hooks.in",
    "examples/mail_actions.in",
    "tests/mail_actions.in",
    "tests/mail_callbacks.in",
    "tests/mail_hooks.in",
    "examples/spending.in",
    "examples/spending.css",
    "examples/assignment.in",
    "examples/assign_selected.in",
    "examples/assignment.css",
    "examples/source.in",
    ".gitignore",
]
for pattern in (
    "gateway/*.go",
    "examples/*/*.in",
    "examples/*/*.sql",
    "examples/*/*.css",
    "examples/*/*.svg",
    "examples/*/*.md",
    "*.blood",
    "site/*.html",
    "site/*.webp",
    "site/*.js",
    "site/*.css",
):
    paths.extend(
        str(path.relative_to(root))
        for path in sorted(root.glob(pattern))
        if path.is_file() and not path.is_symlink()
    )
notice = (root / "LICENSE").read_bytes()
if notice not in (root / "license.blood").read_bytes():
    raise SystemExit("The generated notice must match LICENSE.")
if (root / "site/license.txt").read_bytes() != notice:
    raise SystemExit("The site license must match LICENSE.")
(root / "dist").mkdir(exist_ok=True)
with ZipFile(root / "dist" / f"{version}.zip", "w", ZIP_DEFLATED) as archive:
    for path in paths:
        archive.write(root / path, f"{version}/{path}")
