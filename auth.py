# Copyright 2025 Datafye
#
# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at:
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
JWT validation middleware for the Datafye Agent.

The agent serves exactly one user (whose username is established by the
accounts bootstrap push — see main.py's /bootstrap handler). Every
request that touches user-scoped surfaces (chat, broker actions,
credential reads) must carry a JWT issued by the datafye-accounts
service. The agent verifies the JWT's signature against accounts' JWKS
endpoint and rejects anything whose `sub` claim doesn't match its own
bootstrapped username — so user A's JWT can't operate user B's sandbox
even if it lands at the wrong URL.

This module also verifies the accounts-signed bootstrap token itself
(verify_bootstrap_token), which carries no `sub`-vs-self check since it
is what establishes the agent's identity in the first place.

Trust chain:
  - accounts holds the RSA private key, signs tokens at /auth/login
    and signs the agent-bootstrap token at provision time
  - accounts publishes the public half at /auth/jwks
  - this module fetches that JWKS lazily (PyJWKClient caches with TTL),
    verifies every inbound JWT against it, and additionally checks
    sub == the agent's bootstrapped username
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import time

import jwt
from fastapi import Header, HTTPException, status
from jwt import PyJWKClient

logger = logging.getLogger(__name__)

# Where accounts lives. The JWKS endpoint is a known suffix.
ACCOUNTS_URL = os.getenv("DATAFYE_AGENT_ACCOUNTS_URL", "https://accounts.datafye.io").rstrip("/")
JWKS_URL = f"{ACCOUNTS_URL}/datafye-accounts-api/v1/auth/jwks"
EXPECTED_ISSUER = os.getenv("DATAFYE_AGENT_ACCOUNTS_ISSUER", "https://accounts.datafye.io")

# Tolerance applied to time-based JWT claims (iat / nbf / exp) so small
# clock differences between the accounts host and the agent host don't
# reject otherwise-valid tokens. Without it, an accounts clock a few
# seconds ahead makes every freshly-signed bootstrap token's `iat` land
# in the agent's future -> "token is not yet valid (iat)" 401s.
_CLOCK_SKEW_LEEWAY_SECONDS = int(os.getenv("DATAFYE_AGENT_JWT_LEEWAY_SECONDS", "60"))

# PyJWKClient lazily fetches JWKS on the first verification, then caches
# the keys for `lifespan` seconds. On a key-id miss it refetches, which handles
# accounts rotating its signing key without an agent restart, but at most once
# per JWKS_REFRESH_COOLDOWN_SECONDS after a successful fetch (DAT-583).
#
# The cooldown is deliberate. Anyone can send a Bearer token with a made-up kid
# to the public /health (DAT-554), and without it every such token would make
# this box fetch accounts' JWKS. The cost: for up to this long after accounts
# rotates its key, a token signed with the NEW key is refused as unknown (401),
# not reported as "JWKS unreachable" (503). PyJWT is pinned exactly in
# requirements.txt because older versions refetch on every miss and refuse this
# argument.
JWKS_REFRESH_COOLDOWN_SECONDS = 30
_jwks_client = PyJWKClient(JWKS_URL, cache_keys=True, lifespan=3600,
                           cooldown_duration=JWKS_REFRESH_COOLDOWN_SECONDS)

# Set by main.py's /bootstrap handler once the accounts bootstrap push
# establishes the agent's identity. None until then.
_AGENT_USERNAME: str | None = None


def configure(username: str) -> None:
    """Called by main.py's /bootstrap handler once the agent's identity
    is established by the accounts bootstrap push."""
    global _AGENT_USERNAME
    _AGENT_USERNAME = username
    logger.info("Auth configured: username=%s, jwks_url=%s, issuer=%s",
                username, JWKS_URL, EXPECTED_ISSUER)


def username() -> str | None:
    """The agent's bootstrapped username, or None before bootstrap."""
    return _AGENT_USERNAME


# The agent's own identity (DAT-498 slice 3), from the bootstrap token's `agent_identity` claim. Sent back to accounts
# beside the user's session on every call, so accounts tells a call made THROUGH this agent from one the user made
# themselves, and holds its destructive calls for the owner's approval in the console. Opaque here: accounts signs and
# checks it; it grants nothing. None until bootstrap, or when accounts is too old to issue one (then no header is sent).
AGENT_IDENTITY_HEADER = "X-Agent-Identity"
_AGENT_IDENTITY: str | None = None


_IDENTITY_REFUSED = False
# How many times in a row a re-pushed identity was refused again. Past the cap the agent stops asking: accounts is then
# issuing identities it cannot verify (a key mismatch), and asking every poll would only re-push a bootstrap a minute.
_REFUSALS_IN_A_ROW = 0
MAX_IDENTITY_REFUSALS = 3


def set_agent_identity(identity) -> None:
    """Called by main.py's /bootstrap handler with the token's `agent_identity` claim (absent on an older accounts).
    A refusal is cleared only by a DIFFERENT identity: the same one again is still the one accounts refused."""
    global _AGENT_IDENTITY, _IDENTITY_REFUSED
    new = identity if isinstance(identity, str) and identity else None
    if new != _AGENT_IDENTITY:
        _IDENTITY_REFUSED = False
    _AGENT_IDENTITY = new


def is_identity_refusal(resp) -> bool:
    """Whether this reply is accounts refusing the agent's identity: 401 with `{"error": "AgentIdentityRefused"}`, read
    from the parsed field, never a substring of the body (a message that merely mentions it is not one)."""
    try:
        body = resp.json() if resp is not None and resp.status_code == 401 else None
        refused = isinstance(body, dict) and body.get("error") == "AgentIdentityRefused"
    except Exception:
        refused = False
    return refused


def observe_accounts_reply(resp) -> None:
    """Called after every call to accounts. On a refused identity (re-keyed, or a stale one) the agent reports
    `agent_identity_refused` on /health, and accounts' poll re-pushes the bootstrap, which carries a fresh identity.
    ⚠️ The identity is NOT dropped meanwhile: calls without it would reach accounts as the user's own, never held, which
    is exactly what the refusal stops. ⚠️ And `bootstrapped` stays true: the agent IS bootstrapped and chat works, so
    saying otherwise would tell the workspace the box is starting."""
    global _IDENTITY_REFUSED, _REFUSALS_IN_A_ROW
    if is_identity_refusal(resp) and not _IDENTITY_REFUSED:
        _IDENTITY_REFUSED = True
        _REFUSALS_IN_A_ROW += 1
        if _REFUSALS_IN_A_ROW > MAX_IDENTITY_REFUSALS:
            logger.error("accounts has refused this agent's identity %s times in a row, each a fresh one: accounts is "
                         "issuing identities it cannot verify. No longer asking for another; calls to accounts fail "
                         "until it is fixed", _REFUSALS_IN_A_ROW)
        else:
            logger.warning("accounts refused this agent's identity; asking for a fresh one on /health")
    elif resp is not None and getattr(resp, "status_code", 0) // 100 == 2:
        _REFUSALS_IN_A_ROW = 0


def identity_refused() -> bool:
    """What /health reports as `agent_identity_refused`: refused since the identity last changed, and not past the cap."""
    return _IDENTITY_REFUSED and _REFUSALS_IN_A_ROW <= MAX_IDENTITY_REFUSALS


def accounts_headers(token: str, extra: dict | None = None) -> dict:
    """The headers for one call to accounts with the user's session: the session, and this agent's identity when it has
    one. EVERY call to accounts goes through here, so none of them reaches accounts as the user's own."""
    headers = {"Authorization": f"Bearer {token}"}
    if _AGENT_IDENTITY:
        headers[AGENT_IDENTITY_HEADER] = _AGENT_IDENTITY
    headers.update(extra or {})
    return headers


def verify_bootstrap_token(token: str) -> dict:
    """Verify an accounts-signed agent-bootstrap token and return its claims.

    Unlike require_self_jwt this does NOT check `sub` against the agent's
    identity — at bootstrap time the agent has no identity yet; this token
    is what establishes it. Verifies the RSA signature against accounts'
    JWKS, the issuer, and that the token was minted for the bootstrap
    purpose. Raises ValueError on any failure.
    """
    try:
        signing_key = _jwks_client.get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=EXPECTED_ISSUER,
            leeway=_CLOCK_SKEW_LEEWAY_SECONDS,
            options={"verify_aud": False},
        )
    except jwt.PyJWTError as e:
        raise ValueError(f"invalid bootstrap token: {e}") from e
    if claims.get("purpose") != "agent-bootstrap":
        raise ValueError("token is not an agent-bootstrap token")
    return claims


