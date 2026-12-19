#!/usr/bin/env python3
"""Only a user SESSION token may act as the user (DAT-511). Offline and deterministic.

Accounts signs every token it mints with one key and one issuer, so a valid signature says only
"accounts made this". `require_self_jwt` guards every user-facing route, and it used to refuse
only `mfa-pending`. That let every other purpose through as the user, including the 90-day
deployment token that sits in this agent's own environment where every tool the model runs can
read it.

These checks drive the REAL `require_self_jwt` for each purpose accounts mints. Only the
signature check (`_decode_bearer`) is stubbed, since the claims are what is under test:

  - only purpose "session" passes (DAT-512: absent passed until accounts stamped every session)
  - every other purpose is refused with 401, including ones accounts has not invented yet
  - the subject and MFA checks still apply to a session token

    python3 tests/session_purpose.py

Exits non-zero on any failure.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from fastapi import HTTPException  # noqa: E402

import auth  # noqa: E402

FAILED = []

USERNAME = "u1"

# Every purpose accounts mints today that is not a user session, plus one it has not
# minted yet: an allowlist must refuse a purpose it has never heard of.
NON_SESSION_PURPOSES = [
    "mfa-pending",
    "agent-bootstrap",
    "agent-lifecycle",
    "deployment",
    "broker-deployment",
    "mcp",
    "oauth-client",
    "agent-identity",
    "agent-credentials",
    "some-purpose-added-next-year",
    "",
    "Session",
]


def check(ok, what):
    print(f"  {'PASS' if ok else 'FAIL'}  {what}")
    if not ok:
        FAILED.append(what)


def guard(claims):
    """Run the real guard over these claims; return the HTTP status it raised, or 200."""
    auth._decode_bearer = lambda authorization: dict(claims)
    try:
        asyncio.run(auth.require_self_jwt("Bearer stub"))
        return 200
    except HTTPException as e:
        return e.status_code


def main():
    auth.configure(USERNAME)

    print("A user session token passes")
    check(guard({"sub": USERNAME, "purpose": "session"}) == 200, 'purpose "session" passes')
    check(guard({"sub": USERNAME, "purpose": "session", "mfa_verified": True}) == 200,
          "an MFA-verified session passes")

    print("A token with no purpose is refused (DAT-512)")
    check(guard({"sub": USERNAME}) == 401, "purpose absent is refused")
    check(guard({"sub": USERNAME, "purpose": None}) == 401, "purpose null is refused")
    check(guard({"sub": USERNAME, "purpose": ""}) == 401, "purpose empty is refused")

    print("Every other purpose is refused as the user")
    for purpose in NON_SESSION_PURPOSES:
        got = guard({"sub": USERNAME, "purpose": purpose})
        check(got == 401, f"purpose {purpose!r} refused with 401 (got {got})")

    print("The other checks still apply to a session")
    check(guard({"sub": "someone-else", "purpose": "session"}) == 403, "a session for another user is refused 403")
    check(guard({"sub": USERNAME, "purpose": "session", "mfa_verified": False}) == 403,
          "a session with MFA unmet is refused 403")

    print("The refusal says what was wrong, and nothing else")
    auth._decode_bearer = lambda authorization: {"sub": USERNAME, "purpose": "deployment"}
    try:
        asyncio.run(auth.require_self_jwt("Bearer stub"))
        detail = None
    except HTTPException as e:
        detail = e.detail
    check(detail == "Token is not a session token", f"refusal detail is fixed text (got {detail!r})")

    if FAILED:
        print(f"\n{len(FAILED)} check(s) FAILED")
        sys.exit(1)
    print("\nall checks passed")


if __name__ == "__main__":
    main()
