#!/usr/bin/env python3
"""The public /health carries liveness only; the detail needs proof (DAT-554).

/health is reachable from the internet (the jump routes <username>.app.datafye.io to the
agent), and its full body said who the user is, which credentials are set, when they last
worked and what they trade. An anonymous GET now returns status, bootstrapped,
agent_identity_refused, agent_version and detail:false, and nothing else. The detail goes
only to accounts' signed agent-health token (Datafye Accounts' port of N5's SUT-360), the
user's own session (the workspace reads the foundry block), or the box's local token
(root-only file; the agent holds only its SHA-256). /v1/bom answers the same callers.

Every refusal is proven by the ABSENCE of the detail keys in the real response body, and
every acceptance by their presence, so a test cannot pass against a route that ignores the
header altogether. Ported from the N5 support agent's tests/health_detail.py (RUMI-604), so
the two forks are held to one contract.

Offline: tokens are signed with a throwaway RSA key and the JWKS client is stubbed.

    ../datafye-agent/.venv/bin/python tests/health_detail.py
"""
import asyncio
import hashlib
import json as _json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, HERE)
_tmp = tempfile.mkdtemp(prefix="datafye-health-test-")
os.environ["DATAFYE_AGENT_STATE_DIR"] = _tmp
os.environ.setdefault("DATAFYE_AGENT_SKIP_STORE", "1")
LOCAL_TOKEN = "a" * 64
_sha_file = os.path.join(_tmp, "health-local.sha256")
with open(_sha_file, "w") as f:
    f.write(hashlib.sha256(LOCAL_TOKEN.encode()).hexdigest() + "\n")
os.environ["DATAFYE_AGENT_LOCAL_HEALTH_SHA256_FILE"] = _sha_file
os.environ["DATAFYE_AGENT_HEALTH_PUBLIC_FILE"] = os.path.join(_tmp, "health-detail-public")

import jwt  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import auth  # noqa: E402
import main  # noqa: E402

FAILED = []
OWNER = "alice"
_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC = {"status", "bootstrapped", "agent_identity_refused", "agent_version", "detail"}
DETAIL = {"configured", "anthropic_key_status", "workspace", "docs_available", "cli_available",
          "api_mcp_available", "credentials", "username", "credentials_generation",
          "last_chat_activity_at", "running_jobs", "active_proxied_apps", "foundry", "credential_push"}


def check(ok, what):
    print(("PASS " if ok else "FAIL ") + what)
    if not ok:
        FAILED.append(what)


class _Jwks:
    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": _key.public_key()})()


class _DownJwks:
    def get_signing_key_from_jwt(self, token):
        raise jwt.PyJWKClientConnectionError("Fail to fetch data from the url")


def _claims(**over):
    now = int(time.time())
    claims = {"iss": auth.EXPECTED_ISSUER, "sub": OWNER, "user_id": OWNER, "purpose": "agent-health",
              "aud": "yukti", "iat": now, "exp": now + 120}
    for k, v in over.items():
        if v is None:
            claims.pop(k, None)
        else:
            claims[k] = v
    return claims


def token(key=None, **over):
    return jwt.encode(_claims(**over), key or _key, algorithm="RS256")


def session(**over):
    """The user's own sign-in token, as accounts mints it (purpose "session")."""
    now = int(time.time())
    base = {"iss": auth.EXPECTED_ISSUER, "sub": OWNER, "purpose": "session", "iat": now, "exp": now + 900}
    base.update(over)
    return jwt.encode({k: v for k, v in base.items() if v is not None}, _key, algorithm="RS256")


class _Creds(dict):
    def generation(self):
        return "gen-1"


# A bootstrapped box with a store, and no slow probes: the body is what is under test.
main._bootstrapped = True
main.AGENT_USERNAME = OWNER
main.AGENT_VERSION = "2.0.test"
main.credentials = _Creds(massive_api_key="m")
auth.configure(OWNER)
auth._jwks_client = _Jwks()
main.check_api_mcp_reachable = lambda url, timeout=2.0: False
main.read_foundry_state = lambda: {"state": "ready", "symbols": ["AAPL"], "broker": "alpaca"}
main.warmth.active_work = lambda: []
main.harness.describe = lambda: {"cli_version": "test"}
client = TestClient(main.app)


def get(bearer=None, local=None, raw_auth=None, path="/health"):
    headers = {}
    if raw_auth is not None:
        headers["Authorization"] = raw_auth
    elif bearer is not None:
        headers["Authorization"] = "Bearer " + bearer
    if local is not None:
        headers["X-Agent-Local-Token"] = local
    return client.get(path, headers=headers)


