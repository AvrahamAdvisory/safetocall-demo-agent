"""Offline tests: no network, no keys. Run: python -m unittest -v"""
import base64
import io
import json
import sys
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import agent  # noqa: E402

TOKEN = "0x" + "11" * 20
SPENDER = "0x" + "22" * 20


def answer(verdict):
    return {"verdict": verdict, "reason": f"test {verdict}", "not_checked": ["a", "b", "c", "d"]}


class Decide(unittest.TestCase):
    def test_stop_refuses(self):
        self.assertFalse(agent.decide(answer("stop")))

    def test_no_flags_proceeds(self):
        self.assertTrue(agent.decide(answer("no_flags_found")))

    def test_unknown_verdict_refuses(self):
        self.assertFalse(agent.decide(answer("safe")))
        self.assertFalse(agent.decide({}))

    def test_caution_asks_default_no(self):
        with mock.patch("builtins.input", return_value=""):
            self.assertFalse(agent.decide(answer("caution")))
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertFalse(agent.decide(answer("caution")))
        with mock.patch("builtins.input", return_value="y"):
            self.assertTrue(agent.decide(answer("caution")))


class Run(unittest.TestCase):
    def _run(self, verdict, action="swap"):
        out = io.StringIO()
        with mock.patch.object(agent, "check_free", return_value=answer(verdict)) as chk, \
                mock.patch("builtins.input", return_value="n"), mock.patch("sys.stdout", out):
            code = agent.run(action, 1, TOKEN, SPENDER if action == "approve" else None, 5, False, 0.05)
        return code, out.getvalue(), chk

    def test_stop_builds_nothing(self):
        code, out, _ = self._run("stop")
        self.assertEqual(code, 2)
        self.assertIn("REFUSED", out)
        self.assertNotIn("DRY RUN", out)

    def test_caution_declined(self):
        code, out, _ = self._run("caution")
        self.assertEqual(code, 2)
        self.assertNotIn("DRY RUN", out)

    def test_no_flags_dry_run_only(self):
        code, out, chk = self._run("no_flags_found", "approve")
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN, not signed, not sent", out)
        chk.assert_called_once_with(1, SPENDER)

    def test_check_failure_refuses(self):
        out = io.StringIO()
        with mock.patch.object(agent, "check_free", side_effect=agent.CheckFailed("boom")), \
                mock.patch("sys.stdout", out):
            self.assertEqual(agent.run("swap", 1, TOKEN, None, 5, False, 0.05), 3)
        self.assertNotIn("DRY RUN", out.getvalue())


class Calldata(unittest.TestCase):
    def test_approve_encoding(self):
        data = agent.approve_calldata(SPENDER, 1_000_000)
        self.assertEqual(data[:10], "0x095ea7b3")
        self.assertEqual(len(data), 10 + 128)
        self.assertTrue(data.endswith(format(1_000_000, "064x")))


class PaidCap(unittest.TestCase):
    def _http402(self, amount):
        challenge = {"x402Version": 2, "accepts": [{"scheme": "exact", "network": "eip155:8453",
                     "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", "amount": str(amount)}]}
        hdr = Message()
        hdr["PAYMENT-REQUIRED"] = base64.b64encode(json.dumps(challenge).encode()).decode()
        return urllib.error.HTTPError("u", 402, "Payment Required", hdr, io.BytesIO(b"{}"))

    def test_price_above_cap_refused_before_signing(self):
        with mock.patch("urllib.request.urlopen", side_effect=self._http402(50_000)), \
                mock.patch.dict("os.environ", {}, clear=True), mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaisesRegex(agent.CheckFailed, "above the cap"):
                agent.check_paid(1, TOKEN, 0.02)

    def test_cap_ceiling(self):
        with self.assertRaisesRegex(agent.CheckFailed, "max-usd"):
            agent.check_paid(1, TOKEN, 1.0)

    def test_no_key_no_payment(self):
        with mock.patch("urllib.request.urlopen", side_effect=self._http402(20_000)), \
                mock.patch.dict("os.environ", {}, clear=True), mock.patch("sys.stdout", io.StringIO()):
            with self.assertRaisesRegex(agent.CheckFailed, "SAFETOCALL_PAYER_KEY"):
                agent.check_paid(1, TOKEN, 0.05)


if __name__ == "__main__":
    unittest.main()
