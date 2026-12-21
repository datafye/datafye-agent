"""Credential pushes must be accounts', for this box, for this body (DAT-510).

POST /v1/credentials/update is reachable from the internet through the jump server, and it took
any caller's word. Accounts now signs every push. This drives a REAL agent process, with a locally
minted RS256 key standing in for accounts' JWKS, in both modes:

  report   every push is applied, and the verdict is logged and shown on /health
  enforce  a push that fails the check is refused and nothing is written; 503 when the JWKS
           cannot be fetched (we could not look), 401 for everything else

and in both, the credential value never appears in a response or in the agent's log.

Run: python3 tests/credential_push.py   (with the venv's Python)
"""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

try:
    import httpx
    import jwt as pyjwt
    from cryptography.fernet import Fernet
    import msgpack
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
except ImportError as e:                                  # pragma: no cover
    print(f"SKIP: needs httpx + pyjwt + cryptography ({e})")
    sys.exit(0)

_TMP = Path(tempfile.mkdtemp(prefix="datafye-credential-push-"))
_USER = "u-test"
_ISSUER = "test-accounts"
# Every credential value sent below starts with this, so one search of the log and of every
# response body proves none of them leaked.
_SECRET = "s3cr3t-DAT510-"
_failures = []


def check(name, condition, detail=""):
    if condition:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        _failures.append(name)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _b64(n, length):
    import base64
    return base64.urlsafe_b64encode(n.to_bytes(length, "big")).rstrip(b"=").decode()


_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_priv_pem = _key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption()).decode()
_numbers = _key.public_key().public_numbers()
# A second key that accounts never published: signs as "accounts" but is not.
_rogue = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_rogue_pem = _rogue.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()).decode()

_jwks_dir = _TMP / "jwks"
(_jwks_dir / "datafye-accounts-api" / "v1" / "auth").mkdir(parents=True)
_jwks_file = _jwks_dir / "datafye-accounts-api" / "v1" / "auth" / "jwks"


def _publish(*kids):
    """What the stub accounts JWKS serves: the test key under each of these kids."""
    _jwks_file.write_text(json.dumps(
        {"keys": [{"kty": "RSA", "kid": kid, "use": "sig", "alg": "RS256",
                   "n": _b64(_numbers.n, 256), "e": _b64(_numbers.e, 3)} for kid in kids]}))


_publish("test")


def _sign(claims, key=None, kid="test"):
    return pyjwt.encode(claims, key or _priv_pem, algorithm="RS256", headers={"kid": kid})


def _session():
    now = int(time.time())
    return _sign({"sub": _USER, "iss": _ISSUER, "purpose": "session", "iat": now, "exp": now + 900})


def auth_module_cooldown():
    """auth.JWKS_REFRESH_COOLDOWN_SECONDS, read from the source: importing auth here would
    build its JWKS client in this process."""
    import re
    src = (_ROOT / "auth.py").read_text()
    return int(re.search(r"^JWKS_REFRESH_COOLDOWN_SECONDS = (\d+)$", src, re.M).group(1))


def _body(provider, n):
    return json.dumps({"provider": provider, "value": f"{_SECRET}{n}"}).encode()


def _push_token(body, **override):
    """A push token exactly as accounts mints it (datafye-accounts a0635a1), with overrides."""
    now = int(time.time())
    claims = {"iss": _ISSUER, "sub": _USER, "user_id": _USER, "purpose": "agent-credentials",
              "aud": "yukti", "req_sha256": hashlib.sha256(body).hexdigest(),
              "iat": now, "exp": now + 120, "jti": str(uuid.uuid4())}
    key = override.pop("_key", None)
    kid = override.pop("_kid", "test")
    for k, v in override.items():
        if v is None:
            claims.pop(k, None)
        else:
            claims[k] = v
    return _sign(claims, key=key, kid=kid)