def liveness_only(r, what):
    body = r.json()
    check(r.status_code == 200, f"{what}: 200, never 401 (got {r.status_code})")
    check(set(body) == PUBLIC, f"{what}: body is exactly the public keys (got {sorted(body)})")
    check(body.get("detail") is False, f"{what}: detail is false")
    check(body.get("bootstrapped") is True and body.get("agent_version") == "2.0.test",
          f"{what}: bootstrapped and agent_version still served")


def detailed(r, what):
    body = r.json()
    check(r.status_code == 200, f"{what}: 200")
    check(body.get("detail") is True, f"{what}: detail is true")
    check(DETAIL <= set(body), f"{what}: every detail key present (missing {sorted(DETAIL - set(body))})")


# -- anonymous and refused callers get liveness only ---------------------------
liveness_only(get(), "anonymous")
anon = get().json()
check("username" not in anon and "foundry" not in anon and "credentials" not in anon,
      "anonymous: no username, foundry (symbols, broker) or credential state")
liveness_only(get(raw_auth="Basic Zm9vOmJhcg=="), "non-bearer Authorization")
liveness_only(get(bearer="not-a-jwt"), "garbage bearer")
liveness_only(get(bearer=token(key=_other_key)), "token signed by another key")
liveness_only(get(bearer=token(purpose="agent-credentials")), "agent-credentials purpose")
liveness_only(get(bearer=token(purpose="agent-bootstrap")), "agent-bootstrap purpose")
liveness_only(get(bearer=token(purpose="agent-lifecycle")), "agent-lifecycle purpose")
liveness_only(get(bearer=token(purpose="deployment")), "the 90-day deployment token")
liveness_only(get(bearer=token(sub="mallory", user_id="mallory")), "another user's token")
liveness_only(get(bearer=token(user_id=None)), "no user_id")
liveness_only(get(bearer=token(aud="support")), "another product's audience")
liveness_only(get(bearer=token(aud=None)), "no audience")
liveness_only(get(bearer=token(iss="https://evil.example")), "another issuer")
now = int(time.time())
liveness_only(get(bearer=token(iat=now - 400, exp=now - 200)), "expired token")
liveness_only(get(bearer=token(iat=now, exp=now + 3600)), "token life over 120 s")
liveness_only(get(bearer=token(iat=now + 600, exp=now + 700)), "iat in the future")
liveness_only(get(bearer=session(sub="mallory")), "another user's session")
liveness_only(get(bearer=session(mfa_verified=False)), "a session with MFA unmet")
liveness_only(get(bearer=session(purpose="mfa-pending")), "an mfa-pending token")
liveness_only(get(local="b" * 64), "wrong local token")
liveness_only(get(local=""), "empty local token")

# -- accepted callers get the detail -------------------------------------------
detailed(get(bearer=token()), "accounts' agent-health token")
detailed(get(bearer=token(aud=["yukti", "other"])), "an audience list holding yukti")
t = token()
detailed(get(bearer=t), "a token used once")
detailed(get(bearer=t), "the same token reused (not single-use)")
detailed(get(bearer=token(iat=now - 20, exp=now + 100)), "a token minted 20 s ago")
detailed(get(bearer=session()), "the user's own session (the workspace)")
detailed(get(local=LOCAL_TOKEN), "the box's local token")
detailed(get(local=LOCAL_TOKEN + "\n"), "the local token with a trailing newline")
body = get(bearer=token()).json()
check(body["username"] == OWNER and body["foundry"]["broker"] == "alpaca"
      and body["credentials_generation"] == "gen-1",
      "the detail carries the real values")

# -- /v1/bom answers the same callers ---------------------------------------------
r = get(path="/v1/bom")
check(r.status_code == 401 and "harness" not in r.text, f"/v1/bom anonymous: 401, no versions (got {r.status_code})")
r = get(bearer=token(purpose="deployment"), path="/v1/bom")
check(r.status_code == 401, f"/v1/bom with the deployment token: 401 (got {r.status_code})")
r = get(bearer=session(), path="/v1/bom")
check(r.status_code == 200 and "harness" in r.json(), f"/v1/bom with the user's session: 200 (got {r.status_code})")
r = get(local=LOCAL_TOKEN, path="/v1/bom")
check(r.status_code == 200, f"/v1/bom with the local token: 200 (got {r.status_code})")

# -- the agent-health token unlocks nothing else -------------------------------
# Carries everything a push needs (aud, jti, req_sha256 over this body) except the purpose,
# so only the purpose check can refuse it.
_push_body = b'{"provider":"anthropic_api_key","value":"x"}'
_push_tok = token(jti="health-as-push", req_sha256=hashlib.sha256(_push_body).hexdigest())
r = client.post("/v1/credentials/update", content=_push_body,
                headers={"Content-Type": "application/json", "Authorization": "Bearer " + _push_tok})
