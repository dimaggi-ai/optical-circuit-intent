"""Request bandwidth is numerical evidence of intent, never a boolean."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import unittest
from unittest.mock import patch

from ocintent.cli import main
from ocintent.intent import Intent, compile_intent


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "intent-request-800g.json"


def compile_stdin(value, field="min_bw_gbps"):
    request = json.loads(EXAMPLE.read_text())
    request[field] = value
    output, errors = io.StringIO(), io.StringIO()
    with patch("sys.stdin", io.StringIO(json.dumps(request))):
        with redirect_stdout(output), redirect_stderr(errors):
            code = main(["compile", "-", "--json"])
    return code, output.getvalue(), errors.getvalue()


class TestBandwidth(unittest.TestCase):
    def test_boolean_and_nonfinite_requests_produce_no_plan(self):
        for value in (True, False, None, "800", [], -1, float("nan"),
                      float("inf"), -float("inf"), 10**400):
            with self.subTest(value=value):
                code, output, errors = compile_stdin(value)
                self.assertEqual(code, 2)
                self.assertIn("min_bw_gbps", errors)
                self.assertEqual(output, "")

    def test_replace_refuses_invalid_bandwidth_without_changing_original(self):
        request = Intent.from_dict(json.loads(EXAMPLE.read_text()))
        before = request.digest()
        with self.assertRaisesRegex(ValueError, "min_bw_gbps"):
            request.replace(min_bw_gbps=True)
        self.assertEqual(request.digest(), before)
        self.assertEqual(compile_intent(request).operations[-1].args["expect_min_bw_gbps"], 800)

    def test_recovery_preserves_request_and_verification_threshold(self):
        for value in (0, 1.25, 800):
            with self.subTest(value=value):
                code, output, errors = compile_stdin(value)
                self.assertEqual((code, errors), (0, ""))
                plan = json.loads(output)
                self.assertEqual(plan["operations"][0]["args"]["min_bw_gbps"], value)
                self.assertEqual(plan["operations"][-1]["args"]["expect_min_bw_gbps"], value)

    def test_invalid_hold_never_reaches_a_reservation(self):
        for value in (True, False, "60", [], 0, -1, float("nan"),
                      float("inf"), -float("inf"), 10**400):
            with self.subTest(value=value):
                code, output, errors = compile_stdin(value, "hold_s")
                self.assertEqual(code, 2)
                self.assertIn("hold_s", errors)
                self.assertEqual(output, "")

    def test_hold_extension_and_recovery(self):
        hold = {"verb": "hold-until", "circuit_id": "a", "hold_s": 1}
        intent = Intent.from_dict(hold)
        with self.assertRaisesRegex(ValueError, "hold_s"):
            intent.replace(hold_s=True)
        self.assertEqual(compile_intent(intent).operations[0].args["hold_s"], 1)
        code, output, errors = compile_stdin(0.25, "hold_s")
        self.assertEqual((code, errors), (0, ""))
        self.assertEqual(json.loads(output)["operations"][0]["args"]["hold_s"], 0.25)
