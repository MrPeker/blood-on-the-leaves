"""Build the downloadable source distribution without including local app data."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root = Path(__file__).resolve().parents[1]
version = "leaves-0.4.0"
paths = [
    "README.md",
    "Makefile",
    "scripts/package.py",
    "scripts/database.py",
    "scripts/serve.py",
    "gateway/go.mod",
    "gateway/go.sum",
    "cloudflare.config.ts",
    "tests/integration.py",
    "tests/examples.py",
    "examples/build.sh",
    ".gitignore",
]
for pattern in (
    "gateway/*.go",
    "examples/*/*.in",
    "examples/*/*.sql",
    "examples/*/*.css",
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
with ZipFile(root / "site" / f"{version}.zip", "w", ZIP_DEFLATED) as archive:
    for path in paths:
        archive.write(root / path, f"{version}/{path}")
