"""Isolated local evaluation, with no project execution and no adoption."""

import ast
from collections import Counter
import json
import sys
import re

from .benchmark_cases import PAIRS
from .real_document import canonical, digest


def cases():
    for i, pair in enumerate(PAIRS):
        name, goal, good, bad, smoke, new, old = pair
        contract = (
            f"{name}.py: {goal}. x is an integer. Example f({smoke[0]}) = {smoke[1]}."
        )
        for expr, kind in [(good, "normal"), (bad, "defect")]:
            yield make(kind, contract, [pair], [expr])
        if i < 10:
            yield make(
                "unknown",
                f"{name}.py: multiply integer x by the exact factor returned by the omitted function factor_{name}(). Example f(0) = 0.",
                [pair],
                [f"x * {i + 2}"],
            )
            yield make("single", contract, [pair], [bad])
        elif i < 20:
            other = PAIRS[i + 10]
            yield make(
                "multi",
                contract
                + f" Also fix {other[0]}.py: {other[1]}. Example f({other[4][0]}) = {other[4][1]}.",
                [pair, other],
                [bad, other[3]],
            )
        else:
            yield make("regression", contract, [pair], [bad])


def make(kind, goal, pairs, expressions):
    mode = "review" if kind in ("normal", "defect", "unknown") else "repair"
    files = {
        p[0] + ".py": f"def f(x):\n    return {expr}\n"
        for p, expr in zip(pairs, expressions, strict=True)
    }
    item = dict(request=goal, files=files, mode=mode)
    item["id"] = digest(canonical(item))[:20]
    return item, kind, pairs


def export():
    rows = sorted(cases(), key=lambda row: row[0]["id"])
    return dict(suite=digest(canonical(rows)), items=[item for item, _, _ in rows])


def configure(sub):
    arg = sub.add_parser(
        "bench", help="offline synthetic evaluation, no project access"
    )
    arg.add_argument(
        "--legacy",
        action="store_true",
        help="replay original grading on archived responses",
    )
    arg.add_argument("action", choices=["export", "check", "score", "compare", "audit"])
    arg.add_argument(
        "--require-context",
        action="store_true",
        help="hold reviews missing an explicitly named helper",
    )
    arg.add_argument(
        "--rates", type=int, nargs=3, metavar=("INPUT", "CACHED", "OUTPUT")
    )


def cli(args):
    if args.action == "export":
        return export()
    if args.action == "check":
        return check()
    text = sys.stdin.read(4_000_001)
    if len(text) > 4_000_000:
        raise ValueError("input too large")
    raw = json.loads(text)
    if args.action == "audit":
        if args.require_context:
            raise ValueError("audit preserves raw score and checks context separately")
        return audit(raw, args.rates, legacy=args.legacy)
    if args.action == "compare":
        if not isinstance(raw, list) or len(raw) != 2:
            raise ValueError("supply two runs")
        old, new = [
            score(r, args.rates, args.require_context, legacy=args.legacy) for r in raw
        ]

        def paired(r):
            return {line["id"] for line in r["results"] if line["status"] != "MISSING"}

        ids = paired(old)
        if not ids or ids != paired(new):
            raise ValueError("unpaired tasks")

        def hits(r):
            return {line["id"] for line in r["results"] if line["success"]}

        return dict(
            suite=old["suite"],
            paired=len(ids),
            gained=sorted(hits(new) - hits(old)),
            lost=sorted(hits(old) - hits(new)),
            resolved_delta=new["resolved"] - old["resolved"],
            review_delta=new["review_correct"] - old["review_correct"],
            before_usage=old["usage"],
            after_usage=new["usage"],
        )
    return score(raw, args.rates, args.require_context, legacy=args.legacy)


