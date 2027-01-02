"""Fixed unittest entry point for approved, trusted project copies.

The parent reads one JSON record on the original stdout descriptor. Project
logs (including direct writes to fd 1) go to stderr. This separates streams,
not processes or privileges. Only run code the operator already trusts.
"""
import hashlib
import json
import os
import sys
import unittest


class Result(unittest.TextTestResult):
    passed = 0

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cases = []
        self.diagnostics = []

    def startTest(self, test):
        super().startTest(test)
        self.cases.append(test.id())

    def record(self, test, err):
        if len(self.diagnostics) >= (10 if "--modules" in sys.argv else 3):
            return
        error, value, tb = err
        frames = []
        while tb:
            frame = tb.tb_frame
            path = os.path.relpath(frame.f_code.co_filename)
            if not path.startswith("..") and path.endswith(".py"):
                frames.append([path[-140:], tb.tb_lineno, frame.f_code.co_name[:80]])
            tb = tb.tb_next
        self.diagnostics.append({"test": test.id()[:160], "type": error.__name__[:80],
                                 "detail": str(value)[:240], "frames": frames[-2:]})

    def addError(self, test, err):
        self.record(test, err)
        super().addError(test, err)

    def addFailure(self, test, err):
        self.record(test, err)
        super().addFailure(test, err)

    def addSubTest(self, test, subtest, err):
        if err is not None:
            self.record(subtest, err)
        super().addSubTest(test, subtest, err)

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1


class StringProbe(unittest.TestCase):
    def __init__(self, item, values, rejected):
        super().__init__()
        self.item, self.values, self.rejected = item, values, rejected

    def id(self):
        key = f"probe.{self.item[1]}.{self.item[2]}{self.values!r}"
        return key if len(key) <= 160 else "probe." + hashlib.sha256(key.encode()).hexdigest()

    def __str__(self):
        return self.id()

    def runTest(self):
        import importlib
        path, module, name, _ = self.item
        loaded = importlib.import_module(module)
        if os.path.realpath(loaded.__file__) != os.path.realpath(path):
            self.fail("probe import did not resolve to the selected copy")
        answer = getattr(loaded, name)(*self.values)
        self.assertIs(type(answer), bool, "a guarded predicate should return a boolean")
        if self.id() in self.rejected:
            self.assertIs(answer, False, "Previously unsupported input must return False, not be accepted")


def main():
    report = os.dup(1)
    try:
        os.dup2(2, 1)
        # -I keeps the project off the import path until the runner is loaded.
        sys.path.insert(0, os.getcwd())
        selected = len(sys.argv)==3 and sys.argv[1]=="--modules"
        if selected:
            os.environ["PYTHONDONTWRITEBYTECODE"]="1"
            spec=json.loads(sys.argv[2])
            suite=unittest.defaultTestLoader.loadTestsFromNames(spec['modules'])
            result=unittest.TextTestRunner(verbosity=2,resultclass=Result).run(suite)
        elif len(sys.argv) == 3 and sys.argv[1] == "--discovery":
            probes = json.loads(sys.argv[2])
            rejected = set(json.loads(os.environ.pop("BLUSIL_REJECTED_PROBES", "[]")))
            suite = unittest.defaultTestLoader.discover("tests")
            for item in probes:
                inputs = [("한글",), ("é",)] if item[3] == 1 else [
                    ("한글", "abc"), ("abc", "한글"), ("é", "é")]
                for values in inputs:
                    suite.addTest(StringProbe(item, values, rejected))
            result = unittest.TextTestRunner(verbosity=1, resultclass=Result).run(suite)
        else:
            runner = unittest.TextTestRunner(verbosity=2, resultclass=Result)
            result = unittest.main(module=None, exit=False, testRunner=runner).result
        def fingerprint(names):
            return hashlib.sha256(json.dumps(sorted(names)).encode()).hexdigest()

        counts = {
            "suite_sha256": fingerprint(result.cases),
            "omitted_sha256": fingerprint(
                ["skip:" + t.id() for t, _ in result.skipped] +
                ["expected:" + t.id() for t, _ in result.expectedFailures]),
            "diagnostics": result.diagnostics,
            "reported_tests": result.testsRun, "passed": result.passed,
            "skipped": len(result.skipped), "failures": len(result.failures),
            "errors": len(result.errors), "expected_failures": len(result.expectedFailures),
            "unexpected_successes": len(result.unexpectedSuccesses),
        }
        if selected:
            loaded={os.path.relpath(path) for module in tuple(sys.modules.values())
                    if isinstance(path:=getattr(module,"__file__",None),str) and os.path.isabs(path)}
            counts['loaded_targets']=sorted(loaded.intersection(spec['paths']))
        os.write(report, json.dumps(counts).encode("ascii"))
        return int(not result.wasSuccessful())
    finally:
        os.close(report)


if __name__ == "__main__":
    raise SystemExit(main())