check(r.status_code == 401, f"agent-health token refused on /v1/credentials/update (got {r.status_code})")
r = client.get("/v1/credentials/status", headers={"Authorization": "Bearer " + token()})
check(r.status_code in (401, 403), f"agent-health token refused as a session (got {r.status_code})")

# -- failure modes never raise ---------------------------------------------------
auth._jwks_client = _DownJwks()
liveness_only(get(bearer=token()), "JWKS unreachable")
detailed(get(local=LOCAL_TOKEN), "local token still works with JWKS unreachable")
auth._jwks_client = _Jwks()

saved = auth.LOCAL_HEALTH_SHA256_FILE
auth.LOCAL_HEALTH_SHA256_FILE = os.path.join(_tmp, "missing.sha256")
liveness_only(get(local=LOCAL_TOKEN), "local hash file missing")
open(os.path.join(_tmp, "empty.sha256"), "w").close()
auth.LOCAL_HEALTH_SHA256_FILE = os.path.join(_tmp, "empty.sha256")
liveness_only(get(local=""), "empty hash file and empty token")
auth.LOCAL_HEALTH_SHA256_FILE = saved

auth._AGENT_USERNAME = None
main._bootstrapped = False
r = get(bearer=token())
check(set(r.json()) == PUBLIC and r.json()["bootstrapped"] is False,
      "before bootstrap: a token cannot be judged, liveness with bootstrapped false")
auth.configure(OWNER)
main._bootstrapped = True


class _ResetJwks:
    def get_signing_key_from_jwt(self, token):
        raise ConnectionResetError("reset mid-body")  # NOT wrapped by PyJWKClient


auth._jwks_client = _ResetJwks()
liveness_only(get(bearer=token()), "JWKS body read reset (OSError) -> liveness, not 500")

_on_loop = []


class _LoopProbeJwks:
    def get_signing_key_from_jwt(self, token):
        try:
            asyncio.get_running_loop()
            _on_loop.append(True)
        except RuntimeError:
            _on_loop.append(False)
        return type("K", (), {"key": _key.public_key()})()


auth._jwks_client = _LoopProbeJwks()
detailed(get(bearer=token()), "token checked by the probing JWKS")
check(_on_loop == [False], f"the token check runs OFF the event loop (on loop: {_on_loop})")
auth._jwks_client = _Jwks()

# -- quiet on the public port ------------------------------------------------------
_records = []


class _Capture(logging.Handler):
    def emit(self, record):
        if "detail withheld" in record.getMessage():
            _records.append(record.levelno)


_h = _Capture(level=logging.DEBUG)
auth.logger.addHandler(_h)
_old_level = auth.logger.level
auth.logger.setLevel(logging.DEBUG)
_records.clear()
get(bearer="junk")
check(_records and max(_records) < logging.INFO, f"junk bearer logs below INFO (levels {_records})")
_records.clear()
get(bearer=token(sub="mallory", user_id="mallory"))
check(logging.INFO in _records, f"accounts' agent-health token for another box logs at INFO (levels {_records})")
_records.clear()
get(bearer=session(sub="mallory"))
check(_records and max(_records) < logging.INFO,
      f"another user's SESSION replayed at /health logs below INFO (levels {_records})")
_records.clear()
get()
check(not _records, "an anonymous poll logs nothing")
auth.logger.removeHandler(_h)
auth.logger.setLevel(_old_level)

# -- the two upgrade checks give the same answer for every body ------------------
_inst = open(os.path.join(HERE, "install", "install_template.sh")).read()
_a = _inst.index("""_guard_rj=$(printf '%s' "${_guard_health}" | python3 -c '""")
_a = _inst.index("'", _a + 40) + 1
_guard_py = _inst[_a:_inst.index("' 2>/dev/null || echo unknown)", _a)]
_uc = open(os.path.join(HERE, "install", "upgrade-check.sh")).read()
_b = _uc.index("python3 -c '", _uc.index("verdict=$(printf")) + len("python3 -c '")
_gate_py = _uc[_b:_uc.index("' \"${WINDOW_SECONDS}\"", _b)]


def _run(code, body, *args):
    return subprocess.run([sys.executable, "-c", code, *args], input=body, capture_output=True,
                          text=True).stdout.strip()