def expression(source):
    """Only small total integer expressions on synthetic x, never arbitrary code."""
    if type(source) is not str or not 0 < len(source) <= 256:
        raise ValueError("expression size")
    try:
        root = ast.parse(source.strip(), mode="eval")
    except (SyntaxError, RecursionError, ValueError, OverflowError) as e:
        raise ValueError("syntax") from e
    nodes = list(ast.walk(root))
    if len(nodes) > 64:
        raise ValueError("expression complexity")
    for node in nodes:
        if isinstance(node, ast.Call):
            if not (
                isinstance(node.func, ast.Name)
                and node.func.id in ("min", "max", "abs")
                and not node.keywords
            ):
                raise ValueError("call")
        elif isinstance(node, ast.Constant):
            if type(node.value) is not int or node.value.bit_length() > 32:
                raise ValueError("constant")
        elif isinstance(node, ast.Name):
            if node.id not in ("x", "abs", "min", "max"):
                raise ValueError("identifier")
        elif not isinstance(
            node,
            (
                ast.Expression,
                ast.Load,
                ast.BinOp,
                ast.UnaryOp,
                ast.IfExp,
                ast.Compare,
                ast.UAdd,
                ast.USub,
                ast.Add,
                ast.Sub,
                ast.Mult,
                ast.FloorDiv,
                ast.Mod,
                ast.Eq,
                ast.NotEq,
                ast.Lt,
                ast.LtE,
                ast.Gt,
                ast.GtE,
                ast.BoolOp,
                ast.And,
                ast.Or,
            ),
        ):
            raise ValueError("unsupported expression")
    code = compile(root, "<synthetic integer task>", "eval")

    def compute(x):
        if type(x) is not int or x.bit_length() > 32:
            raise ValueError("invalid input")
        try:
            val = eval(
                code, {"__builtins__": {}, "abs": abs, "min": min, "max": max, "x": x}
            )
        except (TypeError, ArithmeticError, ValueError) as exc:
            raise ValueError("invalid arithmetic") from exc
        if type(val) is not int:
            raise ValueError("result type")
        return val

    return compute


NONNEGATIVE = {
    "pages",
    "minutes",
    "seconds",
    "dozens",
    "triangular",
    "discount",
    "bytes_needed",
}


def samples(pair):
    """Keep archived tasks stable. Check authored vectors against the oracle."""
    reference = expression(pair[2])
    points = dict(pair[4:])
    if any(reference(x) != y for x, y in pair[4:]):
        raise ValueError("conflicting fixture")
    for x in range(0 if pair[0] in NONNEGATIVE else -128, 129):
        points[x] = reference(x)
    return points


def grade(pairs, changes, *, legacy=False):
    paths = {p[0] + ".py" for p in pairs}
    if type(changes) is not dict or not set(changes) <= paths:
        raise ValueError("scope")
    repaired = preserved = True
    witness = None
    for pair in pairs:
        name, _, _, bad, smoke, new, old = pair
        run = expression(changes.get(name + ".py", bad))
        repaired &= run(new[0]) == new[1]
        for x, y in (smoke, old):
            preserved &= run(x) == y
        if not legacy and witness is None:
            for x, expected in samples(pair).items():
                actual = run(x)
                if actual != expected:
                    witness = dict(
                        path=name + ".py", x=x, expected=expected, actual=actual
                    )
                    break
    result = dict(
        fixed=repaired,
        preserved=preserved,
        resolved=repaired and preserved and witness is None,
    )
    if witness:
        result["counterexample"] = witness
    return result


def check():
    result = Counter()
    counts = Counter()
    for _, kind, pairs in cases():
        counts[kind] += 1
        if kind in ("defect", "normal", "unknown"):
            continue
        ref = {p[0] + ".py": p[2] for p in pairs}
        base = grade(pairs, {})
        result["baseline_resolved"] += int(base["resolved"])
        result["reference_resolved"] += int(grade(pairs, ref)["resolved"])
        result["paired_checks"] += int(base["preserved"] and not base["fixed"])
        if kind == "multi":
            ref.popitem()
            result["partial_rejected"] += int(not grade(pairs, ref)["resolved"])
        if kind == "regression":
            p = pairs[0]
            ref[p[0] + ".py"] = f"{p[5][1]} if x=={p[5][0]} else 12345"
            g = grade(pairs, ref)
            result["regressions_detected"] += int(
                g["fixed"] and not g["preserved"] and not g["resolved"]
            )
    if len({i["id"] for i in export()["items"]}) != 100 or tuple(
        result[k]
        for k in (
            "baseline_resolved",
            "reference_resolved",
            "paired_checks",
            "partial_rejected",
            "regressions_detected",
        )
    ) != (0, 30, 30, 10, 10):
        raise ValueError("invalid reference or mutation")
    return dict(categories=dict(counts), **result)


def missing_helpers(item):
    required = set(re.findall(r"\b([a-zA-Z_]\w*)\(\)", item["request"]))
    known = {
        n.name
        for source in item["files"].values()
        for n in ast.parse(source).body
        if isinstance(n, ast.FunctionDef)
    }
    return sorted(required - known)