# The purpose claim on an accounts-issued lifecycle token. Accounts uses these
# to drive the box's environment on nobody's behalf but its own -- stopping the
# foundry before it powers the instance off (DAT-125).
PURPOSE_AGENT_LIFECYCLE = "agent-lifecycle"


def _decode_bearer(authorization: str | None) -> dict:
    """Shared front half of every request guard: a verified set of claims.

    One copy on purpose. The two guards below differ only in what they demand
    of the claims, and a second transcription of the decode would be a second
    place for `algorithms`, the issuer check, or `verify_aud` to drift -- the
    kind of divergence that leaves one endpoint quietly weaker than its
    neighbour and looks identical in review.
    """
    if _AGENT_USERNAME is None:
        # Misconfiguration: configure() wasn't called. Fail closed.
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "Agent identity not bootstrapped; auth cannot be enforced",
        )
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing or malformed Authorization header")
    token = authorization[len("Bearer "):].strip()
    try:
        signing_key = _jwks_client.get_signing_key_from_jwt(token)
        return jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=EXPECTED_ISSUER,
            leeway=_CLOCK_SKEW_LEEWAY_SECONDS,
            # We don't currently set an audience claim; skip aud verification.
            options={"verify_aud": False},
        )
    except jwt.PyJWTError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"Invalid token: {e}")


