#!/usr/bin/env python3
"""safetocall-demo-agent: a toy agent that checks a contract BEFORE it swaps into it or approves it.

    python agent.py demo                                   # three real checks against the live service
    python agent.py swap    --chain 1 --token 0x...        # "swap into" a token
    python agent.py approve --chain 1 --token 0x... --spender 0x...

Policy (the ten lines worth copying are in decide()):
    stop            -> refuse, print the reason and what was not checked
    caution         -> ask the human; anything but "y" means no
    no_flags_found  -> proceed, DRY RUN ONLY (prints the unsigned transaction; never signs, never sends)
    complete: false -> the check was still running: ask again (same address, up to 2 more times, short pause).
                       Still not finished -> a human decides (default no); it is never treated as no_flags_found

Free mode (default) calls the free remote MCP tool check_contract_before_send at https://safetocall.xyz/mcp
(no account, no key; rate-limited per IP). The signature of every answer is checked here with the `safetocall` package
(`pip install -r requirements.txt`; no dependencies of its own).

Paid mode (--paid, off by default) calls GET /v1/check over x402 (USDC on Base) for the full answer. It reads the
price from the 402 first and refuses to pay above --max-usd (default 0.05, hard ceiling 0.10). It needs
`pip install -r requirements-paid.txt` and a payer key in the environment variable SAFETOCALL_PAYER_KEY.
Use a dedicated wallet holding only a few cents of USDC. No key is ever read from or written to a file.

SafeToCall is a read-only check, not an audit. `no_flags_found` means no warning signal in the checks that ran;
it is not a statement that a contract is safe. Read `not_checked` every time.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

from safetocall import answer_trust

BASE_URL = os.environ.get("SAFETOCALL_URL", "https://safetocall.xyz")
TIMEOUT_S = 90
USER_AGENT = "safetocall-demo-agent/0.1"
PARTIAL_RETRIES = 2        # extra calls when the answer says complete: false (the check was still running)
PARTIAL_PAUSE_S = (1, 8)   # wait the answer's pending.retry_after_s, kept inside these bounds (default 3 s)

CHAINS = {"1": 1, "ethereum": 1, "eth": 1, "8453": 8453, "base": 8453, "42161": 42161, "arbitrum": 42161,
          "10": 10, "optimism": 10, "137": 137, "polygon": 137, "56": 56, "bsc": 56, "bnb": 56}

# x402 payment: USDC on Base only; the price is read from the 402 before anything is signed.
PAY_NETWORK = "eip155:8453"
PAY_ASSET = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"  # USDC on Base (6 decimals)
HARD_MAX_USD = 0.10

# Demo inputs: three real addresses on Ethereum whose live answers (checked 2026-12-10) cover the three verdicts.
# They are deliberately not named here. Verdicts can change; the agent acts on whatever the service answers now.
DEMO = [
    ("swap", 1, "0x348BB716bc4378560cD269F4A039aba957E24d1B", None),
    ("swap", 1, "0x6c3ea9036406852006290770BEdFcAbA0e23A0e8", None),
    ("approve", 1, "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", "0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D"),
]


class CheckFailed(Exception):
    """The check could not be completed. The agent treats this like `stop`: no answer, no transaction."""


# --------------------------------------------------------------------------------------------- checking
def _post_json(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
        "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
            raw = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise CheckFailed(f"HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise CheckFailed(f"network error: {e}") from None
    if raw.lstrip().startswith("event:") or raw.lstrip().startswith("data:"):  # SSE framing, if ever used
        raw = "".join(line[5:].strip() for line in raw.splitlines() if line.startswith("data:"))
    return json.loads(raw)


def check_free(chain_id: int, address: str) -> dict:
    """One JSON-RPC tools/call to the free remote MCP. Returns the (condensed) answer dict."""
    rpc = _post_json(f"{BASE_URL}/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "check_contract_before_send", "arguments": {"chain_id": chain_id, "address": address}}})
    if "error" in rpc:
        raise CheckFailed(f"JSON-RPC error: {rpc['error']}")
    result = rpc["result"]
    text = result["content"][0]["text"]
    if result.get("isError"):
        raise CheckFailed(text)
    return json.loads(text)


def is_partial(answer: dict) -> bool:
    """True when the service says the check had not finished (complete: false). Such an answer is not a verdict to
    act on: its not_checked says the check is still running."""
    return answer.get("complete") is False


def check_until_complete(check, chain_id: int, address: str, retries: int = PARTIAL_RETRIES, sleep=None) -> dict:
    """Call `check`; while the answer is partial, pause and call again for the same address (at most `retries` more
    times). A `stop` is returned at once, finished or not: nothing later in this agent turns a stop into a go.
    Returns the last answer; it may still be partial, and decide() then never proceeds on its own."""
    answer = check(chain_id, address)
    for attempt in range(1, retries + 1):
        if not is_partial(answer) or answer.get("verdict") == "stop":
            break
        pending = answer.get("pending") if isinstance(answer.get("pending"), dict) else {}
        try:
            pause = float(pending.get("retry_after_s", 3))
        except (TypeError, ValueError):
            pause = 3.0
        pause = min(max(pause, PARTIAL_PAUSE_S[0]), PARTIAL_PAUSE_S[1])
        print(f"  check not finished yet (complete: false); asking again in {pause:g} s ({attempt}/{retries}) ...")
        (sleep or time.sleep)(pause)
        answer = check(chain_id, address)
    return answer


def read_price(chain_id: int, address: str) -> tuple[int, dict]:
    """Unpaid GET -> HTTP 402. Returns (amount in USDC atomic units, chosen option). Nothing is signed."""
    url = f"{BASE_URL}/v1/check?chain_id={chain_id}&address={address}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=TIMEOUT_S)
        raise CheckFailed("expected HTTP 402 with a price, got 200 without paying")
    except urllib.error.HTTPError as e:
        if e.code != 402:
            raise CheckFailed(f"HTTP {e.code}: {e.read()[:300].decode('utf-8', 'replace')}") from None
        header = e.headers.get("PAYMENT-REQUIRED")
        challenge = json.loads(base64.b64decode(header)) if header else json.loads(e.read())
    for opt in challenge.get("accepts", []):
        if opt.get("network") == PAY_NETWORK and str(opt.get("asset", "")).lower() == PAY_ASSET:
            return int(opt.get("amount") or opt.get("maxAmountRequired")), opt
    raise CheckFailed("the 402 offers no USDC-on-Base option; not paying")


def check_paid(chain_id: int, address: str, max_usd: float) -> dict:
    """Full answer over x402, capped. Refuses before signing anything if the stated price is above the cap."""
    if not 0 < max_usd <= HARD_MAX_USD:
        raise CheckFailed(f"--max-usd must be > 0 and <= {HARD_MAX_USD}")
    cap_atomic = round(max_usd * 1_000_000)
    price, _ = read_price(chain_id, address)
    print(f"  402 price: ${price / 1e6:.2f} USDC on Base; cap ${max_usd:.2f}")
    if price > cap_atomic:
        raise CheckFailed(f"price ${price / 1e6:.2f} is above the cap ${max_usd:.2f}; not paying")
    key = os.environ.get("SAFETOCALL_PAYER_KEY")
    if not key:
        raise CheckFailed("paid mode needs SAFETOCALL_PAYER_KEY in the environment (a dedicated low-balance wallet)")
    try:
        import requests
        from eth_account import Account
        from x402 import max_amount, x402ClientSync
        from x402.http.clients.requests import wrapRequestsWithPayment
        from x402.mechanisms.evm import EthAccountSigner
        from x402.mechanisms.evm.exact import ExactEvmScheme
    except ImportError as e:
        raise CheckFailed(f"paid mode needs: pip install -r requirements-paid.txt ({e})") from None
    client = x402ClientSync()
    client.register(PAY_NETWORK, ExactEvmScheme(signer=EthAccountSigner(Account.from_key(key))))
    client.register_policy(max_amount(cap_atomic))  # the SDK drops any option above the cap
    client.set_spend_controls({"max_amount_per_payment": f"${max_usd}"})
    session = wrapRequestsWithPayment(requests.Session(), client)
    r = session.get(f"{BASE_URL}/v1/check", params={"chain_id": chain_id, "address": address}, timeout=TIMEOUT_S)
    if r.status_code != 200:
        raise CheckFailed(f"paid call answered HTTP {r.status_code}: {r.text[:300]}")
    return r.json()


# --------------------------------------------------------------------------------------------- deciding
def ask_human(question: str) -> bool:
    try:
        reply = input(f"  ? {question} [y/N] ")
    except EOFError:
        reply = ""
    if not sys.stdin.isatty():  # piped input: echo it so the transcript shows what was answered
        print(reply.strip() or "(no answer)")
    return reply.strip().lower() in ("y", "yes")


def why_not_used(answer: dict, chain_id: int, address: str, expected_signer: str | None = None) -> str | None:
    """Why this answer may not be acted on: it is not signed by SafeToCall for this chain and address, it was changed,
    or it is older than 10 minutes. None = it may. Checked here, no request. A stop and an unfinished answer are left
    to decide(): neither one lets the agent go on by itself."""
    if answer.get("verdict") == "stop" or is_partial(answer):
        return None
    trust = answer_trust(answer, chain_id, address, expected_signer=expected_signer)
    return None if trust["ok"] else trust["reason"]


def decide(answer: dict) -> bool:
    """The whole policy. Returns True only if the agent may build the (dry-run) transaction."""
    verdict = answer.get("verdict")
    if verdict == "stop":
        return False                                              # refuse; never override in code
    if is_partial(answer):                                        # unfinished check: never a go on its own,
        return ask_human("The check did not finish (complete: false). Proceed anyway?")  # whatever verdict it shows
    if verdict == "caution":
        return ask_human("SafeToCall says caution. Proceed anyway?")  # a human decides, default no
    return verdict == "no_flags_found"                            # anything unknown -> refuse


def show(answer: dict) -> None:
    print(f"  verdict: {answer.get('verdict')}" + ("  (partial answer: the check did not finish)"
                                                   if is_partial(answer) else ""))
    print(f"  reason:  {answer.get('reason')}")
    nc = answer.get("not_checked") or []
    print(f"  not_checked ({len(nc)} items): " + "; ".join(nc[:2]) + ("; ..." if len(nc) > 2 else ""))


# --------------------------------------------------------------------------------------------- acting (dry run)
def approve_calldata(spender: str, amount: int) -> str:
    """ERC-20 approve(spender, amount) calldata. Built, printed, never signed or sent."""
    return "0x095ea7b3" + spender.lower().removeprefix("0x").rjust(64, "0") + format(amount, "064x")


def act(action: str, chain_id: int, token: str, spender: str | None, amount: int) -> None:
    if action == "approve":
        tx = {"chainId": chain_id, "to": token, "value": 0, "data": approve_calldata(spender, amount)}
        print(f"  DRY RUN, not signed, not sent: {json.dumps(tx)}")
    else:
        print(f"  DRY RUN, not signed, not sent: swap {amount} base units into {token} on chain {chain_id} "
              "(your router/aggregator would build the calldata here)")


def run(action: str, chain_id: int, token: str, spender: str | None, amount: int, paid: bool, max_usd: float) -> int:
    # approve: the spender is who gets the allowance, so that is the contract to check; swap: the token you buy.
    targets = [("spender", spender)] if action == "approve" else [("token", token)]
    print(f"\nagent wants to {action} on chain {chain_id}: token {token}" + (f", spender {spender}" if spender else ""))
    for role, addr in targets:
        print(f"- checking {role} {addr} ({'paid x402' if paid else 'free MCP'}) ...")
        try:
            # paid: one call only (a second call would be a second payment); free: ask again while partial
            answer = check_paid(chain_id, addr, max_usd) if paid else check_until_complete(check_free, chain_id, addr)
        except CheckFailed as e:
            print(f"  check failed: {e}\n  REFUSED: no answer means no transaction.")
            return 3
        show(answer)
        problem = why_not_used(answer, chain_id, addr)
        if problem:
            print(f"  REFUSED: the answer was not used ({problem}).")
            return 3
        if not decide(answer):
            print(f"  REFUSED: not building any transaction ({answer.get('verdict')}"
                  + (", check not finished" if is_partial(answer) else "") + ").")
            return 2
    act(action, chain_id, token, spender, amount)
    print("  The service never says 'safe'; no_flags_found only means no warning signal in the checks that ran.")
    return 0


def parse_chain(s: str) -> int:
    try:
        return CHAINS[s.strip().lower()]
    except KeyError:
        raise argparse.ArgumentTypeError(f"unsupported chain {s!r}; use one of 1, 8453, 42161, 10, 137, 56") from None


def parse_address(s: str) -> str:
    if len(s) != 42 or not s.startswith("0x") or any(c not in "0123456789abcdefABCDEF" for c in s[2:]):
        raise argparse.ArgumentTypeError(f"not an address: {s!r}")
    return s


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--paid", action="store_true", help="full answer over x402 (USDC on Base); off by default")
    p.add_argument("--max-usd", type=float, default=0.05, help=f"max price per paid call (<= {HARD_MAX_USD})")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("demo", help="run three real checks (stop, caution, no_flags_found at the time of writing)")
    for name in ("swap", "approve"):
        s = sub.add_parser(name)
        s.add_argument("--chain", type=parse_chain, required=True)
        s.add_argument("--token", type=parse_address, required=True)
        s.add_argument("--amount", type=int, default=1_000_000)
        if name == "approve":
            s.add_argument("--spender", type=parse_address, required=True)
    a = p.parse_args(argv)
    if a.cmd == "demo":
        codes = [run(act_, c, t, sp, 1_000_000, a.paid, a.max_usd) for act_, c, t, sp in DEMO]
        return 3 if 3 in codes else 0  # refusals are the demo working; only a failed check is an error
    return run(a.cmd, a.chain, a.token, getattr(a, "spender", None), a.amount, a.paid, a.max_usd)


if __name__ == "__main__":
    sys.exit(main())
