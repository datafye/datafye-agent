#!/usr/bin/env python3
"""The first message after a boot or a wake must not time out (DAT-47). Offline and deterministic.

The first /v1/chat on a cold box could die with the SDK's `Control request timeout: initialize`:
the SDK gives the CLI 60 s to answer, and a cold CLI spends that faulting in its ~200 MB binary
and waiting on MCP servers. These checks pin the three parts of the fix:

  - the SDK is given 3 minutes for initialize, through the ONE variable it reads for it, and an
    operator's own setting still wins
  - the installed SDK still reads that variable (an SDK upgrade that renamed it would silently
    put the 60 s back)
  - harness.warm_cli reads the whole binary, and never raises
  - a timeout that still happens tells the user to send again, not a transport error

    python3 tests/first_turn_warmup.py   (with the venv's Python)

Exits non-zero on any failure.
"""
import inspect
import os
import subprocess
import sys
import tempfile

_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, _ROOT)

FAILED = []


def check(ok, what):
    print(f"  {'PASS' if ok else 'FAIL'}  {what}")
    if not ok:
        FAILED.append(what)


def env_after_import(extra):
    """CLAUDE_CODE_STREAM_CLOSE_TIMEOUT as main.py leaves it, in a fresh interpreter."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("CLAUDE_CODE_STREAM_CLOSE_TIMEOUT", "DATAFYE_AGENT_INIT_TIMEOUT_MS")}
    env.update({"DATAFYE_AGENT_SKIP_STORE": "1"}, **extra)
    out = subprocess.run(
        [sys.executable, "-c",
         "import os, main; print(os.environ.get('CLAUDE_CODE_STREAM_CLOSE_TIMEOUT'))"],
        cwd=_ROOT, env=env, capture_output=True, text=True, timeout=120)
    return out.stdout.strip().splitlines()[-1] if out.stdout.strip() else f"ERR {out.stderr[-300:]}"


def main():
    print("The SDK gets 3 minutes for initialize")
    check(env_after_import({}) == "180000", "default: 180000 ms")
    check(env_after_import({"DATAFYE_AGENT_INIT_TIMEOUT_MS": "240000"}) == "240000",
          "DATAFYE_AGENT_INIT_TIMEOUT_MS overrides the default")
    check(env_after_import({"CLAUDE_CODE_STREAM_CLOSE_TIMEOUT": "90000"}) == "90000",
          "a CLAUDE_CODE_STREAM_CLOSE_TIMEOUT already set wins")
    # The SDK int()s this on every turn: a bad value must never reach it (review of SUT-291).
    for bad in ["", "3m", "180", "59999", "-1", "1e5", " "]:
        check(env_after_import({"DATAFYE_AGENT_INIT_TIMEOUT_MS": bad}) == "180000",
              f"DATAFYE_AGENT_INIT_TIMEOUT_MS={bad!r} falls back to 180000")
    check(env_after_import({"CLAUDE_CODE_STREAM_CLOSE_TIMEOUT": "3m"}) == "180000",
          "an unusable CLAUDE_CODE_STREAM_CLOSE_TIMEOUT is replaced, not passed to the SDK")
    check(env_after_import({"DATAFYE_AGENT_INIT_TIMEOUT_MS": " 240000 "}) == "240000",
          "surrounding spaces are tolerated")

    print("The installed SDK still reads that variable for initialize")
    import claude_agent_sdk._internal.client as sdk_client
    src = inspect.getsource(sdk_client)
    check("CLAUDE_CODE_STREAM_CLOSE_TIMEOUT" in src and "initialize_timeout" in src,
          f"claude_agent_sdk {getattr(__import__('claude_agent_sdk'), '__version__', '?')} "
          "derives initialize_timeout from CLAUDE_CODE_STREAM_CLOSE_TIMEOUT")

    print("warm_cli reads the whole binary and never raises")
    import harness
    with tempfile.TemporaryDirectory() as d:
        fake = os.path.join(d, "claude")
        size = 3 * harness._WARM_CHUNK_BYTES + 12345     # several chunks plus a partial one
        with open(fake, "wb") as f:
            f.write(os.urandom(1024) * (size // 1024) + b"x" * (size % 1024))
        real = harness._bundled_cli_path
        try:
            harness._bundled_cli_path = lambda: fake
            r = harness.warm_cli()
            check(r["error"] is None and r["bytes"] == size,
                  f"read all {size} bytes (got {r['bytes']}, error {r['error']})")
            check(isinstance(r["seconds"], float), "reports how long it took")

            os.remove(fake)
            r = harness.warm_cli()
            check(r["error"] is not None and r["bytes"] == 0,
                  f"a missing binary is reported, not raised ({r['error']})")

            harness._bundled_cli_path = lambda: None
            saved_path = os.environ.get("PATH", "")
            os.environ["PATH"] = d                        # no `claude` on PATH either
            try:
                r = harness.warm_cli()
            finally:
                os.environ["PATH"] = saved_path
            check(r["path"] is None and "no bundled" in (r["error"] or ""),
                  "no CLI at all is reported, not raised")
        finally:
            harness._bundled_cli_path = real

    print("A timeout that still happens tells the user what to do")
    os.environ.setdefault("DATAFYE_AGENT_SKIP_STORE", "1")
    import main as agent_main
    msg = agent_main._turn_error_message(Exception("Control request timeout: initialize"))
    check("send it again" in msg and "appear twice" in msg and "Control request" not in msg,
          f"initialize timeout is translated, and says a resend shows twice ({msg!r})")
    check("Nothing was lost" not in msg, "it does not promise nothing was lost")
    other = agent_main._turn_error_message(Exception("Control request timeout: interrupt"))
    check(other == "Control request timeout: interrupt",
          "other control timeouts keep their own text")

    print("The lifespan is still the decorated context manager")
    # Review of #84: inserting _warm_harness under the existing @asynccontextmanager moved the
    # decorator onto it, leaving lifespan a bare async generator that Starlette only tolerated.
    import inspect as _inspect
    check(hasattr(agent_main.lifespan(agent_main.app), "__aenter__"),
          "main.lifespan(app) is an async context manager")
    check(_inspect.isfunction(agent_main._warm_harness)
          and not hasattr(agent_main._warm_harness, "__wrapped__"),
          "_warm_harness is a plain, undecorated function")

    if FAILED:
        print(f"\n{len(FAILED)} check(s) FAILED")
        sys.exit(1)
    print("\nall first-turn warm-up checks passed")


if __name__ == "__main__":
    main()