def _require_subject_is_self(claims: dict) -> None:
    """The token was minted for THIS sandbox.

    Separate from the decode so the two guards state their own requirements
    where a reader can see them, and so the check is testable without a signed
    token.
    """
    sub = claims.get("sub")
    if sub != _AGENT_USERNAME:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"Token subject '{sub}' does not match agent identity '{_AGENT_USERNAME}'",
        )


async def require_accounts_lifecycle_jwt(authorization: str | None = Header(default=None)) -> dict:
    """FastAPI dependency: accounts, acting as accounts, may drive lifecycle.

    Deliberately NOT `require_self_jwt`. That checks a *user* token, and
    reusing one here would mean accounts minting a user-equivalent credential
    every time it wants to stop a foundry -- a machine-to-machine call
    borrowing a person's identity, and a token that grants far more than the
    one thing it is being used for. This purpose is scoped to exactly that one
    thing: possessing it lets you stop this box's environment and nothing else.

    Still bound to `sub`, so a token minted for one sandbox cannot drive
    another's -- the agent knows who it is after bootstrap, and a mismatch is
    a misrouted call, which on a lifecycle endpoint is worth refusing loudly.
    """
    claims = _decode_bearer(authorization)
    if claims.get("purpose") != PURPOSE_AGENT_LIFECYCLE:
        # A login token verifies perfectly well and must still be refused here,
        # or the scoping above is decorative.
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Token is not an agent-lifecycle token")
    _require_subject_is_self(claims)
    return claims


# The purposes a user session token may carry (DAT-511, DAT-512). "session"
# exactly, as N5 requires. Absent used to pass too, while accounts still minted
# sessions without a purpose; accounts has stamped "session" on every session
# since 1.0.84 (live 2026-12-19 09:43 UTC), and every other token it signs
# carries an explicit purpose (checked across JwtService's eleven claim sites),
# so after one session lifetime no valid user token lacks one. A token with no
# purpose is now either very old or not a session, and both are refused.
_SESSION_PURPOSES = ("session",)


