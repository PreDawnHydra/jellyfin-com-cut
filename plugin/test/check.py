"""Try the plugin in a throwaway Jellyfin, together with the scanner and a recording made up on the spot.

    python plugin/test/check.py --scanner com-cut:test --plugin dist/Jellyfin.Plugin.ComCut.dll

copies the plugin in. To do what the README tells a newcomer instead, with the sample compose file and
Jellyfin's catalog, give a folder made by package.py for http://shop:8000, or the address of a manifest:

    python plugin/test/check.py --scanner com-cut:test --catalog release

Needs Docker and nothing else. Everything it starts is removed again.
"""

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = "comcut-check-" + secrets.token_hex(3)
SHOW = "/media/Recordings/Shows/Test Show/Season 1/Test Show S01E01.ts"


def docker(*args: str, check: bool = True) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True)
    if check and done.returncode:
        raise RuntimeError(f"docker {args[0]}: {done.stderr.strip()[-600:]}")
    return done.stdout.strip() + ("\n" + done.stderr.strip() if args[0] == "logs" else "")


def wait(what: str, seconds: float, test):
    end = time.monotonic() + seconds
    problem = None
    while time.monotonic() < end:
        try:
            if (value := test()) not in (None, False, []):
                return value
        except (OSError, ValueError) as exc:  # refused, an error, or no JSON yet
            problem = exc
        time.sleep(1)
    raise RuntimeError(f"{what} did not happen within {seconds:.0f} s" + (f" ({problem})" if problem else ""))


def call(base: str, method: str, path: str, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data, {"Content-Type": "application/json", **(headers or {})}, method=method)
    with urllib.request.urlopen(request, timeout=30) as reply:
        text = reply.read()
    return json.loads(text) if text else True


def administrator(base: str) -> dict:
    """Create the first account of the scanner, and return what its requests need."""
    try:
        call(base, "GET", "/api/recordings")
        raise RuntimeError("the scanner shows its recordings to strangers")
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
    body = json.dumps({"name": "check", "password": secrets.token_urlsafe(12)}).encode()
    request = urllib.request.Request(f"{base}/api/setup", body, {"Content-Type": "application/json", "X-ComCut": "1"}, method="POST")
    with urllib.request.urlopen(request, timeout=30) as reply:
        return {"X-ComCut": "1", "Cookie": reply.headers["Set-Cookie"].split(";")[0]}


def address(container: str, port: int) -> str:
    return "http://" + docker("port", container, str(port)).splitlines()[0]


def record(scanner: str, *options: str) -> None:
    """Make up a recording under /media."""
    docker("run", "--rm", *options, "--entrypoint", "sh", scanner, "-c",
           f"mkdir -p '{SHOW.rpartition('/')[0]}' && ffmpeg -v error -f lavfi -i \"testsrc2=s=320x180:r=30000/1001,eq=brightness='0.3*sin(t*1.7)*sin(t*0.31)':eval=frame\" "
           "-f lavfi -i \"sine=300,volume='0.5+0.5*sin(t*2.3)*sin(t*0.7)':eval=frame\" -t 240 "
           f"-c:v mpeg2video -g 15 -b:v 800k -c:a ac3 '{SHOW}' && chmod -R a+rX /media/Recordings && touch -d '1 hour ago' '{SHOW}'")


def by_hand(image: str, scanner: str, plugin: str) -> str:
    """Everything in one Docker network and the plugin copied in."""
    media, server, cutter = f"{NAME}-media", f"{NAME}-jellyfin", f"{NAME}-scanner"
    docker("network", "create", NAME)
    docker("volume", "create", media)
    record(scanner, "--user", "0", "-v", f"{media}:/media")
    docker("run", "-d", "--name", cutter, "--network", NAME, "--network-alias", "comcut", "-p", "127.0.0.1::8099", "--user", "0",
           "-e", "COMCUT_SETTLE=0", "-v", f"{media}:/media", "-e", "COMCUT_RECORDINGS=/media/Recordings", scanner)
    docker("create", "--name", server, "--network", NAME, "-p", "127.0.0.1::8096", "-v", f"{media}:/media:ro", image)
    docker("cp", plugin, f"{server}:/tmp/plugin.dll")
    docker("start", server)
    docker("exec", server, "sh", "-c", "mkdir -p /config/plugins/Com-Cut && cp /tmp/plugin.dll /config/plugins/Com-Cut/Jellyfin.Plugin.ComCut.dll")
    docker("restart", server)

    return address(cutter, 8099)


