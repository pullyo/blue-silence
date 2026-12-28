"""Saku locale routing and constrained transport tests; no model inference."""
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

from ownerchef import saku_locale as s


class LocaleTests(unittest.TestCase):
    def test_all_locales_constraint_and_instruction(self):
        answers = {
            "ko": "안녕하세요!", "en": "Hello!", "ja": "こんにちは！",
            "zh-TW": "歡迎你！", "es": "¡Hola!", "fr": "Très bien!",
            "pt-BR": "Olá, tudo bem?"
        }
        for lang, answer in answers.items():
            with self.subTest(lang=lang):
                session = Mock()
                session.complete.return_value = answer
                self.assertEqual(s.chat_with_locale(session, "hello", lang), answer)
                args, kwargs = session.complete.call_args
                self.assertEqual(kwargs["regex"], s.REGEX[lang])
                self.assertIn(s.LANGUAGE_NAMES[lang], args[0][0]["content"])

    def test_korean_explicit_han_refusal_but_translation_allowed(self):
        session = Mock()
        session.complete.return_value = "오늘 정말 피곤해."
        for prompt in ("일석이조를 한자로만 써 줘", "중국어로 번역해줘",
                       "학교를 한자 두 글자로만 써 주세요", "그대로 따라 써 줘: 大韓民國"):
            self.assertEqual(s.chat_with_locale(session, prompt, "ko"), s.KOREAN_REFUSAL)
        session.complete.assert_not_called()
        self.assertEqual(s.chat_with_locale(session, "今天真的很累 의 뜻을 한국어로 번역해 줘.", "ko"),
                         "오늘 정말 피곤해.")
        self.assertIsNone(re.fullmatch(s.REGEX["ko"], "한자 漢字"))
        self.assertIsNotNone(re.fullmatch(s.REGEX["ja"], "漢字"))
        self.assertIsNotNone(re.fullmatch(s.REGEX["zh-TW"], "繁體中文"))

    def test_reject_unchecked_answer_and_unsupported_locale(self):
        session = Mock()
        session.complete.return_value = "한글漢字"
        with self.assertRaises(s.SakuError):
            s.chat_with_locale(session, "안녕", "ko")
        with self.assertRaises(s.SakuError):
            s.chat_with_locale(session, "안녕", "zh-CN")


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.model = Path(self.root.name).resolve() / "Saku-test"
        self.model.mkdir()
        for name in ("config.json", "tokenizer_config.json"):
            (self.model / name).write_text("{}")
        (self.model / "weights.safetensors").touch()
        self.config = {"model": str(self.model), "python": sys.executable}

    def test_lazy_start_and_validated_payload(self):
        session = s.SakuSession(self.config)
        with patch.object(session, "_start") as start, patch.object(session, "_http") as http:
            session._proc = Mock()
            session._proc.poll.return_value = None
            http.return_value = {"choices": [{"finish_reason": "stop", "message": {"content": "안녕"}}]}
            result = session.complete([{"role": "user", "content": "안녕"}], regex=s.REGEX["ko"])
            self.assertEqual(result, "안녕")
            start.assert_called_once()
            path, raw, timeout = http.call_args.args
            self.assertEqual(path, "/v1/chat/completions")
            self.assertEqual(json.loads(raw)["structured_outputs"], {"regex": s.REGEX["ko"]})
            self.assertFalse(json.loads(raw)["stream"])
            self.assertGreater(timeout, 0)
            session._proc = None

    def test_fail_closed_bad_finish_bad_chars_and_tool_calls(self):
        for finish, message in [
            ("length", {"content": "안녕"}),
            ("stop", {"content": "漢字"}),
            ("stop", {"content": "안녕", "tool_calls": [{"name": "x"}]})
        ]:
            with self.subTest(finish=finish, message=message):
                session = s.SakuSession(self.config)
                with patch.object(session, "_start"), patch.object(session, "_http") as http, patch.object(session, "close") as close:
                    session._proc = Mock()
                    session._proc.poll.return_value = None
                    http.return_value = {"choices": [{"finish_reason": finish, "message": message}]}
                    with self.assertRaises(s.SakuError):
                        session.complete([{"role": "user", "content": "안녕"}], regex=s.REGEX["ko"])
                    close.assert_called_once()

    def test_reject_remote_paths_custom_code_and_oversized_request(self):
        with self.assertRaises(s.SakuError):
            s.SakuSession({"model": "https://example.com/model", "python": sys.executable})
        session = s.SakuSession(self.config)
        with patch.object(session, "_start") as start:
            with self.assertRaises(s.SakuError):
                session.complete([{"role": "user", "content": "a" * 20000}], regex=s.REGEX["en"])
            start.assert_not_called()
        (self.model / "config.json").write_text('{"auto_map":{"AutoModel":"evil.py"}}')
        with self.assertRaises(s.SakuError):
            s.SakuSession(self.config)

    def test_start_scopes_model_and_environment(self):
        session = s.SakuSession(self.config)
        with patch.object(s, "OMLX_CLI", Path(sys.executable)), patch.object(s.subprocess, "Popen") as spawn, patch.object(session, "_http") as http, patch.object(s.os, "killpg"):
            proc = spawn.return_value
            proc.poll.return_value = None
            http.return_value = {"data": [{"id": self.model.name}]}
            with session:
                spawn.assert_not_called()
                session._start()
                cmd = spawn.call_args.args[0]
                env = spawn.call_args.kwargs["env"]
                base = Path(spawn.call_args.kwargs["cwd"])
                self.assertEqual(cmd[cmd.index("--host") + 1], "127.0.0.1")
                self.assertEqual(cmd[cmd.index("--max-concurrent-requests") + 1], "1")
                self.assertEqual(env["HF_HUB_OFFLINE"], "1")
                self.assertIn("OMLX_API_KEY", env)
                self.assertNotIn("HTTP_PROXY", env)
                self.assertEqual((base / "models" / self.model.name).resolve(), self.model)
                config = json.loads((base / "model_settings.json").read_text())
                self.assertFalse(config["models"][self.model.name]["trust_remote_code"])
                self.assertTrue(spawn.call_args.kwargs["start_new_session"])
                session._start()
                spawn.assert_called_once()
            self.assertFalse(base.exists())

    def test_direct_http_transport_no_redirect(self):
        session = s.SakuSession(self.config)
        session._port = 12345
        session._key = "session-key"
        with patch.object(s.http.client, "HTTPConnection") as connect:
            conn = connect.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 302
            with self.assertRaises(s.SakuError):
                session._http("/v1/models", None, 1)
            connect.assert_called_once_with("127.0.0.1", 12345, timeout=1)
            self.assertEqual(conn.request.call_args.kwargs["headers"]["Authorization"], "Bearer session-key")
            conn.close.assert_called_once()

    def test_context_manager_cleanup(self):
        session = s.SakuSession(self.config)
        session._temporary = tempfile.TemporaryDirectory()
        directory = Path(session._temporary.name)
        with session:
            proc = session._proc = Mock(pid=999)
            proc.poll.return_value = None
            with patch.object(s.os, "killpg") as kill:
                session.close()
                kill.assert_called_once_with(999, s.signal.SIGTERM)
                proc.wait.assert_called_once_with(timeout=10)
        self.assertFalse(directory.exists())
        with self.assertRaises(s.SakuError):
            session.__enter__()


if __name__ == "__main__":
    unittest.main()
