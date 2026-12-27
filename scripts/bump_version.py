"""Version inspection, SemVer bumping, and CHANGELOG extraction for qk80mk2-plugins.

Usage:
    python scripts/bump_version.py --version
    python scripts/bump_version.py --app patch|minor|major
    python scripts/bump_version.py --plugin <id> patch|minor|major
    python scripts/bump_version.py --release-notes [VERSION]
"""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CARGO_TOML = ROOT / "app" / "Cargo.toml"
PYPROJECT_TOML = ROOT / "pyproject.toml"
PLUGINS_DIR = ROOT / "plugins"
CHANGELOG_MD = ROOT / "CHANGELOG.md"


def read_app_version() -> str:
    cargo = tomllib.loads(CARGO_TOML.read_text(encoding="utf-8"))
    pyproj = tomllib.loads(PYPROJECT_TOML.read_text(encoding="utf-8"))
    cargo_ver = cargo["workspace"]["package"]["version"]
    py_ver = pyproj["project"]["version"]
    if cargo_ver != py_ver:
        raise ValueError(
            f"Version mismatch: app/Cargo.toml has {cargo_ver!r}, pyproject.toml has {py_ver!r}"
        )
    return cargo_ver


def _bump_semver(ver: str, part: str) -> str:
    major, minor, patch = (int(x) for x in ver.split("."))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"Unsupported bump part: {part!r}")


def bump_app(part: str) -> str:
    old = read_app_version()
    new = _bump_semver(old, part)

    cargo_txt = CARGO_TOML.read_text(encoding="utf-8")
    cargo_new, c1 = re.subn(
        r'(\[workspace\.package\][^\[]*?^version\s*=\s*")[^"]+(")',
        rf"\g<1>{new}\g<2>",
        cargo_txt,
        count=1,
        flags=re.MULTILINE | re.DOTALL,
    )
    if c1 != 1:
        raise RuntimeError("Could not update [workspace.package] version in app/Cargo.toml")
    CARGO_TOML.write_text(cargo_new, encoding="utf-8", newline="\n")

    py_txt = PYPROJECT_TOML.read_text(encoding="utf-8")
    py_new, c2 = re.subn(
        r'^(version\s*=\s*")[^"]+(")',
        rf"\g<1>{new}\g<2>",
        py_txt,
        count=1,
        flags=re.MULTILINE,
    )
    if c2 != 1:
        raise RuntimeError("Could not update version in pyproject.toml")
    PYPROJECT_TOML.write_text(py_new, encoding="utf-8", newline="\n")

    print(f"Bumped portable app & SDK version: v{old} -> v{new}")
    print(f"  app/Cargo.toml : version = {new!r}")
    print(f"  pyproject.toml : version = {new!r}")
    print(f"  Next step      : add '## [v{new}] - YYYY-MM-DD' section to CHANGELOG.md, test, and push to main.")
    return new


def bump_plugin(plugin_id: str, part: str) -> str:
    manifest_path = PLUGINS_DIR / plugin_id / "plugin.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Plugin manifest not found: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    old = data["version"]
    new = _bump_semver(old, part)
    data["version"] = new
    manifest_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Bumped plugin {plugin_id!r}: {old} -> {new}")
    print(f"  Manifest  : {manifest_path.relative_to(ROOT)}")
    print("  Next step : test with build_registry.py --check & pytest, then push to main (Marketplace auto-updates).")
    return new


def extract_release_notes(version: str | None = None) -> str:
    ver = version.lstrip("v") if version else read_app_version()
    tag = f"v{ver}"
    text = CHANGELOG_MD.read_text(encoding="utf-8")
    pat = re.compile(
        rf"^## \[{re.escape(tag)}\][^\n]*\n(.*?)(?=\n## \[|\Z)",
        re.MULTILINE | re.DOTALL,
    )
    m = pat.search(text)
    if not m:
        raise ValueError(f"Release notes for [{tag}] not found in {CHANGELOG_MD.name}")
    body = m.group(1).strip()
    return re.sub(r"\n+---\s*$", "", body).rstrip()


def print_versions() -> None:
    app_ver = read_app_version()
    print(f"app_version : v{app_ver} (app/Cargo.toml & pyproject.toml in sync)")
    print("plugins     :")
    for child in sorted(PLUGINS_DIR.iterdir()):
        mp = child / "plugin.json"
        if mp.is_file():
            data = json.loads(mp.read_text(encoding="utf-8"))
            print(f"  - {data['id']:12s} v{data['version']}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Inspect and bump qk80mk2-plugins app/plugin versions")
    ap.add_argument("--version", action="store_true", help="Print app and plugin versions and validate sync")
    ap.add_argument("--app", choices=("patch", "minor", "major"), help="Bump portable app & SDK version")
    ap.add_argument(
        "--plugin",
        nargs=2,
        metavar=("ID", "PART"),
        help="Bump a single plugin version: --plugin <id> <patch|minor|major>",
    )
    ap.add_argument(
        "--release-notes",
        nargs="?",
        const="",
        default=None,
        metavar="VERSION",
        help="Extract CHANGELOG.md section for v<VERSION> (defaults to app/Cargo.toml version)",
    )
    args = ap.parse_args()

    if args.version:
        print_versions()
        return
    if args.app:
        bump_app(args.app)
        return
    if args.plugin:
        pid, part = args.plugin
        if part not in ("patch", "minor", "major"):
            ap.error(f"Invalid bump part {part!r}; choose from patch, minor, major")
        bump_plugin(pid, part)
        return
    if args.release_notes is not None:
        print(extract_release_notes(args.release_notes or None))
        return
    ap.print_help()


if __name__ == "__main__":
    main()