def like_a_newcomer(image: str, scanner: str | None, catalog: str, folder: str) -> str:
    """The sample compose file with its one line changed, and a Jellyfin that knows nothing about it."""
    sample = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    ours = sample.replace("/path/to/recordings:", f"{folder}/Recordings:")
    assert ours != sample
    published = next(line.split("image:")[1].strip() for line in sample.splitlines() if "image:" in line)
    record(scanner or published, "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{folder}:/media")
    Path(folder, "docker-compose.yml").write_text(ours.replace(published, scanner or published), encoding="utf-8")
    docker("compose", "-p", NAME, "-f", f"{folder}/docker-compose.yml", "up", "-d")
    docker("network", "create", NAME)
    if "://" not in catalog:
        docker("run", "-d", "--name", f"{NAME}-shop", "--network", NAME, "--network-alias", "shop", "-v", f"{Path(catalog).resolve()}:/shop:ro",
               "--entrypoint", "python", scanner or published, "-m", "http.server", "-d", "/shop", "8000")
    docker("run", "-d", "--name", f"{NAME}-jellyfin", "--network", NAME, "-p", "127.0.0.1::8096", "-v", f"{folder}:/media:ro", image)
    return "http://127.0.0.1:8099"


def install(ask, catalog: str) -> None:
    """Dashboard, Plugins: add the repository, install from it."""
    manifest = catalog if "://" in catalog else "http://shop:8000/manifest.json"
    ask("POST", "/Repositories", [*ask("GET", "/Repositories"), {"Name": "Com-Cut", "Url": manifest, "Enabled": True}])
    offer = wait("the catalog", 60, lambda: next((p for p in ask("GET", "/Packages") if p["name"] == "Com-Cut"), None))
    version = offer["versions"][0]["version"]
    query = urllib.parse.urlencode({"assemblyGuid": offer["guid"], "version": version, "repositoryUrl": manifest})
    ask("POST", f"/Packages/Installed/Com-Cut?{query}")
    wait("the installation", 60, lambda: any(p["Name"] == "Com-Cut" and p["Status"] == "Restart" for p in ask("GET", "/Plugins")))
    print("Installed", version, "from the catalog")


