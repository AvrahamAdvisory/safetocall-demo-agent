"""Signs mock answers with a random key made in memory for one run (never printed or stored)."""

import json
import secrets
from datetime import datetime, timezone

from safetocall import _ethsig as e
from safetocall._verify import _sha256

_KEY = secrets.randbelow(e._N - 1) + 1
_Q = e._mul(_KEY, e._G)
TEST_SIGNER = "0x" + e.keccak256(_Q[0].to_bytes(32, "big") + _Q[1].to_bytes(32, "big"))[12:].hex()


def personal_sign(text):
    body = text.encode()
    prefix = b"\x19Ethereum Signed Message:\n" + str(len(body)).encode()
    z = int.from_bytes(e.keccak256(prefix + body), "big")
    k = secrets.randbelow(e._N - 1) + 1
    x, y = e._mul(k, e._G)
    r, v = x % e._N, y & 1
    s = pow(k, -1, e._N) * (z + r * _KEY) % e._N
    if s > e._N // 2:
        s, v = e._N - s, v ^ 1
    return "0x" + r.to_bytes(32, "big").hex() + s.to_bytes(32, "big").hex() + bytes([27 + v]).hex()


def signed(answer, chain_id, address, *, signed_at=None):
    """The answer with a signature block, as the service sends it."""
    body = {k: v for k, v in answer.items() if k != "signature"}
    at = datetime.now(timezone.utc).timestamp() if signed_at is None else signed_at
    text = json.dumps(
        {
            "address": address,
            "block": body.get("checked_at_block"),
            "chain_id": chain_id,
            "response_sha256": _sha256(body),
            "schema": "safetocall/v0.2",
            "service": "SafeToCall",
            "signed_at": datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "verdict": body.get("verdict"),
        },
        separators=(",", ":"),
    )
    return {
        **body,
        "signature": {
            "scheme": "EIP-191 personal_sign",
            "signer": TEST_SIGNER,
            "message": text,
            "signature": personal_sign(text),
        },
    }
