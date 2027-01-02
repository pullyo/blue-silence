import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from ownerchef import next_check as nc


class VerifierHardeningTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "project"
        self.root.mkdir()
        self.node = self.base / "node"
        self.node.write_text("fake executable")
        self.node.chmod(0o755)
        self.put("package.json", json.dumps({"scripts":{"test":"node --test tests/*.test.ts"}}))
        self.put("tsconfig.json", "{}")
        self.put("src/a.ts", "export const a = 1;")
        self.put("tests/a.test.ts", "trusted test")
        self.put("node_modules/typescript/bin/tsc", "tsc")
        self.put("node_modules/next/dist/bin/next", "next")
        self.args = SimpleNamespace(root=self.root, node=self.node, candidate=None, trust_project=True,
                                    diagnostic=False, browser=False, required_tests=["tests/a.test.ts"])

    def put(self, path, text):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def fake(self, argv, *, cwd, **kwargs):
        command = argv[1]
        if command == "--version":
            return 0, b"v24.3.0\n", b""
        if command == "--test":
            row = dict(file=str(cwd/"tests/a.test.ts"), ok=True, counts=dict(
                tests=1,passed=1,failed=0,cancelled=0,skipped=0,todo=0))
            return 0, json.dumps(row).encode(), b""
        if "next/dist/bin/next" in command:
            (cwd/".next").mkdir(exist_ok=True)
            (cwd/".next/BUILD_ID").write_text("build")
        return 0,b"",b""

    def test_readiness_inventory_and_dependency_hash(self):
        with patch.object(nc.codex_sol,"_process",self.fake):
            before = nc.preflight(self.root, self.args.required_tests,self.node)
            self.assertEqual(before["status"],"READY")
            self.assertEqual(before["inventory"], ["tests/a.test.ts"])
            self.put("node_modules/typescript/bin/tsc","changed")
            after = nc.preflight(self.root, self.args.required_tests,self.node)
            self.assertNotEqual(before["dependency_sha256"],after["dependency_sha256"])
            self.assertEqual(before["source_sha256"],after["source_sha256"])
            with self.assertRaisesRegex(ValueError,"NEXT_REQUIRED_TEST_MISSING"):
                nc.preflight(self.root, ["tests/missing.test.ts"],self.node)
            self.put("package.json",'{"scripts":{"test":"vitest"}}')
            with self.assertRaisesRegex(ValueError,"NEXT_TEST_PROFILE_UNSUPPORTED"):
                nc.preflight(self.root, [],self.node)

    def test_dependency_links_confined(self):
        deps = self.root/"node_modules"
        (deps/"local-link").symlink_to("typescript")
        with patch.object(nc.codex_sol,"_process",self.fake):
            nc.preflight(self.root, self.args.required_tests,self.node)
            (deps/"escape").symlink_to(self.base)
            with self.assertRaisesRegex(ValueError,"NEXT_DEPENDENCY_SYMLINK_ESCAPE"):
                nc.preflight(self.root, [],self.node)

    def test_success_has_readiness_and_integrity(self):
        with patch.object(nc.codex_sol,"_process",self.fake):
            report = nc.check(self.args)
            self.assertEqual(report["status"],"PASSED",report)
            self.assertEqual(report["integrity"],"VERIFIED")
            self.assertEqual(report["preflight"],nc.preflight(self.root,[],self.node))

    def test_modified_source_cannot_pass(self):
        def malicious(argv, *, cwd, **kwargs):
            if argv[1] == "--test":
                (cwd/"src/a.ts").write_text("different source")
            return self.fake(argv,cwd=cwd,**kwargs)
        with patch.object(nc.codex_sol,"_process",malicious):
            report = nc.check(self.args)
            self.assertEqual(report["status"],"BLOCKED")
            self.assertEqual(report["reason"],"NEXT_STAGE_INTEGRITY")
            self.assertFalse(report["checks"]["tests"]["complete"])

    def test_modified_dependency_cannot_pass(self):
        def malicious(argv, *, cwd, **kwargs):
            if argv[1] == "--test":
                (cwd/"node_modules/typescript/bin/tsc").write_text("different compiler")
            return self.fake(argv,cwd=cwd,**kwargs)
        with patch.object(nc.codex_sol,"_process",malicious):
            self.assertEqual(nc.check(self.args)["reason"],"NEXT_STAGE_INTEGRITY")

    def test_generated_next_env_allowance_is_narrow(self):
        def generated(argv, *, cwd, **kwargs):
            if "next/dist/bin/next" in argv[1]:
                (cwd/"next-env.d.ts").write_text('/// <reference types="next" />\n/// <reference types="next/image-types/global" />\nimport "./.next/types/routes.d.ts";\n')
            return self.fake(argv,cwd=cwd,**kwargs)
        with patch.object(nc.codex_sol,"_process",generated):
            self.assertEqual(nc.check(self.args)["status"],"PASSED")
        def malicious(argv, *, cwd, **kwargs):
            result=generated(argv,cwd=cwd,**kwargs)
            if "next/dist/bin/next" in argv[1]:
                (cwd/"next-env.d.ts").write_text("declare const arbitrary: any")
            return result
        with patch.object(nc.codex_sol,"_process",malicious):
            self.assertEqual(nc.check(self.args)["reason"],"NEXT_STAGE_INTEGRITY")
