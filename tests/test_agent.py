"""Offline tests: no network, no keys. Run: python -m unittest -v"""
import base64
import io
import json
import sys
import time
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import agent  # noqa: E402
from signing import TEST_SIGNER, signed  # noqa: E402

REAL_TRUST = agent.answer_trust


def setUpModule():
    """Answers of these tests are signed here, as the service does (class Trust checks the real rule)."""
    patch = mock.patch.object(agent, "answer_trust", lambda a, chain, address, **_kw: REAL_TRUST(
        signed(a, chain, address), chain, address, expected_signer=TEST_SIGNER))
    patch.start()
    unittest.addModuleCleanup(patch.stop)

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


def partial(verdict="caution", retry_after=8):
    a = answer(verdict)
    a.update(complete=False, pending={"retry_after_s": retry_after},
             not_checked=["every check of this answer is still running"])
    return a


class Partial(unittest.TestCase):
    def test_partial_is_never_a_go_on_its_own(self):
        for v in ("no_flags_found", "caution", "something_new", None):
            with mock.patch("builtins.input", return_value=""):
                self.assertFalse(agent.decide(partial(v)), v)
            with mock.patch("builtins.input", side_effect=EOFError):
                self.assertFalse(agent.decide(partial(v)), v)
        self.assertFalse(agent.decide(partial("stop")))
        with mock.patch("builtins.input", return_value="y") as inp:   # only a human can say yes
            self.assertTrue(agent.decide(partial("no_flags_found")))
            self.assertIn("did not finish", inp.call_args[0][0])
        with mock.patch("builtins.input", return_value="y") as inp:   # a partial stop is not even asked
            self.assertFalse(agent.decide(partial("stop")))
            inp.assert_not_called()

    def test_complete_true_or_missing_is_not_partial(self):
        self.assertFalse(agent.is_partial(answer("caution")))
        self.assertFalse(agent.is_partial({**answer("caution"), "complete": True}))
        self.assertTrue(agent.decide({**answer("no_flags_found"), "complete": True}))

    def test_calls_again_until_finished(self):
        chk = mock.Mock(side_effect=[partial(), partial(retry_after=2), answer("no_flags_found")])
        naps = []
        with mock.patch("sys.stdout", io.StringIO()):
            got = agent.check_until_complete(chk, 1, TOKEN, sleep=naps.append)
        self.assertEqual(got["verdict"], "no_flags_found")
        self.assertEqual(chk.call_args_list, [mock.call(1, TOKEN)] * 3)   # same address every time
        self.assertEqual(naps, [8, 2])

    def test_at_most_two_retries_then_returns_the_partial(self):
        chk = mock.Mock(return_value=partial())
        naps = []
        with mock.patch("sys.stdout", io.StringIO()):
            got = agent.check_until_complete(chk, 1, TOKEN, sleep=naps.append)
        self.assertEqual(chk.call_count, 3)
        self.assertEqual(len(naps), 2)
        self.assertTrue(agent.is_partial(got))

    def test_pause_is_bounded_and_tolerates_bad_values(self):
        for given, want in ((0, 1), (999, 8), ("x", 3), (None, 3)):
            chk = mock.Mock(side_effect=[partial(retry_after=given), answer("caution")])
            naps = []
            with mock.patch("sys.stdout", io.StringIO()):
                agent.check_until_complete(chk, 1, TOKEN, sleep=naps.append)
            self.assertEqual(naps, [want], given)
        chk = mock.Mock(side_effect=[{"verdict": "caution", "complete": False, "pending": "soon"}, answer("caution")])
        naps = []
        with mock.patch("sys.stdout", io.StringIO()):
            agent.check_until_complete(chk, 1, TOKEN, sleep=naps.append)
        self.assertEqual(naps, [3])

    def test_finished_answer_and_partial_stop_are_not_called_again(self):
        for first in (answer("caution"), answer("no_flags_found"), partial("stop")):
            chk = mock.Mock(return_value=first)
            agent.check_until_complete(chk, 1, TOKEN, sleep=self.fail)
            chk.assert_called_once()

    def test_check_failure_on_a_retry_propagates(self):
        chk = mock.Mock(side_effect=[partial(), agent.CheckFailed("limit")])
        with mock.patch("sys.stdout", io.StringIO()), self.assertRaises(agent.CheckFailed):
            agent.check_until_complete(chk, 1, TOKEN, sleep=lambda s: None)

    def _run(self, answers, reply="n"):
        out = io.StringIO()
        with mock.patch.object(agent, "check_free", side_effect=answers) as chk, \
                mock.patch.object(agent.time, "sleep") as nap, \
                mock.patch("builtins.input", return_value=reply), mock.patch("sys.stdout", out):
            code = agent.run("swap", 1, TOKEN, None, 5, False, 0.05)
        return code, out.getvalue(), chk, nap

    def test_run_retries_then_proceeds_on_finished_no_flags(self):
        code, out, chk, nap = self._run([partial(), answer("no_flags_found")])
        self.assertEqual((code, chk.call_count, nap.call_count), (0, 2, 1))
        self.assertIn("DRY RUN", out)

    def test_run_still_partial_after_retries_builds_nothing_by_default(self):
        code, out, chk, _ = self._run([partial("no_flags_found")] * 3)
        self.assertEqual((code, chk.call_count), (2, 3))
        self.assertNotIn("DRY RUN", out)
        self.assertIn("check not finished", out)
        self.assertIn("partial answer", out)

    def test_run_retry_failure_refuses(self):
        code, out, _, _ = self._run([partial(), agent.CheckFailed("limit")])
        self.assertEqual(code, 3)
        self.assertNotIn("DRY RUN", out)

    def test_paid_mode_is_called_once(self):
        out = io.StringIO()
        with mock.patch.object(agent, "check_paid", return_value=partial("no_flags_found")) as paid, \
                mock.patch("builtins.input", return_value=""), mock.patch("sys.stdout", out):
            code = agent.run("swap", 1, TOKEN, None, 5, True, 0.05)
        paid.assert_called_once()
        self.assertEqual(code, 2)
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


class Trust(unittest.TestCase):
    def test_only_a_recent_signed_unchanged_answer_is_used(self):
        with mock.patch.object(agent, "answer_trust", REAL_TRUST):
            why = lambda a: agent.why_not_used(a, 1, TOKEN, TEST_SIGNER)  # noqa: E731
            good = signed(answer("no_flags_found"), 1, TOKEN)
            self.assertIsNone(why(good))
            self.assertIsNotNone(agent.why_not_used(good, 1, TOKEN))      # another signer than the service
            for bad in (answer("no_flags_found"), {**good, "reason": "changed"}, signed(answer("caution"), 1, SPENDER),
                        signed(answer("caution"), 8453, TOKEN),
                        signed(answer("caution"), 1, TOKEN, signed_at=time.time() - 660)):
                self.assertIsNotNone(why(bad))
            self.assertIsNone(why(answer("stop")))                        # decide() refuses it in any case

    def test_unsigned_answer_builds_nothing(self):
        out = io.StringIO()
        with mock.patch.object(agent, "answer_trust", REAL_TRUST), mock.patch("sys.stdout", out), \
                mock.patch.object(agent, "check_free", return_value=answer("no_flags_found")):
            self.assertEqual(agent.run("swap", 1, TOKEN, None, 5, False, 0.05), 3)
        self.assertIn("the answer was not used", out.getvalue())
        self.assertNotIn("DRY RUN", out.getvalue())


if __name__ == "__main__":
    unittest.main()