def _require_session_token(claims: dict) -> None:
    """Only a user session token may act as the user here (DAT-511).

    An ALLOWLIST, not a denylist. Accounts signs every token it mints with the
    same key and issuer, so the signature says only "accounts made this", not
    "this is the user's session". The purposes it mints include a 90-day
    deployment token that sits in this agent's own environment (readable by
    every tool the model runs), MCP and OAuth-client tokens, and this box's own
    bootstrap, lifecycle and credential-push tokens. A denylist that named only
    ``mfa-pending`` let every one of those through as the user, and would have
    let through every purpose accounts adds later.

    ``mfa-pending`` falls out of this check too: it proves a password and
    nothing else, and accounts redeems it only at its verify endpoints.
    """
    if claims.get("purpose") not in _SESSION_PURPOSES:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "Token is not a session token",
        )


def _require_mfa_satisfied(claims: dict) -> None:
    """A session accounts itself would not honour must not be honoured here.

    * ``mfa_verified=false`` is a session whose second-factor obligation is
      unmet. Accounts lets such a token reach its own enrolment endpoints and
      nothing else.

    It is not this agent's business to second-guess, but honouring one would
    mean a token means different things depending on which service is asked --
    which is how a real gap gets introduced later, even though the blast radius
    here is only the user's own sandbox.

    An ABSENT ``mfa_verified`` reads as SATISFIED, deliberately. A missing claim
    is "no news", not "not verified": treating it as false would reject every
    token minted before MFA existed, and every token from an accounts deployment
    that does not issue the claim at all.
    """
    if claims.get("mfa_verified") is False:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "MFA enrollment required",
        )


async def require_self_jwt(authorization: str | None = Header(default=None)) -> dict:
    """
    FastAPI dependency: validates the inbound Bearer JWT and ensures its
    subject matches the agent's bootstrapped username. Returns the
    decoded claims on success. Raises 401 on missing/invalid token,
    403 on subject mismatch.

    Apply via:
        @app.post("/foo", dependencies=[Depends(require_self_jwt)])
    or at the router level:
        APIRouter(..., dependencies=[Depends(require_self_jwt)])
    """
    claims = _decode_bearer(authorization)
    _require_subject_is_self(claims)
    _require_session_token(claims)
    _require_mfa_satisfied(claims)
    return claims


# -- Who may read the box's full status (DAT-554) ---------------------------
#
# /health and /v1/bom are reachable from the internet (the jump routes
# <username>.app.datafye.io to the agent). Anonymous /health is liveness only:
# status, agent_version, bootstrapped, agent_identity_refused, detail=false.
# Accounts and the box's own upgrade checks need all of it before bootstrap or
# while accounts is unreachable, and none of it describes the user. The rest
# (who the user is, which credentials are set, activity, running turns, the
# foundry and the descriptor's symbols, broker and mode) goes only to:
#
#   * accounts, which signs every /health poll (Datafye Accounts, port of N5's
#     SUT-360) with
#       iss       accounts' issuer
#       sub       the box's user, and user_id with the same value
#       purpose   "agent-health" (exactly; it passes nowhere else, since the push
#                 and session checks are allow-lists)
#       aud       "yukti", or a list containing it
#       iat, exp  exp - iat <= 120 s. NOT single-use: accounts reuses one token
#                 for its life, so a jti cache would refuse its own retries.
#   * the user's own session token: the Yukti workspace reads the foundry block
#     (DAT-234) and the BOM. A Datafye addition; the N5 agents have no such reader.
#   * the box's own root-run upgrade checks, which send X-Agent-Local-Token. The
#     token lives in a root-only file made fresh at every agent start (each box
#     its own; the bake deletes it); the agent reads only its SHA-256. A turn runs
#     as the agent's user, so it can read the hash and never the token. No
#     loopback-IP check: a proxy on the box (standalone nginx, an app the model
#     built) would make every caller look local.
#
# Neither check ever raises or answers 401: a caller that fails gets liveness
# only, so readiness polls keep working before bootstrap and while accounts is
# unreachable. Same contract as the N5 support agent (RUMI-604), so both forks'
# accounts code reads one shape.

