"""Pack the plugin the way Jellyfin's catalog wants it: a zip, and a manifest that lists it.

    python plugin/package.py --dll dist/Jellyfin.Plugin.ComCut.dll --url https://example.org/files --out release

Also checks that every part carries the same version, and writes the notes of this version to notes.md.
"""

import argparse
import datetime
import hashlib
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "plugin/Jellyfin.Plugin.ComCut"


def find(pattern: str, file: Path) -> str:
    match = re.search(pattern, file.read_text(encoding="utf-8"), re.S | re.M)
    if not match:
        sys.exit(f"{file.relative_to(ROOT)}: nothing matches {pattern}")
    return match[1].strip()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dll", type=Path, required=True)
    parser.add_argument("--url", required=True, help="where the zip will be found")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tag", help="the release this is for, such as v1.2.3")
    parser.add_argument("--previous", type=Path, help="the manifest of the release before, to keep older versions on offer")
    args = parser.parse_args()

    version = find(r'__version__ = "([\d.]+)"', ROOT / "scanner/comcut/__init__.py")
    full = find(r"<Version>([\d.]+)</Version>", PROJECT / "Jellyfin.Plugin.ComCut.csproj")
    if full != f"{version}.0" or (args.tag and args.tag != f"v{version}"):
        sys.exit(f"The versions differ: scanner {version}, plugin {full}, release {args.tag}")
    notes = find(rf"^## {re.escape(version)}\n(.*?)(?=^## |\Z)", ROOT / "CHANGELOG.md")
    jellyfin = find(r"<JellyfinVersion[^>]*>([\d.]+)<", PROJECT / "Jellyfin.Plugin.ComCut.csproj")

    args.out.mkdir(parents=True, exist_ok=True)
    package = args.out / f"com-cut-plugin-{version}.zip"
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as file:
        file.write(args.dll, "Jellyfin.Plugin.ComCut.dll")
    entry = {
        "version": full,
        "changelog": notes,
        "targetAbi": f"{jellyfin}.0",
        "sourceUrl": f"{args.url.rstrip('/')}/{package.name}",
        "checksum": hashlib.md5(package.read_bytes()).hexdigest(),  # what Jellyfin compares
        "timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    older = json.loads(args.previous.read_text(encoding="utf-8"))[0]["versions"] if args.previous else []
    manifest = [{
        "guid": find(r'Guid\.Parse\("([^"]+)"\)', PROJECT / "Plugin.cs"),
        "name": "Com-Cut",
        "description": "Com-Cut finds the commercials in your TV recordings and lets every player skip them, without changing a file. "
                       "This plugin needs the Com-Cut scanner, a Docker container that does the looking.",
        "overview": "Skip commercials in TV recordings",
        "owner": "PreDawnHydra",
        "category": "Live TV",
        "versions": [entry, *(v for v in older if v["version"] != full)],
    }]
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    (args.out / "notes.md").write_text(notes + "\n", encoding="utf-8")
    print(f"Packed {package.name} for Jellyfin {jellyfin} and newer")


if __name__ == "__main__":
    main()
