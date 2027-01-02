import argparse
import json
from pathlib import Path
import sqlite3
import sys

from . import checkpoint, console, handoff, kimchi_runtime
from .visual import ui
from .controller import Controller
from .store import connect, locked, state_root
from .steering import TerminalPause

def main(*, default_state=".owner-chef-state"):
    parser = argparse.ArgumentParser(prog="blusil", description="Blue Silence: synthetic task harness and explicit HWPX document editing")
    parser.add_argument("--state", default=default_state)
    sub = parser.add_subparsers(dest="command")
    start = sub.add_parser("start")
    start.add_argument("spec")
    start.add_argument("--interactive", action="store_true", help="Enter pauses at a safe batch boundary")
    start.add_argument("--one-batch", action="store_true", help="pause after one synthetic batch")
    start.add_argument("--context-demo", action="store_true", help="archive a generated synthetic diagnostic output")
    start.add_argument("--no-channel", action="store_true", help="simulate unavailable local approval channel")
    sub.add_parser("status").add_argument("id",nargs="?")
    sub.add_parser("workbench", help="inspect saved jobs and approvals without changing state").add_argument("id", nargs="?")
    search = sub.add_parser("context-search", help="read only bounded snippets from a job context archive")
    search.add_argument("id")
    search.add_argument("query")
    search.add_argument("--limit", type=int, default=5)
    search.add_argument("--native-context", action="store_true", help="opt in to the local Rust UTF-8 clipping helper")
    resume = sub.add_parser("resume")
    resume.add_argument("id")
    resume.add_argument("--interactive", action="store_true", help="Enter pauses at a safe batch boundary")
    resume.add_argument("--prefer", help="prioritize an existing dependency-ready ungated card")
    resume.add_argument("--approval", help="consume one exact approved call")
    resume.add_argument("--no-channel", action="store_true", help="simulate unavailable local approval channel")
    verify = sub.add_parser("verify")
    verify.add_argument("id")
    verify.add_argument("--repair-loop", action="store_true",
                        help="independently verify again after one selective synthetic repair")
    request = sub.add_parser("approval-request", help="preview an exact synthetic call")
    request.add_argument("id")
    request.add_argument("card")
    request.add_argument("--no-channel", action="store_true", help="deny an approval request without a local channel")
    approve = sub.add_parser("approve", help="approve a previewed exact call once")
    approve.add_argument("id")
    approve.add_argument("approval")
    sub.add_parser("handoff", help="export a read-only JSON handoff").add_argument("id")
    sub.add_parser("checkpoint", help="freeze and verify a partial synthetic job").add_argument("id")
    sub.add_parser("checkpoint-inspect", help="read and check a local partial handoff").add_argument("id")
    receiver = sub.add_parser("handoff-check", help="compare a received checkpoint with local evidence")
    receiver.add_argument("id")
    receiver.add_argument("report")
    sub.add_parser("ui", help="open the human-readable terminal board").add_argument("spec",nargs="?")
    sub.add_parser("shell", help="open the interactive Blue Silence console")
    setup=sub.add_parser("setup",help="initial model and project setup wizard")
    setup_mode=setup.add_mutually_exclusive_group()
    setup_mode.add_argument("--show",action="store_true",help="read settings without changing them")
    setup_mode.add_argument("--advanced",action="store_true",help="configure optional specialist models and permissions")
    chat=sub.add_parser("chat",help="existing legacy local conversation profile; generic local chat: models answer-local chat")
    chat.add_argument("--request",required=True)
    sub.add_parser("split", help="open a split console with local video").add_argument("--video")
    full = sub.add_parser("video", help="play the local video alone in the whole terminal")
    full.add_argument("--video")
    full.add_argument("--fit",action="store_true",help="show all of the image with black margins")
    from . import real_document, document_execution, tool_registry, skill_registry, mcp_bridge, agent_runtime, project_cake
    from . import model_connections
    model_connections.configure(sub.add_parser("models", help="inspect, register and explicitly test model connections"))
    project_cake.configure(sub.add_parser("project", help="explore and propose changes to a selected Git project"))
    agent_runtime.configure(sub.add_parser("agent", help="select and execute explicitly approved bounded tool plans"))
    mcp_bridge.configure(sub.add_parser("mcp", help="discover and explicitly approve local MCP tools"))
    skill_registry.configure(sub.add_parser("skills", help="list and inspect bounded skills"))
    tool_registry.configure(sub.add_parser("tools", help="list and inspect registered tools"))
    document_execution.configure(sub.add_parser("document-job", help="plan, approve, resume and verify real HWPX cards"))
    real_document.configure(sub.add_parser("document", help="preview or edit a real HWPX copy"))
    kimchi_runtime.configure(sub.add_parser("memory", help="review verified advisory memories"))
    from . import benchmark, project_guide, project_pilot, flow_cli
    project_pilot.configure(sub)
    project_guide.configure(sub)
    benchmark.configure(sub)
    flow_cli.configure(sub)
    web = sub.add_parser("next-check", help="verify a trusted Next.js project on a temporary copy")
    web.add_argument("root")
    web.add_argument("--candidate", help="optional src/ tree with up to 32 reviewed changes")
    web.add_argument("--trust-project", action="store_true", help="allow code execution from the project and candidate")
    web.add_argument("--browser", action="store_true", help="run the composer Playwright check on loopback")
    web.add_argument("--node", help="explicit Node executable path")
    web.add_argument("--mac-sandbox", dest="isolation", action="store_const", const="MAC_RESTRICTED", default="TRUSTED_HOST", help="restricted macOS test execution; no host fallback")
    web.add_argument("--diagnostic", action="store_true", help="try other Node versions, never mark as passed")
    from . import next_work
    next_work.register(sub)
    from . import next_mission
    next_mission.register(sub)
    obj=sub.add_parser("next-mission-objective",help="Propose scoped requirements from a natural language objective; no execution")
    obj.add_argument("root");obj.add_argument("--goal",required=True);obj.add_argument("--node");obj.add_argument("--codex");obj.add_argument("--send-sol",action="store_true");obj.add_argument("--draft-state")
    args = parser.parse_args()
    if args.command == "next-mission-objective":
        try:
            from . import mission_objective
            from .mission_cli_security import Broker,DraftLedger
            root=Path(args.root).resolve(strict=True)
            broker=Broker(root,node=args.node,codex=args.codex)
            prepared=mission_objective.prepare(root,args.goal,node=args.node,preflight=broker.preflight)
            if not args.send_sol:
                result=dict(prepared,packet=json.loads(prepared["packet"]))
            else:
                if not args.draft_state:raise ValueError("MISSION_DRAFT_STATE_REQUIRED")
                from .real_document import digest
                identity=dict(root=str(root),source_sha256=prepared["source_sha256"],preflight=prepared["preflight"],packet_sha256=digest(prepared["packet"]),role=mission_objective.ROLE)
                with DraftLedger(args.draft_state,root,identity,broker) as ledger:
                    result=mission_objective.draft(root,args.goal,ledger.model,ledger.approve,node=args.node,preflight=broker.preflight)
            print(json.dumps(result,ensure_ascii=False,indent=2));return 0
        except (OSError,ValueError,KeyError,TypeError,RuntimeError) as exc:
            print(json.dumps({"status":"BLOCKED","error":str(exc)}),file=sys.stderr);return 2
    if args.command == "next-mission-status":
        try:
            print(json.dumps(next_mission.inspect_status(args.out),ensure_ascii=False,indent=2))
            return 0
        except (OSError,ValueError,KeyError,TypeError,RuntimeError) as exc:
            print(json.dumps({"status":"BLOCKED","error":str(exc)}),file=sys.stderr)
            return 2
    if args.command == "next-mission-discover":
        try:
            print(json.dumps(next_mission.discover(args.root,json.loads(Path(args.spec).read_bytes())),ensure_ascii=False,indent=2))
            return 0
        except (OSError,ValueError,KeyError,TypeError,RuntimeError) as exc:
            print(json.dumps({"status":"BLOCKED","error":str(exc)}),file=sys.stderr)
            return 2
    if args.command == "next-mission-draft":
        try:
            print(json.dumps(next_mission.draft_cli(args), ensure_ascii=False, indent=2))
            return 0
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            print(json.dumps({"status":"BLOCKED","error":str(exc)}),file=sys.stderr)
            return 2
    if args.command == "next-mission":
        try:
            result = next_mission.cli(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] in ("PASSED","PLAN_ONLY") else 2
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            print(json.dumps({"status":"BLOCKED","error":str(exc)}),file=sys.stderr)
            return 2
    if args.command == "next-work":
        try:
            result = next_work.run(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "PASSED" else 2
        except (OSError, ValueError) as exc:
            print(json.dumps({"status":"BLOCKED","error":str(exc)}), file=sys.stderr)
            return 2
    if args.command == "next-check":
        from . import next_check
        try:
            result = next_check.check(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "PASSED" else 2
        except (ValueError, OSError, RuntimeError, KeyError, TypeError) as exc:
            print(json.dumps({"status":"BLOCKED","error":str(exc)}), file=sys.stderr)
            return 2
    extensions={"flow":flow_cli,"bench":benchmark,"guide":project_guide,"pilot":project_pilot,"audit":project_pilot}
    if args.command in extensions:
        try:
            print(json.dumps(extensions[args.command].cli(args), ensure_ascii=False))
            return 0
        except (ValueError, OSError, RecursionError, sqlite3.Error, RuntimeError) as exc:
            print(json.dumps({"error":str(exc)}), file=sys.stderr)
            return 2
    if args.command == "models":
        try:
            result = model_connections.cli(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            if args.model_action in {"answer-local","answer-anthropic"} and result.get("status") not in {"COMPLETED_ANSWER","CANCELLED"}:
                return 2
            return 0
        except (ValueError, OSError) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
    if args.command == "workbench":
        from . import workbench
        argv = ["--state", args.state]
        if args.id is not None:
            argv.append(args.id)
        return workbench.main(argv)
    if args.command in {"setup","chat"}:
        from . import setup_wizard
        try:
            if args.command=="chat":
                print(json.dumps(setup_wizard.chat(args.state,args.request),ensure_ascii=False,indent=2))
            elif args.show:
                print(json.dumps(setup_wizard.show(args.state),ensure_ascii=False,indent=2))
            else:
                if args.advanced:
                    setup_wizard.run_wizard(args.state,choose_language=True,generic_setup=True)
                else:
                    from .quick_setup import run
                    run(args.state)
            return 0
        except (ValueError,OSError) as exc:
            print(json.dumps({"error":str(exc)},ensure_ascii=False),file=sys.stderr)
            return 2
    if args.command == "project":
        try:
            if args.project_action=="session":
                from .setup_wizard import workspace_for
                if args.root is None and args.output_dir is None:
                    project=workspace_for(args.state)
                    if project is None:raise ValueError("select a project and output directory or run setup")
                elif args.root is None or args.output_dir is None:
                    raise ValueError("both project and output directory are required")
                else:
                    project=(args.root,args.output_dir)
                return console.main(args.state,project=project)
            result=project_cake.cli(args)
            print(json.dumps(result,ensure_ascii=False,indent=2))
            return 2 if result.get("status") in {"BLOCKED","TESTS_FAILED","TESTS_UNVERIFIED"} else 0
        except (ValueError,OSError,sqlite3.Error) as exc:
            print(json.dumps({"error":str(exc)},ensure_ascii=False),file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            print("Project request interrupted.",file=sys.stderr)
            return 130
    if args.command == "agent":
        try:
            result=agent_runtime.cli(args)
            print(json.dumps(result,ensure_ascii=False,indent=2))
            return 2 if result.get("status")=="BLOCKED" else 0
        except (ValueError,OSError,sqlite3.Error) as exc:
            print(json.dumps({"error":str(exc)},ensure_ascii=False),file=sys.stderr)
            return 2
    if args.command == "mcp":
        try:
            result = mcp_bridge.cli(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 2 if result.get("status") == "BLOCKED" else 0
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
    if args.command == "skills":
        try:
            print(json.dumps(skill_registry.cli(args), ensure_ascii=False, indent=2))
            return 0
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
    if args.command == "tools":
        try:
            print(json.dumps(tool_registry.cli(args), ensure_ascii=False, indent=2))
            return 0
        except (ValueError, OSError) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
    if args.command == "document-job":
        try:
            result = document_execution.cli(args)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 2 if result["status"] == "BLOCKED" else 0
        except (ValueError, OSError, sqlite3.Error) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
    if args.command == "document":
        try:
            print(json.dumps(real_document.run(args), ensure_ascii=False, indent=2))
            return 0
        except (ValueError, OSError) as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
            return 2
    if args.command == "video":
        from .visual import fullvideo

        return fullvideo.main(args.video,args.fit)
    if args.command == "split":
        from .visual import split

        try:
            return split.main(args.state,args.video)
        except KeyboardInterrupt:
            return 130
    terminal_default = args.command is None and sys.stdin.isatty() and sys.stdout.isatty()
    if args.command in {"ui", "shell"} or terminal_default:
        try:
            if args.command == "ui":
                return ui.main(args.state,args.spec)
            if terminal_default:
                from . import setup_wizard
                if setup_wizard.load_settings(args.state) is None:
                    from .quick_setup import run
                    result=run(args.state)
                    if result['status']!='SAVED':return 0
            return console.main(args.state)
        except (ValueError,OSError) as exc:
            print(str(exc),file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            print("\n중단했어요. 다음 실행에서 작업 상태를 확인하세요.")
            return 130
    if args.command is None:
        parser.error("command required; use shell, ui or start/status/resume/verify/handoff")
    try:
        if args.command == "memory":
            value = kimchi_runtime.cli(args)
        elif args.command == "context-search":
            from .store import search_state

            value = search_state(args.state, args.id, args.query, limit=args.limit, native=args.native_context)
        elif args.command == "handoff":
            value = handoff.export(args.state, args.id)
        elif args.command == "handoff-check":
            value = checkpoint.receive(args.state, args.id, args.report)
        elif (args.command == "status" and args.id is None
              and not Path(args.state).expanduser().exists()
              and not Path(args.state).expanduser().is_symlink()):
            # Listing a never-initialized state is an empty read, not a setup
            # action. Explicit job IDs and invalid existing state still fail.
            value = []
        else:
            if args.command == "checkpoint-inspect":
                value = checkpoint.inspect(args.state, args.id)
            else:
                readonly = args.command == "status"
                root = state_root(args.state, create=args.command != "checkpoint" and not readonly)
                with locked(root, read_only=readonly), connect(root, read_only=readonly) as db:
                    interrupt = None
                    if getattr(args, "interactive", False):
                        interrupt = TerminalPause(sys.stdin)
                        if not interrupt.enabled:
                            raise ValueError("interactive pause requires a canonical terminal")
                        print("Enter or /pause: pause at next safe batch boundary; input is not executed.", file=sys.stderr, flush=True)
                    ctl = Controller(db,root,interrupt_requested=interrupt,context_demo=getattr(args, "context_demo", False),
                                     channel_available=not getattr(args, "no_channel", False))
                    if args.command == "start":
                        value = ctl.start(args.spec, one_batch=args.one_batch)
                    elif args.command == "resume":
                        value = ctl.resume(args.id, approval_id=args.approval, prefer=args.prefer)
                    elif args.command == "verify":
                        value = ctl.verify(args.id, repair_loop=args.repair_loop)
                    elif args.command == "approval-request":
                        value = ctl.approval_request(args.id, args.card)
                    elif args.command == "approve":
                        value = ctl.approve(args.id, args.approval)
                    elif args.command == "checkpoint":
                        value = checkpoint.publish(ctl, args.id)
                    else:
                        value = getattr(ctl,args.command)(args.id)
        print(json.dumps(value,ensure_ascii=args.command == "context-search",indent=2))
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(json.dumps({"error":str(exc)},ensure_ascii=False))
        return 2

if __name__ == "__main__":
    sys.exit(main())
