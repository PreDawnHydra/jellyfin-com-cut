"""Command line: `comcut serve`, `comcut scan FILE`, `comcut cut FILE -o COPY`."""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import signal
import sys
import tempfile
import threading
from pathlib import Path

from . import __version__
from .detect import Settings, detect


def _number(name: str, default: float) -> float:
    raw = os.environ.get(name, "")
    try:
        return float(raw) if raw.strip() else default
    except ValueError:
        sys.exit(f"{name} must be a number, not {raw!r}")


def _settings() -> Settings:
    return Settings(
        pre_padding=_number("COMCUT_PRE_PADDING", 0),
        post_padding=_number("COMCUT_POST_PADDING", 0),
        mark_padding=os.environ.get("COMCUT_MARK_PADDING", "1").strip().lower() not in {"0", "no", "false", "off"},
        min_confidence=_number("COMCUT_MIN_CONFIDENCE", 0.6),
    )


def _clock(t: float) -> str:
    return f"{int(t // 3600)}:{int(t // 60 % 60):02}:{t % 60:05.2f}"


def serve(args) -> None:
    from .accounts import Accounts
    from .library import Library
    from .service import Service, whoami
    from .web import make_server

    try:
        os.nice(15)  # never compete with Jellyfin for the processor
    except OSError:
        pass
    try:
        args.data.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=args.data):
            pass
    except OSError as exc:
        sys.exit(f"comcut: cannot write to the data folder {args.data} as user {whoami()} ({exc.strerror}). "
                 "Give that user the folder, or use a Docker volume as in the sample compose file.")
    library = Library(args.data, _settings())
    service = Service(library, args.recordings, int(_number("COMCUT_THREADS", 2)), _number("COMCUT_SETTLE", 120))
    accounts = Accounts(args.data)
    server = make_server((args.host, args.port), library, service, accounts)
    service.start()

    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    logging.getLogger("comcut").info("Com-Cut %s is watching %s, web interface on port %d", __version__, args.recordings, args.port)
    if accounts.empty():
        logging.getLogger("comcut").warning("No account exists. Open the web interface to create the administrator account.")
    server.serve_forever()
    service.stop()


def password(args) -> None:
    """A way back in for whoever can reach the container."""
    from .accounts import Accounts

    if not args.data.is_dir():
        sys.exit(f"comcut: {args.data} does not exist")
    if sys.stdin.isatty():
        word = getpass.getpass("New password: ")
        if word != getpass.getpass("Repeat password: "):
            sys.exit("comcut: the passwords differ")
    else:
        word = sys.stdin.readline().rstrip("\n")
    created = Accounts(args.data).reset(args.name, word)
    print(f"Administrator {args.name} created." if created else f"Password of {args.name} changed.")


def _analyse(path: Path):
    from . import features

    f = features.extract(path)
    return f, detect(f, _settings().for_recording(path.stat().st_mtime, f.duration))


def scan(args) -> None:
    for path in args.files:
        f, result = _analyse(path)
        if args.json:
            from .library import as_dict

            print(json.dumps({"file": str(path), "duration": f.duration, "breaks": [as_dict(b) for b in result.breaks]}))
            continue
        print(f"{path.name}  ({_clock(f.duration)})")
        for b in result.breaks:
            label = {"before": "previous program", "after": "next program"}.get(b.kind, "commercials")
            print(f"  {_clock(b.start)} - {_clock(b.end)}  {b.end - b.start:6.1f} s  {b.confidence:4.0%}  {label}: {', '.join(b.reasons)}")


def cut(args) -> None:
    from .export import cut as write
    from .library import as_dict

    _, result = _analyse(args.file)
    breaks = [as_dict(b) for b in result.breaks if b.confidence >= _settings().min_confidence]
    kept = write(args.file, args.output, breaks)
    print(f"Wrote {args.output}: {_clock(sum(b - a for a, b in kept))} of show, {len(breaks)} parts left out")


def exam(args) -> None:
    """Try this version on every recording that a person corrected, without changing anything."""
    from . import features
    from .library import Library, difference, verdict

    library = Library.rehearsal(args.data, _settings())
    limit = library.settings.min_confidence
    total = [0.0, 0.0, 0.0, 0.0]
    count = 0
    try:
        for row in library.all():
            if not row["corrected"] or not row["automatic"]:
                continue
            try:
                f = features.Features.load(library.features_file(row["id"]))
            except (OSError, ValueError, KeyError):
                if not (args.recordings / row["path"]).is_file():
                    continue  # measured by another version, and the recording is gone
                f = features.extract(args.recordings / row["path"], int(_number("COMCUT_THREADS", 2)))
            before = difference([b for b in json.loads(row["automatic"]) if b["confidence"] >= limit], json.loads(row["corrected"]))
            library.judge(row["id"], f)
            now = difference([b for b in json.loads(library.get(row["id"])["automatic"]) if b["confidence"] >= limit], json.loads(row["corrected"]))
            total = [a + b for a, b in zip(total, (*now, *before))]
            count += 1
            print(f"{Path(row['path']).stem}: skips {now[0]:.1f} s of show (before {before[0]:.1f}), misses {now[1]:.1f} s of commercials (before {before[1]:.1f})")
    finally:
        library.close()
    if not count:
        print("Nothing to compare with: no recording has been reviewed.")
        return
    result = verdict(count, *total)
    print(f"All {count}: skips {total[0]:.1f} s of show (before {total[2]:.1f}), misses {total[1]:.1f} s of commercials (before {total[3]:.1f})")
    if result["worse"]:
        sys.exit("This version does worse on your recordings.")
    print("This version does at least as well on your recordings.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="comcut", description="Find commercials in TV recordings.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("serve", help="watch a folder and run the web interface")
    p.add_argument("--recordings", type=Path, default=Path(os.environ.get("COMCUT_RECORDINGS", "/recordings")))
    p.add_argument("--data", type=Path, default=Path(os.environ.get("COMCUT_DATA", "/data")))
    p.add_argument("--host", default=os.environ.get("COMCUT_HOST", "0.0.0.0"))
    p.add_argument("--port", type=int, default=int(_number("COMCUT_PORT", 8099)))
    p.set_defaults(run=serve)
    p = sub.add_parser("scan", help="show the breaks in one or more files")
    p.add_argument("files", type=Path, nargs="+")
    p.add_argument("--json", action="store_true")
    p.set_defaults(run=scan)
    p = sub.add_parser("cut", help="write a copy without the commercials")
    p.add_argument("file", type=Path)
    p.add_argument("-o", "--output", type=Path, required=True)
    p.set_defaults(run=cut)
    p = sub.add_parser("exam", help="test this version on reviewed recordings, without changing anything")
    p.add_argument("--recordings", type=Path, default=Path(os.environ.get("COMCUT_RECORDINGS", "/recordings")))
    p.add_argument("--data", type=Path, default=Path(os.environ.get("COMCUT_DATA", "/data")))
    p.set_defaults(run=exam)
    p = sub.add_parser("password", help="set the password of an account, or create an administrator")
    p.add_argument("name")
    p.add_argument("--data", type=Path, default=Path(os.environ.get("COMCUT_DATA", "/data")))
    p.set_defaults(run=password)
    args = parser.parse_args()
    logging.basicConfig(level=os.environ.get("COMCUT_LOG", "INFO").upper(), format="%(asctime)s %(levelname)s %(message)s")
    try:
        args.run(args)
    except (FileExistsError, FileNotFoundError, ValueError, RuntimeError) as exc:
        sys.exit(f"comcut: {exc}")


if __name__ == "__main__":
    main()
