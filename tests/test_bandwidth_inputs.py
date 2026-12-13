"""Request bandwidth is numerical evidence of intent, never a boolean."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import unittest
from unittest.mock import patch

from ocintent.cli import main
from ocintent.intent import Endpoint, Intent, Verb, compile_intent


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "intent-request-800g.json"


def compile_stdin(value, field="min_bw_gbps"):
    request = json.loads(EXAMPLE.read_text())
    request[field] = value
    return compile_document(request)


def compile_document(request):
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


class TestIntentInputs(unittest.TestCase):
    def assert_refused(self, document, field):
        with self.assertRaisesRegex(ValueError, field):
            Intent.from_dict(document)
        code, output, errors = compile_document(document)
        self.assertEqual((code, output), (2, ""))
        self.assertIn(field, errors)

    def test_vendor_identifiers_require_strings(self):
        request = json.loads(EXAMPLE.read_text())
        for field in ("circuit_id", "job_id", "hall_id", "port"):
            for bad in (123, True, False, ["x"], {}, None, " ", " x", "x\n", "x\u200b"):
                with self.subTest(field=field, value=bad):
                    if field in ("hall_id", "port"):
                        a, b = request["endpoints"]
                        invalid = dict(request, endpoints=[a, dict(b, **{field: bad})])
                    else:
                        invalid = dict(request, **{field: bad})
                    self.assert_refused(invalid, field)
        for field in ("circuit_id", "hall_id", "port"):
            with self.subTest(field=field):
                if field == "circuit_id":
                    self.assert_refused(dict(request, circuit_id=""), field)
                else:
                    with self.assertRaisesRegex(ValueError, field):
                        Endpoint(**dict(request["endpoints"][0], **{field: ""}))
        for valid in ("", "pretrain-7"):
            code, output, errors = compile_document(dict(request, job_id=valid))
            self.assertEqual((code, errors), (0, ""))
            self.assertEqual(json.loads(output)["intent"]["job_id"], valid)

    def test_malformed_endpoints_never_compile(self):
        request = json.loads(EXAMPLE.read_text())
        for bad in (None, {}, "a", [True, False], [{"port": "x"}]):
            with self.subTest(endpoints=bad):
                self.assert_refused(dict(request, endpoints=bad), "endpoints")
        self.assert_refused(dict(request, replaces="existing"), "replaces")

    def test_failover_cannot_tear_down_its_replacement(self):
        request = json.loads(EXAMPLE.with_name("intent-failover.json").read_text())
        for bad in (True, 123, ["x"], None, "", " ", " x", request["circuit_id"]):
            with self.subTest(replaces=bad):
                self.assert_refused(dict(request, replaces=bad), "replaces")
        code, output, errors = compile_document(request)
        self.assertEqual((code, errors), (0, ""))
        verified, teardown, release = json.loads(output)["operations"][-3:]
        self.assertEqual(verified["args"]["circuit_id"], request["circuit_id"])
        for operation in (teardown, release):
            self.assertEqual(operation["args"]["circuit_id"], request["replaces"])

    def test_release_refuses_hold_and_accepts_round_trip_null(self):
        release = {"verb": "release", "circuit_id": "a"}
        self.assert_refused(dict(release, hold_s=1.5), "hold_s")
        intent = Intent(Verb.RELEASE, "a")
        with self.assertRaisesRegex(ValueError, "hold_s"):
            intent.replace(hold_s=1)
        self.assertEqual(Intent.from_dict(intent.to_dict()), intent)
        for doc in (release, intent.to_dict()):
            code, output, errors = compile_document(doc)
            self.assertEqual((code, errors), (0, ""))
            calls = [op["call"] for op in json.loads(output)["operations"]]
            self.assertEqual(calls, ["teardown", "release_ports"])

    def test_direct_api_validates_before_building_operations(self):
        a, b = Endpoint("a", "s/1"), Endpoint("b", "s/2")
        with self.assertRaisesRegex(ValueError, "endpoints"):
            Intent(Verb.REQUEST, "x", (a, True), hold_s=1)
        with self.assertRaisesRegex(ValueError, "hold_s"):
            Intent("release", "x", hold_s=1)
        mutable = [a, b]
        intent = Intent(Verb.REQUEST, "x", mutable, hold_s=1)
        mutable[1] = a
        self.assertEqual(intent.endpoints, (a, b))
        self.assertEqual(compile_intent(intent).operations[0].args["endpoints"], ["a:s/1", "b:s/2"])

    def test_only_builtin_numbers_on_the_wire(self):
        # Models a float subclass without introducing an optional dependency.
        class Scalar(float):
            pass

        intent = Intent.from_dict(json.loads(EXAMPLE.read_text()))
        for field in ("min_bw_gbps", "hold_s"):
            with self.assertRaisesRegex(ValueError, field):
                intent.replace(**{field: Scalar(800)})
            self.assertEqual(getattr(intent.replace(**{field: 800.0}), field), 800.0)
