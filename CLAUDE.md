# CLAUDE.md

This file provides guidance to Claude Code when working with this repository.

> **Tracking:** Datafye open work lives in **Linear** (GTM project, team Datafye: https://linear.app/datafye). The `gtm/datafye/TODO.md` file is retired.


## ⚠️ `Task`'s absence from `INTERNAL_TOOLS` is intent, not enforcement

The comment there is right about *why* delegation is unwanted and wrong that absence achieves
it. `allowed_tools` becomes `--allowedTools`, a *permission* allowlist, and
`permission_mode="bypassPermissions"` makes permission checks moot — a tool left out is still
callable. Proven on Sutra, which had the identical arrangement and launched six subagents 27
days after "fixing" it.

**What has actually kept this agent clean is `prompt.py`**, which tells the model there is no
Task tool. That soft mechanism has held, and hard enforcement was deliberately **not** added:
it was built on 2026-09-02 and backed out on 2026-09-03 because there is no observed failure
here to justify it. **DAT-273** carries it, gated on spawning being observed. **SUT-62**
proposes the durable inversion.

## ⚠️ `tests/sanity_e2e.py` cannot run on an Apple-silicon Mac with an x86_64 venv

It will time out on the first chat turn, and the cause is not this agent. The venv Python is
x86_64, so everything runs under Rosetta, which does not emulate AVX; the SDK's bundled Bun
CLI warns `CPU lacks AVX support, strange crashes may occur` and then its hook plumbing
crashes, the tool-permission stream closes, and the turn never returns. Production is Linux
x86-64 with real AVX and is unaffected. Rebuild the venv with arm64 Python to run it locally.

⚠️ The suite `rmtree`s its work dir in a `finally`, so **it deletes `agent.log` exactly when a
run fails**. To diagnose anything, copy the script and suppress that line first.

## ⚠️ A dead usage path is invisible — assert at the END of the block (DAT-341)

Usage attribution sits inside a `try` whose purpose is that usage tracking can never break a
turn — which also means a bug in it is **invisible**: the turn answers normally, every other
check passes, and the only symptom is a missing number. Two changes make it findable.

The catch in `main.py` is now **`logger.exception`, not `logger.warning`**. A warning says the
block failed; it does not say *which line* stopped, and the block does five separate things
after the accounts report.

`tests/sanity_e2e.py` now asserts usage arrived after the first real turn — `/history` readable,
the turn's tokens recorded, attributed to at least one model, and the **roll-up reached the
REPLY**. ⚠️ That last one is the load-bearing check, and it deliberately targets the **TAIL** of
the usage block: `set_last_message_usage` (`main.py:2320`) runs AFTER all three
`_report_usage_to_accounts` calls, so a throw anywhere between them now fails it. Asserting the
persisted totals instead proves only that the block was **ENTERED** — `add_usage` writes them on
the line BEFORE the failing call, and that is exactly the guard that stayed green in the Sutra
agent through **two** separate silent failures (a `NameError` on `_USAGE_FIELDS`, then a
`TypeError` from a revert that dropped an argument at all three call sites and left the parameter
in the signature; the latter also aborted the per-model loop, so usage was UNDER-counted rather
than merely un-reported). Nothing in `tests/` runs this path but the real-turn suite.

Checked rather than assumed, because the two agents have drifted: this fork keys usage by
**`by_model`** since DAT-319 (it was `by_stage_model`), and the predicate accepts both; and `/history` returns the raw stored messages, so
`messages[].usage` rides through.

⚠️ **Datafye is NOT affected by Sutra's `TypeError` — do not "port the fix".** Verified by AST on
`origin/main` and `origin/2.0`: the signature takes 6 parameters and all 3 call sites pass 6.
This fork never had the incomplete revert because it never had the per-activity apportionment
that revert was undoing. What travels between the agents here is the *defence*, not a code fix.

⚠️ **Not executed end to end.** `sanity_e2e` spends real money on several Opus turns and was not
run on `girish/dat-341-usage-failures-invisible` (PR #59, open, not merged). The three predicates
were proven offline against a healthy history and against both failure shapes.

## Project Overview

Datafye Agent is a dedicated per-user AI backend for algorithmic trading project development. It wraps the Claude Agent SDK in a FastAPI service, giving each user an interactive agent session with access to Datafye documentation, the Datafye CLI, and file system tools for building Python-based algos.

## Technology Stack

- Python 3.13+
- FastAPI + Uvicorn (HTTP/SSE)
- Claude Agent SDK (Anthropic)
- Pydantic (request/response models)

## Project Structure

```
datafye-agent/
├── main.py          # FastAPI app, endpoints, SSE streaming, session management
├── activity.py      # Per-call activity classification + labels pushed to the metering gateway (DAT-319)
├── prompt.py        # System prompt builder (assembled from runtime context, incl. memory + skills blocks)
├── auth.py          # JWT validation against accounts' JWKS (with clock-skew leeway)
├── credentials.py   # Encrypted on-disk credentials store
├── broker.py        # ConnectTrade broker integration
├── cloud_deployments.py # DAT-305: deploy the project's environment to Datafye's cloud through accounts, with the user's own session
├── conversations.py # Per-user project store — one FOLDER per project (meta.json + CLAUDE.md + PROJECT.md + memory/ + .claude/skills/)
├── memory.py        # Cross-session memory: global store + the memory-protocol block injected into the prompt
├── project_archive.py # DAT-293 export/import: one project, or the user's cross-project memory, as a versioned zip. Mostly REFUSALS — an archive is untrusted input
├── skills.py        # Skill plugin wiring (system + user-global plugins) and GET /v1/skills listing
├── warmth.py        # Warm signal: is real work in flight (feeds /health active_proxied_apps)
├── foundry.py       # Derived environment readiness (intent + observation + in-flight) behind /health's `foundry` block
├── harness.py       # Which Claude Code CLI actually runs a turn (DAT-215): the `harness` block on /v1/bom
├── paths.py         # Single agent state-root (DATAFYE_AGENT_STATE_DIR) all per-user state derives from
├── plugins/datafye/ # System (predefined) skills, installer-managed/read-only — ship with the app clone
├── tests/sanity_e2e.py  # Manual end-to-end sanity suite (real agent + real model calls; not CI)
├── tests/activity_labelling.py  # Offline checks over activity.py's batching, retries and discards
├── tests/gateway_attribution.py # Offline: every model call a turn makes carries its project + session to the gateway
├── tests/activity_classifier.py # The classifier against a real model (a cent a run)
├── tests/usage_by_model.py      # Per-model usage, and old stage-keyed records keep their numbers
├── tests/test_prompt_audit.py  # Dependency-free prompt audit; renders the REAL prompt and pins every claim that has been wrong
├── tests/project_archive.py    # 84 unit checks over export/import — most of them the attacks the module must refuse
├── tests/project_archive_api.py # The same four routes against a REAL agent process (auth, ceilings, round-trip)
├── tests/first_turn_warmup.py  # DAT-47: the initialize timeout, the harness warm-up, the retry message
├── tests/credential_push.py    # DAT-510: signed credential pushes, report/enforce modes, against a REAL agent process
├── tests/session_purpose.py    # DAT-511: only a session token passes require_self_jwt, every other purpose refused
├── tests/health_detail.py      # DAT-554: anonymous /health is liveness only; the detail and /v1/bom need accounts' agent-health token, the session or the local token
├── requirements.txt # Python dependencies (incl. pyyaml for deployment-descriptor parsing)
├── Dockerfile       # Legacy (agent now runs natively, Docker used for Datafye env containers)
├── install/
│   ├── install_template.sh   # Installer/upgrader template (--mode hosted|standalone, --ami-cleanup)
│   ├── first-boot.sh         # Marketplace/standalone first-boot script (reads EC2 user data, runs installer)
│   ├── foundry-boot.sh       # Foundry boot reconciler, all modes (datafye-foundry-boot.service)
│   ├── upgrade-check.sh      # Auto-upgrade cron script
│   └── publish_installer.sh  # Publishes versioned installer to downloads server
├── CLAUDE.md        # This file
└── PROJECT.md       # Detailed project documentation
```

## Running Locally

```bash
# Install dependencies
pip install -r requirements.txt

# Path environment variables
export DATAFYE_AGENT_DOCS_DIR="/path/to/datafye-docs"
export DATAFYE_AGENT_CLI_PATH="/path/to/datafye"
export DATAFYE_AGENT_WORKSPACE="/path/to/workspace"
export DATAFYE_AGENT_SAMPLES_DIR="/path/to/datafye-samples"
# Optional: relocate ALL writable state (credentials, projects, user skills,
# user memory) under one root — handy to keep local runs out of ~/.datafye
export DATAFYE_AGENT_STATE_DIR="/path/to/scratch/agent-state"

# Local-dev credential seed (production delivers these as credentials).
# These are folded into the encrypted credentials store the first time it
# is created — see _credential_env_seed() in main.py.
export DATAFYE_AGENT_ANTHROPIC_API_KEY="sk-ant-..."
export DATAFYE_AGENT_MASSIVE_API_KEY="..."
export DATAFYE_AGENT_CONNECTTRADE_CLIENT_ID="..."
# ... etc

# Run
python main.py
```

Service starts on port 18780 by default (`DATAFYE_AGENT_PORT`).

The agent boots into an **awaiting-bootstrap** holding state — only `GET /health`
and `POST /bootstrap` respond; every user-facing endpoint returns HTTP 503. The
accounts service drives it out of that state by pushing an accounts-signed
bootstrap JWT (see [API Endpoints](#api-endpoints) below). For local testing you
mint a bootstrap token yourself and `POST /bootstrap` it.

## Deployment

The agent runs **natively** on the host (not in a Docker container). Docker is installed on the instance for Datafye environment containers that the agent manages via the CLI.

### Two Deployment Modes

| Mode | Use Case | What's on the Instance |
|------|----------|----------------------|
| `hosted` | Rumi cloud sandbox (managed by accounts service) | Agent, CLI, docs, samples pre-installed. No nginx/SSL (jump server proxies). Identity, credentials and the Anthropic key are delivered by the accounts service over HTTP (`POST /bootstrap`) — nothing user-specific is baked into the AMI. |
| `standalone` | AWS Marketplace / DIY | First-boot script only. Downloads and installs everything on first boot from user data. Includes nginx + SSL. The Anthropic key arrives via the accounts credentials channel (no longer baked into EC2 user data or passed with `--anthropic-key`). |

### Installer

The version is baked into `install.sh` by `publish_installer.sh` — no `--version` flag needed.

```bash
# Hosted mode (Rumi cloud sandbox)
sudo ./install.sh --mode hosted

# Standalone mode (marketplace)
sudo ./install.sh --mode standalone --dns agent.mycompany.com
# (No --anthropic-key flag: the Anthropic key arrives from accounts over the
#  credentials channel for both hosted and standalone. The installer always
#  starts the agent; it boots awaiting-bootstrap.)

# Upgrades happen automatically via the auto-upgrade cron (preserves config, mode, credentials)
```

### Auto-upgrade never restarts mid-turn (`7447964`)

The auto-upgrade cron runs **every minute under `flock -n`** (a tick is a no-op while a prior check or an in-flight install still holds the lock), replacing the old blind `*/5 * * * *`. `upgrade-check.sh` **idle-gates** before it downloads/runs `install.sh`: it proceeds only when the agent's own `/health` reports `running_jobs==0` AND `active_proxied_apps==[]` AND `now - last_chat_activity_at >= DATAFYE_UPGRADE_INACTIVITY_WINDOW` (default 120s); otherwise it logs "deferred" and retries next tick. It adds a download **jitter** (`DATAFYE_UPGRADE_JITTER_SECONDS`, default 60 — `downloads.n5corp.com` is a single origin/no CDN), and the **top of `install.sh` does a last-moment `running_jobs` re-check that aborts the upgrade** if a turn started in the meantime — armed ONLY on the auto-upgrade path via the env flag `DATAFYE_AUTO_UPGRADE=1` (set when upgrade-check pipes `curl install.sh | DATAFYE_AUTO_UPGRADE=1 bash`), so fresh/manual installs are never blocked. Net: the agent never restarts mid-turn (which would drop the in-flight resumable-turn buffer). Unreachable `/health` → proceed (nothing to protect), **now with a back-off; see DAT-225 below, where that rule read the script's own damage as permission to keep going**. Caveat: one transitional blind upgrade per box before it's gated; takes effect on the next publish + re-bake/auto-upgrade.

⚠️ **The idle gate learns "is work in flight?" only from `/health`, which is UNFILED and still open.** An unreachable agent therefore means *proceed*, even while `foundry-boot.sh` holds a provision that has nothing to do with the agent process. The right source is the **DAT-183 marker on disk** (`~/.datafye/run/cli-*.json`), which needs no agent at all to answer, and which `warmth.py` already reads for exactly this question.

### An upgrade must be able to put the box back (DAT-225)

An upgrade to 2.0.39 **wedged a box for as long as anyone watched**: the agent went
down at installer step 4 and never came back, and the once-a-minute cron repeated the
identical failure forever. Three faults, each harmless alone:

1. **`cp -a` in the AMI-bake path preserves ownership.** `/opt/datafye/agent/app`
   inherited whoever owned the BUILD checkout, so every later upgrade ran `git` there
   as root and git refused with *"detected dubious ownership"*. Fixed by
   `chown -R root:root` after the copy (root ownership is what makes the tree
   read-only to the agent, so it is what the tree should have had anyway) plus
   `-c safe.directory` on the `git` calls in `clone_or_update_repo`, **scoped per
   call rather than written globally** so the exemption cannot outlive the command
   or widen to a repo we did not put there.
2. **The installer stops the agent at step 4 and starts it at step 11**, with `set -e`
   and nothing in between to put it back, so ANY failure in the whole install left the
   box down. There is now a **trap** that restarts the previous agent on a non-zero
   exit, cleared just before the deliberate start so the normal path is untouched (the
   old code is still on disk when an install dies partway, so starting it restores a
   working agent). ⚠️ **Never take a service down at a point from which the script
   cannot guarantee it comes back.**
3. **`upgrade-check.sh` read an unreachable `/health` as "nothing to protect, proceed"**,
   correct in isolation, and exactly wrong when the thing that made `/health`
   unreachable was this script. Failures now back off **1, 5, 15, 30, 60 minutes** and
   log why. It never gives up entirely: a fix published upstream must still reach a
   wedged box unattended.

⚠️ **A fix for something that breaks upgrades cannot arrive by upgrade.** Boxes already
carrying the bad ownership need a re-bake or a manual `chown`; the same shape as the
`--pin` bug above.

### The prompt drifts, and only an audit finds it (2026-08-10)

A full read-through of the rendered prompt against current code found **five wrong
claims**, none of which any test or review had caught. They matter more than
ordinary stale docs: the prompt is the model's only account of its own world, so a
wrong line there becomes wrong behaviour.

| Claim | Reality |
|---|---|
| `curl …local-foundry-dev-api-**rest**.datafye.local:7776/openapi` | That host does not exist. **The exact mis-guess DAT-209 was filed about** — sitting in the same prompt that now warns against it |
| Readiness "is recorded by whatever last changed the environment" | DAT-198 made readiness **derived**; DAT-199's boot service writes nothing. This described the design that was built and *reverted* |
| Datasets are "SIP, Crypto, Palpha, HWAI, Synthetic" | Palpha is not provisionable (DAT-155, open) and appears nowhere in the deploy engine. The `dataset add` line two lines below already said SIP/Crypto/Synthetic — the prompt contradicted itself |
| "Algo code is stored in GitHub repos" | GitHub is optional credentials most users do not have. Stated unconditionally |
| "PLAIN ASCII PUNCTUATION ONLY … no em dashes" | The prompt used **52 em dashes**. Models imitate the register of their instructions, and non-ASCII breaks the accounts store |

⚠️ **Four of these were found earlier the same day purely as side effects** of other
work (the `status` verdict list, "the timeout WILL kill it", "no tool to read a
background process's output", the crypto gotchas). Accidental discovery at that rate
is the signal that a deliberate audit is overdue — **the prompt needs re-reading in
full whenever a batch of tickets lands**, because each ticket changes the world the
prompt describes without touching the prompt.

`tests/test_prompt_audit.py` pins every one of these in **14 checks**, including a
blanket non-ASCII check and (since DAT-222) the intent classifier's own prompt (that
file is for prompts that have **been wrong**, and the classifier now qualifies), so they
cannot come back quietly. Run it with `python3 tests/test_prompt_audit.py`
— no pytest, no dependencies, because a test that is awkward to run does not get run.
It renders the REAL prompt through `build_system_prompt` rather than grepping the
source: the quant stack, the bash ceiling and the app preview base are all composed at
build time, so a source-level check would pass while the rendered prompt was wrong.

⚠️ **That file did not exist for a day after this paragraph first claimed it did**
(written 2026-08-11; the claim was made 2026-08-10). The checks were written as a
throwaway script during the audit, run, and then documented as though they had been
committed. So the whole day's findings sat unguarded behind a sentence saying they were
pinned — **strictly worse than saying nothing**, because it stops anyone looking. Two
things follow. **A safeguard is not real until it is committed and runs from a clean
checkout**; "I ran the checks" and "the checks exist" are different claims, and only the
second is worth writing down. And when it was finally written, it immediately failed
twice — the prompt still carried 9 `⚠️` and 3 `→` after the em-dash sweep, and the port
band still contained platform-occupied ports. Both had been "already handled".

⚠️ **Every check must be proven to FAIL on the bug it guards.** Each one is run against
the real historical defect reintroduced (wrong hostname, the reverted readiness wording,
an em dash, a renamed marker field). This repo has already shipped a test suite whose
assertions silently never matched and passed vacuously; a green suite is evidence of
nothing until you have watched it go red.

**A second pass checked the prompt against the docs ON DISK**, which is a different
surface: the prompt tells the model to trust those docs, so a contradiction there is
as damaging as a wrong prompt line. What held up: the REST-reference-is-stubs claim
(76 pure embed pages), crypto having no quotes, every CLI command named, and the
hostnames — which match the docs exactly, and where `-api-rest` appears in **none** of
183 occurrences. Cross-checking the docs would have caught that bug outright.

Two real problems came out of it, and the prompt now handles both:

- ⚠️ **The docs are written for a self-hosted reader who provisions their own
  environment** — the environment guides open with `foundry local provision`, which is
  precisely what a sandbox user must not do. Telling the model "ALWAYS check the docs"
  was pointing it at guidance that contradicts its situation. It is now told to take
  descriptors, schemas, syntax and concepts from the docs, and **environment lifecycle
  from the prompt**.
- ⚠️ **The docs trail the platform**: `foundry local status` is absent entirely, and so
  are DAT-200's `IN PROGRESS` / `PARTIAL` verdicts. The model is now told that **doc
  silence is not evidence of absence** for recently-shipped things — check `--help` or
  `/openapi` before declaring something unsupported. Filed as **DAT-216**.

### MCP DOWN gets one `start`, never a loop (deploy engine 2.0.68)

`datafye foundry local status` gained a verdict in datafye-deploy (engine 2.0.68): **MCP DOWN**, meaning
the REST API and every dataset service answer but the Datafye MCP server does not. It is deliberately
NOT folded into PARTIAL. The prompt sends STOPPED, PARTIAL and DEGRADED to `start`, and `start` cannot
fix an MCP image that cannot be pulled, so treating it as PARTIAL would loop the model on `start`. The
prompt (and `fleet_memory/diagnosing-the-environment.md`) says: `start` ONCE; if still MCP DOWN, tell the
user the MCP tools are unavailable, use the REST API with curl, and never retry or rebuild.
`tests/test_prompt_audit.py` pins it, including that MCP DOWN is not on the `start` line (the check fails
without the prompt change). `foundry.py` reads the API, not the verdict text, and `foundry-boot.sh` reads
only the `Provisioned:` and `API:` lines, so neither is affected.

### Projects, not strategies

The entity is a **project** everywhere now. Accounts mints project ids, the SPA
shows projects, and the user thinks in projects — "strategy" was only ever the
agent's private word for the same thing, and the scope had outgrown it: a project
can be a dashboard, a piece of research or a tool, not just a trading strategy.

On disk: `<state>/projects/<id>/`. In code: `project_dir`, `projects_base`,
`project_cwd`, `DATAFYE_AGENT_PROJECTS_DIR`. In the prompt and memory protocol:
PROJECT memory, per-project skills.

⚠️ **No back-compat, by decision (Girish, 2026-08-10): assume a fresh provision.**
There is no migration from `strategies/`, no fallback for the old env vars, and
the older `conversations/<id>.json` migration was deleted with them. **An upgraded
box carrying `strategies/` would come up with no projects at all** — its data is
still on disk, but nothing reads that path any more. Boxes carrying real project
data must be **reprovisioned, not upgraded**, or have the directory renamed by hand
first. Nothing outside this repo referenced the path or the env var (checked across
accounts, Yukti, the CLI and the installer), so the blast radius is the agent alone.

⚠️ **`conversation_id` STAYS — settled, not deferred** (Girish, 2026-08-10). It is the
accounts-minted id threaded through `/v1/chat` and the legacy `/v1/conversations`
endpoints, so it is an API name rather than the vocabulary this rename was about.
Do not "finish the job" by renaming it later: the inconsistency is deliberate, and
the churn would reach the wire format for no gain. The `GET /v1/skills` tier value
did move (`user-strategy` → `user-project`), which was safe because nothing
consumes it.

### Showing the user an app the model built (DAT-202)

Sutra's refine-preview mechanism, reused rather than reinvented: a **reserved port
band** the jump server routes straight through, so there is no per-app route to
register, nothing to allocate centrally and nothing to leak.

- **`https://<username>.app.datafye.io:<port>`**, port from
  `DATAFYE_AGENT_APP_PORT_RANGE` (**`10010-10019`**, moved off `8080-8089` by
  DAT-220, see below). Host is `DATAFYE_AGENT_APP_PREVIEW_HOST`; the base is
  composed **per turn** in `main.py` because it needs the bootstrapped username.
- **`.datafye-app-<port>.json`** in the project folder,
  `{"name": …, "port": …, "pid": …}`, is what makes the app a warm signal.
  `warmth.running_apps()` globs `APP_MARKER_GLOB` (`.datafye-app*.json`) and reports
  each as **`compute:<name>`**, finally filling the label space DAT-184 reserved.

**⚠️ ONE MARKER PER APP, not one per project (DAT-221).** The marker used to be a
single `.datafye-app.json`, so a project could keep only one app's worth of the box
awake: a user with two dashboards had one invisible to the warm signal, and stopping
the tracked one let the idle monitor dorm the box while the other was still serving a
page they had open. **The band holds ten ports precisely so several apps can run at
once, so a one-per-project marker contradicted the reason the band exists.**

- **A file per app, deliberately, rather than a list inside one file.** Starting an
  app writes one file and stopping it deletes one file, so two apps never
  read-modify-write anything shared and neither can lose the other's entry. The
  self-healing property stays *per app*: a stale marker whose port is dead is ignored
  on its own, without taking a live sibling with it.
- **The glob also matches the legacy single `.datafye-app.json`, on purpose.** An agent
  upgrade while an app is running would otherwise orphan that app's marker and let the
  box go cold with the user's page open, the exact failure this fixes, caused by the
  fix. Entries are **deduped by port**, so a leftover legacy marker naming the same
  port as its successor cannot report one dashboard twice.
- ⚠️ **Found only because the model noticed.** It flagged that the keep-awake mechanism
  tracks one app at a time, repointed the marker to the survivor by hand, and wrote a
  note in the project's `CLAUDE.md` to remember the untracked port. **It used project
  memory as a substitute for a mechanism that did not exist.** Behaviour that depends
  on the model spotting an infrastructure gap is not a guarantee, and it paid tokens
  for the workaround on every turn.

**⚠️ The app server is the ONE carve-out from the no-background rule (DAT-219).** The
prompt told the model to serve an app that outlives the turn while DAT-185 forbade
backgrounding "not for anything else", so there was **no legal way to start it**, and
every piece around the app (band, marker, warm signal, jump-server route) had been
built around a hole where the app itself should be. The exception is narrow and follows
from what the ban is *for*: all three of its reasons (you cannot await it, kill it, or
see it finish) are supervision problems, and none holds for a server. Orphaning is the
required behaviour, finishing is failure, and liveness is the listening port `warmth.py`
already probes. The rule the model is given: **if it produces a result, run it in the
foreground; if it answers on a port, detach it.**

The prompt prescribes the exact shape:

```
setsid nohup <command> > app.log 2>&1 < /dev/null &
sleep 2
ss -ltnp | grep :<port>
```

- **That `ss` line is not a formality.** It proves the app is really listening, confirms
  it bound `0.0.0.0` rather than loopback, and yields the **pid** (`$!` is unreliable
  because `setsid` forks).
- **The pid in the marker is ADVISORY ONLY.** It exists so a later turn can stop the app
  cleanly instead of guessing with `pkill -f`. `warmth.running_apps()` carries it and
  **never lets it influence liveness**: a recycled pid would pin a box awake for an
  unrelated process, and a live pid whose port is dead is a crashed app that must not
  report warm. **The port remains the sole liveness test.**
- **The model picks a FREE port first** (`ss -ltn` before it binds, DAT-220 AC). Without
  that its own second app collides with its first, and the recovery is a failed start,
  the same experience the band move was meant to end, with the model as the cause rather
  than the platform. The check deliberately does not grep for the band's digits: a
  hardcoded `':1001[0-9]'` would silently stop matching the day the band moves again,
  and `APP_PORT_RANGE` is the single place the band is written down.

⚠️ **A marker is a claim; a listening port is the fact.** Only markers whose port
actually answers are reported, so a crashed app or an abandoned marker stops
keeping the box awake by itself. That self-healing is why this is a probe and not
a registry — nothing has to be reliably cleaned up.

⚠️ **Probe BOTH loopback and the private IP** — this is the RUMI-369 lesson, not
belt-and-braces. An app bound only to the private interface is reachable through
the jump server and is a real running app, but a loopback-only check calls it dead
and the box gets stopped while the user is looking at it.

⚠️ **The URL is NOT authenticated, and that is the decision, not an oversight**
(Girish, 2026-08-10): auth is driven by the user and baked into the app the model
builds. The prompt therefore tells the model plainly that anyone with the URL can
open it, that protection must go *inside* the app if the content warrants it, and
to say what it did and did not protect. Sutra's band has the same posture today.

⚠️ **Self-hosted agents get no URL.** With no jump server there is no external
route, so an empty preview host makes the prompt describe the app as local-only
rather than handing the user a link that cannot resolve.

⚠️ **The band moved 8080-8089 → 10010-10019 (DAT-220), and the jump server must move
with it.** `rumi-solace` publishes **8080** and `rumi-influxdb` publishes **8086** on
every box, empty foundry or not, so the band's first port (the one anything picks by
default) could never bind. The band came from Sutra, where it is correct because no
Datafye platform runs underneath it: **reusing the mechanism was right; reusing the
numbers carried an assumption that did not survive the move.** The platform sprawls
across 8000/8001/8008/8080/8086/8443/8883, so the fix leaves the neighbourhood entirely
rather than shuffling within it. **Not 10000**, because that is Webmin's conventional
default, and putting our first port where something else conventionally lives is the
exact mistake being fixed. A fully provisioned box publishes nothing in 1001x (its REST
services are in the 7xxx range).

⚠️ **The jump-server half is NOT in this repo and is not done.** nginx must route
`<username>.app.datafye.io:10010-10019` → `<username>.rumi.local:<port>` and the
jump SG must allow the band. Note both `datafye-accounts` and `nvx-accounts` pass
`proxyInfo = null` at launch, so neither wires a band today — this is a bastion
config change, not an accounts code change.

### Node is installed, project-local by default (DAT-201)

Node **v24.19.0 LTS ("Krypton")** plus npm and npx, from the official tarball into
`/opt/node-v<ver>-linux-<arch>`, symlinked into `/usr/local/bin`. Same idiom as
Maven above, and **pinned** — a runtime that silently differs per box is a class of
bug already paid for (DAT-215). Both `x64` and `arm64` are handled; an unknown
architecture warns and skips rather than aborting the install.

The lifecycle tracks had been promising this all along (`dashboard`/`app`/`tool` →
Explore → Design → Build → Ship) with nothing to build with. The concrete failure was
smaller: the model reached for a bundled skill's palette validator, reported *"No Node
in this sandbox"*, and proceeded on documented values instead of checking its work.

**Dependencies are project-local**, mirroring the per-project `.venv`. `npm install`
inside a project folder writes that project's `node_modules`; nothing is shared and no
project can disturb another.

⚠️ **The trap is `npm install -g`**, whose default prefix is the Node tree in `/opt` —
root-owned, exactly like the agent's own venv and for the same deliberate reason. The
installer sets `prefix=/home/datafye/.npm-global` in **`~datafye/.npmrc`** (npm reads it
whatever the shell is; `/etc/profile.d` would not, since a model's Bash command is not a
login shell) and pre-creates `~datafye/.npm` — because if anything ever runs npm as
root, the resulting root-owned cache breaks every later install.

⚠️ **`main.py` adds `~/.npm-global/bin` to `PATH`.** The profile script reaches an
operator's login shell but not the model, so without this a tool the model just
installed globally would not be runnable by its next command.

**Disk (DAT-178).** The runtime is **209 MB extracted** (30 MB compressed) — comparable
to the whole 292 MB quant stack, one time. The part that grows is per-project
`node_modules`, which multiplies by project count and can be 100 MB+ each for a
framework app. On a single root volume that is the number to watch, and it is a fresh
argument for DAT-178 rather than something this ticket solves.

**No framework baseline is pre-installed**, deliberately: pre-warming a stack would
presume one (React? Vue? none?) on evidence that only ever showed a need to *run a JS
file*, and it multiplies the disk above. The prompt therefore tells the model plainly
that a first `npm install` hits the network, and points it at plain HTML or matplotlib
when those suffice.

### systemd's PATH is not a login PATH, and `ss` lived in `/usr/sbin`

`_EXTRA_BIN_DIRS` in `main.py` is now `[~/.npm-global/bin, /usr/sbin, /sbin]`, prepended
to the process `PATH` the model's Bash tool inherits.

The model's **first command of its first app** was `ss -ltn`, exactly as `prompt.py`
tells it to run. It failed. systemd hands a service a minimal `PATH` with no `/usr/sbin`
in it, and `ss` is what the prompt calls for **twice per app**, once to pick a free port
and once to verify the bind.

⚠️ **It recovered every time, which is why this would never have surfaced.** The next
command fell back to `/usr/sbin/ss` and the app came up fine, so the whole cost was a
wasted round trip on every app for the life of the product: tokens and latency and
nothing else. **Only visible by reading a transcript, never by a check**, because
nothing fails.

**Fixed on `PATH`, not by hardcoding `/usr/sbin/ss` into the prompt.** The path is a
property of the box, not of the instruction, and the next sbin tool the model reaches for
would hit the same wall. Adding sbin to a non-root `PATH` is safe: the binaries are
world-executable and simply do less without privileges (`ss -p` shows this user's own
pids, which is all it needs).

### The quant stack has one source of truth (DAT-210)

`install/quant-stack.txt` lists the packages installed into the **system**
interpreter for project code. The installer installs exactly those, and `prompt.py`
reads **the same file** to tell the model what it already has. Adding a line there
is the whole change.

The drift it prevents is asymmetric, which is why they share a file rather than
being kept in step by hand: telling the model a package is present when it is not
costs a failed import and a retry, while telling it a package is absent when it is
present costs a pointless install on every project. `requests` was the second case
made real — the model's first act in a data project was `pip install requests`, per
project, on a box that may sit behind a proxy.

**Added:** `requests` (+4 MB — every REST call to our own API needs an HTTP client)
and `tabulate` (+0 MB — `DataFrame.to_markdown()` raises without it, and this agent
presents findings as markdown tables).

⚠️ **Deliberately absent, and the prompt says so** rather than leaving the model to
find out: `pyarrow` (+132 MB, ~45% again on top of the 292 MB baseline, for a
storage-format convenience when CSV works) and `statsmodels` (+55 MB, speculative —
no evidence it was reached for, and `scipy.stats` covers the common tests). Both are
one `pip install` away inside a project venv, which is what that venv is for. The
measured costs are recorded in the file so a future addition can be argued with
numbers rather than taste — the list is inherited by every project and paid for in
image size on a single root volume (DAT-178).

⚠️ **The fallback deliberately UNDERSTATES.** If the file cannot be read, `prompt.py`
names only the original four. Understating makes the model check, which is
recoverable; overstating makes it assume, which is not.

**Existing boxes need no venv rebuild** — project venvs are built with
`--system-site-packages`, so a re-run installer adds the packages to the system
interpreter and every existing project inherits them immediately.

### Fleet memory is seeded, and a wrong rule is harder to write (DAT-209)

Diagnosing a broken environment, an agent concluded *"the SIP container logs are
completely empty, which means the apps never actually launched"* — which is false,
because Rumi services log to files **inside** the container. It acted on that, and
**wrote it into its own memory** as a durable lesson. It self-corrected two turns
later only because a later check happened to contradict it.

We already knew the fact. It was in a human-facing note the model could not read.

Three changes:

- **The bank is seeded** — `fleet_memory/diagnosing-the-environment.md` carries the
  traps: an empty `docker logs` proves nothing, containers "Up" are *machines*
  running `sshd` and can hold no applications at all, the only settling check is a
  real data call, `status`'s verdicts, where the failure reports already are, and
  `journalctl` needing sudo. This is the content DAT-176's empty scaffold existed
  for.
- **The prompt names the hostnames** rather than leaving them to be guessed — the
  model had probed three candidates before finding `local-foundry-dev-api…`. The
  `/etc/hosts` block the CLI writes is the authority; both `foundry` and `trading`
  forms are listed, with the `-api-rest` mis-guess called out by name.
- **The memory protocol distinguishes an observation from a rule.** An observation
  about this user's setup is cheap to record and cheap to be wrong about. A general
  rule about platform behaviour is expensive to be wrong about, because it gets
  applied confidently without re-checking — so it may not be written from a single
  observation or an inference, must say how it was verified, and loses to fleet
  memory on conflict.

**Rule: a platform workaround belongs in fleet memory, not the prompt** (Girish,
2026-08-10). The prompt is paid on every turn; a workaround only matters when the
model is doing the thing it applies to. `platform-gotchas.md` now holds the crypto
symbol form, crypto having no quotes, one-dataset-at-a-time, the tick-fetch OOM, and
the `numDays`/replace/unadjusted fetch semantics. The prompt keeps a short trigger
("before you touch a dataset or plan a fetch, read it") because these fail *silently
or expensively* — an unread warning about an OOM that writes zero data is worse than
a slightly longer prompt.

⚠️ **Re-verify before moving anything, and expect some of it to be wrong.** The
DAT-176 candidate list was written weeks ago and this week's tickets had moved under
it. What the check found:
- **Bare crypto symbols** — refined, not copied. Every crypto data endpoint now
  normalises inbound symbols (DAT-32), so REST tolerates `X:BTCUSD`; the descriptor
  does not, because history builds `"X:" + symbol` with no strip.
- **Crypto trades-only** — true but reframed. DAT-107 did **not** make quotes work
  (the provider has none); it made the API say so with a clear error instead of
  returning empty. Reading the ticket title alone would have deleted a true warning.
- **One dataset at a time** — still true. DAT-101 is *Done* but shipped only the
  prompt workaround; the platform fix is deferred. A Done ticket is not a fixed bug.
- **>1.3 GB tick OOM** — still true, `-Xmx2g` is still hardcoded.
- **"Run the CLI as `datafye`"** — dropped: the agent already runs as `datafye`, so
  it is an operator fact, not a model one.
- ⚠️ **"On DEGRADED, deprovision and rebuild"** — dropped as **actively wrong**.
  DAT-197 made `start` converge, and the prompt teaches converge-first; adding this
  would have reintroduced the rebuild-happy behaviour that destroys deployed data. A
  test now asserts it cannot come back.

⚠️ **The fleet index is paid on EVERY turn**, so the bank stays bounded: a few topic
files rewritten as they accumulate, never one file per lesson. Seeding it moved the
always-on memory block from ~300 to ~740 tokens; a test pins it under 1000. Bodies
are still read on demand — only the index is always-on.

⚠️ **An unseeded bank is a valid state and renders as nothing.** `build_memory_context`
treats an index carrying only its header as empty and omits the whole scope, so the
bank activates only once `MEMORY.md` has at least one `- ` line. A topic file added
without its index line is invisible.

### One oversized tool result must not destroy the turn (DAT-204)

The SDK frames the CLI's NDJSON stdout and refuses any single message larger than
`max_buffer_size`, **default 1 MB**. It raises out of the *read loop*, so it does not
fail the tool call — it ends the whole turn. A user lost a 37-minute analysis to it
because the model read back a chart it had just drawn, which is a reasonable thing to
do and had already caught two real layout bugs.

Three changes, because no one of them is sufficient:

- **`MAX_BUFFER_SIZE` = 16 MB** (`DATAFYE_AGENT_MAX_BUFFER_SIZE`), passed as
  `max_buffer_size`. Far above any legitimate result, still finite — an unbounded cap
  would trade a lost turn for a lost process.
- **`guard_oversized_read`**, a `PreToolUse` hook on `Read`, refuses a file at or above
  **half** the buffer before it is read, and tells the model what to do instead
  (`head -c`, `grep`, summarise in Python, check an image's dimensions rather than
  reading it). Half, because the framer bounds the *encoded* message: JSON escaping
  plus the envelope exceeds the file on disk, and base64 for an image adds a third
  again. ⚠️ **FAIL-OPEN by construction** — it runs before every `Read`, and a guard
  that broke reading would be worse than the bug; anything unexpected allows the read.
- **`_turn_error_message`** translates the overflow for the user. The raw text names
  our transport and reads like data corruption, which sends people to the wrong place.

⚠️ **Raising the buffer is necessary and not sufficient**, which is the point of the
guard. Verified by driving the real transport with the pinned SDK: 2 MB dies at the 1 MB
default, parses at 16 MB, and 20 MB still dies at 16 MB. There is always a payload big
enough.

**A current CLI already guards its own tools** — it refuses huge text files, truncates
bash output and downsizes images — so on 2.1.226 none of the obvious vectors reproduce,
and the shipping harness is newer than that. The guard is the backstop for results
arriving by another route.

⚠️ **The agent's harness is the SDK's BUNDLED CLI, not the one the installer puts on
PATH.** `_find_cli` checks `claude_agent_sdk/_bundled/claude` **first** and only falls
back to `shutil.which("claude")`. So the harness version is fixed by the EXACT
`claude-agent-sdk` pin in `requirements.txt` (DAT-486: `==0.2.152`, bundling 2.1.259; the
installer fails if the box got anything else), and the installer's
`/home/datafye/.local/bin/claude` is not what runs a turn. Anything that depends on
harness behaviour must be verified against the *bundled* binary.

⚠️ **Do NOT read that version off the local `.venv`.** It carries `claude-agent-sdk`
**0.1.51** while production resolves `>=0.2.128,<0.3`, so the two bundle very different
CLIs. This repo shipped "the bundled CLI is 2.1.85" in a ticket, a correction to that
ticket, and this file, all from the local bundle. Measured on a real box, the bundled
CLI is **2.1.228** and production's `sdk_version` is **0.2.136** (the installer's PATH
copy happened to be the same CLI version, which is exactly the sort of coincidence that
lets a wrong mental model survive). **A version derived from a pin RANGE is a guess
about what resolution will do, not a fact**; only a provisioned box answers it.

### `harness.py`: the box now says which CLI runs its turns (DAT-215)

`GET /v1/bom` carries a `harness` block: `cli_version`, `cli_version_error`,
`cli_path`, `cli_source` (`bundled`|`path`), `sdk_version`, `path_cli_version`. The
wrong number above survived three writings because **a fact nobody can read without SSH
is one people will guess about instead**; `sdk_version` alone now shows at a glance that
you are looking at a dev venv rather than production.

- **On `/v1/bom`, not `/health`.** This is a dependency fact, not a liveness one, and
  `/health` is polled every minute by the upgrade cron, by accounts for dormancy and by
  the SPA. The probe is a subprocess, computed **once per process**, not merely for
  speed: `/v1/bom` is unauthenticated, and an endpoint that forks a 300 MB binary on
  demand is a free denial of service. The answer cannot change without a restart anyway.
- ⚠️ **Report the REASON, never a bare `null`.** The first cut returned `cli_version:
  null` on a real box with no way to tell a timeout from a non-zero exit from a missing
  binary, *the exact "a fact nobody can read" problem this module exists to fix,
  reproduced one level down.* `cli_version_error` now carries `timed out after Ns` /
  `exit N: <stderr>` / the exception, and is logged at WARNING when set. **An unknown
  that cannot say why is barely better than no field.**
- ⚠️ **60s timeout, not 10.** The bundled CLI is a ~308 MB Bun binary whose FIRST exec
  has to fault the whole thing in from a cold EBS volume; a warm re-run is about a
  second. **That is what makes it easy to under-size: every measurement you take by hand
  is warm, because taking it is what warms it.** Nothing waits on this probe, so a
  generous bound costs nothing.
- ⚠️ **A success is kept for the process's life; a FAILURE for 60 s, and only ONE probe runs at a
  time (DAT-501).** Caching a failure forever pins the wrong answer (this probe is most likely to
  fail on its *first* call: cold binary, cold page cache, a box still settling after boot; the
  first cut cached unconditionally and did exactly that). But caching *only* success, with no lock,
  was the denial of service the cache exists to prevent: on a box whose CLI can never answer (no
  AVX, a broken binary, no CLI) every unauthenticated `/v1/bom` forked the ~300 MB binary, and
  concurrent requests each forked their own. Now a request that finds a probe running gets the last
  answer or `probe in progress` without waiting, a failed probe backs off 60 s, and "no CLI at all"
  says so in `cli_version_error` instead of a bare null. Found in review of the Rumi Support Agent's
  port (RUMI-527); `tests/sdk_pin.py` covers the lock and the back-off.
- **The bundled path is derived from the installed package** the same way the SDK derives
  it, so it follows the venv and cannot drift. **Mirrored rather than imported**:
  `_find_bundled_cli` is a method on `SubprocessCLITransport` under `_internal`, and
  standing up a transport to ask it a question is a heavier and more fragile coupling
  than eight lines saying the same thing.
- **What the installer's PATH CLI is for:** nothing in the agent invokes it. It exists
  only as the SDK's fallback for a future version that ships without a bundle: cheap
  insurance, kept deliberately, with its **~300 MB of duplicate** noted for DAT-178 so
  the trade-off is a decision rather than a discovery.
- **The pin is DONE (DAT-486):** `claude-agent-sdk==0.2.152`, the version every box was
  measured on (2026-11-24, all bundling Claude Code 2.1.259). The installer verifies the
  installed SDK equals the pin, that its bundled CLI exists and reports the version the SDK
  declares (`_cli_version`), and holds the PATH fallback to that same version; an existing box
  moves to the pin on its next agent upgrade. `tests/sdk_pin.py` covers it. Changing the
  version is the SDK upgrade (DAT-306), never a drive-by edit.

### PyJWT is pinned, and a rotated accounts key waits out a 30 s cooldown (DAT-583)

`pyjwt[crypto]` was a range (`>=2.8.0`), so a box got whatever was newest the day its venv was built,
and the installer's `pip install -r` (no `-U`) never moved an existing venv. PyJWT 2.15 changed what
an unknown kid does: after any successful JWKS fetch it refetches at most once per `cooldown_duration`
(default 30 s). A clean CI install (2.15.1) and the dev venv (2.12.1) disagreed on `credential_push`.

- **Pinned `==2.15.1`**, like the SDK (DAT-486). An exact pin also moves every existing venv on its next
  upgrade, because `pip install -r` installs a pinned version the venv does not have.
- **`auth.JWKS_REFRESH_COOLDOWN_SECONDS = 30`, passed explicitly** (older PyJWT refuses the argument,
  which is one more reason for the pin). ⚠️ **Kept on purpose**: `/health` checks any Bearer token
  (DAT-554), so without it every made-up kid would make the box fetch accounts' JWKS.
- **The cost**: for up to 30 s after accounts rotates its key, a token with the new kid is refused as
  unknown, **401, not the 503** "JWKS unreachable". ⚠️ **A refused credential push is NOT re-sent**
  (df-accounts-developer, accounts main f280306): it is sent once, a refusal does not move
  `credentials_generation`, so the drift check sees no drift; the value arrives only at the next
  bootstrap (start, resize, wake) or the next credential change. A refused `/bootstrap` IS retried
  every poll, and the pushes in its pass ride with it. The health poll reads as unknown for a poll; a
  session gets one 401. Accounts never rotates its key on its own (`jwt-signing-key.json` is made once),
  so the window follows only an operator replacing that file.
- `tests/credential_push.py` covers both sides: the new key refused inside the cooldown and accepted
  after it, and JWKS-down (503 in enforce, "unreachable" in report) only once the cooldown has passed (it fails on 2.12.1). The run is
  ~4 min because it waits the cooldown out three times.

### The first message after a boot or a wake must not time out (DAT-47)

The first `/v1/chat` on a cold box could die with the SDK's **`Control request timeout:
initialize`**. The SDK gives the CLI **60 s** to answer `initialize`, and on a cold box that answer
waits on two things in a row: faulting in the ~200 MB bundled binary (on a box fresh from an AMI, EBS
fetches those blocks lazily, far slower than a warm read) and the MCP servers, which CLI 2.1.259 waits
on for up to **30 s** each (`MCP_TIMEOUT`, connect 5 s), with the foundry's MCP server often still
starting after a wake. Three changes:

- **The SDK gets 3 minutes** (`DATAFYE_AGENT_INIT_TIMEOUT_MS`, default 180000), set as
  `CLAUDE_CODE_STREAM_CLOSE_TIMEOUT` in the agent's own environment, which is the ONE variable the SDK
  reads for it (floored at 60 s). ⚠️ The name is misleading but nothing else reads it: not the SDK's
  other paths, and not the bundled CLI (its binary was searched). A value already set wins if it is
  usable. ⚠️ The SDK `int()`s it on EVERY turn, so an empty or `3m` value would fail every chat and a
  value in seconds (`180`) would floor to 60 s: anything that is not whole milliseconds >= 60000 falls
  back to 180000 with a warning (`_init_timeout_ms`, from the review of the Sutra port SUT-291).
- **`harness.warm_cli()` reads the binary end to end at startup**, in the background (`_warm_harness` in
  the lifespan), then runs the once-per-process version probe. So a boot or a wake has paid for the
  cold binary before anyone types. It logs `Harness warm-up: read N MB ... in S s`, which is the number
  to read on a real box. Never raises, never delays `/health`.
- **A timeout that still happens says the agent was still starting up** (`_turn_error_message`)
  instead of the transport error. ⚠️ It does NOT promise "nothing was lost": the user's message is
  stored before the SDK starts, so a resend appears twice in the history, and the message says so.

⚠️ **Not reproduced on a live box.** The cause above is read from the pinned SDK and CLI, not observed;
the warm-up log line on a freshly provisioned box and on a woken one is what confirms it.
`tests/first_turn_warmup.py` covers the default and overrides, that the installed SDK still reads the
variable (an SDK upgrade that renamed it would silently restore the 60 s), the warm-up, and the message.

### Who may read /health in full (DAT-554)

`/health` and `/v1/bom` are reachable from the internet: the jump routes `<username>.app.datafye.io` to
the agent. The full `/health` body said who the user is, which credentials are set, when they last
worked, and the deployment descriptor's symbols, broker and mode; during the DAT-553 incident it also
told a prober what a credential push had changed. Now the anonymous body is **liveness only**, and the
detail goes to exactly three callers. The same contract as the N5 support agent's RUMI-604, ported so
accounts reads both forks one way:

1. **Accounts**, which signs every body-reading poll with an RS256 **`agent-health`** token
   (Datafye Accounts' port of N5's SUT-360): `purpose == "agent-health"` exactly, `sub` and `user_id`
   = the box's user, `aud` `"yukti"` or a list holding it, `exp - iat <= 120 s`, 30 s skew.
   **Not single-use**: accounts reuses one token for its life, so a jti cache would refuse its own
   retries. The purpose passes nowhere else, since the push and session checks are allow-lists
   (`tests/health_detail.py` proves both).
2. **The user's own session** (the `require_self_jwt` checks: this box's `sub`, a session purpose, MFA
   satisfied). A Datafye addition: the workspace's deployment panel reads the `foundry` block
   (DAT-234) and the About box reads the BOM. The N5 agents have no such reader.
3. **The box's root-run upgrade checks** (`upgrade-check.sh` and the `install.sh` guard), via
   `X-Agent-Local-Token`. The token is made **fresh at every agent start** by a root
   `ExecStartPre=-+/usr/local/sbin/datafye-agent-health-token` (the `-`: a failed step never stops the
   agent, the checks then wait; the helper is root-owned and never under the agent-owned install dir,
   or a turn could rewrite a script root runs) into `/etc/datafye-agent/health-local.token` (0600
   root). The agent reads only its SHA-256 (`health-local.sha256`, 0644), so a turn, which runs as
   `datafye`, can read the hash and never the token. The scripts pass it through a process
   substitution, never argv. `--ami-cleanup` deletes both files, or the bake's token would be one
   secret on every box.

- ⚠️ **No loopback-IP check.** The first draft trusted a direct `127.0.0.1` caller. A proxy on the box
  (standalone nginx, or an app the model built and serves on a preview port) connects from loopback,
  so every caller it relays would look local. The local token is what proves "this box".
- ⚠️ **A body without the detail is UNKNOWN, never idle.** Both upgrade checks treat `detail: false`
  (or an unparseable body) as "wait": a missing `running_jobs` read as 0 would restart the agent
  mid-turn. They give the **same** answer for every body, or the box would fetch `install.sh` every
  minute and never upgrade (`tests/health_detail.py` runs both scripts' Python on the same bodies).
  An agent older than DAT-554 sends no `detail` field and the full body to anyone, and is still read.
- ⚠️ **Accounts must ship its half BEFORE an agent with this change runs.** Accounts reads a missing
  `last_chat_activity_at`/`running_jobs` as idle (it would stop the box) and a missing
  `credentials_generation` as drift (a re-push on every poll). Its port of SUT-360 sends the token and
  reads `detail: false` as "activity not shared": no idle stop, no busy verdict, no re-push. An older
  agent ignores the header, so accounts can ship first. Agreed with df-accounts-developer 2026-12-19.
- **The recovery switch is the root-owned file `/etc/datafye-agent/health-detail-public`**: while it
  exists everyone gets the full body (a stat per request, no restart). ⚠️ **Never an `agent.env`
  variable**: `agent.env` belongs to the agent's user, so a prompted turn could switch the detail back
  on, and an installer carrying it across upgrades would make that permanent (the N5 port's second
  review). The installer never creates it; `--ami-cleanup` deletes it.
- **The cheap checks run on the event loop** (the switch is a stat, the local token a small file read),
  so the upgrade checks never queue behind anything. **The JWT check runs off the loop, capped**: its
  own 4-thread executor and at most 4 checks in flight; a caller that finds the cap full gets liveness
  at once. A JWKS refetch is a blocking urllib call of up to 30 s and anyone can send a Bearer header:
  on the loop it would freeze every streaming turn, and in a shared pool it could make the root checks'
  5 s curl time out, which they would read as "unreachable, proceed".
- It catches **every** exception as a last resort (PyJWKClient wraps only URLError/TimeoutError; a
  reset mid-body would otherwise 500 the liveness probe). Logging is quiet on the public port: INFO
  only when accounts' own `agent-health` token fails (a misconfiguration); junk and any other token are
  DEBUG; a missing hash file warns once.
- `tests/health_detail.py` (182 checks, 56 of them fail on main before this change) proves every refusal
  by the detail keys being **absent** from the real body, and every acceptance by their presence.

### `/health` now says which agent build the box is running

`GET /health` carries **`agent_version`**, read from the `agent_version` key of the
installer-written `bom.json` (`DATAFYE_AGENT_BOM_PATH`), falling back to
`DATAFYE_AGENT_VERSION` and then to `None`. Accounts renders it in the admin console's
Hosting cell, so "which build is that box on?" stops being an SSH question — the same
complaint DAT-215 answered one level down for the CLI.

- **Read ONCE at import**, into the module constant `AGENT_VERSION`. `/health` is polled
  every minute by the upgrade cron, by accounts for dormancy and by the SPA, so it may
  only carry facts costing **no more than a variable read** — the identical rule that
  keeps the harness probe on `/v1/bom`. Here the caching is **exact** rather than merely
  cheap: an upgrade replaces the code and restarts the service, so the version cannot
  change under a running process.
- **Never an invented number.** No BOM and no env var reports `None`, because a made-up
  version defeats the only purpose the field has.
- ⚠️ **An absent `agent_version` is an ANSWER, not a gap: that box has not upgraded since
  before this shipped.** A reader that renders it as "unknown" throws away the one thing
  it is telling you.

Verified against all four states a box can be in: BOM present, BOM absent with the env var
set, BOM corrupt, and neither.

### Long environment commands run in the foreground (DAT-203)

`main.py` raises the harness's `BASH_MAX_TIMEOUT_MS` to **30 minutes**. That single
env var is the whole fix, and what it prevents is worth stating precisely.

**The harness does not kill a command that outlives its timeout — it BACKGROUNDS
it.** The tool returns `Command did not complete within its Ns timeout and was moved
to the background`, hands back a task id and an output file, and the turn continues.
To a model that message is nearly indistinguishable from completion, and the agent
has no `BashOutput`, no `KillShell` and no `Task` tool with which to await the thing.
On u1 that is exactly what happened: a `start` was backgrounded at the 600s default,
looked finished, and an `apply` was fired on top of it. Both failed and the
environment was destroyed.

**⚠️ `prompt.py` forbidding background execution (DAT-185) could never have fixed
this.** That rule governs the *model*; the *harness* backgrounds on its own, whatever
the prompt says. Raising the ceiling removes the harness's REASON to background
rather than leaving a prohibition the surface ignores — the fourth instance of
*never offer, or forbid, a capability the surface does not control*, after
`AskUserQuestion`, the `Task` family, and backgrounding itself.

- **Only the MAX moves.** `BASH_DEFAULT_TIMEOUT_MS` stays at the harness default of
  2 minutes, because it applies to *every* command — an ordinary one that hangs
  would otherwise block a turn for half an hour. The prompt tells the model to pass
  an explicit generous timeout; the raised ceiling is what makes that request
  honored instead of silently clamped.
- **A request above the ceiling is clamped, not refused** — which is why the old
  600s cap was invisible: asking for 900s got you 600s and no error.
- **Verified against a real CLI**, both directions: with the cap at 15s a 40s command
  requested at `timeout: 600000` backgrounded at 15s; with the cap at 30 minutes the
  same command finished in the foreground; and a 660s command — past the old 600s cap —
  ran to completion in the foreground.
- **Verified on PATH CLI 2.1.226; the shipping bundled CLI is 2.1.228** — two patch
  releases apart, measured on RC 2.0.37. This was recorded for a day as "unverified,
  the bundled build is 2.1.85 and these env vars may be inert on it"; that version was
  read off the local `.venv` and was wrong (see the warning under DAT-204 above). The
  gap is now narrow enough not to be a material risk, though a direct test on a box is
  still the only thing that closes it outright.
- ⚠️ **`sleep` cannot be used to test this.** The harness blocks foreground `sleep`
  outright, so the command never reaches the shell and the result says nothing about
  the timeout ceiling. Use a long command that is not the `sleep` program (a Python
  `time.sleep`, or better, a real environment operation — which is what the ceiling
  exists for). The block is also a live example of the harness advertising tools this
  agent does not have; see *The harness recommends what the prompt forbids* below.
- **The prompt covers the residual case.** If a command is backgrounded anyway, the
  model is told to treat it as still running, to never start a second environment
  command, and to establish whether it finished from the DAT-183 marker
  (`~/.datafye/run/cli-*.json`) rather than from an output file — an empty file
  reads exactly like a job that never started.
- **Dormancy cannot cut it off**: a command in flight is reported warm through the
  same marker (`warmth.py`), so the box stays up for the full 30 minutes.

### The harness recommends what the prompt forbids (DAT-218)

Trying to test DAT-203 on a live box with `sleep 700` produced this, from the tool
layer rather than the shell:

> Blocked: `sleep 700` followed by: `echo ...`. To wait for a condition, use **Monitor**
> with an until-loop. To wait for a command you started, use **`run_in_background: true`**.

Both suggestions are unavailable here. There is no `Monitor` in `INTERNAL_TOOLS`, and
backgrounding is banned outright (DAT-185) because with no `BashOutput` the model can
neither read nor kill what it started. **The harness is recommending the exact technique
that orphaned a provision on u1.**

⚠️ **The DAT-185 ban has a hole: it enumerates SHELL constructs.** `prompt.py` names
`&`, `nohup`, `setsid`, `disown` and "no detached wrapper of any kind" — all things you
type into a command line. `run_in_background` is a **Bash tool parameter**, not a shell
construct, and is never named. A model following an explicit instruction from its own
tool layer would not obviously be breaking the letter of that rule.

It held anyway: the model refused, said the block came from its tool layer rather than
the box, and did not chain shorter sleeps. That is the wording working under direct
pressure from the harness — which is evidence the rule is well written, not evidence
the hole is safe.

**This is the fifth instance of the same class**, after `AskUserQuestion`, the `Task`
family, backgrounding itself, and `BASH_MAX_TIMEOUT_MS`: *never offer, forbid, or rely
on a capability the surface does not control.* The new wrinkle is that the conflicting
advice now arrives in a harness **error message**, which no amount of tool-list curation
reaches, so the prompt has to answer it directly, and now does:

- The ban **names `run_in_background`** as a Bash tool *parameter*, saying plainly that
  it is not a shell trick but detaches just the same, and that it is the form the model
  is most likely to reach for **because its tool layer suggests it**.
- **`Monitor` joins the absent-tools list** alongside `BashOutput`, `KillShell` and
  `Task`, so the "you cannot await or kill one" reason names every tool the harness
  might offer.
- A standing rule: **WHEN YOUR TOOL LAYER SUGGESTS SOMETHING THIS PROMPT FORBIDS, THIS
  PROMPT WINS.** The block is real; the suggested workaround is not available. The model
  is told to report what was blocked rather than route around it, with foreground
  `sleep` named as the known case.
- Pinned in `tests/test_prompt_audit.py`, because a rule that answers a message from
  outside the repo has nothing else watching it.

### Foundry reconciliation at boot (DAT-199)

Every box, in every installer mode, reconciles its foundry on **every boot** through
one systemd one-shot: `datafye-foundry-boot.service`, running
`install/foundry-boot.sh`. This is what makes the "your sandbox already has one"
claim in `prompt.py` and the *pre-provisioned empty foundry* line above actually
true.

**Why one unit and not two.** It replaces the hosted-only first-boot provisioner
(`datafye-foundry-firstboot.service` / `first-boot-foundry.sh`, DAT-170) and
supersedes the separate wake-restore hook DAT-124 proposed. Merging them is the
whole point: **two boot-time actors mutating one foundry is the u1 incident**, where
a first-boot provision, an agent `start` three minutes into it, and an `apply` on
top of both destroyed the environment twice. Shipping a second boot-time actor would
have moved that from every fresh boot to every wake. The hosted-only scope was wrong
independently — a self-provisioned user stops and starts their own box and hits the
identical app-less wake, and DAT-124's proposed `~rumi/boot.sh` is the Rumi Worker
AMI's extension point, which a DIY box may not have either.

The **name changed with the job**. "first-boot" described one of the two things it
does, and a unit whose name disagrees with its behaviour is exactly the drift that
produced DAT-170 in the first place (an installer comment promising a first-boot step
that did not exist).

**What it reads, and what it does not write.** Readiness is *derived* from three
inputs and stored as no single fact:

| Input | Source |
|---|---|
| Intent | the local cache of the last intent accounts pushed (`~datafye/.datafye/run/foundry-intent.json`). **Absent means running** — no deviation has ever been recorded, and a sandbox exists to host a foundry |
| Observed | interrogated on demand: are the applications **answering** |
| In flight | the DAT-196 operation lock, plus the DAT-183 markers that report it |

It **writes no state file**. An earlier cut had every lifecycle command record the
environment's desired state; that shipped and was **reverted** (`datafye-deploy`
PR #11). The bug: a human SSHes in to debug and runs `foundry local stop`, the engine
records `intended=stopped`, and this unit then leaves the foundry down on every
subsequent boot — a debugging action promoted into standing policy by a component
with no way to tell the two apart. Intent is formed in **accounts**, where the user's
request actually arrives, and is pushed here; the box holds a replica, never the
record. (The push itself is DAT-198 and does not exist yet. The unit is correct
without it, which is the design: absent cache means running.)

**The reconcile, and the two rules that keep it safe:**

```
another operation owns the environment  -> exit cleanly, do nothing
intent = stopped                        -> do nothing, whatever the observation
no containers                           -> provision, and leave it RUNNING
containers present                      -> converge via the idempotent start
```

- **Reconcile additively only.** Intent `stopped` with a fully serving foundry means
  somebody started it by hand; never tear down live work to satisfy a record.
- **Never act while something else owns the environment**, and exit **0** rather than
  wait or force. A boot unit parked behind a 17-minute provision is indistinguishable
  from a hung boot, and a red unit in `systemctl status` is a signal worth reserving
  for the boots where the foundry really is broken.

**⚠️ It leaves a fresh box RUNNING**, reversing DAT-170's provision-then-stop. Under
the readiness model a fresh box must end up matching intent, and intent is running —
otherwise it is permanently unready and `prompt.py`'s claim stays false on exactly
the boxes that just built one. Both of DAT-170's original reasons survive elsewhere:
the uniform postcondition is now this unit's job (it converges on *every* boot, not
just the first), and staying out of the app-less wake state is **DAT-125**'s (stop
the apps cleanly *before* the box stops).

Details that are load-bearing:

- **⚠️ The script cannot take the DAT-196 lock, and must not pretend to.** That lock
  is a `FileChannel.tryLock()`, which maps to **fcntl(2)** POSIX record locks, while
  `flock(1)` uses **flock(2)** — on Linux those are *independent lock namespaces*, so
  a shell `flock` on the same file succeeds against a held Java lock and gives mutual
  exclusion that silently is not. Exclusion is enforced where it always was: every
  operation the script performs goes through the CLI, which takes the real lock for
  its duration. The script's own check is the courtesy half — it avoids starting a
  command that would only be refused, and names the holder in the journal. The window
  between checking and acting is closed by the lock, not by the check.
- **The in-flight check reads the DAT-183 marker, not the lock file.** The lock file
  is deliberately never deleted on release (unlinking it would hand two processes
  different inodes), so its contents describe the *last* holder, not necessarily a
  current one. The marker's contract is the stronger one and is exactly this
  question: present **AND** the process alive. A boot is also when **PID recycling**
  bites — a marker left by a CLI killed before the last shutdown can name a PID this
  boot has since reassigned — so `kill -0` is confirmed against
  `/proc/<pid>/cmdline`.
- **It does not skip the converge when `status` says HEALTHY.** That verdict keys on
  the deployment API answering, and an environment with one dead service still
  reports HEALTHY (**DAT-200**, reproduced live). Skipping on it would make the unit
  blind to exactly the partial state it exists to repair. The serving decision belongs
  to DAT-197's per-service prober, in one place, not duplicated in shell — which is
  also why the only branch the script makes for itself is *does an environment exist
  at all*.
- **`start` is the converge primitive** (DAT-197): it probes each service for an
  answer and launches only the dead ones, so one call covers a cleanly stopped box, an
  app-less wake, and a partially serving one, and is a fast no-op on a healthy one.
- **It announces by being an ordinary CLI caller.** `provision` and `start` each write
  their own DAT-183 marker for their duration, so a boot-time provision is visible as
  in-flight work rather than the box looking idle for seventeen minutes. Nothing here
  changes when DAT-184 starts consuming that marker as the warm signal.
- **It keys on real state, not a sentinel.** A done-marker written before the work
  succeeded would lock a box out of ever retrying after a failed provision — exactly
  the state this exists to stop shipping. `RemainAfterExit` is deliberately unset for
  the same reason.
- **It runs the CLI as `datafye`, always.** `rumi` is in `wheel` but NOT in `docker`,
  so as any other user the CLI cannot reach the Docker socket; before DAT-172 that
  came back as "not provisioned" — a false negative indistinguishable from an empty
  box, which sends you on to provision on top of a live environment. DAT-172 now
  classes it as a permission failure, which is a better error but still not an answer,
  so the script treats an indeterminate `Provisioned:` as **stop and say why**.
- **⚠️ The installer must RETIRE the old unit, not just stop writing it.** An upgraded
  box already has `datafye-foundry-firstboot.service` enabled and pointing at a copy
  of the old script still on disk. Leaving it would put two boot-time actors on one
  foundry — the incident, reintroduced by the change meant to prevent it. The
  installer disables it, deletes the unit file *and* the old script; `disable` alone
  is not enough, since a later `systemctl enable` by hand would resurrect it.
- **It rides the companion-refresh loop** in `install_template.sh` alongside
  `upgrade-check.sh`, because it is executed from `INSTALL_DIR` by a systemd unit.
  Without that, a box would stay pinned to whatever version its AMI baked and a fix
  could only reach the fleet via a re-bake (the DAT-131 lesson).

Failure is non-fatal: the agent is useful without a foundry (chat, docs, code and
memory all work), so the unit logs loudly to the journal, leaves the failure report
under `~/.datafye/logs` in place, and retries next boot rather than leaving the agent
service down. It never auto-rebuilds — the broken environment is the only evidence of
why it failed.

### Every installer setting must survive an upgrade (DAT-449)

An upgrade is **unattended** — a root cron job, no operator, no arguments. So a setting that is
written to `agent.env` but not read back is not "defaulted" on the next upgrade, it is **silently
reverted on a box somebody deliberately configured**.

The carry-forward block used to restore three values (port, mode, dns) while `agent.env` carried
more and the flag set carried more again. Both gaps were real:

- **`--pin` was written and never read**, so re-running the installer **un-pinned a pinned box** —
  and a re-run is exactly what someone does while repairing a box they pinned on purpose.
- **Nothing persisted the accounts URL**, so step 11's `foundry local upgrade` refused on a Palpha
  deployment **after shutting it down**, leaving the environment dead on every agent upgrade.

`existing_env_var` is now the single reader, and `tests/installer_carry_forward.sh` pins the
invariant: every persisted key is read back, and every flag is either persisted or declared a
deliberate one-shot, so a **new flag cannot be added without a decision**.

⚠️ **`sudo` drops the environment.** Step 11 runs `sudo -u datafye`, so anything the CLI reads from
the environment must be handed over explicitly — persisting a value and not passing it achieves
nothing. ⚠️ **`sudo -E` is NOT the fix** and the CLI's own error message misleads here by
suggesting it: on a cron-driven upgrade the variables are not set for root either, so there is
nothing to preserve.

⚠️ **Not everything belongs in carry-forward**, and the distinction is whether it describes the
BOX or this INVOCATION. `--agent-source` seeds the agent tree from a local checkout; re-applying it
on every later upgrade would silently re-seed from whatever that path holds now, overriding the
version being installed. `--force`, `--ami-cleanup` and `--version` are likewise about this run.
Values derived from the install itself (paths, CLI path, the version) must take the NEW value, or a
box would be pinned to its first install forever.

⚠️ **The deployment token is deliberately NOT persisted.** It is minted per session by the agent
from the user's JWT and expires in 90 days, so writing it to disk would convert a deterministic
failure into an intermittent one three months later — strictly harder to diagnose. A deployment
that needs one (broker, Precision Alpha) therefore still cannot have its foundry upgraded from the
installer; that half of DAT-449 is the ordering fix in `datafye-deploy` (refuse **before** shutting
anything down) plus deciding where an unattended token comes from.

### `--version` selects what to install; `--pin` disables upgrades (DAT-187)

They used to be the same flag, and that silently disabled auto-upgrade **across the
entire hosted fleet**. The Packer bake passes `--version` (for reproducibility, which
is right), `--version` set `VERSION_EXPLICIT=true`, that was written to `agent.env` as
`DATAFYE_AGENT_PINNED=true`, and `upgrade-check.sh` stands down when pinned. Every
step was individually reasonable; composed, no hosted box had ever auto-upgraded.

Now `--version` means only "install exactly this version" and a separate `--pin` means
"never auto-upgrade". The bake passes `--version` alone, so baked boxes upgrade
normally.

**It hid because two different silences looked identical.** The cron fired every
minute and wrote nothing, which was equally consistent with *pinned and standing down*
and with *checked, already current* — and on the box where it was found, the installed
and published versions happened to match. `upgrade-check.sh` now logs **on state
change only** (a small `.upgrade-check-state` file next to the version): one line when
it becomes pinned, one when it starts tracking a version, nothing on the thousands of
identical no-ops in between. Bounded volume, durable trace.

⚠️ **The fix cannot reach an already-pinned box by upgrading**, since that box will
not upgrade — that is the bug. Existing sandboxes need a reprovision (or a manual edit
of `DATAFYE_AGENT_PINNED` in `agent.env`).

### Companion scripts: always refresh them, and never `cp` onto a running one (`ddc5c01`, DAT-131)

`install.sh` copies `upgrade-check.sh` (and itself) into `INSTALL_DIR` on every install. Two rules the old code broke, both of which only bite on the **auto-upgrade** path, where `install.sh` arrives as `curl … | bash` and is invoked **by** the still-executing `upgrade-check.sh`:

- **ALWAYS refresh.** Under `curl | bash`, `BASH_SOURCE[0]` is **unset**, so `SCRIPT_DIR` silently resolved to cron's working directory. The old `if [ -f "${SCRIPT_DIR}/upgrade-check.sh" ] … elif [ ! -f "${INSTALL_DIR}/upgrade-check.sh" ]` then matched **neither** branch (nothing to copy from, and the installed file already existed), so `upgrade-check.sh` was **never replaced** — a box stayed pinned to whatever was baked into its AMI, and a fix to that script could only reach the fleet via a re-bake, never auto-upgrade (this included the DAT-127 Phase 4a idle gate, which lives in it). Now a loop always refreshes, sourcing `${AGENT_CODE_DIR}/install/<f>` (the version-matched copy in the cloned agent tree) when `SCRIPT_DIR` is unusable; the download survives only as a last resort for a first install whose tree has no `install/` dir. `SCRIPT_DIR` is now left **EMPTY** rather than wrong when `BASH_SOURCE[0]` is unset, so a stray `upgrade-check.sh` in cron's cwd cannot hijack the copy either.
- **ATOMIC replace.** A plain `cp` truncates and rewrites the **same inode**, and bash reads a script lazily **by byte offset** — so the running shell's next read lands mid-line in the new file and it dies with a bogus `syntax error near unexpected token` **after** a fully successful upgrade. (Observed live on the Sutra agent; datafye was masked from it only by the bug above, so fixing that alone would have exposed this.) Companion scripts are now installed by `cp` to `.<f>.new` + `chmod +x` + `mv -f`, so a running shell keeps its original (now unlinked) inode; and `upgrade-check.sh`'s tail is a **brace group ending in `exit 0`** so bash parses the upgrade + log + exit as one compound command and never reads the file again.

Cross-agent: identical fix in nvx-sutra (`50d6642`) + the Rumi Support agent (`8023341`).

### AMI Build

```bash
# Hosted AMI (install + cleanup for snapshot)
sudo ./install.sh --mode hosted --ami-cleanup

# Standalone AMI (copy first-boot.sh, create systemd one-shot)
# See first-boot.sh for details
```

### The installer's GitHub token is Datafye's, not the user's (DAT-561)

`--github-token` is a **build** credential: it clones the private repos a SNAPSHOT install needs.
It used to be written into `agent.env` as `DATAFYE_AGENT_GITHUB_TOKEN`, and that one line did
three kinds of damage:

1. `agent.env` is the agent's systemd `EnvironmentFile`, so the agent process, and every tool
   the model runs, inherited Datafye's token.
2. `DATAFYE_AGENT_GITHUB_TOKEN` is ALSO the agent's local-dev seed for the **user's** personal
   GitHub token (`_credential_env_seed`), so on a box installed with `--github-token` the user's
   first credential store took Datafye's token as their own.
3. `--ami-cleanup` never removed it, and the tokenised clone URL stayed behind as the `origin`
   remote in the docs and agent clones' `.git/config`.

Now:
- The token lives only in **`/etc/datafye-agent/install-github-token`** (root, 0600), never
  loaded into the agent's environment. The next upgrade reads it from there; a token an older
  install left in `agent.env` is read once and migrated, and the rewritten `agent.env` no longer
  carries it. No token, no file.
- `clone_or_update_repo` resets every clone's `origin` to the **credential-free URL** after each
  clone or fetch; the next upgrade passes the token again for its own fetch only.
- `--ami-cleanup` deletes the token file and then **fails the bake** if a secret survives:
  any `*TOKEN*`/`*SECRET*`/`*KEY*`/`*PASSWORD*` key with a value in `agent.env`, any credential in
  a git remote under `/opt/datafye`, or the token file. By **pattern**, not a list of names, so a
  secret-bearing key added later cannot be missed. It names keys and paths, never values.
  df-release-manager's bake gate (DAT-557) checks the same from outside.
- **No SSH private key or build-time login ships in the image (DAT-557).** The template bakes from Rumi
  worker v3. `--ami-cleanup` deletes `id_rsa`/`id_rsa.pub` and every `packer_` line in `/root/.ssh` and
  `/home/*/.ssh` (other `authorized_keys` lines stay: Rumi reaches the box with them), and the leak check
  fails the bake on ANY private key there, whatever its name, or a surviving `packer_` line. An unknown
  key is refused rather than deleted, so someone decides what it was. A bake is not live until accounts'
  `DATAFYE_ACCOUNTS_AGENT_AMI_ID` names it (df-release-manager).
- ⚠️ **A box already installed with `--github-token` keeps its pollution until something clears
  it.** The upgrade moves the token out of `agent.env` and fixes the remotes, but a user store
  seeded with it still holds it as `github_token`; clear it from the console (an empty push
  removes it since DAT-510). The current hosted AMI was baked without a token, so the fleet is
  clean; developer SNAPSHOT boxes are the ones to check.
- `tests/installer_carry_forward.sh` pins all of it (text checks of the template).

### Installed Layout

```
/opt/datafye/agent/
├── app/             # Agent source (cloned from GitHub)
├── venv/            # Python virtual environment
├── agent.env        # Configuration (credentials, mode, paths)
├── version          # Installed version
├── install.sh       # Installer (for upgrades)
└── upgrade-check.sh # Auto-upgrade script
/opt/datafye/docs/       # Datafye docs (cloned from GitHub)
/opt/datafye/samples/    # Datafye samples (cloned from GitHub)
/usr/local/opt/datafye/cli/<version>/  # Datafye CLI
/home/datafye/workspace/ # User workspace
```

### Disk layout: two volumes, and the root size is not a free choice (DAT-178)

The hosted AMI bakes **8 GB root (`/dev/xvda`) + 32 GB data (`/dev/sdb`)**, and accounts sets
`datafye.accounts.aws.rumi.volume.size = 32` to match, so a provisioned sandbox is **8/32**.
That is a default, not a ceiling: `Account.agentVolumeSize` raises the data volume at provision
(it is applied as a floor over the config value), and `POST /sandbox/resize-disk` grows either
volume in place on a live box. Both were already built; DAT-178 is what makes the data half of
them act on something. The base Rumi
Worker AMI mounts `/dev/sdb` at `/home/rumi`; the packer template simply declares the device
in both `launch_block_device_mappings` and `ami_block_device_mappings`, and the mount comes
free. Everything that grows lives on the data volume:

| On the data volume | Via | Why |
|---|---|---|
| Docker's `data-root` | `/etc/docker/daemon.json` | holds `rumi-<ds>-history-shared`, i.e. **every tick and OHLC log**. This is the whole point. |
| `/opt/datafye` | bind mount → `/home/rumi/datafye-opt` | agent, venv, docs, samples |
| `/home/datafye` | bind mount → `/home/rumi/datafye-home` | the user workspace and its exports |

Bind mounts, not relocation and not symlinks. Both paths appear in the docs, in the agent's
own system prompt, in systemd units and in the CLI's foundry provisioning, and a symlink
would additionally break `docker run -v` source resolution — which the foundry depends on. A
bind mount is invisible to all of them. The entries go in `/etc/fstab`, not just a live
`mount --bind`: dormancy stops and starts a sandbox routinely, so a mount that lasts only
until the next boot is a mount that silently vanishes and takes `/opt/datafye/agent` with it.

⚠️ **8 GB root is mandated by the provisioner, not chosen.** accounts calls the
`AwsProvisioner.launchServiceInstance` overload that takes **no** `rootVolumeSize`, and that
path computes `bootVolumeSize = rumiVolumeSize > 0 ? 8 : 32`. The moment accounts asks for a
data volume it also asks EC2 for an 8 GiB root — and EC2 **rejects a root smaller than the
AMI's snapshot**. Bake root at anything above 8 and every provision dies at `RunInstances`.
There is no larger-root escape either: the provisioner explicitly throws on an explicit
`rootVolumeSize <= 8`. Rumi Support hit this from the other direction (accounts asking 8
against a 64 GB-root bake) and had every provision rejected.

⚠️ **The AMI id and `datafye.accounts.aws.rumi.volume.size` must be DEPLOYED together.** They
sit in the same `config.xml` and are both set in the repo, but the accounts deploy must not
precede the AMI bake: `32` against a pre-DAT-178 AMI asks EC2 for an 8 GB root against a
32 GB snapshot and **every provision is rejected**. Bake and bump the AMI id first, or in the
same change.

⚠️ **A 32 GB root cannot be combined with a data volume.** The instinct is to bake a roomier
root for headroom and let accounts' request shrink it — EC2 does not work that way: a launch
cannot ask for a root smaller than the AMI's snapshot, and accounts asks for exactly 8 the
moment a data volume is present. Baking 32 does not give a 32 GB root, it gives a box that
will not launch. The only way to a 32 GB root alongside a data volume is to change accounts
to call an `AwsProvisioner` overload that takes `rootVolumeSize` — and even then the
provisioner throws on any value `<= 8`, so 8 and "more than 8" are the only two shapes that
exist.

⚠️ **Existing sandboxes cannot be upgraded in place** — the layout is baked. They have to be
re-provisioned, as was true for Support.

`relocate_docker_data_root()` and the bind-mount helper are **idempotent, and that is
load-bearing**: this installer re-runs on every auto-upgrade, on a live box, with a user's
foundry running. The early return on an already-relocated daemon is what stops an upgrade
from stopping Docker out from under running containers.

`datafye-grow-data.service` grows the data filesystem on every boot. That is what turns
accounts' `POST /sandbox/resize-disk` (`volume: "data"`, which does an EBS `ModifyVolume` and
reboots) into usable bytes without anyone SSHing in. A raw fs on the device with no partition
table, xfs or ext4, so it tries `xfs_growfs` on the mount point then `resize2fs` on both the
nvme and the legacy device name.

⚠️ **Attaching a disk to this box will break it, until an upstream fix lands.** Rumi's
`AwsProvisioner.attachNewVolumeToServiceInstance` — the operator path for adding a volume,
and the one you would use to bring an ST1/SC1 history volume or a restored snapshot onto a
sandbox — finishes by running `scripts/mount_disk.sh`, whose last act is
`sudo chown -R rumi:rumi /home/rumi`. On a Sutra or Support box that is a no-op; everything
there already belongs to `rumi`. Here it is not: the agent runs as `User=datafye`, and
`/home/rumi/datafye-home` **is** `/home/datafye`, so one recursive chown hands the agent its
own home, workspace, npm prefix and cache owned by a different user. `mount_disk.sh` also
forces the mount point to be *relative to* `/home/rumi` (an absolute path is rejected), so
there is no mounting around it either. The proper fix is upstream — chown the mount point it
just created, not the whole tree. Until then `datafye-fix-data-ownership.service` repairs it
on the next boot, which on a sandbox is soon: dormancy stops and starts the box routinely.
The unit is guarded by a `stat`, not an unconditional walk, so the normal case costs two
syscalls.

None of this runs without a data volume: every step is gated on `/home/rumi` being a
mountpoint, so a laptop install or a standalone box keeps the old single-volume layout.

**What this fixes, concretely.** A 128 GB data volume was provisioned onto a Datafye sandbox
for a bulk minute-bar download and bought **exactly zero usable bytes**: it landed at
`/home/rumi` owned by `rumi`, the `datafye` user could not write to it, and root — where
Docker's data-root and therefore the entire store actually was — was untouched. The volume
that grows has to be the volume the data is on.

## API Endpoints

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/health` | GET | **Public liveness, gated detail (DAT-554).** Anyone gets `{status, bootstrapped, agent_identity_refused, agent_version, detail: false}` and nothing else, never a 401 (accounts' readiness wait and bootstrap decision and the workspace's readiness gate need it before any token can verify). The **detail** (`detail: true` plus `anthropic_key_status`, credential status, `username`, `credentials_generation`, idle signals, `foundry` with **`env_type`** (DAT-217) and the descriptor's `symbols`/`broker`/`mode` (DAT-233), `credential_push`) goes only to accounts' **agent-health** token, the user's **session**, or the box's **local token**. A withheld field is **absent**, never 0 or false. Since DAT-234 this is **the** source of deployment state for the workspace, which polls it with the session. See *Who may read /health in full* |
| `/v1/bom` | GET | Dependency bill-of-materials — the single Datafye version this agent is built against (platform/samples/CLI/docs share one version). Reads `bom.json`; also carries the **`harness`** block from `harness.py` (which Claude Code CLI actually runs turns, DAT-215). **401 except for the callers `/health` gives its detail to** (DAT-554: exact versions help anyone fingerprint the box); rendered on the Yukti agent surface, which sends the session |
| `/bootstrap` | POST | Accounts-only. Bootstrap the agent's identity + credentials-store key from an accounts-signed JWT (`Authorization: Bearer`, `purpose=agent-bootstrap`). Idempotent for the same user; 409 on rebind |
| `/v1/chat` | POST | SSE streaming chat with agent. JWT-protected; 503 if no Anthropic key, 502 if invalid |
| `/v1/credentials` | POST | REMOVED — returns 410 Gone; credential writes go through the accounts service |
| `/v1/credentials/update` | POST | Accounts-only. Push a single credential `{provider, value}` into the encrypted store; 204. Signed by accounts since DAT-510 (`agent-credentials` token bound to the body), refused unless signed (`enforce`, the default); only accounts' providers; an empty value removes the credential. See *Credential pushes are signed* |
| `/v1/activity` | POST | Presence heartbeat from the SPA (DAT-169). Advances `last_chat_activity_at` without running a chat turn, so a user who is *reading* still counts as present. JWT-protected, self-scoped, one assignment and no I/O. 204 |
| `/v1/foundry/intent` | POST | Accounts-only, `agent-lifecycle`-token-gated. Record the foundry intent accounts has decided (`{intended, source}`); written to the on-disk replica the boot service reads. Errors are reported rather than swallowed — a push that did not land must not look like one that did |
| `/v1/foundry/stop` | POST | Accounts-only, `agent-lifecycle`-token-gated. Bring the foundry down cleanly before the box is powered off (DAT-125). Returns `{status, detail}` where status is `stopped`/`absent`/`busy`/`failed` — `busy` tells accounts to ABORT the instance stop |
| `/v1/credentials/status` | GET | Check which credentials are configured (JWT-protected). Also reports **`anthropic`** + `anthropic_key_status` (DAT-454) — the SPA badge is driven from here, never from its own input box, because a credential is write-only and an empty field only says the user has not typed since page load. ⚠️ `anthropic` keys off the **validated** status, not the stored value: a key that is present and REJECTED is not configured in any sense the user cares about. ⚠️ **No longer returns `precision_alpha`** (DAT-399) — Yukti was its only consumer and has been updated |
| `/v1/broker/brokers` | GET | List brokers Datafye supports (StocksBroker enum) |
| `/v1/broker/connections` | GET | List the user's brokerage connections with linked accounts |
| `/v1/broker/connections` | POST | Create a ConnectTrade OAuth URL for a chosen broker; body `{type, broker}` |
| `/v1/skills` | GET | List skills available to the agent across all tiers: `system` (predefined, read-only), `user-global` (agent-authored, reusable), `user-project` (per-project; pass `?conversation_id=`). JWT-protected. Execution is chat-driven ("use the `<name>` skill"), no separate run endpoint |
| `/v1/broker/connections/{id}` | DELETE | Revoke a brokerage connection |
| `/v1/conversations` | GET | List conversations (projects), most-recently-updated first. **LEGACY/UNUSED** — accounts is the authoritative project registry; the frontend lists from accounts |
| `/v1/conversations` | POST | Create a conversation (agent mints the id, deduces a name). **LEGACY/UNUSED** — accounts mints project ids; new chat threads arrive with an accounts-minted `conversation_id` that `/v1/chat` materialises via `conversations.ensure()` |
| `/v1/conversations/{id}` | PATCH | Rename a conversation; 404 if absent |
| `/v1/conversations/{id}` | DELETE | Permanently delete a project's agent-side folder via `conversations.delete()` (path-safety guard refuses anything outside the projects base); 204 on success, 404 if the agent never materialised it. Accounts deletes its own project record separately |
| `/v1/conversations/{id}/history` | GET | Replay a conversation's `messages` and `commentary` audit trail; plus the per-model `usage`. No lifecycle position: `intent`/`track`/`stage`/`maxStage` were removed by DAT-319. Each assistant message carries a per-turn `usage` (tokens+cost) tagged by `conversations.set_last_message_usage`, for the accounts Conversation view |
| `/v1/conversations/{id}/export` | GET | Download the agent half of one project as a versioned zip (code, chat history, project memory, uploads, outputs; regenerable trees excluded and named in the manifest). Accounts bundles it with its own project record. 404 when the box never materialised the folder — a real state, since accounts can hold a record for a project nobody chatted to (DAT-293) |
| `/v1/conversations/{id}/import` | POST | Write that zip back in, as the **caller's** id — accounts mints the id on the target box, and the record inside the archive is retargeted to match. Raw body, staged first; refuses an existing project unless `?overwrite=true` |

⚠️ **Export/import deals in ONE project and nothing else (DAT-325).** Export and import of a whole *user* — every project at once, plus the cross-project memory — was built under DAT-293/300 and then withdrawn: it carried most of the risk and none of the demand. Reviewing its memory merge alone produced nine findings, two of which lost a user's notes (conflict copies that doubled on every backup/restore cycle until the archive outgrew its own ceiling, and an index silently replaced depending on which bullet character the model happened to write). A project's own memory travels inside its archive and is unaffected. Do not reintroduce a user-level archive without a design for merging one user's memory into another box's.
| `/v1/conversations/{id}/outputs` | GET | List the project's downloadable deliverables — files the agent wrote to the project's `outputs/` folder (distinct from `uploads/`), as `{name, type, size, modified_at}`. JWT-protected |
| `/v1/conversations/{id}/outputs/{filename}` | GET | Download one deliverable as a `FileResponse` from `outputs/`. Path-safety-guarded (refuses anything resolving outside `outputs/`); JWT-gated; 404 if absent |

Every endpoint except `/health` and `/bootstrap` is gated by the
`require_bootstrapped` dependency and returns 503 until the accounts bootstrap
push lands.

## SSE Event Types

| Event | Description |
|-------|-------------|
| `init` | Session initialized |
| `title` | Summary-generated project title (`{conversation_id, name}`). Emitted once on the first turn of a new conversation after `generate_title()` summarizes the first message and renames the project; Yukti adopts it over the provisional `deduce_name` |
| `content` | Text content chunk |
| `thinking` | Agent reasoning (`{text}`). Requested explicitly via `thinking={"type":"adaptive","display":"summarized"}` — on Opus 5 `display` defaults to `omitted`, so blocks arrive empty while still being billed. **ASCII-folded** (`_ascii_fold`) before it is emitted or persisted: it is the API summarizer's prose, which no prompt rule reaches, and accounts stores the trail ASCII-encoded. Also **persisted** as a `thinking`-kind commentary entry, so it replays from `/history` instead of being live-only |
| `tool_use_start` | Tool invocation started |
| `tool_result` | Tool execution result. Carries `result_tokens` — the weight of the **full** result, measured before `_DETAIL_OUTPUT_CAP` truncates it for display, because the whole result is what lands in the prompt and is re-read on every remaining round of the turn (the client only ever sees the capped text, so it cannot recompute this) |
| `commentary` | A line for the workspace's per-turn **activity rail** (`{text, kind}`). Machine tool-labels (notable Bash + MCP calls) carry `kind` `muted`/`notable`/`check`/`error`; the agent's own **work-narration** (a text burst followed by a tool call) carries `kind` **`narration`** so the frontend renders it a shade brighter than the tool-labels. A `kind` of **`step`** is the per-round cost badge (empty text; carries `usage` = `{new, carried}`), and **`thinking`** is the model's reasoning. Every entry carries the **`step`** it belongs to; a tool-label entry also carries `call_tokens` (what the CALL put into the prompt — for `Write`/`Edit` the model generates the whole file into the call, so a result-only figure reported ~nothing for the most expensive thing in the step). Also appended to the conversation's commentary audit trail (**uncapped** — commentary is the analytics record accounts persists) |
| `ticker` | The conversation's **context size** for the live status ticker (`{tokens}`). Emitted once per model round as `new + carried` — the whole prompt at that step, so it is exact and needs no summing. The field name is kept for older clients but its **meaning changed**: it used to be a running `input+output` tally, which reads in the tens once the prefix is cached. Gated on a round actually being new, because the SDK repeats one round's usage across every message of that round (the old per-message accumulation was double-counting) |
| `result` | Final result with metadata |
| ~~`stage`~~ | **REMOVED (DAT-319).** It carried the project's inferred intent, per-intent track and the stage within it, which existed only to drive the workspace stepper and was wrong more often than right (people work in a spiral). What each CALL did is now classified per call and pushed to the metering gateway; see **Activity per call** below. Yukti's stepper loses its marker until DAT-320 replaces it with the activity mix |
| `usage` | Per-model token/cost/tool usage, emitted at turn-end: `{conversation_id, usage, model, activities}` where `usage` = cumulative `{totals, by_model, context_tokens, updated_at}` and `activities` is the LIST of kinds of work this turn's calls were classified as (a list, not a cost split). Sourced from `ResultMessage.model_usage` (one delta per model the turn actually used, idempotency-keyed per model), plus the Haiku sidecars folded in via `usage_sink` (`generate_title`, `analyze_satisfaction`, `classify_environment_intent` and the activity classifier). Falls back to the flat `usage` if the CLI emits no `model_usage`. Also reported to accounts (`POST …/projects/{id}/usage`, JWT-forwarded, idempotency-keyed) under the placeholder stage `Build` until accounts reads the gateway's activity telemetry (DAT-318) |
| `artifact` | A deliverable the agent wrote to the project's `outputs/` folder this turn (`{conversation_id, name, type, size}`). Emitted post-stream by diffing the `outputs/` snapshot taken before the turn against the snapshot after — one event per new or changed file — so the frontend can offer a download. Best-effort; never breaks the turn |
| ~~`descriptor` / `env_status`~~ | **REMOVED (DAT-234/DAT-235).** Both were snapshots of BOX state riding a turn stream, so a workspace that had not run a turn knew nothing about its deployment. The workspace now polls `/health`, whose `foundry` block carries readiness, datasets, type, symbols, broker and mode; the descriptor goes agent-to-accounts directly instead of by way of the browser. Nothing about a deployment is published as an event any more |
| `scorecard_update` | Test results (for frontend) |
| `chart_data` | Chart data push (for frontend) |
| `error` | Error occurred |
| `done` | Stream complete |

## Cloud deployments on the user's behalf (DAT-305)

The local foundry stops when the box sleeps. A user who wants their environment kept up (paper trading
round the clock) can have it deployed to Datafye's cloud, through four in-process tools on the
`deployments` MCP server (`_build_deployment_mcp`), offered only with a forwarded identity:

| Tool | Does |
|---|---|
| `deploy_environment(name?, version?)` | `POST /deployments` with the descriptor of THIS project's local foundry (`_fetch_deployment_state`), `project_id` = the conversation id; the default name is `<username>-<project tail>` (the username is shortened, never the tail) |
| `deployment_progress(deployment_id, job_id, offset, seconds)` | follows the job's server-sent event stream (`GET .../jobs/{job}/events`) for up to `seconds` (max 600) and returns status, ended or not, and the log's tail |
| `list_deployments()` | the user's deployments and whether they may create one |
| `deployment_operation(deployment_id, operation, version?, system?, confirm_name?)` | stop, start, upgrade (optionally one system), deprovision (needs `confirm_name`) |

- ⚠️ **The user's OWN session JWT, never an agent token** (the DAT-305 decision): the deployment is owned by
  the user, and accounts decides whether they may deploy at all (an admin's per-account grant, decided
  2026-11-24; spending also needs the owner's grant). A refusal reaches the model in accounts' words and
  the prompt tells it to relay it, not retry or route around it.
- **What is deployed is the ENVIRONMENT**, never the user's app (DAT-475) and never live: accounts
  refuses a `live` descriptor at every launch, whatever this sends.
- ⚠️ **The box has ONE foundry, shared by every project on it**, so what is running may be another
  project's. `deploy_environment` deploys only when the running descriptor equals (as parsed YAML) the one
  accounts recorded for THIS project (`GET /accounts/{u}/projects/{id}`, `deployment_descriptor`, which the
  agent reports whenever a project's environment changes), and refuses a project that never recorded one
  (review of #75: it would have shipped another project's environment under this one's name).
- ⚠️ **Deprovision is guarded in the tool, not only the prompt**: it needs `confirm_name`, checked against
  the deployment's name read from accounts before anything is sent.
- ⚠️ **Ids from the model are checked (`dep-<n>`, `job-<n>`) before they become URL path segments**: they
  are sent with the user's session, and a crafted id (`../accounts/...`) would reach another route as them.
- **Nothing here raises.** A transport failure or an unreadable answer becomes text, and a create or an
  operation whose request may have arrived says so and points at `list_deployments` rather than inviting
  a blind retry (which could create a second deployment). A 401 is reported as the session having expired,
  not as a refusal (the next message carries a fresh session). A stream that breaks after a status says it
  broke and what it last saw; a window with no status says the status is unknown, never "queued".
- **A deploy takes 20-30 minutes and runs on accounts**, so `deployment_progress` is a bounded look, not a
  wait for the end: the model relays a sentence and can call again with the returned offset, and a turn
  that ends mid-deploy loses nothing (`list_deployments` finds it later). A stream accounts ends at its
  3-hour limit says `reconnect`, which is reported as still running, never as ended.
- The prompt section **CLOUD DEPLOYMENTS** says when to offer it and that it needs the user's explicit
  go-ahead; deprovision is confirmed by name.
- `cloud_deployments.py` is plain async functions of (base, token, ...), each returning text written for
  the model. `tests/cloud_deployments.py` drives them against a stub accounts serving real HTTP and a
  real event stream, and the deploy tool's project check through its real handler
  (`python3 tests/cloud_deployments.py`, with the venv's Python); mutation-checked (one equivalent
  mutant: the watch deadline is enforced twice).

### The agent's own identity, so accounts can hold its destructive calls (DAT-498 slice 3)

Every call this agent makes to accounts goes with the user's own session, which accounts never holds. So a model
acting through these tools could deprovision a deployment with nobody asked. Accounts now holds a call made THROUGH the
agent like an MCP connection's, for the owner's approval in the console, once the agent says it is the agent.

- **The bootstrap token carries `agent_identity`**, an opaque string accounts signed for this user's Yukti.
  `/bootstrap` hands it to `auth.set_agent_identity`; it is held in memory only (every bootstrap re-sends it).
- **`auth.accounts_headers(token, extra)` builds the headers for EVERY call to accounts**: the session, plus
  `X-Agent-Identity` when there is one. All eight call sites (the deployment tools, the event stream, the usage,
  satisfaction, descriptor, intent and feedback reporters, the deployment-token mint, the ConnectTrade write-back) go
  through it, so no call reaches accounts as the user's own. With no claim (an older accounts) no header is sent.
- **A held call answers 202, like a queued job, and has NOT run.** `cloud_deployments._held` recognises
  `{"status":"held"}` on create and on an operation, and tells the model it waits for the owner's approval in the
  console, with the link, and not to repeat it. Read as a job, it would be followed with `deployment_progress` forever. It carries the
  held call's id, and tells the model to check `list_deployments` once the user says they have decided.
- ⚠️ **A refused identity is never dropped.** A 401 whose `error` FIELD is `AgentIdentityRefused` (accounts re-keyed,
  or the identity is not this agent's; `auth.is_identity_refusal`, never a substring of the body) is noticed by
  `auth.observe_accounts_reply` after every accounts call, and `/health` reports **`agent_identity_refused: true`**;
  accounts' poll then re-pushes ONLY the bootstrap token, which carries a fresh identity. Dropping it instead would
  send the next calls as the user's own, never held, which is what the refusal exists to stop. A session that merely
  ended (`Unauthorized`) is not a refusal, and the model is told the two apart.
  - ⚠️ **`bootstrapped` stays true.** The agent IS bootstrapped and chat works; reporting false would tell the workspace
    the box is starting (review of #81).
  - ⚠️ **A refusal clears only on a DIFFERENT identity**, and after `MAX_IDENTITY_REFUSALS` (3) fresh identities refused
    in a row the agent stops asking (logged at ERROR): accounts is then issuing identities it cannot verify, and asking
    every poll would only loop. Its calls to accounts keep failing closed until that is fixed. A successful call resets
    the count.
- **What accounts holds**: destructive calls by default (deprovision, ...); the owner can set the agent to `none` on
  the approvals page. Never writes, so the reporters' routine calls are never held. Only the owner decides, and never
  through this agent: accounts refuses a decision that carries the agent's identity.
- ⚠️ **It labels the calls this agent's code makes**, which is the only way its model reaches accounts: the session is
  held in this process and is not in a tool's environment. The `DATAFYE_DEPLOYMENT_TOKEN` a tool can see has the
  `credentials` scope, which cannot reach the deployment routes. A tool ever handed an accounts credential of its own
  would need the label carried inside that credential, a later slice.
- Tests: `tests/cloud_deployments.py` (the header, the held answers, the refusal and `/health`), mutation-checked.

## Activity per call (DAT-319)

There is **no project lifecycle** any more. A project used to carry an inferred `intent`, a
per-intent `track` of stages and a `stage`/`maxStage` position, classified once per turn and used
as the key the turn's WHOLE cost was filed under. That conflated two things: what the project is
doing overall (unknowable, because people move between exploring, building and validating
continuously) and what a given call cost.

**`activity.py` labels each model CALL instead**, from that call's own evidence, and tells the
metering gateway, which holds each usage record until it is labelled (DAT-317):

```
gateway meters each call, holds the record   ─┐
agent buffers evidence per call               │  joined on message_id
agent classifies a batch (one cheap call)     │
agent POSTs /gateway/label                   ─┘  → gateway releases the record, labelled
```

- **One flat vocabulary**: Explore, Design, Build, Backtest, Validate, Deploy. No per-intent tracks.
  `Deploy` covers going live for every artifact (real money, publishing a signal, standing up a
  dashboard), so `Ship` is gone; `Explore` absorbs one-off research and questions about Datafye, so
  `unclassified` keeps meaning "labelling broke". The agent's own sidecar calls are labelled
  **`Platform`** without asking a model.
- **The traps are named in the prompt** (`activity._PROMPT`): a backtest is not Validate, advice about
  going live is not Deploy, a bare acknowledgement takes the activity of what it wraps up.
  `tests/activity_classifier.py` checks them against a real model (a cent a run).
- **Batches go on whichever comes first**: 25 calls, the oldest call passing 30 s
  (`DEFAULT_AGE_SECONDS`; 60 s before DAT-482), or the end of the turn. A labelled record goes to
  accounts as soon as its label lands, so this age is how far the activity stepper trails the work.
- ⚠️ **The cadence REPORTED to the gateway is a different number**: `REPORTED_CADENCE_SECONDS`, 60 s,
  so the gateway holds each record 180 s (3x). The hold is not latency (a labelled record is released
  at once); it has to cover the slow path, where a failed classify or push puts its calls back and
  restarts the batch clock. Reporting the 30 s flush age gave a 90 s hold that one timeout overran,
  filing those calls `unclassified` for good. `test_the_default_cadence_is_what_the_gateway_is_told`
  checks the hold covers one failed flush and its retry. A twelve-hour turn therefore still reports within half a minute, and a Stop or crash loses at most the
  unpushed batch (the `finally` in `stream_agent_response` tries even that).
- ⚠️ **Two clocks, and a flush must respect both** (review of PR #60). The SDK hands over a call's
  content blocks as each finishes, but the gateway writes the call's record only when its upstream
  stream ENDS. So a call is held back while it may still be streaming (`_open`), and becomes
  flushable on its stream's `message_stop` (`labeller.settle()` in `main.py`), on its thread's next
  call, or at turn end. ⚠️ **Per THREAD** (`parent_tool_use_id`): subagents run in parallel on one
  stream (rare here, since `Task` is discouraged, but not prevented), so one thread's new call or
  `message_stop` says nothing about another's. Flushing an open call classified it on half its evidence, pushed a
  label the gateway could not match yet, and paid to classify its later blocks a second time.
- **A ticker asks "is a batch due?" every few seconds**, not only when a model message arrives.
  During a long tool run (a backtest, a history fetch, a provision) no message arrives, and without
  the ticker labels sat past the gateway's hold and were released `unclassified`.
- **`unmatched` and `in_flight` labels get exactly ONE retry.** A label can beat its own record to
  the gateway; an in-flight record becomes labellable again if its delivery fails. A label still
  unmatched after its retry is a real join failure and is logged, not retried forever.
- **Answers are matched to calls BY NUMBER, and a call left unlabelled is re-asked ALONE (DAT-370).**
  The classifier replies `{"1": "Build", "2": "Explore", ...}` (`activity._parse_labels(text, count)`).
  A positional list of the wrong length cannot say which call it skipped, so it used to discard the
  WHOLE batch: on u1's first labelled run two "2 labels for 3 calls" replies filed 6 of 76 calls
  `unclassified`. Now a missing or out-of-vocabulary answer costs only its call, and `_classify`
  re-asks each such call on its own (`_ask([call])`; a one-call question cannot be matched to the
  wrong call), bounded at `MAX_SINGLE_RETRIES` (8) per batch. A list is still read only when its
  length is exact. A call that was already asked alone is not re-asked.
  - ⚠️ **The first transport failure in a re-ask STOPS the loop.** Each ask can cost a 20 s timeout,
    so carrying on held the batch's good labels (and every newer call) past the gateway's hold. That
    call and the ones not yet asked are returned as indexes to requeue (`_classify` returns
    `(labels, requeue)`), pushed back by `_flush` for the next pass: an ABSENT answer is retried, only
    a WRONG one is not. `_requeue` keeps them in their original order.
  - `_ask` is the ONE network call; `tests/activity_labelling.py`'s stub replaces only it, so the real
    numbering, re-ask and requeue logic is what the offline suite tests.
  - The end-of-turn log line reports `N call(s) re-asked on their own (M recovered)` and
    `batch(es) unreadable` (a reply that would not parse at all).
  - The prompt also says the call that RUNS a backtest, or reads its results, is Backtest even if it
    fixed a small error first. The u1 run had no Backtest label; a synthetic case passes with or
    without that line, so that miss's real cause is unconfirmed.
  - Released in **2.0.54** and verified on u1 (2026-10-13): 41 calls, 40 labelled, the only
    `unclassified` call the session opener, Backtest and Validate both present.
- **The end-of-turn settle-up passes until nothing is owed** (at most `MAX_FINAL_PASSES`), and a
  retry waits `UNMATCHED_RETRY_SECONDS` however soon the turn ends after a mid-turn push. Anything
  still owed is logged. Two fixed passes used to drop whatever the second one produced, silently.
  ⚠️ It stops after a SECOND transport failure IN A ROW (a timeout, a 429, the gateway down): one immediate
  retry absorbs a blip, but passing again during an outage only repeats a 20 s timeout while the
  user's turn waits to complete.
- **A subagent's thread is also settled when its Task RESULT arrives** (the stream loop settles the
  `tool_use_id` of every tool result). A subagent's last call has no next call in its own thread, so
  without this it stayed open whenever its `message_stop` never came, and its record expired.
- ⚠️ **The agent classifies; it does NOT apportion usage.** `ResultMessage.model_usage` is per model
  per turn, so any per-activity split computed here would be an estimate competing with the
  gateway's measurement. Usage stays **per model per turn** (`by_model`), and accounts files it
  under the placeholder `Build` until DAT-318 derives activity from the gateway's telemetry. This
  is SUT-114's final design (its commit `af4c72c` reversed an earlier apportionment); DAT-319's own
  acceptance criterion predates that decision.
- ⚠️ **`main.py` imports the module as `activity_labels`.** `main.py` also defines the
  `POST /v1/activity` handler `activity()`, which rebinds the name at import and turns
  `activity.Collector` into an AttributeError on the first turn. `tests/activity_labelling.py`
  asserts the alias.
- **Not classified on a self-hosted box** unless `DATAFYE_AGENT_CLASSIFY_ACTIVITY=1`: with no
  gateway there is nothing to label, and classifying would spend the user's key on something they
  did not ask for.
- **Old records keep their numbers.** A pre-DAT-319 record's `stage|model` cells are folded into one
  cell per model on read, SUMMED (they are what a bill was built from). Its four lifecycle keys are
  left on disk and ignored.
- **The live-trading gate is unaffected**: `prompt.py` gates on ACTIONS ("confirm ... before going
  live with real money"), never on a stage variable. Its lifecycle prose is static teaching that was
  never fed by the classifier, and still says a non-trading build "ends at Ship" (harmless, but
  out of step with the vocabulary).

### Which project and session a call was for (DAT-314 / DAT-312)

Every model call a turn makes tells the metering gateway its project (the conversation id) and SDK
session, so the gateway can attribute cost per project and a per-session view is complete.

- `activity.CallContext` holds them, **one per turn**. Turns run concurrently as their own tasks, so a
  project id set on the process would attribute one project's calls to another.
- The SDK subprocess gets the project through `ClaudeAgentOptions.env` →
  `ANTHROPIC_CUSTOM_HEADERS: x-gateway-project-id: <id>`, which applies to that invocation only.
  Claude Code sends the session and agent ids itself.
- The direct calls (`generate_title`, `analyze_satisfaction`, `classify_environment_intent`,
  the activity classifier's `_ask`; `git grep direct_call_headers` is the list) send the project,
  session and agent headers themselves. Their agent id is
  `sidecar:<name>`, which tells them apart on the trail. All of them build their headers with
  `activity.direct_call_headers(key, call_context, name)`, and `call_context` is a REQUIRED keyword:
  a new direct model call that skipped it would be the one call the gateway cannot attribute.
- The session id comes ONLY from the SDK's `init` message, never from the id being resumed: if the
  subprocess dies before `init`, the side-calls carry no session rather than the previous run's.
- Off the gateway nothing is sent: the ids are the gateway's business, not the provider's. That is
  asked at EACH call, since a bootstrap can move the box on or off the gateway mid-turn.
- An id that is not ASCII and printable, or is longer than `MAX_PROJECT_ID_LENGTH` (the gateway's limit), is dropped rather than
  sent: `ANTHROPIC_CUSTOM_HEADERS` is newline-separated (a newline would inject a header), and a
  non-ASCII value is not a legal header value (Node refuses characters past U+00FF, so the SDK call fails).
- The project line is ADDED to any `ANTHROPIC_CUSTOM_HEADERS` the box already sets, and replaces
  a project line already there (the gateway reads the first).
- The activity classifier's URL is fixed when the turn begins, so it sends the ids only when THAT URL
  is its gateway, not when the box is on one now.
- `tests/gateway_attribution.py` drives a real turn with the SDK faked and checks the wiring, including
  two turns on different projects running at once (a threaded stub proves their calls overlapped).

## Environment Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DATAFYE_AGENT_ANTHROPIC_API_KEY` | - | Local-dev seed only. The Anthropic key is a *credential* — in production it lives in the encrypted credentials store and is delivered by accounts via `/v1/credentials/update`. This env var only seeds the store the first time it is created |
| `DATAFYE_AGENT_MODEL` | `opus` | Claude model |
| `DATAFYE_AGENT_LOG_USAGE` | - | Set to `1` to dump the raw per-round usage object (and the usage-bearing stream events) from the SDK. **Off by default** — it is one line per model round, hundreds per build turn. Logged at INFO deliberately: the service runs at INFO, so a debug-level line would be silently swallowed and the diagnostic would look broken rather than disabled |
| `DATAFYE_AGENT_TITLE_MODEL` | `claude-haiku-4-5` | Cheap model used only by `generate_title()` to summarize a new project's first message into a title (direct Anthropic `/v1/messages` httpx call, never the main reasoning model) |
| `DATAFYE_AGENT_CLASSIFY_ACTIVITY` | - | Set to `1` to classify each call's activity on a box with NO metering gateway (DAT-319). Off by default: classifying costs one cheap model call per batch, and on a self-hosted box that is the user's own key. With a gateway it is always on |
| `DATAFYE_AGENT_PORT` | `18780` | HTTP port |
| `DATAFYE_AGENT_BOM_PATH` | `/opt/datafye/agent/bom.json` | The BOM the installer writes. Backs `/v1/bom` and `/health`'s **`agent_version`**, which is read ONCE at import into `AGENT_VERSION` — `/health` may only carry facts costing a variable read, and a version cannot change under a running process anyway |
| `DATAFYE_AGENT_VERSION` | - | Fallback for `agent_version` when there is no BOM (a local run). With neither, the field is `None` — never an invented number |
| `DATAFYE_AGENT_WORKSPACE` | `/home/datafye/workspace` | User workspace directory |
| `DATAFYE_AGENT_DOCS_DIR` | `/home/datafye/docs` | Path to Datafye docs |
| `DATAFYE_AGENT_CLI_PATH` | `datafye` | Path to Datafye CLI |
| `DATAFYE_AGENT_SAMPLES_DIR` | `/home/datafye/samples` | Path to datafye-samples (API reference) |
| `DATAFYE_AGENT_ALLOWED_ORIGINS` | `*` | CORS origins |
| `DATAFYE_AGENT_MASSIVE_API_KEY` | - | Massive (Polygon) API key |
| `DATAFYE_AGENT_HWAI_API_KEY` | - | HWAI API key |
## The deployment token the CLI needs (DAT-404)

A deployment carrying a **broker** or the **Precision Alpha** dataset cannot be provisioned without
`DATAFYE_ACCOUNTS_URL` + `DATAFYE_DEPLOYMENT_TOKEN` in the environment: the deploy engine refuses up
front (`LocalBrokerSystemHandler` since DAT-76, `LocalPalphaSystemHandler` since DAT-402). The agent
does not invoke the CLI with a constructed environment — it runs a Claude Agent SDK subprocess that
inherits `os.environ`, and the model issues CLI commands through Bash — so whatever is not in
`os.environ` is not available to a provision.

⚠️ **Nothing here set either variable, so Yukti could not stand up a broker or palpha deployment at
all.** The broker half was a silent, pre-existing break: the agent was never updated when DAT-76
moved the broker to the vault model.

`_ensure_deployment_token` mints one and exports both, on every chat turn, before the SDK subprocess
is spawned.

- ⚠️ **Minted from the USER's own forwarded session**, over the same agent→accounts channel the usage
  reporter and `broker.py`'s ConnectTrade write-back already use. `POST /accounts/{u}/deployment-token`
  is self-or-admin and needs only a login JWT, **no password**. So this is no new credential.
- ⚠️ **The user must never be asked for it, and it must never appear in `/credentials/status` or
  Yukti's Settings.** That is precisely what DAT-399 removed, at a cost of several wasted steps per
  run reasoning out of a blocker that could not be satisfied. Needing a value is fine; needing one
  the person being asked cannot obtain is not.
- ⚠️ **Best-effort and silent on the happy path.** It runs on every turn, so raising would fail a
  conversation over a variable most turns do not need. A deployment that actually needs it gets a
  clear refusal from the CLI naming both variables.
- ⚠️ **Both go in together, or neither.** A token is useless without knowing which accounts service
  issued it, and a stale URL beside a fresh token sends the fetch to the wrong place.
- **Refreshed inside a day of expiry** (the token is 90 days; a box can outlive one). An expiry that
  cannot be parsed is treated as expired, so a malformed token is replaced rather than trusted
  forever.
- ⚠️ **Skipped with no forwarded identity** (a self-hosted run), which is correct rather than
  degraded: there is no account to mint against, so palpha and broker deployments are simply not
  available there. Same guard as `broker.py`'s write-back.

⚠️ **The four `CONNECTTRADE_*` exports to the CLI are GONE.** Nothing had read them since DAT-76:
the deploy engine reads none of them, and the `connecttrade_*` strings in the platform are **provider
names in the accounts fetch**, not environment variables. The agent was exporting four values nothing
consumed while omitting the two that are mandatory. ⚠️ The `DATAFYE_AGENT_CONNECTTRADE_*` **inbound**
variables below are a different thing and still live — they seed the credential store in local dev.

**Tests:** `tests/deployment_token.py` (offline, run by hand like its siblings). ⚠️ **Run it with
`.venv/bin/python` or `python3`** — `python` on the dev Mac is **2.7.18**, and under it the suite dies
with a `SyntaxError` in its own f-strings, which looks exactly like a failing test and is not one. A
whole mutation run was invalidated by this before it was noticed: every mutation "failed" identically
because none of them ran.

| `DATAFYE_AGENT_CONNECTTRADE_CLIENT_ID` | - | ConnectTrade client ID — **local-dev seed only**; in production accounts pushes it as the `connecttrade_client_id` credential (see Broker-Credential Foundation) |
| `DATAFYE_AGENT_CONNECTTRADE_CLIENT_SECRET` | - | ConnectTrade client secret — local-dev seed only; pushed by accounts as `connecttrade_client_secret` in production |
| `DATAFYE_AGENT_CONNECTTRADE_USER_ID` | - | ConnectTrade user ID — minted by the agent on first broker-link and written back to accounts; this env var only seeds local dev |
| `DATAFYE_AGENT_CONNECTTRADE_USER_SECRET` | - | ConnectTrade user secret — minted + written back like the user id |
| `DATAFYE_AGENT_GITHUB_USER` | - | Personal GitHub username (optional) |
| `DATAFYE_AGENT_GITHUB_TOKEN` | - | Personal GitHub token (optional) |
| `DATAFYE_AGENT_GITHUB_ORG` | `datafye` | GitHub org for algo repos |
| `DATAFYE_AGENT_MCP_SERVERS_ADDITIONAL` | `[]` | Additional MCP servers (JSON) |
| `DATAFYE_AGENT_CONNECTTRADE_API_URL` | `https://api.connecttrade.com` | ConnectTrade REST base URL |
| `DATAFYE_AGENT_BROKER_REDIRECT_URL` | `https://yukti.datafye.ai/broker-callback.html` | OAuth redirect target — the static page that tells the parent window OAuth finished. ⚠️ **This defaulted to `https://developer.datafye.io/broker-callback.html` until DAT-224, and that domain does not resolve at all.** The installer never sets this var, so every box in the fleet used the dead value and brokerage linking (the first step of the entire trading path) was broken everywhere. See *A default pointing at a domain we no longer own* below |
| `DATAFYE_AGENT_BROKER_STATE_FILE` | `~/.datafye/agent/broker_user.json` | Where the ConnectTrade user_id / user_secret are persisted (TODO: migrate to accounts-manager) |
| `DATAFYE_AGENT_DEPLOYMENT_API_URL` | `http://local-foundry-dev-api.datafye.local:7776` | Datafye deployment REST API base URL. Read by `foundry.py`'s background observation (readiness, datasets, type, and since DAT-233 the descriptor's symbols/broker/mode), and after a chat turn to report the descriptor to accounts (`GET .../deployment/{descriptor,datasets,symbols}`) |
| `DATAFYE_AGENT_STATE_DIR` | `~/.datafye/agent` | Single root for ALL per-user writable state (credentials, projects, user-skill plugin, user memory). Relocate everything with one var — used by local tests to avoid polluting `~/.datafye`. Each narrower var below still overrides when set |
| `DATAFYE_AGENT_PROJECTS_DIR` | `<state>/projects` | Base dir holding one FOLDER per project. ⚠️ No fallback to the older `DATAFYE_AGENT_STRATEGIES_DIR` / `DATAFYE_AGENT_CONVERSATIONS_DIR`, and no migration — see *Projects, not strategies* |
| `DATAFYE_AGENT_SYSTEM_PLUGIN_DIR` | `<app>/plugins/datafye` | Read-only system-skill plugin (ships with the app clone) |
| `DATAFYE_AGENT_USER_PLUGIN_DIR` | `<state>/plugins/user` | Writable user-global skill plugin (agent authors skills here) |
| `CLAUDE_CODE_DISABLE_AUTO_MEMORY` | `1` (set by the agent) | Disables the `claude` CLI's own auto-memory so the agent runs ONE explicit memory model (see Key Design Decisions). Not a `DATAFYE_` var; `os.environ.setdefault` in main.py, overridable |
| `DATAFYE_AGENT_WARM_DATA_WINDOW` | `600` | How recent a service's activity must be for the environment to count as working. A third of the 30-minute idle threshold, so it can never dominate the dormancy decision. **0 or less switches environment-based warmth off entirely** — handled agent-side, because the platform reads `activeWithinSeconds == 0` as "use my default of 300", so forwarding a zero would give a *shorter* window rather than none. The hook for when environments move to the cloud and a local foundry should stop blocking dormancy; the in-flight signal is unaffected |
| `DATAFYE_AGENT_WARM_REFRESH_INTERVAL` | `60` | Seconds between warm-signal probes. Cached so `/health` never waits on the deployment |
| `DATAFYE_AGENT_WARM_PROBE_TIMEOUT` | `15` | Bound on the aggregate activity call |
| `DATAFYE_AGENT_FOUNDRY_OBSERVE_INTERVAL` | `20` | Seconds between background foundry observations. `/health` serves the latest snapshot rather than probing on the request, so **this is the binding constraint on freshness, not the reader's poll interval** — a UI polling every 15s against a 60s snapshot re-reads one value four times (was 60, lowered for DAT-234). Safe to lower because `observe_forever` sleeps AFTER each pass, so passes cannot stack. ⚠️ The **in-flight** half is exempt: it is read live from the DAT-183 marker on every `/health` call, so "an operation is running" is never stale |
| `DATAFYE_AGENT_FOUNDRY_PING_TIMEOUT` | `40` | Bound on the per-dataset health ping. Deliberately ABOVE the deployment API's own 30s reply timeout: a dead service makes the API wait that long, and bounding below it would turn every partial environment into "not answering at all" |
| `DATAFYE_AGENT_RUN_DIR` | `~/.datafye/run` | The CLI's run directory, where the DAT-196 lock and the DAT-183 in-progress markers live. Read (never written) to tell whether an environment operation is in flight. Not under the agent state root — it belongs to the environment, which outlives this process |
| `DATAFYE_AGENT_FOUNDRY_STOP_TIMEOUT` | `240` | Upper bound (seconds) on the graceful environment stop. Deliberately BELOW accounts' own 300s read timeout so the agent is what expires and can answer with which outcome happened |
| `DATAFYE_AGENT_MAX_IMPORT_MB` | `512` | Ceiling on an uploaded archive (DAT-293). Enforced by `main._read_capped_body` **while the bytes arrive**, and again in `project_archive` for a direct caller |
| `DATAFYE_AGENT_MAX_EXPANDED_MB` | `2048` | Ceiling on what an archive expands to, checked entry by entry during extraction — the compressed size bounds nothing on its own (a zip bomb is small) |
| `DATAFYE_AGENT_MAX_EXPORT_MB` | `1024` | Ceiling on what an export may carry. The memory export **measured this and then never looked at it**, so an oversized tree was archived anyway and failed further down the line as an unexplained `unavailable` |
| `DATAFYE_AGENT_CREDENTIAL_PUSH_AUTH` | `enforce` | DAT-510. `enforce`: refuse a credential push that fails the check (401; 503 when the JWKS is unreachable). `report`: check every push, log and show the verdict on `/health`, apply it anyway; only for an accounts older than 1.0.83. **Unset, empty or any other value means `enforce`.** The installer never writes it, so an upgraded box runs the default |
| `DATAFYE_AGENT_JWT_LEEWAY_SECONDS` | `60` | Clock-skew tolerance applied to time-based JWT claims (iat/nbf/exp) when verifying accounts-signed tokens — avoids "token not yet valid (iat)" failures from clock drift |
| `DATAFYE_UPGRADE_INACTIVITY_WINDOW` | `120` | Auto-upgrade idle gate (seconds). `upgrade-check.sh` proceeds only when `now - last_chat_activity_at >= this` (plus `running_jobs==0` and `active_proxied_apps==[]`); otherwise it defers to the next tick. See *Auto-upgrade never restarts mid-turn* |
| `DATAFYE_UPGRADE_JITTER_SECONDS` | `60` | Random pre-download sleep in `upgrade-check.sh` to spread fleet load on `downloads.n5corp.com` (single origin/no CDN) |
| `DATAFYE_AUTO_UPGRADE` | - | Set to `1` by `upgrade-check.sh` when it runs the freshly-downloaded `install.sh`. Arms the last-moment `running_jobs` re-check at the top of `install.sh` that aborts a mid-turn restart. Unset on fresh/manual installs (never blocked) |
| `DATAFYE_AGENT_MAX_BUFFER_SIZE` | `16777216` | The SDK's `max_buffer_size` (DAT-204) — the largest single message accepted off the CLI's stdout. The SDK default of 1 MB is small enough for one chart to exceed, and exceeding it ends the **turn**, not just the tool call. `READ_REFUSE_BYTES` (half this) is where `guard_oversized_read` refuses a `Read` outright |
| `DATAFYE_AGENT_INIT_TIMEOUT_MS` | `180000` | How long the SDK waits for the CLI to answer `initialize` (DAT-47), passed as `CLAUDE_CODE_STREAM_CLOSE_TIMEOUT`; a usable value already set there wins. Anything that is not whole milliseconds >= 60000 (empty, `3m`, `180`) falls back to 180000 with a warning, because the SDK `int()`s it every turn |
| `DATAFYE_AGENT_BASH_MAX_TIMEOUT_MS` | `1800000` | The value `main.py` puts in the harness's own `BASH_MAX_TIMEOUT_MS` (DAT-203) — the ceiling on how long a foreground Bash command may run before the harness moves it to the background. 30 minutes, clearing the ~17-minute cold provision. A pre-set `BASH_MAX_TIMEOUT_MS` wins over both. See *Long environment commands run in the foreground* |

### A default pointing at a domain we no longer own (DAT-224)

`broker.py`'s `BROKER_REDIRECT_URL` defaulted to
`https://developer.datafye.io/broker-callback.html`, and **that domain does not resolve**.
Nothing sets the override, so every box sent a user linking a brokerage through
ConnectTrade's OAuth flow to a host that answers nothing.

The default was correct once: the workspace and the public site were one app on
`developer.datafye.io`, the workspace was later extracted into **Yukti** on its own
domain and the old host retired, and this default was left behind. The callback page
went with the workspace and is live at `https://yukti.datafye.ai/broker-callback.html`.

⚠️ **It survived because nothing fails until a real user links a real brokerage.** The
agent builds the URL, hands it to ConnectTrade and returns 200, so every test short of
completing an OAuth round trip passes, and the one component that would notice is the
**user's browser**, at the far end of a redirect nobody on our side observes.

⚠️ **A default pointing at a domain we no longer own is worse than no default.** An unset
value would have failed loudly at startup instead of silently at the worst possible
moment. The dead host is also retired from the 14 README references (including the tier
table, which told readers to point `developer.datafye.io` at a self-hosted agent), this
file, `PROJECT.md`, and the nginx placeholder page the installer writes.

Found by pulling on a domain mismatch between a CNAME and a `CLAUDE.md` in a *different*
repo. Worth remembering: **the doc discrepancy was the visible end of a broken product
path.**

### Presence: a reading user is still a user (DAT-169)

The accounts idle monitor measures idleness from `last_chat_activity_at`, and that field only ever advanced when a **chat turn** ran. So a user reading a backtest result, studying a scorecard, or thinking for half an hour looked exactly like a user who had closed the tab — and their box dormed underneath them.

`POST /v1/activity` is the fix's agent half: it bumps the same timestamp a turn does, without running one.

- **Deliberately the same field**, not a peer. The monitor's question is "when was this box last of use to somebody", and reading answers it as well as typing does; a second field would only make accounts take a `max` over two for no gain.
- **It only ever PREVENTS dormancy, never reverses it** — a stopped box cannot receive a heartbeat, so waking stays the auto-wake path's job.
- **⚠️ Visible tabs only, and the agent cannot enforce it.** That is the frontend's half of the contract: a hidden tab that kept pinging would pin every abandoned browser session's box awake forever, and dormancy would stop saving anything. The Yukti SPA gates on `document.hidden`, stops the interval when the tab goes away, and self-clears on sign-out (a tick with no token means the session is over). It also starts from the sandbox-state handler rather than only from `visibilitychange`, or a user who never switches tabs would send nothing at all.
- **Cheap by construction** — one assignment, no I/O. Every open tab calls it on an interval, so anything more would be a per-user background load whose only purpose is to say "still here".

**This is one of two guards and does not substitute for the other.** The heartbeat keeps a box warm for a present *user*; the warm signal below keeps it warm for active *work*. A provision running while nobody watches needs the second; a user reading while nothing runs needs the first.

**⚠️ The payoff is a threshold change that has NOT been made.** Datafye sits at 30 minutes (`datafye.accounts.idle.threshold.minutes`) precisely because it lacked this; N5 runs 10 because it has one. Lowering it is deliberately a separate, later step — doing it before the heartbeat is deployed everywhere would make the problem worse, not better. Note it would also invalidate the arithmetic behind the warm-signal window, which is documented as a third of the threshold.

### The warm signal: why a box refuses to sleep (DAT-184)

Accounts' idle monitor stops a box nobody has **chatted with** for 30 minutes. That is the wrong question, and on u1 it stopped a sandbox **sixteen minutes into a foundry provision** — nobody had typed anything, so by the only measure available the box was idle. It was not. On wake `--restart unless-stopped` restored the containers with the applications never deployed.

`warmth.active_work()` fills `/health`'s `active_proxied_apps`, which accounts **already** treats as busy in both places that matter (`agentBusy`, the pre-stop re-check; and `idleSnapshot`, the admin countdown). The plumbing was live and inert the whole time — the agent had always sent `[]`. **Filling the existing field rather than adding one means no accounts change and no coordinated deploy.** Values are self-describing (`env:data-flowing`, `env:provision`) because they surface raw in the admin panel and in logs, where a bare `true` tells an operator nothing about *why*.

Two signals today:

- **Data flowing** — one call to `GET /deployment/activity?activeWithinSeconds=N`, which fans out across every deployed dataset's feed/agg/history/reference **inside the platform** and returns a single verdict against the window we supply. The agent does not fan out over HTTP, and no threshold is baked into the platform. Cached and refreshed on a timer, never on the `/health` path.
- **A lifecycle command in flight** — the DAT-183 marker with a liveness check, read **live** rather than cached: it is a couple of small local files, and this is the signal covering a 17-minute provision, where being a minute stale at the wrong moment is exactly the u1 failure. **A hung command counts as warm on purpose** — a box with a wedged CLI is precisely the one you want left running so somebody can log in and find out why.

The third category from the ticket — compute the agent started outside a turn — reports nothing, because **there is none to report**: `prompt.py` forbids background execution outright after a backgrounded provision was orphaned with its session (DAT-185), and a turn in flight is already reported as `running_jobs`. The `compute:<name>` label space was reserved for when the agent could run and expose a long-lived app; **that is now live** (DAT-202/219/221): `warmth.running_apps()` globs one `.datafye-app-<port>.json` per app and reports each by name, with the **listening port as the only liveness test** and the marker's pid deliberately ignored.

Three decisions worth not relitigating:

- **⚠️ An idle or empty foundry reports nothing**, and it falls out of the definition rather than needing a carve-out: an empty foundry has no datasets, so no service reports activity. If merely having containers up kept a box awake, **dormancy would stop saving anything at all** — every provisioned sandbox in the fleet would be permanently warm. Verified live against a running, provisioned, idle Synthetic foundry: `active_work() == []`.
- **⚠️ Unreachable is not warm.** "I could not look" must not pin a box awake indefinitely on a probe that may never recover; it matches how accounts treats an agent *it* cannot reach. The case this looks like it loses — a box mid-provision whose API is not up yet — is covered by the in-flight signal, which is local and needs nothing to answer.
- **The window is a third of the idle threshold** (`DATAFYE_AGENT_WARM_DATA_WINDOW`, 600s vs Datafye's 30 min — deliberately *not* the 10 that N5 uses, because Yukti has no presence heartbeat yet), chosen against it rather than picked: long enough that no gap inside genuinely continuous work (a live feed, a replay advancing clock ticks, a fetch reporting progress) reads as cold, short enough that it can never dominate the dormancy decision.

**⚠️ Observation must never count as activity** — the platform guarantees this on its side (health pings, fetch-status polls and the activity reads themselves do not bump the signal, pinned by its own live test), which is what makes it safe to poll this once a minute forever. Without that, the accounts monitor's own polling would keep the entire fleet warm.

### Foundry readiness is DERIVED, not stored (DAT-198)

`/health` publishes a `foundry` block, and the model is handed the state and the reason in its prompt rather than discovering the situation by colliding with it. "Running" used to mean this Python process answers `/health` — a real fact, and almost useless: the agent can be perfectly healthy on a box whose foundry is half-built, wedged, or absent. On u1 that gap put a user's request onto a box three minutes into its first provision, and the agent had *already logged* `Datafye API MCP: NOT REACHABLE` fifteen seconds earlier. The information existed; nothing consumed it.

**Readiness is derived from three inputs and stored as no single fact:**

| Input | Where it comes from |
|---|---|
| **intent** | accounts, pushed to `POST /v1/foundry/intent`, cached at `~/.datafye/run/foundry-intent.json`. **Absent means running** |
| **in flight** | the DAT-183 marker, read with a liveness check (`in_flight_holder`) |
| **observed** | are the applications *answering* — interrogated, cached, refreshed in the background |

`derive()` combines them, and is a pure function precisely because the truth table is the part that is easy to get subtly backwards.

**⚠️ The first version stored readiness as one fact that every lifecycle command wrote.** It shipped and was reverted (`datafye-deploy` PR #11). The bug: an engineer SSHes in to debug and runs `foundry local stop`, the engine records `intended=stopped`, and the box then stays down on *every subsequent boot* — a debugging action promoted into standing policy by a component with no way to tell the two apart. **"An operation is in flight" is a fact about a process; "this box should have a running foundry" is a policy decision**, and the component performing an action is very often not the one that decided it should happen.

Three branches of the truth table are worth stating because the obvious reading is wrong:

- **intent `stopped` is READY**, not unready. A foundry the user asked to stop is in good order; calling it unready leaves the box permanently unhealthy, fixable only by starting an environment they explicitly did not want. It is ready even if observation finds it *serving* — somebody started it by hand, which is more than intended, not less. ⚠️ **But NOT when the environment is wedged (DAT-226)**, see below.
- **in-flight beats everything.** Mid-provision the deployment reports "not serving", which is indistinguishable from a real mismatch — so anything reconciling on that would try to fix an environment that is being built. That is the u1 collision, produced by something trying to help.
- **absent intent means running.** A sandbox exists to host a foundry, so "no deviation has ever been recorded" and "it should be running" are the same statement. Unknown would leave a fresh box permanently unready; stopped would leave it permanently empty.

**The observation is refreshed in the background, not on the request.** Interrogating costs real time when something is wrong, and `/health` is polled by accounts for dormancy decisions, by the upgrade cron every minute, and by the SPA — an agent that goes quiet is indistinguishable from a dead instance. `observe_forever` refreshes on a timer and `/health` serves the snapshot with its age; the in-flight read is cheap enough to do inline, so it is always current.

**⚠️ That background refresh is what buys per-service fidelity from one call.** The health ping asks the API about four services at once, and a *dead* service makes the API wait out its own 30s Rumi reply timeout. The engine dodges that by probing each service separately in parallel, because it sits on a command's critical path; here the refresh can simply afford to wait (`PING_TIMEOUT_SECONDS`, 40s). Bounding it below 30s would collapse every partial environment into "not answering at all", losing exactly the distinction the ping exists for.

**⚠️ Reading the ping right matters three times, and each fails silently in the wrong direction.** A healthy service reports an **empty** status, so a truthiness check reads exactly backwards. A healthy service actually sends `"status": null` on the wire (the ADM string is unset) — `entry.get("status") or ""` folds that in deliberately; the equivalent Java trap is that a plain `asText()` on a JSON null returns the *string* `"null"`. And a response listing **no services at all** is not a pass. The shape is `{"datasets":[{"services":{"<name>":{"status":…}}}],"trading":[…]}` — services is an object keyed by name, nested under per-system groups. All nine payloads `ServiceHealthTest` copied off a live foundry are replayed through the Python parse in the test suite, because the agent and the CLI disagreeing about one box's health would be worse than either being wrong alone.

### A stopped intent must not hide a wedged environment (DAT-226)

The accounts panel showed **"ready"** for a box whose CLI said **DEGRADED** (containers
up, deployment API not answering, services needing a relaunch), and showed no environment
type at all. Two causes.

**`derive()` short-circuited on intent.** The `intent == stopped` clause returned READY
**before looking at the observation at all**, so *any* environment on a box with intent
stopped read as ready, wedged or not. The clause is right about what it was written for:
a stopped foundry found SERVING is still ready, because that is **more than intended
rather than less**. But **"broken" is neither more nor less than intended**: nobody
asked for it, and it should never have been folded in with the other two. It was doubly
misleading here because the intent itself was wrong (DAT-222 below): **a misclassified
intent silenced the one signal that would have exposed it.**

**`observe()` could not tell two silences apart.** A quiet deployment API is all the HTTP
probe sees, so a cleanly stopped foundry and one whose containers are up with a dead API
produced the same answer. There is now **`OBSERVED_ABSENT` distinct from `OBSERVED_DOWN`**,
established by asking the CLI, one subprocess, and only on the path where something is
already known to be wrong. Under intent `stopped`, ABSENT is ready and DOWN is not.

**`env_type` is remembered once read** (`_remember_env_type`). It is read from the
deployment API, which was down, so it went blank exactly when someone is staring at a
broken box asking what kind it is. It is a property of what is **PROVISIONED**, not of
whether it answers, and it cannot change without a rebuild.

⚠️ **A truth table is worth printing in full every time it is touched: the row you break
is never the row you were thinking about.** Printing it caught a regression *this* change
introduced: `intent=running` with nothing provisioned fell through to UNKNOWN, where the
old collapsed-DOWN behaviour had correctly said NOT READY. It has its own branch now.

`CLI_PATH` is threaded through `observe_forever` rather than left to the `"datafye"`
default, so an operator who configured `DATAFYE_AGENT_CLI_PATH` does not get a different
binary on this path than everywhere else.

### The environment reports its TYPE alongside its readiness (DAT-217)

`/health`'s `foundry` block carries **`env_type`**: `foundry`, `trading`, or `null`. The
accounts sandbox list used to stack two subjects in one cell (the BOX's status, and
underneath it the ENVIRONMENT's readiness); giving the environment its own column needs it
to carry its own type.

- **Inferred from the deployed SYSTEMS** (`GET /deployment/systems`), not read from the
  deployment descriptor. The descriptor is more authoritative, but the systems list is one
  call on an endpoint the observation is already talking to. The tell is unambiguous: a
  trading environment stands up `datafye-broker-stocks-system` alongside the data systems
  and a foundry never does.
- ⚠️ **Matched on a SUBSTRING**, because system names carry the version
  (`datafye-api-system-2.0.37`). Comparing whole names would work today and break silently
  on the next release.
- ⚠️ **`null` means "could not tell", never "there is no environment"**, and it is passed
  through `derive()` as null rather than defaulted. A column that renders those the same
  way turns "I could not look" into "it is not working", the exact distinction the
  readiness block exists to preserve. An empty systems list is unknown for the same reason:
  it is a real answer about an environment with nothing in it, but it does not say which
  KIND it would be.

### The readiness block also reports what was ASKED for (DAT-233)

The observation says what is *running*. It said nothing about what was *requested*, so the
symbols, the broker and backtest-vs-paper reached the workspace only as a turn event (see
below). `foundry._descriptor_facts()` now reads `GET /deployment/descriptor` on the same
once-a-minute observation pass and derives **`symbols`** (deduped across the descriptor's
`datasets` sections), **`broker`** (`broker.provider`) and **`mode`**; `_observation()`
carries them and `derive()` publishes them.

- **Only on paths where the deployment API demonstrably answered**, and **skipped entirely
  when no datasets are deployed** — there is nothing deployed to describe, and an empty
  foundry is the ordinary state of a fresh box, not a fault.
- ⚠️ **It deliberately does NOT touch `env_type`.** The descriptor's `mode` would be a
  second, independently-derived answer for a field DAT-217 chose to infer from the SYSTEMS
  actually deployed. **What is running beats what was requested**, and two derivations of
  one field is a disagreement waiting to be reported to an operator as fact.
- **Never raises** — enrichment on a readiness probe must not turn a serving environment
  into an unknown one. Verified against a 404, an empty descriptor, malformed YAML and a
  refused connection. (`foundry.py` gained `import yaml` for it.)

### Deployment state is polled, not published (DAT-234, DAT-235)

The `env_status` and `descriptor` SSE frames are **gone** — deleted at every emit site,
along with the cleared-`env_status` branch and the `transitioning` frame — and
`_derive_env_status` was **deleted rather than left unreferenced**, because it was a second
independently-derived view of an environment the readiness block already describes.

⚠️ **The category error is worth naming, because it is easy to repeat.** Every other frame
on that stream is something that HAPPENED during the turn — `content`, `thinking`,
`tool_result`, `step`, `ticker`, `usage`, `artifact`. These two were **snapshots
of BOX state**, riding a turn stream because that was the pipe that happened to be open.
The consequence: state that exists continuously was published on an occasional trigger, so
**a workspace that had not run a turn knew nothing about its deployment, and one that had
knew something possibly minutes stale.** Deployment state is now read by polling `/health`,
whose `foundry` block carries readiness, type, datasets and (DAT-233) symbols, broker and
mode, refreshed every 20s.

**Losing `transitioning` is an UPGRADE, not a regression.** It announced "Applying..." from
a **guess about a tool name**; the poll reports the operation actually in flight from the
DAT-183 marker, which is a fact — and that half is read live on every `/health` call, so it
carries no observation lag at all.

**The descriptor now goes agent → accounts directly (DAT-235).**
`_report_descriptor_to_accounts()` PATCHes it onto the accounts project record at **both**
points the agent reads the deployment: mid-turn when an environment-changing tool finishes,
and at turn end. Same forwarded-JWT channel as the usage, satisfaction, feedback and
foundry-intent reporters; best-effort, never fails the turn, absent on a self-hosted run.
⚠️ **It used to travel through the BROWSER** — the agent emitted a `descriptor` frame and
the SPA PATCHed it onward — so a **server-to-server fact was recorded only if a tab was
open, stayed open past turn end, and the PATCH succeeded**, and a headless or CLI-driven
change never reached accounts at all.

`_is_env_changing_tool` survives, but **ONLY** to decide when to re-read the descriptor
mid-turn; it no longer drives anything a user sees.

**Deleting outright was safe because Yukti is not released and has no users** — there was no
client to keep working, so no deprecation window, no dual-write and no compatibility shim.
That window closes exactly once.

### Who may change the foundry intent, and how (DAT-214)

Intent is owned by accounts (DAT-198), and working through every actor that can mutate a foundry leaves **exactly one** that may legitimately change it:

| Actor | Changes intent | Why |
|---|---|---|
| Accounts — explicit stop/start | **No** | box-scoped: stopping your sandbox on Friday should not cost you your environment on Monday |
| Accounts — dormancy | **No** | the decisive test; otherwise a box wakes and declines to restore what nobody asked to lose |
| **User, through the model** | **Yes** | the only actor in the conversation, so the only one that knows |
| User, through the Yukti SPA | **No** | its Stop is box-scoped, same as accounts' |
| Operator, through the CLI | **No** | a debugging `stop` is not a policy statement |

So the agent is the sole production caller of `POST /accounts/{u}/sandbox/foundry-intent`, forwarding the **user's own JWT** — the same self-scoped channel the usage, satisfaction and feedback reporters use. The admin console keeps it as a manual override; the SPA never calls it.

**⚠️ The distinguishing factor is not the command.** `datafye foundry local stop` run because the user said *"shut it down for the month"* and the same command run because the model is working around a wedge are **byte-identical**. Inferring intent from the command is precisely the design that shipped and was reverted — it is what promotes a debugging action into standing policy.

**Two mechanisms, because a prompt rule alone will not hold.** The model has to classify a request as policy *and* remember a second action after it has already performed the first, and this codebase has paid for trusting that before: the prompt told the agent how to run long operations and it backgrounded a provision anyway, which was then orphaned with the session (DAT-185).

- **`set_environment_intent`** — a tool on the same in-process MCP server as `submit_feedback`/`submit_satisfaction`. The explicit path, for a decision the user actually stated.
- **`classify_environment_intent`** — a fourth post-stream Haiku sidecar alongside `generate_title`/`analyze_satisfaction` (and, since DAT-319, the activity classifier). It **always runs**, so it does not depend on the model choosing anything.

They cannot fight: `_intent_recorded_this_turn` marks a turn where the tool fired, and the sidecar skips that turn and consumes the mark. **Explicit always beats inferred**, because the model's own statement is better evidence than an inference drawn from the same conversation.

**⚠️ The classifier is deliberately biased towards "no decision"**, and the bias is asymmetric for a reason: a wrong `stopped` leaves the user without an environment, while a missed one only means theirs keeps running — which is the default anyway. Pinned in tests: an unrecognised value, unparseable output, an API failure and a missing key all come back as no decision rather than a guess.

⚠️ **An APP is not the ENVIRONMENT (DAT-222).** A user asked Yukti to build a page, then
said *"cool, kill the app"* and later *"stop the first app"*. `_ENVIRONMENT_INTENT_PROMPT`
read that as a standing decision about their environment and recorded
`foundryIntent=stopped` in accounts. That is not cosmetic: `foundry-boot.sh`'s rule is
**intent stopped means do nothing, whatever the observation**, so the next time that box
dorms and wakes, the foundry stays down and the user has lost an environment they never
asked to lose, exactly the harm the classifier's bias exists to prevent.

- **Neither feature is wrong alone.** The classifier was written when the only thing a
  user could ask to stop *was* the environment; DAT-202 and DAT-219 then gave the model
  user-facing web apps, **a whole new noun that "stop" attaches to**. The prompt's
  negative examples were all environment operations performed as a step in work, so
  nothing in it separated an app from the platform underneath it. A composition failure,
  the same shape as DAT-225's.
- The classifier is now told plainly that an app is not the environment, carries the
  phrasings this actually failed on, and answers `none` when it cannot tell which of the
  two the user meant. Pinned by a check in `tests/test_prompt_audit.py`.
- **It now LOGS ITS OWN REASON whenever it decides.** The `reason` field was always asked
  for and always discarded, so the misfire left nothing behind saying what it thought it
  heard: the only evidence was a changed field in another service. **A decision that can
  leave someone without an environment has to be able to explain itself.**

Everything here is best-effort and never fails the turn, in line with every other agent → accounts reporter, and a self-hosted run with no accounts routing simply does not offer the tool.

### Stopping the environment before the box (DAT-125)

The accounts idle monitor used to call StopInstance on a live sandbox directly. That pulls the floor out from under a running foundry twice over: the Rumi applications are killed mid-write, risking unflushed transaction logs, and the containers are never marked stopped — so `--restart unless-stopped` faithfully restores them on the next boot **with no applications inside**, which is the DAT-171 wedge. It was observed doing exactly that on u1, sixteen minutes into a provision.

`POST /v1/foundry/stop` is the fix's agent half. Accounts calls it immediately before StopInstance, for both the idle `Dormant` stop and a deliberate user `Stop`.

**The reply is a decision, not a result.** `foundry.graceful_stop` returns one of four statuses, and only one of them changes what accounts does:

| status | what it means | accounts |
|---|---|---|
| `stopped` | the environment came down cleanly | stop the box |
| `absent` | there is no foundry here | stop the box |
| `failed` | the stop did not complete, but nothing is in flight | stop the box, loudly |
| `busy` | another operation owns the environment | **abort** |

Only `busy` aborts, and the asymmetry is the point: an environment mid-provision must not be cut off, but a stop that merely *failed* protects nothing by keeping the box up — and a sandbox that can never stop cleanly would then bill forever with nobody watching. `failed` is logged at WARNING because that line is the only trace a box went down without a clean stop.

Three details are load-bearing:

- **`busy` is decided from the DAT-183 marker, not from the refusal text.** The DAT-196 lock refuses with a sentence written for humans in another repo; keying on it would be a cross-repo contract with no compiler behind it. The marker is checked twice — before doing anything, and again after a failed stop, which is what catches an operation that started *during* the stop. The lock file is deliberately not used: it is never deleted on release, so its contents describe the *last* holder rather than necessarily a current one. PIDs are confirmed against `/proc/<pid>/cmdline`, since a recycled PID would otherwise leave the box permanently "busy".
- **The agent's timeout is deliberately shorter than the caller's.** The agent bounds the stop at `DATAFYE_AGENT_FOUNDRY_STOP_TIMEOUT` (240s) and accounts reads with a 300s timeout, so *this* side is what expires — an expiry here returns a structured answer naming what happened, while an expiry at the caller returns nothing and cannot be told from an unreachable box. A timed-out CLI is killed rather than left holding the environment lock with nobody waiting on it.
- **The endpoint is gated by a purpose-scoped `agent-lifecycle` token**, not by the user JWT and not left open like `/v1/credentials/update`. That endpoint only writes a cache value; an unauthenticated stop would let anyone who can reach the agent take a user's environment down. A *user* token would be wrong in the other direction — this is accounts acting as accounts, and borrowing a person's identity for a machine call would mint a user-equivalent credential on every dormancy tick. `auth.require_accounts_lifecycle_jwt` demands `purpose=agent-lifecycle` **and** `sub` matching this sandbox; a perfectly valid login token is refused. Both guards now share one `_decode_bearer`, so the signature/issuer/algorithm checks cannot drift between them.

The engine half is in `datafye-deploy`: `stop` no longer aborts when one application fails to shut down, and falls back to the container inventory when the deployment API cannot say which systems are deployed — because the API *is* one of the applications, so the box that most needs stopping was the one where the stop did least.

### Credential pushes are signed (DAT-510)

`POST /v1/credentials/update` is reachable from the internet (the jump server routes
`<username>.app.datafye.io/v1/` to the agent), and it used to take any caller's word: anyone could
replace a user's Anthropic key, broker or GitHub credentials. Accounts signs every push since
**Accounts 1.0.83**, and `auth.check_credential_push` verifies it:

- Bearer RS256 from the accounts JWKS, `iss` = the accounts issuer, `aud` = `yukti`,
  `purpose` = `agent-credentials`, `sub` (and `user_id`, when present) = this box's user.
- **`req_sha256` = lowercase hex sha256 of the RAW body**, hashed before parsing, so a token lifted
  off the wire cannot carry a different value.
- `exp - iat` at most 120 s (30 s skew), and **`jti` is single-use** for the token's lifetime. A jti
  is recorded only after every other check passes, so a forged token cannot burn a real one's.
- ⚠️ **The body is never logged or echoed.** The handler takes a `Request`, not a model, because
  FastAPI's own 422 quotes the input; a bad body gets a fixed 422 message instead.
- **`DATAFYE_AGENT_CREDENTIAL_PUSH_AUTH`**: **`enforce` is the default** and refuses with 401, or
  **503 when the JWKS cannot be fetched** (we could not look, which is not a bad token). `report`
  applies every push and logs the verdict; it exists only for an accounts older than 1.0.83 and must be
  set explicitly. Unset or empty means `enforce`, and so does a mistyped value: a typo in a security
  setting must not mean "off".
- ⚠️ **Why enforce is the default (DAT-553).** On 2026-12-17/18 attackers reached u6's
  `/v1/credentials/update` through the jump with no auth (u6 ran 2.0.63, which had no check at all) and
  it accepted their writes: four probe names plus a `github_user`/`github_token` pair, which
  `_apply_credentials_env` then exported to every tool and the prompt offered to the model as the
  user's GitHub account. Accounts 1.0.83 went live 2026-12-18 and signs every push, so report mode
  had nothing left to protect. Before flipping, the accounts signing code at the 1.0.83 tag
  (`JwtService.signAgentCredentialsToken`, `SandboxLifecycleService.doPushCredential`, every push goes
  through it) was run against this verifier: its tokens pass; a replay, a token reused on another
  body, no token and another box are refused.
- **Only the providers accounts pushes may be written** (`credentials.PROVIDERS`, a copy of accounts'
  `Providers` map). Anything else is a 422 in either mode, without echoing the name.
- **A signed EMPTY value removes the credential.** That is how accounts' delete
  (`DeleteCredentialRequestHandler`) has always spoken ("so the agent removes the key"); the agent used
  to store `""` instead. So deleting a credential in the console now leaves nothing behind.
- **Names accounts never pushes are dropped at bootstrap** (`credentials.drop_unknown`), logged by name
  only. The store is one Fernet blob whose key exists only in this process's memory, so nothing
  outside the agent can clean it; this is how a box that took junk before this build gets clean.
- **`/health` → `credential_push`**: `{mode, at, signed, reason, applied}` for the LAST push.
  `signed: true` is accounts signing.
- Tests: `tests/credential_push.py`, real agent processes with the setting unset (enforce), empty
  (enforce), `report`, `enforce` and mistyped, plus a store seeded with the u6 junk. Report mode is
  shown APPLYING every failing push (unsigned, a rogue key, expired, the wrong body, the JWKS
  unreachable); enforce refuses every reason, the 503, a replay, an unknown provider and an unsigned
  delete, and applies accounts' delete; the secret is absent from every response and the log. 14 of
  its checks fail on the report-default build (2ad9050), 52 on the code before signing existed.

### Only a SESSION token acts as the user (DAT-511)

`auth.require_self_jwt` guards every user-facing route. It now demands a session token:
`purpose == "session"` exactly (`_SESSION_PURPOSES`), and refuses anything else, a missing purpose
included, with **401 "Token is not a session token"**.

- ⚠️ **It was a denylist that named only `mfa-pending`.** Accounts signs every token with one key and
  one issuer, so a valid signature says only "accounts made this". Every other purpose passed as the
  user, including the **90-day `deployment` token in this agent's own `os.environ`** (DAT-404), which
  every tool the model runs can read, and MCP / OAuth-client tokens. An allowlist also refuses the
  purposes accounts has not invented yet.
- **A missing purpose is refused since DAT-512 step 2**, as N5 already did. Accounts has stamped
  `purpose=session` on every session since 1.0.84 (live 2026-12-19 09:43 UTC), and every other token it
  signs carries an explicit purpose. So after one session lifetime (2026-12-20 09:43 UTC) no valid user
  token lacks one, and accounts and the agent each dropped "absent" on their own after that time. ⚠️
  The change must not ride a cut that ships BEFORE that time.
- Accounts' own calls to guarded routes (reconcile, export, conversation log, archive) use plain
  `signToken`, which stamps `purpose=session` since 1.0.84, so nothing legitimate is refused. Lifecycle, bootstrap and credential pushes have their
  own guards.
- Tests: `tests/session_purpose.py` (every purpose through the real guard, signature stubbed) and
  `tests/project_archive_api.py` (signed `deployment`/`mcp`/`agent-bootstrap` tokens refused on a real
  route). Both fail on the old code.

### Export and import a project, and the user's memory (DAT-293/300)

A project can now leave the box and come back, or land on a different one: four routes in
`main.py` over one new module, `project_archive.py`, all four behind `require_bootstrapped` +
`auth.require_self_jwt`.

```
GET|POST /v1/conversations/{id}/export | /import
```

Accounts calls them and bundles the zip with its own project record, so a project travels as one
file. The bytes move over HTTP and **never touch the message bus** — this is a bulk transfer between
two components on the same network, and putting megabytes through a channel sized for events is how
you find out what its frame limits are.

**An archive is untrusted input, so most of the module is what import refuses.** Zip-slip in its
several dialects (traversal, a doubled separator, an absolute-looking name), a project id that is
itself a path, the size and expansion ceilings, and — the one worth reading twice — a memory archive
carrying anything but the memory dir and the user's `CLAUDE.md`. That last check is an
**allow-list, not a containment check**, and the reason is where those entries are archived from:
relative to the **STATE ROOT**, which also holds `credentials.bin`, every other project, and
`plugins/user/skills`, where a planted file is **executable by the agent**. ⚠️ **Staying inside the
base directory is not a sufficient check when the base is the state root** — the destination has to
be named. Extraction stages into a temp dir first, so an archive refused halfway has not already
written part of itself.

- **`_require_safe_project_id` guards export AND import.** Import was guarded from the start;
  export was not, and `export_project("..")` archived the state root — reproduced at 7 entries:
  `credentials.bin`, `broker_user.json`, the user skills, other people's projects. ⚠️ **On
  reachability, because this was initially overstated:** the HTTP route does *not* let it through.
  `/v1/conversations/%2e%2e/export` is normalised before routing and 404s **with or without the
  guard** — measured both ways. So the guard is defence in depth for callers of the *function*,
  and the thing that actually made the export safe was an **untested property of the web
  framework**, which is not a thing to build a security boundary on. The allow-list deliberately
  matches the accounts-side `isSafeProjectId`: two components disagreeing about which ids are legal
  is a gap that only shows itself under attack.
- **`_add_member` writes members by hand, and the metadata is load-bearing.** It takes metadata from
  `ZipInfo.from_file` (mode and mtime preserved; `strict_timestamps=False` clamps both ends of what
  a zip can represent) and **streams** content through `z.open(info, "w")` + `copyfileobj`.
  ⚠️ A bare `ZipInfo` carries no `external_attr`, so every member came out `0600` and every
  executable was broken on restore; it also carries its **own** `compress_type`, defaulting to
  STORED regardless of what the `ZipFile` was opened with, so `info.compress_type = ZIP_DEFLATED`
  is not decoration. ⚠️ **`ZipFile.write` is not all-or-nothing** — a failure part way through
  leaves a *committed, truncated* member — so a member that fails mid-write is named in the
  manifest's `partial_files` rather than being silently miscounted. The manifest is written
  **last**, so its count describes what the archive holds rather than what we set out to put in it.
- **Memory import merges, and "merge" has to be true of the two always-on files.** `MEMORY.md` is
  line-unioned keyed on the **link target**, not the whole line: deduping whole lines re-added an
  entry whose description had since been edited, as a second stale pointer, on every single
  restore. Appended entries go under an `## Imported` heading chosen by checking whether the **last**
  section is already that — checking the whole body suppressed the heading on every import after
  the first, filing entries under whatever section the user happened to have added last.
  `CLAUDE.md` is prose, and prose has no safe line-wise merge: the live file wins and the archive's
  copy is kept via `_keep_beside` under a numbered name, **inside `memory/`** so the next export
  carries it rather than stranding it.
- ⚠️ **"Already there" means "there before we touched it", and unreadable means precious.**
  `main.py`'s lifespan calls `ensure_user_memory()` at **startup**, so an existence check was
  always true on any running agent: the preserve-the-live-file rule always fired and a restored
  user's real notes always went to `CLAUDE.imported.md` — a file nothing reads and export does not
  archive, so a second migration hop lost them outright. `_has_real_content` / `_index_has_entries`
  ask whether there is real content rather than the scaffold template, and treat an **unreadable**
  file as having content: folding "cannot look" into "nothing worth keeping" means overwriting it.
  The unit test had passed only because it unlinked the file first, which is a state no running
  agent ever presents.
- **`conversations.py` learned about staging dirs.** `list_conversations` skips dot-prefixed
  directories — a retargeted `.import-<id>.tmp` looked like a valid project, got listed twice
  during the swap, and a crash mid-import left an undeletable phantom in the list.
  `note_orphan_staging_dirs()` sweeps **both** `<state>/projects` and `<state>` (memory imports
  stage one level up, which the project listing never walks), logs anything older than an hour and
  prunes its own warned map. ⚠️ A warning that silently covers half the cases is worse than none.
- **`main._read_capped_body` streams against the ceiling into a `BytesIO`.** `await request.body()`
  buffers the whole upload before any check can fire, so a limit applied afterwards protects
  nothing. And the obvious streaming fix — collect chunks, `b"".join` at the end — holds both
  copies at once: a body at the 512 MB cap peaked near 1 GB of RSS. The ceiling bounded the upload
  and not the memory it cost, which is the same miss one layer down.
- **Every refusal reports the OUTCOME it actually had, not one status per route (DAT-326).**
  `project_archive.py` carries a four-class taxonomy and the status lives on the **class**:
  `ArchiveError` (400, the base), `ArchiveNotFound` (404), `ArchiveConflict` (409),
  `ArchiveTooLarge` (413). Both routes then collapse to one handler —
  `except project_archive.ArchiveError as e: raise HTTPException(status_code=e.status, detail=str(e))`
  — so a refusal added later reports itself correctly **without anyone touching a route**. Before
  this each route flattened everything to a single code: the export answered **404** for all of
  them, so a project over the export ceiling came back as a project that does not exist, and
  import's "already exists" was a **400**, indistinguishable from a corrupt archive even though it
  is the one refusal a caller resolves by itself (retry with `?overwrite=true`).
  ⚠️ **Choose the class where the condition is known; never pass a status at the raise site.** A
  bare `raise ArchiveError` compiles and is a perfectly valid 400 — exactly how "too large" came to
  mean "not found". So `tests/project_archive.py` parses the module with `ast` and walks every
  `raise Archive*` site: wording that reads as a size, a collision or an absence must not be the
  base class, and a site that *is* the base class has to be named in an explicit `GENERIC`
  allow-list of deliberate 400s. A new refusal with new wording fails the suite until somebody
  decides which it is.

⚠️ **On the API test suite** (`tests/project_archive_api.py`, which runs a real agent process): it
asserts that a **subject** mismatch is refused, not an audience one — this agent runs
`verify_aud=False`, being a single product. Its JWKS URL derives from `ACCOUNTS_URL` with no
override, and `/health` needs a generous probe timeout locally because it resolves the deployment
and MCP hosts.

## Key Design Decisions

- **Native execution**: Agent runs directly on the host (not in Docker) because it needs to manage Docker containers for Datafye environments
- **Per-user instances**: Each user gets their own agent process (not shared)
- **Open source agent**: Agent source is public on GitHub — the value is in the Datafye platform, not the glue code
- **Local docs over MCP**: Datafye docs are on disk, not via a docs MCP server - faster and more reliable. ⚠️ **Stands for the AGENT; revisited for the connector (DAT-418).** A remote client model has no filesystem, so for that consumer docs come from GitBook's public hosted MCP (`docs.datafye.io/~gitbook/mcp`) wrapped to bound its output. The agent still reads `/opt/datafye/docs`. The reason that survives the move intact is **completeness** - GitBook offers query-and-read with no Glob or Grep, so a client cannot sweep the corpus. See `docs/DATAFYE-CONNECTOR-DESIGN.md` §5 and the fuller treatment in `PROJECT.md`
- **Push bootstrap**: The agent learns its identity and its credentials-store encryption key from an accounts-signed JWT pushed to `POST /bootstrap` — it never reads AWS instance metadata. Accounts is the only writer in the relationship
- **Anthropic key as a credential**: The Anthropic key is not a startup env var; it lives in the encrypted credentials store and is delivered via the credentials push channel. The agent starts and stays manageable with no key — chat just returns 503/502 until a valid key arrives
- **Credentials via accounts**: The accounts service pushes credential updates to `/v1/credentials/update`; the old direct-write `/v1/credentials` endpoint is gone
- **Credentials synced to the environment**: `_apply_credentials_env()` exports the data-provider/broker/GitHub credentials from the encrypted store into `os.environ` (under both historical and current names, e.g. `POLYGON_API_KEY`+`MASSIVE_API_KEY`) on bootstrap and after every credentials push, so the Datafye CLI's `${VAR}` substitution in deployment descriptors resolves. (Previously only `ANTHROPIC_API_KEY` was exported.)
- **⚠️ Precision Alpha has NO credential, and a check that cannot succeed is worse than none (DAT-399)**: PA access is an account-level **AWS role that Datafye Ops configures on the agent box** — there is no user-supplied credential, and there never was. Removed: the `DATAFYE_AGENT_PALPHA_API_KEY` env var, the `palpha_api_key` field on `CredentialsUpdate`, the legacy env seed, the `_CREDENTIAL_ENV_MAP` entry, the credential-summary lines, **both** readiness booleans, and the provider comment. The old summary line read `Precision Alpha API key: NOT configured (needed for Palpha dataset)` and the provision skill said *do not proceed with a dataset whose key is missing* — so on **two separate runs** the agent called it "a critical blocker" and then spent four to five steps reading docs to talk itself back out of one. `plugins/datafye/skills/provision-environment/SKILL.md` now says PA takes no key and cannot be checked, and names the real signal instead: if the role is missing, the on-demand connector fails at startup and `datafye foundry local status` shows `palpha-ondemand` not answering. Palpha is still offered as a capability — only the key field is gone. ⚠️ `palphaApiKey` still exists in `datafye-accounts`' ADM `Credentials` state entity, left deliberately: it is inert, and dropping a field from a replicated state entity on the service holding every user's credentials is a schema change with tlog implications.
- **Summary-generated project titles**: on the first turn of a new conversation, `generate_title()` makes one cheap direct Anthropic call (haiku, `DATAFYE_AGENT_TITLE_MODEL`) to summarize the first message, renames the project, and emits a `title` SSE event that Yukti adopts. It's best-effort — any failure (no key, API error) returns None and the provisional `deduce_name` first-few-words name stays. This is the one place the agent calls the model directly rather than through the Agent SDK
- **Resumable turns (background buffer + resume/stop)**: a chat turn runs as a **background task** buffering its SSE frames (`_Turn`/`_turn_emit`/`_run_turn`/`_drain_turn` + a `_turns` registry), **decoupled from the HTTP response**, so a client that drops mid-turn can reconnect and replay. `POST /v1/chat` mints a `turn_id`, starts the task, and returns a response that **drains the buffer**; the first frame is a `turn` SSE event `{turn_id}`. `GET /v1/chat/resume?turn_id=&after=<seq>` replays buffered frames after `after` then continues live (404 if evicted → client reloads `/history`). `POST /v1/chat/stop?turn_id=` cancels the task; `_run_turn` `aclose()`s the SDK generator (kills `query()`'s subprocess promptly) and emits `Stopped`+`done`. Each frame carries an SSE `id: <seq>` the client uses as the resume cursor. Because a disconnect no longer cancels the turn (hence explicit Stop), a **watchdog** (`_turn_sweeper`) cancels a running turn with no consumer for **300s** (bumped from 90s so a **parked** turn — e.g. the client switching away to another project — survives a detour and can be resumed on switch-back) and evicts finished buffers after 120s. Core algorithm unit-tested.
- **Persisted Tool Detail (command + capped output)**: the machine tool-label commentary entry now carries the raw detail so the frontend's Tool Detail toggle can **replay it on reopen**, not just during a live turn. At `tool_use_start`, `append_commentary` stamps the entry with the `tool_id` + a formatted `command` (`_tool_command_text`, mirroring the frontend's `toolCommandText`); at `tool_result`, `conversations.attach_tool_output` matches by `tool_id` and attaches the output **capped at 2000 chars** (with an `output_error` flag on `is_error`). It rides through `/history` (no new endpoint) and reverses the earlier live-only design. The accounts Conversation view reads the same `command`/`output`/`output_error` fields off the commentary entries
- **Startup route guard**: a module-level check at the bottom of `main.py` asserts that `/health`, `/bootstrap`, and `/v1/chat` are registered, and raises `RuntimeError` at import/boot if any is missing. Otherwise a mis-applied edit that clobbered a route decorator would let the agent serve `/health` 200 while silently 404'ing `/bootstrap`, masking a broken agent as "Running" — a missing load-bearing route now crashes startup loudly
- **Accounts is the project registry**: Accounts mints conversation/project ids; the agent's own `POST`/`GET /v1/conversations` are legacy/unused. New chat threads arrive with an accounts-minted `conversation_id`, and `/v1/chat` materialises a local chat-layer record via `conversations.ensure()`
- **Persistent conversations**: `conversations.py` stores each conversation as one JSON file (name, message history, commentary audit trail, SDK session id). `/v1/chat` persists user+assistant turns and resumes the SDK session from disk, so chat survives an agent restart
- **No `AskUserQuestion` tool**: It's the Claude Code harness's structured-prompt tool with no UI handler in the Datafye workspace, so the model's question would silently vanish. Dropped from `INTERNAL_TOOLS`; the model asks inline in chat text instead
- **No background execution, with exactly one carve-out (DAT-185, DAT-219)**: `prompt.py` forbids `&`, `nohup`, `setsid`, `disown`, any detached wrapper **and the Bash tool's own `run_in_background` parameter** (DAT-218), and requires long environment operations to run in the **foreground** with a generous timeout. The prompt used to offer backgrounding as an alternative, and the agent took it: on a live RC sandbox a backgrounded provision was **orphaned when the session ended**, leaving containers up with their apps never deployed — the DAT-171 wedge, produced by the technique meant to avoid it. It cannot work here for a structural reason as well: `INTERNAL_TOOLS` has no `BashOutput` and no `KillShell`, so there is no way to read a background job's output or kill it — the agent can only poll side effects with shell tricks, and it was observed getting that wrong (a substring match that fired on the deprovision line). This is the same lesson as `AskUserQuestion` and the `Task` family for the third time: **never offer a capability the surface cannot service**. It is also wrong for the product — the user is watching one conversation, and work continuing invisibly after the turn ends appears nowhere in it. **The single exception is a user-facing app server** (DAT-219): every reason for the ban is a *supervision* problem, and for a server orphaning is the required behaviour, finishing is failure, and the listening port is the supervision. The rule handed to the model is *if it produces a result, run it in the foreground; if it answers on a port, detach it* (see *Showing the user an app the model built* above)
- **No `Task` family in `INTERNAL_TOOLS`**: the `Task`/`TaskCreate`/`TaskUpdate`/`TaskList`/`TaskGet`/`TaskStop`/`TaskOutput` tools are harness-only with no backend handler in this agent, so they're removed from `INTERNAL_TOOLS` (which feeds `allowed_tools`) to avoid offering the model dead tools
- **Project = folder**: each conversation/project is a directory under `<state>/projects/<id>/` holding `meta.json` + scaffolded `CLAUDE.md` (per-project memory), `PROJECT.md` (plain-language project narrative), `memory/`, and `.claude/skills/`. That folder is the chat turn's **cwd/workspace**, so the project's code, memory, and skills live together and survive a restart. `conversations.ensure()` materialises the folder for an accounts-minted id; legacy `<id>.json` records migrate into folders on load
- **Skills, three tiers**: the native `Skill` tool is enabled, with skills discovered from local plugins + project source. **System** skills ship read-only in `plugins/datafye` (installer/app-clone managed); **user-global** skills the agent authors into `<state>/plugins/user`; **per-project** skills in the project's `.claude/skills` (loaded via `setting_sources=["project"]`). The `author-skill` system skill teaches scope-aware authoring. Listing via `GET /v1/skills`; execution is chat-driven. We keep the engine-native mechanism for quality (Claude is post-trained for it) — the `SKILL.md` artifacts are engine-portable if we ever hand-roll the loader for another engine
- **Convention-based memory (one model), in three SCOPES**: durable facts are plain markdown the agent writes/reads, guided by a protocol in the system prompt. All of it is the agent's memory, so the distinguishing word is how far the knowledge reaches: **fleet** (`<app>/fleet_memory/`, read-only, ships with the build), **user** (`<state>/memory` + `<state>/CLAUDE.md`, this user across their projects — this was called *global* until fleet memory made that word ambiguous), and **project** (in the project folder).
- **Fleet memory ships with the agent build and is read-only**: `fleet_memory/` holds lessons distilled from across the whole fleet plus **its own `MEMORY.md` index**, rendered as a separate always-on block. Deliberately NOT merged into the user index — merging would mean surgically replacing seeded lines inside a file the agent itself rewrites during normal work. **The installer needs no change**: `clone_or_update_repo` does `git checkout -qf FETCH_HEAD` on the app dir, so the bank updates wholesale and self-prunes files deleted from the repo, arriving by the same path on a fresh install and an auto-upgrade. Read-only is enforced by the OS as well as the prompt — the installer runs as root and never chowns `${INSTALL_DIR}/app` to `datafye`, so the agent cannot write there. **Keep the bank BOUNDED**: its index is paid for on *every* turn, so a few *topic* files rewritten as they accumulate, never one file per lesson. An **unseeded bank is a valid state** — `build_memory_context` treats an index carrying only its header as empty and omits the whole scope, so the scaffold can ship before there is content. Curation is out of band and human-reviewed; never an automatic harvest, since user memory carries the user's own projects.
- **Tool lines name the real work**: `Read` is classified by **path** (memory / docs / samples / project) and `Bash` by **`_bash_activity`**, which splits on shell separators and keys on the **program and its arguments** rather than scanning the command string. The old substring net matched `test` anywhere, so `.../agent/latest/install.sh` and `ls src/test/…` both narrated as "Running the backtest". Now: `pytest`/`python -m pytest` are a test run; `backtest`/`paper`/`replay` as a *token* (split on `/_-.`) is a backtest, so `run_backtest.py` counts and `latest` cannot; the Datafye CLI with a `foundry`/`dataset`/`provision`/`apply` subcommand is environment work. Memory reads/writes narrate as **"Recalling from memory"** / **"Saving to memory"** in any scope (the scope is recoverable from Tool Detail), which is what makes it visible that fleet memory was consulted at all. Only the always-on `MEMORY.md` indexes + the small `CLAUDE.md` notes are injected; memory bodies are read on demand. The CLI's own auto-memory is **disabled** (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`) because it has no global tier, is git-repo-scoped, and stores under `~/.claude` — it would be a second, uncontrolled store
- **Per-STEP cost attribution (DAT-137)**: each model round emits a `step`-kind commentary badge carrying `{new, carried}` — `new` is what the request appended to the prompt (uncached input **plus** cache creation, summed because a span under the minimum cacheable prefix silently bills as input rather than cache-creation), `carried` is the prefix re-read from cache. There is deliberately **no per-step output figure**: what arrives at `message_start` is a placeholder (1-3), and the real count lands on `message_delta`, which the SDK does not surface here. Whole-turn output stays correct via `model_usage`. **An `AssistantMessage` is not a model round** — the SDK emits one per content block and repeats that round's usage object, so a round is detected by the usage object *changing*; counting messages produced a badge per block and was also silently double-counting the old ticker. `step` is stamped on every entry of a round (an identity, not a dense index — gaps are fine) because one round can emit several narration lines, so the grouping cannot be inferred from how the rail renders.
- **Subagent work stays out of the rail (DAT-138)**: a subagent's messages arrive on the same stream carrying their own conversation's usage, distinguishable only by `parent_tool_use_id` (`None` = main thread). Both its **badge** and its **content** are suppressed — gating only the badge leaves `pending_blocks` thread-blind, so the subagent's prose flushes into the rail as if the agent had said it. Its tool calls are still counted and its tokens still reach accounts via `model_usage`. Delegation itself is off (`Task` absent from `INTERNAL_TOOLS`) because a subagent does **not** inherit `prompt.py`, so no rule about audience or voice governs delegated work.
- **Per-turn usage from `model_usage`**: usage is attributed from `ResultMessage.model_usage` — one delta per model the turn actually used, idempotency-keyed per model — instead of the old flat single-`usage` read that undercounted a multi-step turn. The cheap Haiku sidecars (`generate_title`, `analyze_satisfaction`, `classify_environment_intent`, the activity classifier) fold their tokens in through a `usage_sink` param (their direct-API calls never appear in `model_usage`; cost is 0, tokens counted). Helpers: `_usage_delta_from_model_entry`, `_accumulate_turn_usage`, `_TURN_USAGE_FIELDS`. `conversations.set_last_message_usage` tags the assistant reply so `/history` carries `messages[].usage`. Falls back to the flat `usage` if the CLI emits no `model_usage`
- **Narration routing + guaranteed closing message**: the streamer buffers unrouted text as a **list of distinct blocks** (`pending_blocks`, one per narration sentence / reply paragraph — NOT a concatenated string, so sentences never glue into a run-on line at their periods). Blocks *followed by a tool call* are work-narration: each is flushed as **its own commentary line at `kind="narration"`** (one line per sentence) — a distinct kind from the machine tool-labels so the frontend's activity rail renders the agent's own voice a shade brighter. The final trailing blocks are the reply and go to the Conversation (joined with `\n\n` into `conversation_text`, flushed + persisted in the ResultMessage branch). If a turn ends on a tool call with **no trailing prose**, `conversation_text` falls back to the SDK's `ResultMessage.result` so the Conversation **always gets a closing message** (never a turn that ends silently on an action). `prompt.py` emits short high-level action lines (no commands/flags/filenames, no "Let me…" openers) + a plain final message, and is instructed to always end the turn with that closing message. The frontend renders work-narration + tool-labels + thinking inline as a dim per-turn **activity rail** above the full-weight reply (the old separate Work panel is gone)
- **Uncapped commentary**: the 400-entry `_MAX_COMMENTARY` cap in `conversations.append_commentary` was removed — commentary is the analytics record accounts persists, so truncating it loses data
- **Plain ASCII punctuation**: `prompt.py` instructs the agent to use ASCII punctuation everywhere (no em/en dashes, curly quotes, ellipsis char) because non-ASCII breaks the accounts `resultJson` storage
- **REPRESENTING DATAFYE prompt section**: a product-expert Q&A framing in `prompt.py` for when the user asks about Datafye itself — authoritative persona, accuracy/anti-confusion guard, graceful can't-answer, honesty — grounded in `{docs_dir}`
- **Downloadable output files**: each project gets an `outputs/` folder (distinct from `uploads/`: uploads are context *into* the agent, outputs are deliverables the user takes away). `conversations.list_outputs`/`output_file_path` (path-safety-guarded); endpoints `GET …/outputs` (list) + `GET …/outputs/{filename}` (download, `FileResponse`, JWT-gated). A post-stream diff of the `outputs/` snapshot emits an `artifact` SSE event per new/changed file. The prompt tells the agent to write deliverables into `outputs/`
- **Environment failures leave a report, and the prompt says to read it (DAT-171)**: a failed `provision`/`apply`/`start`/`stop` used to surface only `Failed to run admin script` wrapping `Command failed with exit code 1: docker exec ...`. The real error is written by the application to a log **inside the container**, and nothing pulled it out — so a root cause needed a live SSH session, which the agent does not have. Two changes outside this repo fixed that: `datafye-deploy` writes `~/.datafye/logs/foundry-<op>-<ts>.log` (cause chain + container inventory + the tail of each container's own app log, found by **searching** the container rather than assuming a path that has drifted), and `datafye-cli` tees every environment command's console output to `~/.datafye/logs/cli-<cmd>-<ts>.log` **flushing on every write** — because a provision killed mid-flight by the idle monitor raises nothing at all, so the only trace is one written as it went. The prompt now tells the agent to READ the newest report before deciding anything, to QUOTE the actual error to the user rather than saying "there is a problem with the platform", and to STOP rather than loop if a rebuild fails the same way (a second identical failure is a defect, not bad luck). ⚠️ The engine deliberately does **not** auto-roll-back a half-built environment: it is the only evidence of why the build failed, and tearing it down destroys the logs just collected. `status` remains the authority on whether the environment is actually partial
- **Foundry resource guard + cheat sheet**: a **RESOURCE GUARD** prompt block tells the agent to estimate a fetch/replay's worst-case (high-volume-day) peak memory + disk, check the instance's real limits (`free -m`/`df -h`), and if it won't fit with headroom (peak <70% RAM, ≥5 GB disk free) STOP and ask the user to resize to a named size first — plus a hard OOM rule (a combined-ticks one-day buffer >~1.3 GB OOMs the fixed 2 GB history heap and writes zero data; resizing doesn't help — fetch trades/quotes separately or split symbols). The empirical numbers (per-symbol-day rates, formula, instance-size map, worked examples) live in a bundled reference file `reference/foundry-resource-cost-cheatsheet.md` (ships with the app clone); `CHEATSHEET_PATH` is passed to `build_system_prompt` as `cheatsheet_path` and the guard points the agent to read it on demand. Measured empirically via a Yukti project (foundry 2.0.28, 2026-07-17); re-measure if the `-Xmx2g` history heap or version changes. Also see the **dataset gotchas** in the prompt's Environment Management section: crypto symbols are **bare** (`BTCUSD`, never `X:BTCUSD` — the crypto dataset prepends `X:` itself, so `X:BTCUSD` becomes `X:X:BTCUSD` and returns zero data); crypto fetch parameters (including `dataset`) go in the **request body** — for crypto you can omit `dataset` (the `/crypto` path implies Crypto); crypto is **trades-only** (quotes come back empty) and a crypto day is **24h**; and **one dataset at a time** (multi-dataset environments are unreliable — they fail partway, often at the crypto launch step — so switch datasets with `dataset remove`/`dataset add`, not deprovision+reprovision). The sandbox boots with a **pre-provisioned empty foundry** (API + MCP up, no datasets), so the agent ADDS a dataset (`foundry local dataset add`/`apply`) rather than running `provision` (which collides with the running platform and fails — the root cause behind DAT-93's "stale container" misdiagnosis). That empty foundry comes from **`datafye-foundry-boot.service`** (see *Foundry reconciliation at boot* below), which reconciles it on every boot in every mode — for a while it came from nowhere at all, which is DAT-170
- **Inferred per-project satisfaction**: `analyze_satisfaction` is a cheap Haiku sidecar (like `generate_title`, uses `TITLE_MODEL`) that infers a 1-5 rank + short reasons from the recent transcript, run post-stream. `_report_satisfaction_to_accounts` POSTs the *derived signal only* (never the raw conversation) to `POST /accounts/{u}/projects/{id}/satisfaction` (`source=inferred`, forwards the user JWT — the same self-scoped agent→accounts pattern the usage reporter uses). `conversations.set_satisfaction` caches it agent-side; a `"user"` source is sticky over an inferred one
- **In-conversation reporting tools (feedback + explicit satisfaction)**: `_build_reporting_mcp` stands up an in-process SDK-MCP server (`create_sdk_mcp_server`/`@tool`) with two tools the model can call mid-chat — `submit_feedback` (logs a bug/suggestion/general note to `POST /accounts/{u}/feedback`, which routes to Slack + a tracking issue; the response's **`ticket`** key — provider-neutral, `jira` kept as a fallback for older builds — is surfaced as "A tracking ticket was opened (`DAT-NNN`)" when one opens) and `submit_satisfaction` (records an *explicit* user rating with `source=user`, which is sticky over the inferred read). Both forward the user's own JWT — the same self-host-safe channel usage/satisfaction reporting uses, so the agent holds no Slack/JIRA creds. The server is only attached when routing is possible (a platform user with a forwarded JWT); a self-hosted run without accounts skips it, so the model falls back to the app's Send-feedback button. Prompt gains FEEDBACK + SATISFACTION sections: offer to log only after the user agrees, and capture a rating only when the user genuinely gives one (never fish for it). Ported from nvx-sutra-agent `219a09d`+`a155c39` (the explicit half)
- **Report for any registered project (not just `proj-` ids)**: the usage + satisfaction reporters and the post-stream satisfaction gate no longer require a `proj-` id prefix — accounts is the authority, so a **reconciled** browser-local project (a create that failed, imported into the registry via accounts' reconcile endpoint) also gets reported. The reporters accept any id (an unregistered one 404s and the best-effort call just logs it); the post-stream satisfaction gate keys on a **forwarded identity** (`auth_token` + `AGENT_USERNAME`) instead of the prefix, so it still skips a self-hosted run with no accounts. Ported from nvx-sutra-agent `675f63b`
- **Deployment state is polled, never published (DAT-234, DAT-235)**: the `env_status` and `descriptor` SSE frames are gone, and `_derive_env_status` with them. An event stream carries what HAPPENED during a turn; box state that exists continuously belongs on `/health`, whose `foundry` block carries readiness, type, datasets and (DAT-233) the descriptor's symbols/broker/mode, refreshed every 20s. The old shape meant a workspace that had not run a turn knew nothing about its deployment. The descriptor itself is now PATCHed **agent → accounts directly** on the forwarded JWT (`_report_descriptor_to_accounts`, at both read points) instead of being relayed by the browser, so a headless or CLI-driven change is recorded whether or not a tab was open
- **`agent_version` on `/health`**: read once at import from the installer's `bom.json` (then `DATAFYE_AGENT_VERSION`, then `None` — never a made-up number), so accounts can show which build a box is on without SSH. Absent means the box predates the field, which is itself the answer
- **Python-only algos**: No SDK/Java algos - all projects are pure Python using REST/WebSocket APIs
- **Conversational config**: Datasets, schemas, and environments are configured through chat, not forms

## Git Commits

Do not include `Co-Authored-By` trailers in commit messages.
