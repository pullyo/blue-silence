import argparse
import json
import sqlite3
import sys

from . import console, fullvideo, split, ui
from .controller import Controller
from .store import connect, locked, state_root

def main(*, default_state=".owner-chef-state"):
    parser = argparse.ArgumentParser(prog="blusil", description="Blue Silence: synthetic-only task harness")
    parser.add_argument("--state", default=default_state)
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("start").add_argument("spec")
    sub.add_parser("status").add_argument("id",nargs="?")
    for command in ("resume","verify"):
        sub.add_parser(command).add_argument("id")
    sub.add_parser("ui", help="open the human-readable terminal board").add_argument("spec",nargs="?")
    sub.add_parser("shell", help="open the interactive Blue Silence console")
    sub.add_parser("split", help="open a split console with local video").add_argument("--video")
    full = sub.add_parser("video", help="play the local video alone in the whole terminal")
    full.add_argument("--video")
    full.add_argument("--fit",action="store_true",help="show all of the image with black margins")
    args = parser.parse_args()
    if args.command == "video":
        return fullvideo.main(args.video,args.fit)
    if args.command == "split":
        try:
            return split.main(args.state,args.video)
        except KeyboardInterrupt:
            return 130
    terminal_default = args.command is None and sys.stdin.isatty() and sys.stdout.isatty()
    if args.command in {"ui", "shell"} or terminal_default:
        try:
            if args.command == "ui":
                return ui.main(args.state,args.spec)
            return console.main(args.state)
        except KeyboardInterrupt:
            print("\n중단했어요. 다음 실행에서 작업 상태를 확인하세요.")
            return 130
    if args.command is None:
        parser.error("command required; use shell, ui or start/status/resume/verify")
    try:
        root = state_root(args.state)
        with locked(root), connect(root) as db:
            ctl = Controller(db,root)
            value = ctl.start(args.spec) if args.command == "start" else getattr(ctl,args.command)(args.id)
        print(json.dumps(value,ensure_ascii=False,indent=2))
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"error":str(exc)},ensure_ascii=False))
        return 2

if __name__ == "__main__":
    sys.exit(main())