def score(raw, rates=None, require_context=False, *, legacy=False):
    public = export()
    suite = public["suite"]
    held = {
        item["id"]
        for item in public["items"]
        if require_context and missing_helpers(item)
    }
    if (
        not isinstance(raw, dict)
        or raw.get("suite") != suite
        or type(raw.get("responses")) is not list
    ):
        raise ValueError("suite or response format")
    if rates is not None and (
        len(rates) != 3 or any(type(n) is not int or n < 0 for n in rates)
    ):
        raise ValueError("rates")
    items = {i["id"]: (k, p) for i, k, p in cases()}
    answers = {}
    usage = Counter()
    timing = []
    for row in raw["responses"]:
        if (
            not isinstance(row, dict)
            or type(row.get("id")) is not str
            or row["id"] not in items
            or row["id"] in answers
            or "answer" not in row
        ):
            raise ValueError("invalid response ID, missing answer or duplicate")
        answers[row["id"]] = row["answer"]
        fields = ["input_tokens", "cached_tokens", "output_tokens"]
        if any(f in row for f in fields):
            if (
                any(type(row.get(f)) is not int or row[f] < 0 for f in fields)
                or row["cached_tokens"] > row["input_tokens"]
            ):
                raise ValueError("usage")
            usage.update({f: row[f] for f in fields})
            usage["measured"] += 1
        if "elapsed_ms" in row:
            if type(row["elapsed_ms"]) is not int or row["elapsed_ms"] < 0:
                raise ValueError("time")
            timing.append(row["elapsed_ms"])
    if rates and usage:
        a, b, c = rates
        usage["estimated_micros"] = (
            (usage["input_tokens"] - usage["cached_tokens"]) * a
            + usage["cached_tokens"] * b
            + usage["output_tokens"] * c
        )
    results = []
    metrics = dict.fromkeys(
        (
            "context_holds",
            "missing",
            "invalid",
            "false_accepts",
            "false_rejects",
            "review_correct",
            "binary_correct",
            "unknown_correct",
            "resolved",
            "regressions",
            "fixed",
        ),
        0,
    )
    labels = dict(normal="PASS", defect="FAIL", unknown="INSUFFICIENT_CONTEXT")
    for ident, (kind, pairs) in sorted(items.items()):
        line = dict(id=ident, kind=kind, success=False)
        results.append(line)
        if ident not in answers:
            metrics["missing"] += 1
            line.update(status="MISSING")
            continue
        answer = answers[ident]
        if kind in labels:
            if answer not in labels.values():
                metrics["invalid"] += 1
                line.update(status="INVALID")
                continue
            if ident in held:
                line["original"] = answer
                answer = "INSUFFICIENT_CONTEXT"
                metrics["context_holds"] += 1
            ok = labels[kind] == answer
            line.update(status=answer, success=ok)
            metrics["review_correct"] += ok
            metrics["unknown_correct" if kind == "unknown" else "binary_correct"] += ok
            metrics["false_accepts"] += kind == "defect" and answer == "PASS"
            metrics["false_rejects"] += kind == "normal" and answer == "FAIL"
        else:
            try:
                g = grade(pairs, answer, legacy=legacy)
            except ValueError:
                line.update(status="INVALID")
                metrics["invalid"] += 1
                continue
            metrics["fixed"] += g["fixed"]
            metrics["regressions"] += not g["preserved"]
            metrics["resolved"] += g["resolved"]
            line.update(status="TESTED", success=g["resolved"], **g)
    return dict(
        suite=suite,
        grading_version=1 if legacy else 2,
        usage=dict(usage) or None,
        timed=len(timing),
        total_ms=sum(timing) if timing else None,
        review_total=70,
        repair_total=30,
        results=results,
        **metrics,
    )


