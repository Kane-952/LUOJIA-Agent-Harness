import subprocess
import unittest
from unittest.mock import patch

from luojia.runtime import PiRuntime


def completed(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess(["node"], code, stdout, stderr)


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.runtime = PiRuntime("https://example.invalid", "test", "test", 25000)

    @patch("luojia.runtime.subprocess.run")
    def test_repair_invalid_output_within_original_deadline(self, call):
        call.side_effect = [completed("invalid"), completed('```json\n{"intent":"contact"}\n```')]
        self.assertEqual(self.runtime.run("Intent", {}), {"intent": "contact"})
        first, second = call.call_args_list
        self.assertLessEqual(second.kwargs["timeout"], first.kwargs["timeout"])
        self.assertIn("完整 JSON", second.kwargs["input"])

    @patch("luojia.runtime.subprocess.run")
    def test_persistent_invalid_output_fails_closed(self, call):
        call.return_value = completed('{"supported":"yes"}')
        with self.assertRaisesRegex(RuntimeError, "Verify: invalid_model_output"):
            self.runtime.run("Verify", {})
        self.assertEqual(call.call_count, 2)

    @patch("luojia.runtime.subprocess.run")
    def test_provider_failure_preserves_reason(self, call):
        call.return_value = completed(stderr="provider_401", code=1)
        with self.assertRaisesRegex(RuntimeError, "Reflect: provider_401"):
            self.runtime.run("Reflect", {})
        call.assert_called_once()

    @patch("luojia.runtime.subprocess.run")
    def test_transient_provider_error_retries_once(self, call):
        call.side_effect = [completed(stderr="provider_503", code=1), completed('{"intent":"other"}')]
        self.assertEqual(self.runtime.run("Intent", {}), {"intent": "other"})