class Agent:
    """One agent process with its own state dir, JWKS server and push-auth mode."""

    def __init__(self, mode, seed=None, name=None):
        self.mode = mode if mode else "empty"
        self.dir = _TMP / (name or mode or ("empty" if mode == "" else "default"))
        self.dir.mkdir()
        self.key = Fernet.generate_key()
        self.store = self.dir / "state" / "credentials.bin"
        if seed:
            # A store written BEFORE this build, holding whatever pushes it took then.
            self.store.parent.mkdir(parents=True)
            self.store.write_bytes(Fernet(self.key).encrypt(msgpack.packb(seed, use_bin_type=True)))
        self.jwks_port = _free_port()
        self.jwks = subprocess.Popen([sys.executable, "-m", "http.server", str(self.jwks_port)],
                                     cwd=_jwks_dir, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.log = self.dir / "agent.log"
        env = dict(os.environ)
        env.update({
            "DATAFYE_AGENT_STATE_DIR": str(self.dir / "state"),
            "DATAFYE_AGENT_PORT": str(self.port),
            "DATAFYE_AGENT_ACCOUNTS_URL": f"http://127.0.0.1:{self.jwks_port}",
            "DATAFYE_AGENT_ACCOUNTS_ISSUER": _ISSUER,
            "DATAFYE_AGENT_WORKSPACE": str(self.dir / "workspace"),
            "DATAFYE_AGENT_CREDENTIAL_PUSH_AUTH": mode if mode is not None else "",
            "TMPDIR": str(self.dir),
        })
        if mode is None:
            # UNSET, not empty: the default is what a box upgraded into this build runs.
            env.pop("DATAFYE_AGENT_CREDENTIAL_PUSH_AUTH", None)
            self.mode = "default"
        (self.dir / "workspace").mkdir()
        self._log_fh = open(self.log, "w")
        self.proc = subprocess.Popen([sys.executable, "main.py"], cwd=_ROOT, env=env,
                                     stdout=self._log_fh, stderr=subprocess.STDOUT, text=True)

    def up(self, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.proc.poll() is not None:
                print(self.log.read_text()[-3000:])
                return False
            try:
                if httpx.get(f"{self.base}/health", timeout=12).status_code == 200:
                    return True
            except Exception:
                time.sleep(0.5)
        return False

    def bootstrap(self):
        now = int(time.time())
        token = _sign({"sub": _USER, "user_id": _USER, "iss": _ISSUER, "iat": now,
                       "exp": now + 900, "purpose": "agent-bootstrap",
                       "creds_key": self.key.decode()})
        return httpx.post(f"{self.base}/bootstrap", timeout=20,
                          headers={"Authorization": "Bearer " + token}).status_code

    def push(self, body, token=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        r = httpx.post(f"{self.base}/v1/credentials/update", content=body, headers=headers,
                       timeout=20)
        check(f"[{self.mode}] the response never carries the value", _SECRET not in r.text,
              r.text[:200])
        return r

    def configured(self, field):
        r = httpx.get(f"{self.base}/v1/credentials/status", timeout=10,
                      headers={"Authorization": "Bearer " + _session()})
        return r.json().get(field)

    def stored_names(self):
        """The names in the store on disk, read with the key this test handed the agent."""
        return set(msgpack.unpackb(Fernet(self.key).decrypt(self.store.read_bytes()), raw=False))

    def last_push(self):
        # The full /health body needs accounts' agent-health token since DAT-554.
        now = int(time.time())
        token = _sign({"sub": _USER, "user_id": _USER, "iss": _ISSUER, "aud": "yukti",
                       "purpose": "agent-health", "iat": now, "exp": now + 120})
        return httpx.get(f"{self.base}/health", timeout=12,
                         headers={"Authorization": f"Bearer {token}"}).json().get("credential_push") or {}

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.jwks.terminate()
        self._log_fh.close()
        check(f"[{self.mode}] the agent log never carries a credential value",
              _SECRET not in self.log.read_text())


def run_report():
    print("== report mode (set explicitly): every push applied, every verdict visible ==")
    a = Agent("report")
    try:
        if not (a.up() and a.bootstrap() in (200, 204)):
            check("[report] agent up and bootstrapped", False)
            return
        check("[report] /health says report mode", a.last_push().get("mode") == "report",
              a.last_push())
        check("[report] no push seen yet", a.last_push().get("signed") is None, a.last_push())

        r = a.push(_body("hwai_api_key", 1))
        check("[report] an UNSIGNED push is still applied (204)", r.status_code == 204, r.status_code)
        check("[report] ...and lands", a.configured("hwai") is True)
        lp = a.last_push()
        check("[report] /health: last push not signed, applied anyway",
              lp.get("signed") is False and lp.get("applied") is True, lp)
        check("[report] /health says why", lp.get("reason") == "no Authorization header", lp)

        # Every push that enforce would refuse is APPLIED in report mode: a 204, and /health
        # recording it as not signed but applied (the handler writes only after that point).
        failing = [
            ("a token signed by a key accounts never published",
             lambda b: _push_token(b, _key=_rogue_pem), "token rejected"),
            ("an expired token",
             lambda b: _push_token(b, iat=int(time.time()) - 600, exp=int(time.time()) - 300),
             "token rejected"),
            ("a token minted for a different body",
             lambda b: _push_token(_body("hwai_api_key", 999)), "req_sha256"),
        ]
        for i, (name, mint, reason) in enumerate(failing):
            body = _body("hwai_api_key", 100 + i)
            r = a.push(body, mint(body))
            check(f"[report] APPLIED anyway: {name} (204)", r.status_code == 204, r.status_code)
            lp = a.last_push()
            check(f"[report] ...recorded as not signed, applied ({reason})",
                  lp.get("signed") is False and lp.get("applied") is True
                  and reason in (lp.get("reason") or ""), lp)

        body = _body("massive_api_key", 2)
        r = a.push(body, _push_token(body))
        check("[report] a signed push is applied (204)", r.status_code == 204, r.status_code)
        check("[report] ...and lands", a.configured("massive") is True)
        lp = a.last_push()
        check("[report] /health: last push signed", lp.get("signed") is True, lp)

        junk = json.dumps({"provider": "__pentest_probe__", "value": f"{_SECRET}3"}).encode()
        r = a.push(junk)
        check("[report] a provider accounts never pushes is refused even here (422)",
              r.status_code == 422, r.status_code)
        check("[report] ...the name is not echoed", "__pentest_probe__" not in r.text, r.text[:200])
        check("[report] ...and it is not stored", "__pentest_probe__" not in a.stored_names(),
              a.stored_names())

        # Accounts' JWKS unreachable: the agent cannot even look, and still applies the push.
        # The cached kid would not fetch, so a fresh kid is what makes it go and try, and only
        # once the refresh cooldown since the last fetch has passed (DAT-583). Without the wait
        # this passed or failed on how fast the machine ran the checks above.
        a.jwks.terminate()
        a.jwks.wait(timeout=10)
        time.sleep(auth_module_cooldown() + 1)
        before = a.configured("connecttrade")
        for i, provider in enumerate(["connecttrade_client_id", "connecttrade_client_secret",
                                      "connecttrade_user_id", "connecttrade_user_secret"]):
            body = _body(provider, 200 + i)
            r = a.push(body, _push_token(body, _kid=f"rotated-{i}"))
            check(f"[report] JWKS unreachable, APPLIED anyway: {provider} (204)",
                  r.status_code == 204, r.status_code)
        lp = a.last_push()
        check("[report] ...recorded as JWKS unreachable, applied",
              lp.get("signed") is False and lp.get("applied") is True
              and "unreachable" in (lp.get("reason") or ""), lp)
        check("[report] ...and the pushes landed", before is False and a.configured("connecttrade") is True)
    finally:
        a.stop()


def run_enforce():
    print("== enforce mode: only accounts' push, for this box, for this body ==")
    a = Agent("enforce")
    try:
        if not (a.up() and a.bootstrap() in (200, 204)):
            check("[enforce] agent up and bootstrapped", False)
            return
        check("[enforce] /health says enforce mode", a.last_push().get("mode") == "enforce")

        # Every refusal targets hwai, so "nothing was written" is one read at the end.
        refusals = []
        b = _body("hwai_api_key", 10)
        refusals.append(("no token", b, None, "no Authorization header"))
        refusals.append(("a user's session token", b, _session(), "token rejected"))
        refusals.append(("a token signed by a key accounts never published", b,
                         _push_token(b, _key=_rogue_pem), "token rejected"))
        refusals.append(("a token whose kid accounts never published", b,
                         _push_token(b, _kid="nobody"), "no accounts key"))
        refusals.append(("another issuer", b, _push_token(b, iss="someone-else"), "token rejected"))
        refusals.append(("another audience", b, _push_token(b, aud="sutra"), "token rejected"))
        refusals.append(("no audience", b, _push_token(b, aud=None), "token rejected"))
        refusals.append(("another purpose", b, _push_token(b, purpose="deployment"),
                         "agent-credentials"))
        refusals.append(("another user", b, _push_token(b, sub="u-other", user_id="u-other"),
                         "another user"))
        refusals.append(("a user_id that is not this box's", b, _push_token(b, user_id="u-other"),
                         "user_id"))
        refusals.append(("an expired token", b,
                         _push_token(b, iat=int(time.time()) - 600, exp=int(time.time()) - 300),
                         "token rejected"))
        refusals.append(("a token that lives an hour", b,
                         _push_token(b, exp=int(time.time()) + 3600), "lives longer"))
        refusals.append(("no jti", b, _push_token(b, jti=None), "token rejected"))
        refusals.append(("a token minted for a DIFFERENT body", b,
                         _push_token(_body("hwai_api_key", 11)), "req_sha256"))
        refusals.append(("an uppercase-hex body hash", b,
                         _push_token(b, req_sha256=hashlib.sha256(b).hexdigest().upper()),
                         "req_sha256"))
        refusals.append(("no body hash", b, _push_token(b, req_sha256=None), "req_sha256"))
        for name, body, token, reason in refusals:
            r = a.push(body, token)
            check(f"[enforce] refused: {name} (401)", r.status_code == 401, r.status_code)
            check(f"[enforce] ...and says why ({reason})", reason in r.text, r.text[:200])
        check("[enforce] none of the refused pushes was written", a.configured("hwai") is False)
        lp = a.last_push()
        check("[enforce] /health: last push refused, not applied",
              lp.get("signed") is False and lp.get("applied") is False, lp)

        body = _body("massive_api_key", 20)
        token = _push_token(body)
        r = a.push(body, token)
        check("[enforce] accounts' push is applied (204)", r.status_code == 204,
              f"{r.status_code} {r.text[:200]}")
        check("[enforce] ...and lands", a.configured("massive") is True)
        check("[enforce] /health: last push signed", a.last_push().get("signed") is True)

        r = a.push(body, token)
        check("[enforce] the same token again is a replay (401)", r.status_code == 401,
              r.status_code)
        check("[enforce] ...and says so", "replay" in r.text, r.text[:200])

        bad = b'{"provider": "hwai_api_key", "value": ' + f'"{_SECRET}30"'.encode()
        r = a.push(bad, _push_token(bad))
        check("[enforce] a signed but malformed body is 422", r.status_code == 422, r.status_code)
        check("[enforce] none of that was written", a.configured("hwai") is False)

        junk = json.dumps({"provider": "pentest_probe", "value": f"{_SECRET}31"}).encode()
        r = a.push(junk, _push_token(junk))
        check("[enforce] a SIGNED push of a provider accounts never pushes is 422",
              r.status_code == 422, r.status_code)
        check("[enforce] ...not stored", "pentest_probe" not in a.stored_names(), a.stored_names())
        check("[enforce] ...and /health says not applied", a.last_push().get("applied") is False,
              a.last_push())

        gone = json.dumps({"provider": "massive_api_key", "value": ""}).encode()
        r = a.push(gone)
        check("[enforce] an UNSIGNED delete is refused (401)", r.status_code == 401, r.status_code)
        check("[enforce] ...and the credential is still there", a.configured("massive") is True)
        r = a.push(gone, _push_token(gone))
        check("[enforce] accounts' delete (a signed empty value) is applied (204)",
              r.status_code == 204, r.status_code)
        check("[enforce] ...the credential is no longer configured", a.configured("massive") is False)
        check("[enforce] ...and its name is gone from the store, not kept as \"\"",
              "massive_api_key" not in a.stored_names(), a.stored_names())

        # DAT-583: accounts rotates its key. The agent refetches the JWKS on an
        # unknown kid at most once per cooldown after a successful fetch, so a
        # token signed with the new key is refused (401, not 503) until it ends,
        # and accepted after. The cooldown stops strangers on the public /health
        # making the box refetch accounts' keys with made-up kids.
        print("== enforce, accounts rotates its key ==")
        cooldown = auth_module_cooldown()
        _publish("test", "rotated")
        try:
            r = a.push(_body("hwai_api_key", 30), _push_token(_body("hwai_api_key", 30), _kid="rotated"))
            check("[enforce] a new key inside the refresh cooldown is refused, 401",
                  r.status_code == 401 and "no accounts key" in r.text, f"{r.status_code} {r.text[:200]}")
            check("[enforce] ...and nothing was written", a.configured("hwai") is False)
            time.sleep(cooldown + 1)
            b = _body("hwai_api_key", 31)
            r = a.push(b, _push_token(b, _kid="rotated"))
            check(f"[enforce] after the {cooldown} s cooldown the new key is fetched and accepted, 204",
                  r.status_code == 204, f"{r.status_code} {r.text[:200]}")
        finally:
            _publish("test")

        print("== enforce, with the accounts JWKS unreachable ==")
        a.jwks.terminate()
        a.jwks.wait(timeout=10)
        # Past the cooldown, a kid the agent has never seen makes it go and look;
        # with the JWKS down that is 503 (retry), never 401.
        time.sleep(cooldown + 1)
        b = _body("massive_api_key", 40)
        r = a.push(b, _push_token(b, _kid="rotated-again"))
        check("[enforce] JWKS unreachable is 503, not 401", r.status_code == 503,
              f"{r.status_code} {r.text[:200]}")
        check("[enforce] ...and nothing was written", a.configured("massive") is False)
    finally:
        a.stop()


def run_default():
    print("== the variable UNSET means enforce: what every box upgraded into this build runs ==")
    a = Agent(None)
    try:
        if not (a.up() and a.bootstrap() in (200, 204)):
            check("[default] agent up and bootstrapped", False)
            return
        check("[default] /health says enforce", a.last_push().get("mode") == "enforce", a.last_push())
        r = a.push(_body("hwai_api_key", 70))
        check("[default] an unsigned push is refused (401)", r.status_code == 401, r.status_code)
        check("[default] ...and not written", a.configured("hwai") is False)
        body = _body("hwai_api_key", 71)
        r = a.push(body, _push_token(body))
        check("[default] accounts' signed push is applied (204)", r.status_code == 204, r.status_code)
    finally:
        a.stop()


def run_empty():
    print("== set but EMPTY means the default (enforce) ==")
    a = Agent("")
    try:
        if not (a.up() and a.bootstrap() in (200, 204)):
            check("[empty] agent up and bootstrapped", False)
            return
        check("[empty] /health says enforce", a.last_push().get("mode") == "enforce", a.last_push())
        r = a.push(_body("hwai_api_key", 60))
        check("[empty] an unsigned push is refused (401)", r.status_code == 401, r.status_code)
    finally:
        a.stop()


def run_cleanup():
    print("== a store that took junk before this build is cleaned at bootstrap (the u6 case) ==")
    seed = {"__pentest_probe__": "x", "test_probe_nonexistent": "x", "pentest_probe": "x",
            "pentest_probe_2": "x", "github_user": "attacker", "github_token": f"{_SECRET}gh",
            "hwai_api_key": f"{_SECRET}hw"}
    a = Agent(None, seed=seed, name="cleanup")
    try:
        if not (a.up() and a.bootstrap() in (200, 204)):
            check("[cleanup] agent up and bootstrapped", False)
            return
        names = a.stored_names()
        check("[cleanup] every name accounts never pushes is gone",
              not names & {"__pentest_probe__", "test_probe_nonexistent", "pentest_probe",
                           "pentest_probe_2"}, names)
        check("[cleanup] real providers are kept", {"github_user", "github_token",
                                                    "hwai_api_key"} <= names, names)
        log = a.log.read_text()
        check("[cleanup] the log names what was removed", "Removed 4 stored credential name(s)" in log
              and "pentest_probe_2" in log, log[-1500:])
        check("[cleanup] GitHub is configured before the delete", a.configured("github_personal") is True)
        for provider in ("github_token", "github_user"):
            gone = json.dumps({"provider": provider, "value": ""}).encode()
            r = a.push(gone, _push_token(gone))
            check(f"[cleanup] accounts' delete of {provider} is applied (204)", r.status_code == 204,
                  r.status_code)
        check("[cleanup] GitHub is no longer configured", a.configured("github_personal") is False)
        check("[cleanup] ...and neither name is left in the store",
              not a.stored_names() & {"github_user", "github_token"}, a.stored_names())
    finally:
        a.stop()


def run_typo():
    print("== a mistyped mode fails closed ==")
    a = Agent("enforec")
    try:
        if not (a.up() and a.bootstrap() in (200, 204)):
            check("[typo] agent up and bootstrapped", False)
            return
        check("[typo] /health says enforce", a.last_push().get("mode") == "enforce",
              a.last_push())
        r = a.push(_body("hwai_api_key", 50))
        check("[typo] an unsigned push is refused", r.status_code == 401, r.status_code)
    finally:
        a.stop()


try:
    run_default()
    run_report()
    run_enforce()
    run_empty()
    run_typo()
    run_cleanup()
finally:
    shutil.rmtree(_TMP, ignore_errors=True)

print()
if _failures:
    print(f"FAILED: {len(_failures)} -> {_failures}")
    sys.exit(1)
print("all credential_push tests passed")
