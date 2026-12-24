"""Full selected-document search and bounded evidence (not unrestricted file access)."""
import json
import tempfile
import unittest
from pathlib import Path
from io import BytesIO
from zipfile import ZipFile

from ownerchef import real_document as doc
from ownerchef.tool_registry import builtin_registry, MAX_RESULT_BYTES
from ownerchef.agent_runtime import AgentController
from ownerchef.store import state_root, locked, connect

NS="http://www.hancom.co.kr/hwpml/2011/paragraph"


def package():
    b=BytesIO()
    with ZipFile(b,"w") as z:
        z.writestr("mimetype","application/hwp+zip")
        # Query is beyond the first many entries in the normal selector budget.
        z.writestr("Contents/section0.xml",
            f'<root xmlns:hp="{NS}">'+
            "".join(f"<hp:p><hp:run><hp:t>앞쪽 {i} {'가'*140}</hp:t></hp:run></hp:p>" for i in range(80))+
            '<hp:p><hp:run><hp:t>행사</hp:t></hp:run><hp:run><hp:t>계획</hp:t></hp:run></hp:p>'+
            '<hp:p><hp:run><hp:t>행사계획 및 결과보고</hp:t></hp:run></hp:p>'+
            '<hp:p><hp:run><hp:t>행사</hp:t></hp:run></hp:p>'+
            '<hp:p><hp:run><hp:t>계획</hp:t></hp:run></hp:p></root>')
    return b.getvalue()


class DocumentSearchTests(unittest.TestCase):
    def run_search(self, original, query, limit=10):
        r=builtin_registry()
        args={"query":query,"limit":limit}
        return r.invoke("document.search",args,original,allowed={"document.search"},
                        binding=r.bind("document.search",args,original))

    def test_searches_beyond_preview_and_across_adjacent_runs_not_paragraphs(self):
        data=package()
        result=self.run_search(data,"행사계획")
        self.assertEqual(result["matched_segments"],2)
        self.assertEqual(result["matches"][0]["paragraph"],81)
        self.assertEqual(result["matches"][0]["snippet"],"행사계획")
        self.assertNotIn("editable_run",result["matches"][0])
        self.assertEqual(result["matches"][1]["editable_run"],"행사계획 및 결과보고")
        self.assertEqual(result["source_sha256"],doc.digest(data))
        self.assertEqual(result["text_trust"],"untrusted_document")

    def test_bounds_and_omission(self):
        data=package()
        result=self.run_search(data,"앞쪽",1)
        self.assertEqual(result["matched_segments"],80)
        self.assertEqual(len(result["matches"]),1)
        self.assertEqual(result["omitted"],79)
        self.assertLessEqual(len(doc.canonical(self.run_search(data,"앞쪽",20))),MAX_RESULT_BYTES)
        self.assertEqual(self.run_search(data,"없는 내용")["matched_segments"],0)
        for query in ("", " ", "a\n", "가"*100):
            with self.assertRaises(ValueError):
                self.run_search(data,query)

    def test_agent_search_receipt_and_followup_edit_with_new_approval(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            source=root/"source.hwpx"; source.write_bytes(package())
            original=source.read_bytes()
            state=state_root(root/"state")
            with locked(state),connect(state) as db:
                c=AgentController(db,state)
                p=c.create("행사계획을 찾아줘",source=source,output=root,infer=lambda packet:
                    '{"calls":[{"tool":"document.search","arguments":{"query":"행사계획","limit":3}}]}')
                result=c.run(p["id"],p["approval"])
                self.assertEqual(result["status"],"COMPLETED_READ_ONLY")
                self.assertEqual(result["steps"][0]["receipt"]["result"]["matched_segments"],2)
                self.assertEqual(source.read_bytes(),original)
                def infer(packet):
                    x=json.loads(packet)
                    self.assertEqual(x["prior_results"]["steps"][0]["data"]["matches"][1]["editable_run"],"행사계획 및 결과보고")
                    return '{"calls":[{"tool":"document.replace","arguments":{"before":"행사계획 및 결과보고","after":"행사 운영 결과"}}]}'
                q=c.create_next(p["id"],"두 번째 검색 결과를 수정",infer=infer)
                self.assertEqual(q["source"],str(source.resolve()))
                self.assertEqual(q["status"],"WAITING_APPROVAL")
                self.assertNotEqual(p["approval"],q["approval"])
                edited=c.run(q["id"],q["approval"])
                self.assertEqual(edited["status"],"VERIFIED_STRUCTURE")
                self.assertEqual(source.read_bytes(),original)
                self.assertIn("행사 운영 결과",doc.texts(doc.read_package(Path(edited["verification"]["document"]).read_bytes())[1]))
                # A later round must build on the verified output, not silently
                # revert the previous edit by reopening the original template.
                third=c.create_next(q["id"],"이전 수정에 이어 변경",infer=lambda _:
                    '{"calls":[{"tool":"document.replace","arguments":{"before":"행사 운영 결과","after":"교사 행사 운영 결과"}}]}')
                self.assertEqual(third["source"],edited["verification"]["document"])
                final=c.run(third["id"],third["approval"])
                self.assertEqual(final["status"],"VERIFIED_STRUCTURE")
                self.assertIn("교사 행사 운영 결과",doc.texts(doc.read_package(Path(final["verification"]["document"]).read_bytes())[1]))
                self.assertEqual(source.read_bytes(),original)

    def test_inherited_source_change_is_rejected_before_selection(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); source=root/"source.hwpx"; source.write_bytes(package())
            state=state_root(root/"state")
            with locked(state),connect(state) as db:
                c=AgentController(db,state)
                p=c.create("검색",source=source,infer=lambda _:
                    '{"calls":[{"tool":"document.search","arguments":{"query":"행사계획","limit":3}}]}')
                c.run(p["id"],p["approval"])
                source.write_bytes(package()+b"changed")
                with self.assertRaisesRegex(ValueError,"STALE_OBSERVATION"):
                    c.create_next(p["id"],"다시 검색",infer=lambda _: self.fail("model called"))

    def test_prior_retains_bounded_search_matches(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); source=root/"source.hwpx"; source.write_bytes(package())
            state=state_root(root/"state")
            with locked(state),connect(state) as db:
                c=AgentController(db,state)
                p=c.create("찾아줘",source=source,infer=lambda _:
                    '{"calls":[{"tool":"document.search","arguments":{"query":"앞쪽","limit":20}}]}')
                c.run(p["id"],p["approval"])
                prior=c.prior(p["id"])["results"]
                self.assertLessEqual(len(doc.canonical(prior)),2048)
                data=prior["steps"][0]["data"]
                self.assertGreater(len(data["matches"]),0)
                self.assertEqual(data["omitted"],80-len(data["matches"]))

    def test_cannot_open_a_model_chosen_path_or_search_without_source(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); state=state_root(root/"state")
            with locked(state),connect(state) as db:
                c=AgentController(db,state)
                with self.assertRaises(ValueError):
                    c.create("검색",infer=lambda _:
                        '{"calls":[{"tool":"document.search","arguments":{"query":"행사","limit":3}}]}')
                source=root/"source.hwpx";source.write_bytes(package())
                with self.assertRaises(ValueError):
                    c.create("경로",source=source,infer=lambda _:
                        '{"calls":[{"tool":"document.search","arguments":{"query":"행사","limit":3,"path":"/etc/hosts"}}]}')
                self.assertEqual(db.execute("select count(*) from agent_jobs").fetchone()[0],0)