for body, want_upgrade in [
    ('{"status":"healthy","bootstrapped":true,"agent_version":"x","detail":false}', False),
    ('{"detail":true,"running_jobs":1,"active_proxied_apps":[],"last_chat_activity_at":0}', False),
    ('{"detail":true,"running_jobs":0,"active_proxied_apps":["env:provision"],"last_chat_activity_at":0}', False),
    ('{"detail":true,"running_jobs":0,"active_proxied_apps":[],"last_chat_activity_at":0}', True),
    ('{"running_jobs":0,"active_proxied_apps":[],"last_chat_activity_at":0}', True),   # pre-DAT-554 agent
    ('{"running_jobs":2}', False),                                                    # pre-DAT-554, busy
    ('{"status":"healthy"}', False),
    ("<html>not json</html>", False),
]:
    gate = _run(_gate_py, body, "120")
    guard = _run(_guard_py, body)
    gate_go = gate.startswith("PROCEED")
    guard_go = guard.isdigit() and int(guard) == 0
    # The guard re-checks only running_jobs (the gate already judged apps and recency),
    # so on the busy-apps body it may proceed; what must agree is "unknown" and "busy turn".
    if "env:provision" in body:
        check(not gate_go, f"gate waits on live work: {gate!r}")
        continue
    check(gate_go == want_upgrade and guard_go == want_upgrade,
          f"gate and guard agree ({'upgrade' if want_upgrade else 'wait'}) on {body[:60]}: gate={gate!r} guard={guard!r}")

# -- the switch, the token files and the unit ----------------------------------------
check("DATAFYE_AGENT_HEALTH_DETAIL" not in _inst,
      "installer neither writes nor carries a /health switch in agent.env (agent-user writable)")
check("rm -f /etc/datafye-agent/health-detail-public" in _inst,
      "--ami-cleanup deletes the recovery switch")
check("rm -f /etc/datafye-agent/health-local.token /etc/datafye-agent/health-local.sha256" in _inst,
      "--ami-cleanup deletes the local token and its hash")
check("ExecStartPre=-+/usr/local/sbin/datafye-agent-health-token" in _inst,
      "the unit makes the token as root, and a failure never blocks the start")
check('-H @<(printf \'X-Agent-Local-Token: %s\\n\' "$(<"${LOCAL_TOKEN_FILE}")")' in _uc,
      "the upgrade gate sends the token through a process substitution, never argv")

# -- the local token never waits behind JWT checks ------------------------------------
_release = threading.Event()
_entered = threading.Semaphore(0)


class _HangingJwks:
    def get_signing_key_from_jwt(self, token):
        _entered.release()
        _release.wait(20)
        raise jwt.PyJWKClientConnectionError("hung")


auth._jwks_client = _HangingJwks()
_hogs = [threading.Thread(target=lambda: get(bearer="x.y.z")) for _ in range(main._HEALTH_CHECK_MAX)]
for t_ in _hogs:
    t_.start()
for _ in range(main._HEALTH_CHECK_MAX):
    _entered.acquire(timeout=10)
_t0 = time.time()
liveness_only(get(bearer=token()), "token check with the cap full")
check(time.time() - _t0 < 2, f"cap full answers at once ({time.time() - _t0:.1f}s)")
_t0 = time.time()
detailed(get(local=LOCAL_TOKEN), "local token while every JWT check hangs")
check(time.time() - _t0 < 2, f"local token never queues behind JWT checks ({time.time() - _t0:.1f}s)")
_release.set()
for t_ in _hogs:
    t_.join(20)
check(main._health_checks_in_flight == 0, f"in-flight count returns to 0 ({main._health_checks_in_flight})")
auth._jwks_client = _Jwks()
detailed(get(bearer=token()), "token checks work again once the hung ones finish")

# -- a missing hash file warns once, then DEBUG -----------------------------------
_warns = []


class _WarnCapture(logging.Handler):
    def emit(self, record):
        if "local token could not be checked" in record.getMessage():
            _warns.append(record.levelno)


_wh = _WarnCapture(level=logging.DEBUG)
auth.logger.addHandler(_wh)
auth.logger.setLevel(logging.DEBUG)
_saved_sha = auth.LOCAL_HEALTH_SHA256_FILE
auth.LOCAL_HEALTH_SHA256_FILE = os.path.join(_tmp, "gone.sha256")
auth._local_unreadable_warned = False
for _ in range(5):
    get(local="x")
check(_warns.count(logging.WARNING) == 1 and len(_warns) == 5,
      f"missing hash file: one WARNING, then DEBUG (levels {_warns})")
auth.LOCAL_HEALTH_SHA256_FILE = _saved_sha
auth.logger.removeHandler(_wh)
auth.logger.setLevel(_old_level)

# -- the recovery switch ---------------------------------------------------------
_switch = auth.HEALTH_PUBLIC_FILE
liveness_only(get(), "switch file absent: locked down")
open(_switch, "w").close()
detailed(get(), "switch file present: everyone gets the detail (no restart needed)")
os.remove(_switch)
liveness_only(get(), "switch file removed: locked down again")

print()
print("FAILED: %d" % len(FAILED) if FAILED else "ALL PASSED")
sys.exit(1 if FAILED else 0)
