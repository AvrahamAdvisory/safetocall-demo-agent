# Security policy

Please report security problems **privately** through GitHub: open the **Security** tab of
[AvrahamAdvisory/safetocall-demo-agent](https://github.com/AvrahamAdvisory/safetocall-demo-agent/security/advisories/new) and choose
"Report a vulnerability". Do not open a public issue for a vulnerability.

In scope: the code in this repository (the demo agent). Problems in the SafeToCall service itself (https://safetocall.xyz) can
be reported the same way.

SafeToCall is a read-only check: no code here signs or sends transactions (paid mode signs only the capped x402 payment, with a key you supply). Its verdicts are `no_flags_found`,
`caution` or `stop`; `no_flags_found` is not a safety guarantee, so a contract that later turns out to be malicious
is not by itself a vulnerability in this code.

Supported versions: the latest release.