def check_review_candidate(files, vectors):
    """Replay independently specified integer examples on a bounded synthetic function.

    This is a test witness, not a proof for every input or an arbitrary-code
    executor. The expected vectors must be supplied independently of the model.
    Unsupported source or missing/conflicting vectors cannot acquire a PASS.
    """
    unchecked = dict(status="UNCHECKABLE", checks=0, counterexamples=[])
    if (
        type(files) is not dict
        or type(vectors) is not dict
        or not 1 <= len(files) <= 8
        or any(type(key) is not str for key in files)
        or any(type(key) is not str for key in vectors)
        or set(files) != set(vectors)
    ):
        return unchecked
    prepared = []
    try:
        for path, source in files.items():
            if (
                type(path) is not str
                or not path.endswith(".py")
                or type(source) is not str
                or len(source) > 1024
                or type(vectors[path]) not in (list, tuple)
                or not 2 <= len(vectors[path]) <= 264
            ):
                return unchecked
            samples = {}
            for pair in vectors[path]:
                if (
                    type(pair) not in (list, tuple)
                    or len(pair) != 2
                    or any(
                        type(value) is not int or value.bit_length() > 32
                        for value in pair
                    )
                ):
                    return unchecked
                x, y = pair
                if x in samples and samples[x] != y:
                    return unchecked
                samples[x] = y
            if len(samples) < 2:
                return unchecked
            nodes = ast.parse(source).body
            if len(nodes) != 1 or not isinstance(nodes[0], ast.FunctionDef):
                return unchecked
            fn = nodes[0]
            args = fn.args
            if (
                fn.name != "f"
                or fn.decorator_list
                or fn.returns is not None
                or getattr(fn, "type_params", ())
                or args.posonlyargs
                or len(args.args) != 1
                or args.args[0].arg != "x"
                or args.args[0].annotation is not None
                or args.vararg
                or args.kwarg
                or args.kwonlyargs
                or args.defaults
                or len(fn.body) != 1
                or not isinstance(fn.body[0], ast.Return)
                or fn.body[0].value is None
            ):
                return unchecked
            prepared.append((path, expression(ast.unparse(fn.body[0].value)), samples))
    except (SyntaxError, ValueError, RecursionError, OverflowError):
        return unchecked
    checks = 0
    counterexamples = []
    for path, fn, samples in prepared:
        for x, expected in sorted(samples.items()):
            checks += 1
            try:
                actual = fn(x)
            except ValueError:
                actual = None
            if actual != expected:
                counterexamples.append(
                    dict(path=path, input=x, expected=expected, actual=actual)
                )
    return dict(
        status="COUNTEREXAMPLE" if counterexamples else "TESTS_PASS",
        checks=checks,
        counterexamples=counterexamples,
    )


def audit(raw, rates=None, *, legacy=False):
    """Separate synthetic test-witness audit, never rescore model classifications.

    The built-in benchmark fixture authors independently specified smoke,
    challenge and preservation vectors. Replay them only after the model
    response, without passing them or correctness labels to a model. Passing
    examples are bounded evidence; contradictory negative reviews stay held.
    This command has no live project routing or execution/adoption authority.
    """
    model_score = score(raw, rates, legacy=legacy)
    lines = {row["id"]: row for row in model_score["results"]}
    summary = dict.fromkeys(
        (
            "model_pass_counterexamples",
            "model_pass_missing_context",
            "missing_context",
            "counterexamples",
            "awaiting_independent_review",
            "model_negative_disagreements",
            "model_context_disagreements",
            "uncheckable",
            "invalid_or_missing",
        ),
        0,
    )
    results = []
    for item, _label, pairs in sorted(cases(), key=lambda row: row[0]["id"]):
        if item["mode"] != "review":
            continue
        ident = item["id"]
        answer = lines[ident]["status"]
        row = dict(id=ident, model_answer=answer, checks=0, counterexamples=[])
        results.append(row)
        if answer in ("INVALID", "MISSING"):
            row["status"] = "INVALID_OR_MISSING"
            summary["invalid_or_missing"] += 1
            continue
        missing = missing_helpers(item)
        if missing:
            row.update(status="MISSING_CONTEXT", missing_helpers=missing)
            summary["missing_context"] += 1
            summary["model_pass_missing_context"] += answer == "PASS"
            continue
        vectors = {
            p[0] + ".py": (list(p[4:7]) if legacy else list(samples(p).items()))
            for p in pairs
        }
        witness = check_review_candidate(item["files"], vectors)
        row.update(
            witness,
            witness_sha256=digest(
                canonical(
                    dict(
                        candidate_sha256=digest(canonical(item)),
                        vectors=vectors,
                        witness=witness,
                    )
                )
            ),
        )
        if witness["status"] == "COUNTEREXAMPLE":
            summary["counterexamples"] += 1
            summary["model_pass_counterexamples"] += answer == "PASS"
        elif witness["status"] == "UNCHECKABLE":
            summary["uncheckable"] += 1
        elif answer == "PASS":
            row["status"] = "AWAITING_INDEPENDENT_REVIEW"
            summary["awaiting_independent_review"] += 1
        elif answer == "FAIL":
            row["status"] = "HOLD_MODEL_DISAGREEMENT"
            summary["model_negative_disagreements"] += 1
        else:
            row["status"] = "HOLD_MODEL_CONTEXT"
            summary["model_context_disagreements"] += 1
    return dict(
        version="synthetic-witness-audit-v1",
        suite=model_score["suite"],
        raw=model_score,
        summary=summary,
        results=results,
        adopted=False,
        execution_authority=False,
    )
