from __future__ import annotations

from datetime import datetime
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from wechat_minutes.app import load_settings, run
from wechat_minutes.models import Message
from wechat_minutes.summarizer import CodexSummarizer


class CodexSummarizerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.model = CodexSummarizer("gpt-6.1-sol", 5)
        self.patch_command = patch.object(self.model, "_command", return_value=["codex.exe"])
        self.patch_command.start()
        self.addCleanup(self.patch_command.stop)

    def test_stdin_utf8_isolated_directory_explicit_model_and_last_message(self) -> None:
        observed: dict[str, object] = {}

        def invoke(arguments, **kwargs):
            observed.update(kwargs)
            observed["arguments"] = arguments
            output = Path(arguments[arguments.index("--output-last-message") + 1])
            self.assertEqual(output.parent, Path(kwargs["cwd"]))
            self.assertEqual(arguments[arguments.index("-C") + 1], kwargs["cwd"])
            self.assertEqual(list(output.parent.iterdir()), [])
            output.write_text("- 午餐提议：面条。\n", encoding="utf-8")
            return subprocess.CompletedProcess(arguments, 0)

        with patch("wechat_minutes.summarizer.subprocess.run", side_effect=invoke):
            result = self.model.summarize(
                "Example Group", datetime(2026, 11, 5), 24, ("事件",),
                [Message("Example Group", datetime(2026, 11, 5, 10), "Raw Sender", "示例工作消息")],
            )
        self.assertEqual(result, "- 午餐提议：面条。")
        arguments = observed["arguments"]
        self.assertIn("gpt-6.1-sol", arguments)
        self.assertNotIn("示例工作消息", " ".join(arguments))
        self.assertIn("示例工作消息", observed["input"].decode("utf-8"))
        self.assertIn("不要使用任何工具", observed["input"].decode("utf-8"))
        self.assertFalse(observed["shell"])
        self.assertEqual(observed["stdout"], subprocess.DEVNULL)
        self.assertEqual(observed["stderr"], subprocess.DEVNULL)
        self.assertFalse(Path(observed["cwd"]).exists())

    def test_nonzero_timeout_and_missing_or_empty_result_fail_without_private_logs(self) -> None:
        def empty_result(arguments, **kwargs):
            Path(arguments[arguments.index("--output-last-message") + 1]).write_text(" \n", encoding="utf-8")
            return subprocess.CompletedProcess(arguments, 0)

        cases = (
            {"return_value": subprocess.CompletedProcess([], 7, stdout=b"private chat", stderr=b"private log")},
            {"side_effect": subprocess.TimeoutExpired("codex", 5, output=b"private chat")},
            {"side_effect": OSError("private path")},
            {"return_value": subprocess.CompletedProcess([], 0)},
            {"side_effect": empty_result},
        )
        for case in cases:
            with self.subTest(case=list(case)), patch("wechat_minutes.summarizer.subprocess.run", **case):
                with self.assertRaises(RuntimeError) as caught:
                    self.model._request("private chat")
                self.assertNotIn("private", str(caught.exception))

    def test_progress_reports_elapsed_status_without_chat_content(self) -> None:
        progress: list[str] = []
        model = CodexSummarizer("gpt-6.1-sol", 5, progress=progress.append)

        def invoke(arguments, **kwargs):
            output = Path(arguments[arguments.index("--output-last-message") + 1])
            output.write_text("有效纪要", encoding="utf-8")
            return subprocess.CompletedProcess(arguments, 0)

        with patch.object(model, "_command", return_value=["codex.exe"]), patch(
            "wechat_minutes.summarizer.subprocess.run", side_effect=invoke,
        ):
            model._request("私密聊天正文")

        self.assertTrue(any("模型调用开始" in event for event in progress))
        self.assertTrue(any("模型调用完成，耗时" in event for event in progress))
        self.assertTrue(all("私密聊天正文" not in event for event in progress))

    def test_codex_provider_requires_opt_in_and_routes_to_cli(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.toml"
            base = '[monitor]\ngroups = ["target"]\ndimensions = ["events"]\n[llm]\nprovider = "codex"\n'
            path.write_text(base, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "allow_remote"):
                load_settings(path)
            path.write_text(base + 'allow_remote = true\n', encoding="utf-8")
            settings = load_settings(path)
            self.assertEqual(settings.llm_model, "gpt-6.1-sol")
            with patch("wechat_minutes.app.CodexSummarizer", return_value=Mock()) as codex, patch("wechat_minutes.app.OllamaSummarizer") as ollama:
                run(settings, once=True)
            codex.assert_called_once_with("gpt-6.1-sol", 180, "codex")
            ollama.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows locks a running helper's working directory")
    def test_busy_helper_directory_does_not_discard_result_or_hide_timeout(self) -> None:
        for timeout in (False, True):
            helpers = []
            folders = []

            def invoke(arguments, **kwargs):
                folder = kwargs["cwd"]
                folders.append(folder)
                helpers.append(subprocess.Popen(
                    [sys.executable, "-c", "import time; time.sleep(60)"],
                    cwd=folder, creationflags=subprocess.CREATE_NO_WINDOW,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                ))
                if timeout:
                    raise subprocess.TimeoutExpired("codex", 5)
                output = Path(arguments[arguments.index("--output-last-message") + 1])
                output.write_text("有效纪要", encoding="utf-8")
                return subprocess.CompletedProcess(arguments, 0)

            try:
                with self.subTest(timeout=timeout), patch(
                    "wechat_minutes.summarizer.subprocess.run", side_effect=invoke,
                ):
                    if timeout:
                        with self.assertRaisesRegex(RuntimeError, "超时"):
                            self.model._request("sample")
                    else:
                        self.assertEqual(self.model._request("sample"), "有效纪要")
            finally:
                for helper in helpers:
                    helper.terminate()
                    helper.wait(timeout=10)
                for folder in folders:
                    shutil.rmtree(folder, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
