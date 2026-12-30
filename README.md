# <img src="https://safetocall.xyz/logo.png" alt="SafeToCall logo" width="32" height="32"> safetocall-demo-agent

[![checks contracts before sending: SafeToCall](assets/pre-send-check.svg)](https://safetocall.xyz/docs)

Part of [SafeToCall](https://safetocall.xyz): token and contract risk check for AI agents before a swap, approval or
deposit: honeypot and rug-pull signals (owner powers; on Ethereum, Base and Arbitrum also a simulated buy/sell and taxes), recent proxy upgrades, queued
timelock changes, who can change the contract. Read-only. Not an audit; every answer lists `not_checked[]`.

A toy agent that checks a contract **before** it swaps into it or approves it, and acts on the answer:

| SafeToCall verdict | What this agent does |
|---|---|
| `stop` | refuses, prints the reason and what was not checked |
| `caution` | asks the human; anything but `y` means no |
| `no_flags_found` | proceeds, **dry run only**: prints the unsigned transaction, never signs, never sends |
| `complete: false` (the check was still running) | asks again for the same address, up to 2 more times with a short pause; if it is still not finished, a human decides (default no). A partial answer is never treated as `no_flags_found` |
| anything else, or the check fails | refuses (no answer means no transaction) |

One file (`agent.py`), Python 3.10+ and the small `safetocall` package (no dependencies of its own), used to check
the signature of every answer on your machine: an unsigned or changed answer, or one older than 10 minutes, is refused. The check is the free remote MCP tool
`check_contract_before_send` at `https://safetocall.xyz/mcp`: no account, no key.

```bash
git clone https://github.com/AvrahamAdvisory/safetocall-demo-agent
cd safetocall-demo-agent
pip install -r requirements.txt
python agent.py demo
```

## Use it for

- **Check a token before a swap** - owner powers; on Ethereum, Base and Arbitrum also a simulated buy and sell and taxes: [safetocall.xyz/check/before-swap](https://safetocall.xyz/check/before-swap)
- **Is this token a honeypot?** - if the simulated sell reverts, the verdict is `stop`: [safetocall.xyz/check/honeypot](https://safetocall.xyz/check/honeypot)
- **Rug pull check** - what the owner can still do (mint, pause, blacklist, change fees) and the liquidity: [safetocall.xyz/check/rug-pull](https://safetocall.xyz/check/rug-pull)
- **Token risk check for an AI agent**: [safetocall.xyz/check/token-risk](https://safetocall.xyz/check/token-risk)
- **Check the spender before an approve** - recent upgrade, queued timelock change, single key / multisig / timelock: [safetocall.xyz/check/before-approve](https://safetocall.xyz/check/before-approve)
- **Contract upgrade check** - was the code changed recently (proxy upgrade), who can upgrade it: [safetocall.xyz/check/contract-upgrade](https://safetocall.xyz/check/contract-upgrade)
- **Timelock check** - queued changes and when they can execute: [safetocall.xyz/check/timelock](https://safetocall.xyz/check/timelock)
- **Any contract before a transaction**: [safetocall.xyz/check/before-transaction](https://safetocall.xyz/check/before-transaction)

## Real run

This is the unedited output of `echo n | python agent.py demo` against the live service on 2026-12-10 at 08:46 UTC
(the `n` answers the caution prompt). The three addresses are on Ethereum and are not named on purpose; their
verdicts can change, and the agent acts on whatever the service answers at the time.

```text
$ echo n | python agent.py demo

agent wants to swap on chain 1: token 0x348BB716bc4378560cD269F4A039aba957E24d1B
- checking token 0x348BB716bc4378560cD269F4A039aba957E24d1B (free MCP) ...
  verdict: stop
  reason:  simulated sell reverts (honeypot): Error(transfer failed)
  not_checked (12 items): business logic / economic bugs in the code (this is not an audit); role-based permissions (AccessControl roles, custom modifiers) are not enumerated; only owner()/admin/Safe/timelock interfaces; ...
  REFUSED: not building any transaction (stop).

agent wants to swap on chain 1: token 0x6c3ea9036406852006290770BEdFcAbA0e23A0e8
- checking token 0x6c3ea9036406852006290770BEdFcAbA0e23A0e8 (free MCP) ...
  verdict: caution
  reason:  owner/upgrade authority ends in a single key (EOA)
  not_checked (12 items): business logic / economic bugs in the code (this is not an audit); role-based permissions (AccessControl roles, custom modifiers) are not enumerated; only owner()/admin/Safe/timelock interfaces; ...
  ? SafeToCall says caution. Proceed anyway? [y/N] n
  REFUSED: not building any transaction (caution).

agent wants to approve on chain 1: token 0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48, spender 0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D
- checking spender 0x7a250d5630B4cF539739dF2C5dAcb4c659F2488D (free MCP) ...
  verdict: no_flags_found
  reason:  no warning signal found in the checks that ran (code age, queued changes, authority, verified source, hidden paths, token checks) - this is not a safety guarantee; see not_checked
  not_checked (10 items): business logic / economic bugs in the code (this is not an audit); role-based permissions (AccessControl roles, custom modifiers) are not enumerated; only owner()/admin/Safe/timelock interfaces; ...
  DRY RUN, not signed, not sent: {"chainId": 1, "to": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48", "value": 0, "data": "0x095ea7b30000000000000000000000007a250d5630b4cf539739df2c5dacb4c659f2488d00000000000000000000000000000000000000000000000000000000000f4240"}
  The service never says 'safe'; no_flags_found only means no warning signal in the checks that ran.
```

The whole run took 1.4 s (wall clock; the answers were served from the service's cache).

## Your own addresses

```bash
python agent.py swap    --chain base --token 0x...                    # checks the token you would buy
python agent.py approve --chain 1    --token 0x... --spender 0x...    # checks the spender that gets the allowance
```

Chains: `1` Ethereum, `8453` Base, `42161` Arbitrum One, `10` Optimism, `137` Polygon, `56` BNB Smart Chain
(names like `base` work too). The free MCP is rate-limited per IP (see https://safetocall.xyz/llms.txt).

## The part to copy into your agent

```python
def decide(answer: dict) -> bool:
    verdict = answer.get("verdict")
    if verdict == "stop":
        return False                                              # refuse; never override in code
    if is_partial(answer):                                        # unfinished check: never a go on its own,
        return ask_human("The check did not finish (complete: false). Proceed anyway?")  # whatever verdict it shows
    if verdict == "caution":
        return ask_human("SafeToCall says caution. Proceed anyway?")  # a human decides, default no
    return verdict == "no_flags_found"                            # anything unknown -> refuse
```

`check_free()` in `agent.py` is the call itself: one JSON-RPC `tools/call` POST, no `initialize` step needed.
Any MCP client can call the same tool instead (`https://safetocall.xyz/mcp`, streamable HTTP).

## Paid mode (optional, off by default)

The free MCP answer is condensed (verdict, reason, `not_checked`). The full answer (facts, evidence links, block
checked, signature) is on the paid HTTP API `GET /v1/check?chain_id=&address=` over x402, USDC on Base, $0.02 cached /
$0.05 fresh. `--paid` uses it with a cap:

1. It makes one unpaid request and reads the price from the HTTP 402. Nothing is signed.
2. If the price is above `--max-usd` (default 0.05; the code refuses any cap above 0.10), it refuses and stops.
3. Otherwise it pays through the official [x402 Python SDK](https://pypi.org/project/x402/) with the same cap set
   as an SDK policy and spend control.

```bash
pip install -r requirements-paid.txt
export SAFETOCALL_PAYER_KEY=...   # a dedicated wallet holding a few cents of USDC on Base, nothing else
python agent.py --paid --max-usd 0.05 swap --chain base --token 0x...
```

The key is read only from the environment; this repo never stores one. Real run of the cap with a cap below the
price (no key set, nothing signed):

```text
$ python agent.py --paid --max-usd 0.01 swap --chain base --token 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913

agent wants to swap on chain 8453: token 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913
- checking token 0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913 (paid x402) ...
  402 price: $0.02 USDC on Base; cap $0.01
  check failed: price $0.02 is above the cap $0.01; not paying
  REFUSED: no answer means no transaction.
```

## Tests

```bash
python -m unittest discover -s tests -v
```

Offline (no network, no keys): stop refuses, caution defaults to no, unknown verdicts refuse, a failed check
refuses, a partial answer (`complete: false`) is asked again at most twice and never proceeds on its own,
`no_flags_found` only prints a dry run, the approve calldata encoding, and the paid cap refuses before
signing.

## What this is not

SafeToCall is a read-only check of public chain data: recent code changes (proxy upgrades), queued timelock changes,
who can change the contract, and for tokens owner powers and, on Ethereum, Base and Arbitrum only, a simulated buy/sell and taxes. It is **not an audit**, not
financial advice, and it never says a contract is safe: `no_flags_found` means no warning signal in the checks that ran, and every answer
lists what was not checked. This demo never signs or sends a transaction.

## Badge

If your agent checks before it sends, you can show it:

```markdown
[![checks contracts before sending: SafeToCall](https://safetocall.xyz/badge/pre-send-check.svg)](https://safetocall.xyz/docs)
```

The badge describes what your agent does. It says nothing about any contract.

Docs: https://safetocall.xyz/docs. License: MIT.