def check(image: str, scanner: str | None, plugin: str | None, catalog: str | None, folder: str) -> None:
    server = f"{NAME}-jellyfin"
    comcut = by_hand(image, scanner, plugin) if plugin else like_a_newcomer(image, scanner, catalog, folder)
    wait("the scanner", 60, lambda: call(comcut, "GET", "/api/status"))
    us = administrator(comcut)
    row = wait("the analysis", 120, lambda: next((r for r in call(comcut, "GET", "/api/recordings", headers=us) if r["status"] == "done"), None))
    print("The scanner has analysed the recording")
    call(comcut, "PUT", f"/api/recordings/{row['id']}/breaks", [{"start": 60, "end": 120}], us)

    jellyfin = address(server, 8096)
    who = 'MediaBrowser Client="check", Device="check", DeviceId="check", Version="1"'

    def started():
        info = call(jellyfin, "GET", "/System/Info/Public")
        return info if "StartupWizardCompleted" in info else None  # a stand-in answers while the database is prepared

    info = wait("the start of Jellyfin", 180, started)
    print("Jellyfin", info["Version"])
    wait("the first user", 60, lambda: call(jellyfin, "GET", "/Startup/User", headers={"Authorization": who}))
    word = secrets.token_urlsafe(12)
    call(jellyfin, "POST", "/Startup/Configuration", {"UICulture": "en-US", "MetadataCountryCode": "US", "PreferredMetadataLanguage": "en"}, {"Authorization": who})
    call(jellyfin, "POST", "/Startup/User", {"Name": "check", "Password": word}, {"Authorization": who})
    call(jellyfin, "POST", "/Startup/Complete", headers={"Authorization": who})
    token = call(jellyfin, "POST", "/Users/AuthenticateByName", {"Username": "check", "Pw": word}, {"Authorization": who})["AccessToken"]

    def ask(method: str, path: str, body=None):
        return call(jellyfin, method, path, body, {"Authorization": f'{who}, Token="{token}"'})

    if catalog:
        install(ask, catalog)
        docker("restart", server)
        jellyfin = address(server, 8096)  # Docker may hand out another port
        wait("the restart", 180, started)
        wait("the plugin", 60, lambda: ask("GET", "/Plugins"))

    state = next((p["Status"] for p in ask("GET", "/Plugins") if p["Name"] == "Com-Cut"), "missing")
    if state != "Active":
        raise RuntimeError(f"the plugin is {state}")
    print("The plugin is active")
    try:
        call(jellyfin, "GET", "/ComCut/Status")
        raise RuntimeError("anyone may ask for the plugin's status")
    except urllib.error.HTTPError as exc:
        if exc.code not in (401, 403):
            raise

    report = wait("the connection", 90, lambda: (r := ask("GET", "/ComCut/Status"))["Scanner"] and r)
    if not report["Automatic"] or not report["Scanner"]["FolderOk"] or report["Analysed"] != 1:
        raise RuntimeError(f"wrong report: {report}")
    print("It found the scanner by itself, at", report["Address"])
    settings = ask("GET", "/System/Configuration/livetv")
    ask("POST", "/System/Configuration/livetv", {**settings, "PrePaddingSeconds": 60, "PostPaddingSeconds": 180})
    query = urllib.parse.urlencode({"name": "Recorded", "collectionType": "tvshows", "refreshLibrary": "true"})
    ask("POST", f"/Library/VirtualFolders?{query}",
        {"LibraryOptions": {"PathInfos": [{"Path": "/media/Recordings/Shows"}], "EnableInternetProviders": False, "TypeOptions": []}})
    asked = [time.monotonic()]

    def episodes():
        # A scan that was running already may have missed the new folder, so ask again now and then.
        if time.monotonic() - asked[0] > 15:
            asked[0] = time.monotonic()
            ask("POST", "/Library/Refresh")
        return ask("GET", "/Items?recursive=true&includeItemTypes=Episode")["Items"]

    item = wait("the library scan", 120, episodes)[0]

    def segments():
        found = ask("GET", f"/MediaSegments/{item['Id']}")["Items"]
        return [(s["Type"], round(s["StartTicks"] / 1e7), round(s["EndTicks"] / 1e7)) for s in found]

    first = wait("a skippable break", 180, segments)
    if first != [("Commercial", 60, 120)]:
        raise RuntimeError(f"wrong break: {first}")
    print("The break is offered to players")
    if ask("GET", "/ComCut/Status")["InLibrary"] != 1:
        raise RuntimeError("the recording is in a library, but the settings page says it is not")
    call(comcut, "PUT", f"/api/recordings/{row['id']}/breaks", [{"start": 70, "end": 100}], us)
    wait("the update after a correction", 180, lambda: segments() == [("Commercial", 70, 100)])
    print("A correction arrives as well")
    wait("the padding set in Jellyfin", 90, lambda: call(comcut, "GET", "/api/status")["padding"] == {"pre": 60, "post": 180, "by_hand": False})
    print("The scanner knows the padding")

    owner = lambda: docker("exec", server, "stat", "-c", "%u:%g %a", SHOW)
    before = owner()
    call(comcut, "POST", f"/api/recordings/{row['id']}/delete-breaks", {"breaks": [[70, 100]]}, us)
    wait("the deletion", 120, lambda: (r := call(comcut, "GET", f"/api/recordings/{row['id']}", headers=us))["edited"] and not r["edit"])
    if owner() != before:
        raise RuntimeError(f"the file belonged to {before}, and now to {owner()}")
    wait("the end of the markers", 180, lambda: segments() == [] or None)
    wait("the new length", 120, lambda: 205 < ask("GET", f"/Items/{item['Id']}?fields=MediaSources")["RunTimeTicks"] / 1e7 < 213)
    print("Deleted breaks are gone from Jellyfin, too")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--image", default="jellyfin/jellyfin:latest")
    parser.add_argument("--scanner", help="the scanner's image; without it, the one in the sample compose file")
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument("--plugin", help="the plugin's file, to copy in")
    how.add_argument("--catalog", help="a folder made by package.py, or the address of a manifest")
    args = parser.parse_args()
    if args.plugin and not args.scanner:
        parser.error("--plugin needs --scanner")
    with tempfile.TemporaryDirectory() as folder:
        os.chmod(folder, 0o755)
        try:
            check(args.image, args.scanner, args.plugin, args.catalog, folder)
        except Exception as exc:
            print(docker("logs", "--tail", "60", f"{NAME}-jellyfin", check=False))
            print(docker("logs", "--tail", "20", "comcut" if args.catalog else f"{NAME}-scanner", check=False))
            sys.exit(f"FAILED with {args.image}: {exc}")
        finally:
            if args.catalog and Path(folder, "docker-compose.yml").exists():
                docker("compose", "-p", NAME, "-f", f"{folder}/docker-compose.yml", "down", "-v", check=False)
            for part in ("jellyfin", "scanner", "shop"):
                docker("rm", "-fv", f"{NAME}-{part}", check=False)
            docker("volume", "rm", f"{NAME}-media", check=False)
            docker("network", "rm", NAME, check=False)
    print(f"All good with {args.image}")


if __name__ == "__main__":
    main()
