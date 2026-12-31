"""Try the plugin in a throwaway Jellyfin, together with the scanner and a recording made up on the spot.

    python plugin/test/check.py --image jellyfin/jellyfin:latest --scanner com-cut:test --plugin dist/Jellyfin.Plugin.ComCut.dll

Needs Docker and nothing else. Everything it starts is removed again.
"""

import argparse
import json
import secrets
import subprocess
import sys
import time
import urllib.parse
import urllib.request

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


def address(container: str, port: int) -> str:
    return "http://" + docker("port", container, str(port)).splitlines()[0]


def check(image: str, scanner: str, plugin: str) -> None:
    media, server, cutter = f"{NAME}-media", f"{NAME}-jellyfin", f"{NAME}-scanner"
    docker("network", "create", NAME)
    docker("volume", "create", media)
    folder = SHOW.rpartition("/")[0]
    docker("run", "--rm", "--user", "0", "-v", f"{media}:/media", "--entrypoint", "sh", scanner, "-c",
           f"mkdir -p '{folder}' && ffmpeg -v error -f lavfi -i testsrc2=s=320x180:r=30000/1001 -f lavfi -i sine=300 -t 240 "
           f"-c:v mpeg2video -g 15 -b:v 800k -c:a ac3 '{SHOW}' && chmod -R a+rX /media")
    docker("run", "-d", "--name", cutter, "--network", NAME, "--network-alias", "comcut", "-p", "127.0.0.1::8099", "--user", "0",
           "-e", "COMCUT_SETTLE=0", "-v", f"{media}:/media:ro", "-e", "COMCUT_RECORDINGS=/media/Recordings", scanner)
    docker("create", "--name", server, "--network", NAME, "-p", "127.0.0.1::8096", "-v", f"{media}:/media:ro", image)
    docker("cp", plugin, f"{server}:/tmp/plugin.dll")
    docker("start", server)
    docker("exec", server, "sh", "-c", "mkdir -p /config/plugins/Com-Cut && cp /tmp/plugin.dll /config/plugins/Com-Cut/Jellyfin.Plugin.ComCut.dll")
    docker("restart", server)

    comcut = address(cutter, 8099)
    row = wait("the analysis", 120, lambda: next((r for r in call(comcut, "GET", "/api/recordings") if r["status"] == "done"), None))
    call(comcut, "PUT", f"/api/recordings/{row['id']}/breaks", [{"start": 60, "end": 120}], {"X-ComCut": "1"})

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

    state = next((p["Status"] for p in ask("GET", "/Plugins") if p["Name"] == "Com-Cut"), "missing")
    if state != "Active":
        raise RuntimeError(f"the plugin is {state}")
    print("The plugin is active")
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
    call(comcut, "PUT", f"/api/recordings/{row['id']}/breaks", [{"start": 70, "end": 100}], {"X-ComCut": "1"})
    wait("the update after a correction", 180, lambda: segments() == [("Commercial", 70, 100)])
    print("A correction arrives as well")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--image", default="jellyfin/jellyfin:latest")
    parser.add_argument("--scanner", default="com-cut:test")
    parser.add_argument("--plugin", required=True)
    args = parser.parse_args()
    try:
        check(args.image, args.scanner, args.plugin)
    except Exception as exc:
        print(docker("logs", "--tail", "60", f"{NAME}-jellyfin", check=False))
        print(docker("logs", "--tail", "20", f"{NAME}-scanner", check=False))
        sys.exit(f"FAILED with {args.image}: {exc}")
    finally:
        for part in ("jellyfin", "scanner"):
            docker("rm", "-fv", f"{NAME}-{part}", check=False)
        docker("volume", "rm", f"{NAME}-media", check=False)
        docker("network", "rm", NAME, check=False)
    print(f"All good with {args.image}")


if __name__ == "__main__":
    main()