PURPOSE_AGENT_HEALTH = "agent-health"
HEALTH_AUDIENCE = "yukti"
HEALTH_TOKEN_MAX_LIFETIME_SECONDS = 120
_HEALTH_LEEWAY_SECONDS = 30
LOCAL_HEALTH_SHA256_FILE = os.getenv("DATAFYE_AGENT_LOCAL_HEALTH_SHA256_FILE",
                                     "/etc/datafye-agent/health-local.sha256")

# Recovery switch: while this file exists everyone gets the full body, as before
# DAT-554. Only for a box paired with an accounts that does not sign its polls yet
# (it would otherwise lose the activity it needs and show the box's activity as not
# shared). A ROOT-owned file, deliberately not an agent.env variable: agent.env is
# readable and writable by the agent's user, so a prompted turn could switch the
# detail back on, and an installer that carried the switch across upgrades would
# make that permanent (review 2 of N5's port). The installer never creates it;
# --ami-cleanup deletes it. Checked per request (a stat), so it takes effect
# without a restart.
HEALTH_PUBLIC_FILE = os.getenv("DATAFYE_AGENT_HEALTH_PUBLIC_FILE",
                               "/etc/datafye-agent/health-detail-public")


def health_detail_public() -> bool:
    """Is the recovery switch on? Never raises."""
    return os.path.isfile(HEALTH_PUBLIC_FILE)


_local_unreadable_warned = False


def local_token_ok(local_token: str | None) -> bool:
    """Does the X-Agent-Local-Token header hash to the box's recorded hash?

    Never raises. A small local file read, so callers may run it on the event
    loop: the upgrade checks must never queue behind slow JWT checks (their 5 s
    curl timeout reads as "unreachable, proceed" and would upgrade mid-turn).
    """
    global _local_unreadable_warned
    ok = False
    if local_token:
        try:
            with open(LOCAL_HEALTH_SHA256_FILE, encoding="ascii") as f:
                expected = f.read().strip().lower()
            got = hashlib.sha256(local_token.strip().encode()).hexdigest()
            ok = len(expected) == 64 and hmac.compare_digest(got, expected)
        except (OSError, UnicodeError) as e:
            # Once: anyone can send the header, so a per-request WARNING would let
            # the public port flood the journal while the hash file is missing.
            if not _local_unreadable_warned:
                _local_unreadable_warned = True
                logger.warning("/health local token could not be checked (further failures at DEBUG): %s", e)
            else:
                logger.debug("/health local token could not be checked: %s", e)
    return ok


def _health_claims_ok(claims: dict) -> str:
    """Empty when these verified claims are accounts' agent-health token for
    this box, otherwise why not. Separate from the decode so it is testable
    without a signed token."""
    reason = ""
    try:
        lifetime = float(claims["exp"]) - float(claims["iat"])
        future = float(claims["iat"]) > time.time() + _HEALTH_LEEWAY_SECONDS
    except (KeyError, TypeError, ValueError):
        lifetime, future = None, False
    if claims.get("purpose") != PURPOSE_AGENT_HEALTH:
        reason = f"purpose is {claims.get('purpose')!r}"
    elif claims.get("sub") != _AGENT_USERNAME or claims.get("user_id") != _AGENT_USERNAME:
        reason = "token is for another user"
    elif lifetime is None:
        reason = "token exp/iat unreadable"
    elif lifetime > HEALTH_TOKEN_MAX_LIFETIME_SECONDS or future:
        reason = f"token life {lifetime:.0f}s or iat in the future"
    return reason


def health_token_ok(authorization: str | None) -> bool:
    """May this Bearer token read the box's full status? Never raises.

    True for accounts' agent-health token for this box, or the user's own
    session token (the same checks require_self_jwt makes). BLOCKING: a JWKS
    refetch is a synchronous urllib call of up to 30 s, so run it off the event
    loop, and capped (main.py), since anyone can send a Bearer header.
    """
    ok = False
    health_purpose = False
    reason = ""
    if _AGENT_USERNAME is None:
        reason = "not bootstrapped"
    elif not authorization or not authorization.lower().startswith("bearer "):
        reason = "no bearer token"
    else:
        token = authorization[len("Bearer "):].strip()
        try:
            signing_key = _jwks_client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token, signing_key.key, algorithms=["RS256"], issuer=EXPECTED_ISSUER,
                leeway=_HEALTH_LEEWAY_SECONDS,
                options={"verify_aud": False, "require": ["exp", "iat", "sub"]},
            )
            health_purpose = claims.get("purpose") == PURPOSE_AGENT_HEALTH
            if health_purpose:
                # The audience is checked here, not in decode: a session token
                # carries none, and must not fail on its absence.
                aud = claims.get("aud")
                auds = aud if isinstance(aud, list) else [aud]
                reason = _health_claims_ok(claims)
                if not reason and HEALTH_AUDIENCE not in auds:
                    reason = f"aud does not include {HEALTH_AUDIENCE!r}"
            else:
                try:
                    _require_subject_is_self(claims)
                    _require_session_token(claims)
                    _require_mfa_satisfied(claims)
                except HTTPException as e:
                    reason = str(e.detail)
            ok = not reason
        except jwt.PyJWKClientConnectionError as e:
            reason = f"JWKS unreachable: {e}"
        except (jwt.PyJWTError, KeyError, TypeError, ValueError) as e:
            reason = f"invalid token: {e}"
        except Exception as e:  # noqa: BLE001 -- liveness must never 500 on a token check
            # PyJWKClient wraps only URLError/TimeoutError; a reset or short read
            # of the JWKS body (OSError, http.client.IncompleteRead) would escape.
            reason = f"token check failed: {type(e).__name__}: {e}"
    if not ok and health_purpose:
        # Only accounts' own agent-health token failing (wrong box, life,
        # audience) is worth a line: that is a misconfiguration. Junk and any
        # other token are DEBUG: the public port must not flood the journal.
        logger.info("/health detail withheld: %s", reason)
    elif not ok and authorization:
        logger.debug("/health detail withheld: %s", reason)
    return ok


# -- Credential pushes from accounts (DAT-510) ------------------------------
#
# POST /v1/credentials/update is reachable from the internet (the jump server
# routes <username>.app.datafye.io/v1/ to the agent), and it used to take any
# caller's word. Accounts now signs every push (Accounts 1.0.83). The contract:
#
#   Authorization: Bearer <RS256 JWT from the accounts JWKS>
#     iss          the accounts issuer
#     sub, user_id this box's username
#     purpose      "agent-credentials"
#     aud          "yukti"
#     req_sha256   lowercase hex sha256 of the RAW request body
#     iat, exp     exp = iat + 120
#     jti          unique; a replay inside its lifetime is refused
#
# The body hash binds the token to the one credential it was minted for, so a
# token lifted off the wire cannot carry a different value.

PURPOSE_AGENT_CREDENTIALS = "agent-credentials"
CREDENTIALS_AUDIENCE = "yukti"
# Accounts mints these for 120 s. Anything that claims to live longer was not
# minted by that code path, so it is refused rather than trusted for longer.
CREDENTIAL_PUSH_MAX_LIFETIME_SECONDS = 120
# Tighter than the session leeway: a push is minted and sent within a second.
_CREDENTIAL_PUSH_LEEWAY_SECONDS = 30

# jti -> exp (epoch seconds). Held only for the token's lifetime, so it stays
# tiny: accounts pushes a handful of credentials per bootstrap or user edit.
_seen_push_jtis: dict[str, float] = {}


class CredentialPushCheck:
    """The verdict on one push. `reason` is safe to log and to show on /health:
    it never carries the body, the token, or a claim value."""

    __slots__ = ("ok", "reason", "unavailable")

    def __init__(self, ok: bool, reason: str, unavailable: bool = False):
        self.ok = ok
        self.reason = reason
        # The JWKS could not be fetched: we could not LOOK, which is not the
        # same as a bad token (503, not 401, when enforcing).
        self.unavailable = unavailable


def _forget_expired_push_jtis(now: float) -> None:
    for jti in [j for j, exp in _seen_push_jtis.items() if exp + _CREDENTIAL_PUSH_LEEWAY_SECONDS < now]:
        del _seen_push_jtis[jti]


def check_credential_push(authorization: str | None, raw_body: bytes, now: float | None = None) -> CredentialPushCheck:
    """Verify a credential push against the DAT-510 contract. Never raises.

    The caller decides what a failed check means (report-only or refuse); this
    only says whether the push is accounts', for this box, for this body.
    """
    now = time.time() if now is None else now
    if _AGENT_USERNAME is None:
        return CredentialPushCheck(False, "agent not bootstrapped")
    if not authorization:
        return CredentialPushCheck(False, "no Authorization header")
    if not authorization.lower().startswith("bearer "):
        return CredentialPushCheck(False, "Authorization is not a Bearer token")
    token = authorization[len("Bearer "):].strip()

    try:
        signing_key = _jwks_client.get_signing_key_from_jwt(token)
    except jwt.PyJWKClientConnectionError:
        return CredentialPushCheck(False, "accounts JWKS unreachable", unavailable=True)
    except jwt.PyJWTError as e:
        return CredentialPushCheck(False, f"no accounts key for this token ({type(e).__name__})")

    try:
        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256"],
            issuer=EXPECTED_ISSUER,
            audience=CREDENTIALS_AUDIENCE,
            leeway=_CREDENTIAL_PUSH_LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "jti", "sub", "aud", "iss"]},
        )
    except jwt.PyJWTError as e:
        # PyJWT's messages name the failed check ("Signature has expired",
        # "Invalid audience"), never a value.
        return CredentialPushCheck(False, f"token rejected: {e}")

    if claims.get("purpose") != PURPOSE_AGENT_CREDENTIALS:
        return CredentialPushCheck(False, "token is not an agent-credentials token")
    if claims.get("sub") != _AGENT_USERNAME:
        return CredentialPushCheck(False, "token was minted for another user")
    if "user_id" in claims and claims.get("user_id") != _AGENT_USERNAME:
        return CredentialPushCheck(False, "token user_id is not this box's user")
    try:
        lifetime = float(claims["exp"]) - float(claims["iat"])
    except (TypeError, ValueError):
        return CredentialPushCheck(False, "token exp/iat unreadable")
    if lifetime > CREDENTIAL_PUSH_MAX_LIFETIME_SECONDS:
        return CredentialPushCheck(False, "token lives longer than a credential push may")

    expected = hashlib.sha256(raw_body).hexdigest()
    claimed = claims.get("req_sha256")
    if not isinstance(claimed, str) or not hmac.compare_digest(claimed, expected):
        return CredentialPushCheck(False, "req_sha256 does not match the body")

    jti = claims.get("jti")
    if not isinstance(jti, str) or not jti:
        return CredentialPushCheck(False, "token jti unreadable")
    _forget_expired_push_jtis(now)
    if jti in _seen_push_jtis:
        return CredentialPushCheck(False, "token already used (replay)")
    # Recorded only once every other check has passed, so a forged token
    # cannot burn a real token's jti ahead of it.
    _seen_push_jtis[jti] = float(claims["exp"])
    return CredentialPushCheck(True, "signed by accounts")
