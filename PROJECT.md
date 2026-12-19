# Datafye Agent

> **Tracking:** Datafye open work lives in **Linear** (GTM project, team Datafye: https://linear.app/datafye). The `gtm/datafye/TODO.md` file is retired — moved to Linear 2026-06-24.

## What Is This?

This is the brain behind Datafye's AI-powered algo development experience. When a user sits down in the Datafye Agent App (the frontend) and says "I want to build a project that buys stocks when their 10-day moving average crosses above the 50-day," this backend is what turns that sentence into a working, testable trading algorithm.

Think of it as giving every algo developer their own personal quant assistant — one that knows the Datafye platform inside out, can spin up data environments, write Python code, test projects against historical data, and set up simulated trading. All through conversation.

## How It Works

### The Big Picture

```
User (browser)
    ↓ chat message
Datafye Agent App (frontend)
    ↓ POST /v1/chat (SSE)
Datafye Agent (this service)
    ↓ Claude Agent SDK
Claude (Anthropic)
    ↓ tool calls
Local Machine:
  ├── Datafye Docs (on disk)
  ├── Datafye CLI (foundry, trading, data)
  ├── User's Python algo code (workspace)
  └── GitHub (algo repos)
```

Each user gets their own instance of this service. That's not an accident — algo development is stateful. The agent needs to remember what you're building, what environment is running, what you tried last. A shared service would be a concurrency nightmare and a security risk (user A's broker credentials leaking to user B).

### The Claude Agent SDK

At the heart of this service is the Claude Agent SDK's `query()` function. It's an async generator that yields a stream of messages as Claude thinks, calls tools, and generates responses. We wrap this in a FastAPI SSE endpoint that the frontend consumes.

The SDK gives Claude access to tools — file operations (Read, Write, Edit), shell execution (Bash), search (Glob, Grep), and planning tools. We add the Datafye-specific capabilities through the system prompt and the Bash tool: the agent can run `datafye foundry local provision`, `curl` the REST API, execute Python scripts, and manage git repos. The exact allowed set lives in `INTERNAL_TOOLS` in `main.py`.

**One tool we deliberately removed: `AskUserQuestion`.** It's the Claude Code harness's *structured-prompt* tool — in the Claude Code CLI it renders an interactive multiple-choice question. The Datafye workspace has no UI handler for it, so when the model reached for it, the question simply vanished into the void — the user saw the agent go quiet instead of being asked anything. Dropping it from `INTERNAL_TOOLS` forces the model to fall back to asking its question inline as ordinary chat text, which the frontend already renders. The broader lesson: an agent's tool list has to match the *surface it's actually running on*, not the SDK's full menu — a tool with no handler is worse than no tool, because it fails silently. For the same reason we also dropped the harness-only `Task` family (`Task`/`TaskCreate`/`TaskUpdate`/`TaskList`/`TaskGet`/`TaskStop`/`TaskOutput`) from `INTERNAL_TOOLS` — they have no backend handler in this agent, so offering them only invites the model to call into a dead end. That was the original reason. A second and stronger one turned up later, when we looked at what a subagent's output actually does to a user-facing surface; it's written up in [A Subagent Is Not the Agent](#a-subagent-is-not-the-agent-dat-138) below, and it's why `Task` stays out even if a handler ever appeared.

### The Anthropic Key Is a Credential, Not a Setting

It would be tempting to treat the Anthropic API key as plumbing — a startup env var, set once, assumed present. We deliberately don't. The key is just another **credential**: it lives in the same encrypted credentials store as the user's data-provider keys, under `anthropic_api_key`, and it arrives through the same accounts push channel as everything else.

The Claude Agent SDK runs Claude in a subprocess and that subprocess reads `ANTHROPIC_API_KEY` from the environment. So whenever the key changes — at bootstrap, or on a later credentials push — `_apply_anthropic_key()` syncs the stored value into `os.environ["ANTHROPIC_API_KEY"]` and then validates it against the Anthropic API. The agent tracks `anthropic_key_status` — one of `missing`, `ok`, `invalid`, or `unvalidated` (a network blip the agent treats as a soft pass) — and reports it on `/health`.

The payoff is that the agent **starts and stays manageable with no Anthropic key at all**. It can be bootstrapped, accept credential pushes, answer health probes — everything except chat. `/v1/chat` returns 503 when the key is missing and 502 when it's invalid, so the frontend can show a precise "add an Anthropic key" message instead of the agent failing to boot or crashing mid-stream. This matters because a sandbox might be provisioned before the user has chosen a billing plan or entered a bring-your-own key.

### The System Prompt

The system prompt (in `prompt.py`) is assembled at runtime from the current state:
- Where the docs are on disk
- Where the CLI is
- What credentials the user has configured
- Which algo they're currently working on

This means the agent always knows what it can and can't do. If the user hasn't configured their Massive (Polygon) API key, the agent knows it can't provision a SIP dataset and will tell the user to add their key in Settings rather than failing silently.

### Session Continuity

The Claude Agent SDK supports session resumption. When a user sends a message, we check if there's an existing session for their conversation. If so, we resume it — Claude remembers the entire conversation history, what files it created, what environments are running. This is critical for algo development where a single project might take dozens of back-and-forth exchanges to refine.

Originally that session-id lookup was an in-memory dict, which meant a restarted agent forgot every session — a fresh sandbox boot would start every conversation from scratch even though the SDK's own transcript was still on disk. Now the SDK session id is persisted (see [Conversations: Projects That Survive a Restart](#conversations-projects-that-survive-a-restart)), so `/v1/chat` resumes the right SDK session even across a process restart. The in-memory dict is kept only as a fallback for conversations that have no on-disk record.

### Conversations: Projects That Survive a Restart

> **Superseded** — a conversation is now a *folder*, not a single JSON file. See [Projects, Skills, and Memory](#projects-skills-and-memory) below. The `ensure()`/`create()` identity story in this section still holds; only the on-disk shape changed (`<state>/projects/<id>/meta.json` plus scaffolded files, with legacy `<id>.json` records migrated in on load).

What the frontend calls a **project** the agent calls a **conversation**, and `conversations.py` is its little on-disk database — one JSON file per conversation under `~/.datafye/agent/conversations/<id>.json`. Each record holds the human-readable name, the message history (user + assistant turns), a *commentary* log (the audit trail of background activity — see below), and the SDK session id.

Three design choices are worth calling out:

- **Plain JSON, not the encrypted store.** Conversation content isn't a secret key, and the Claude Agent SDK already writes its own transcripts to disk unencrypted — encrypting an *index* of those would buy nothing. Files are mode `0600` and written via temp-file-plus-atomic-rename, so a crash mid-write can't truncate an existing file. (Contrast with `credentials.bin`, which *is* encrypted because it holds Fernet-protected secrets.)
- **`ensure()` vs `create()` — who mints the id.** This is the load-bearing distinction. The accounts service is now the authoritative project registry: it mints project ids and the frontend creates/lists projects against accounts, not the agent. So a chat turn arrives with an *accounts-minted* `conversation_id` the agent has never seen. `conversations.ensure(id)` lazily materialises a local record for that exact id (never minting its own), which is what makes `append_message`/`append_commentary` actually persist — those helpers no-op when no file exists, so `/v1/chat` calls `ensure()` first. The agent's own `create()` (and the `POST`/`GET /v1/conversations` endpoints that use it) are now **legacy/unused** — left in place because they're harmless, but no longer on the frontend's path.
- **No per-user namespacing or locking.** The agent serves exactly one user, so there's nobody to collide with; the atomic rename is the only concurrency control needed.

The lesson here is a recurring one in this codebase: **decide who owns identity, then make every other component a follower.** Just as accounts owns the agent's *identity* (bootstrap push) and its *credentials* (credentials push), it now owns the *project registry* too. The agent's job is to materialise local state for ids it's handed, never to invent them — which keeps the agent and accounts from drifting into two competing lists of "what projects exist."

## Projects, Skills, and Memory

Three capabilities turn the agent from a stateless chat endpoint into a workspace that *remembers* and *learns*. They share one idea — **progressive disclosure**: keep a tiny always-on index in context, fetch the detail on demand.

### A project is a folder

What the frontend calls a project, the agent stores as a **directory** — `<state>/projects/<id>/` — and that directory *is* the working directory for the project's chat turns. Inside live the algo's code, a `meta.json` (history + SDK session id), a `CLAUDE.md` (the agent's concise working memory for this project, auto-loaded by the engine as project memory), a `PROJECT.md` (a plain-language story of the project for the user), a `memory/` folder, and a `.claude/skills/` folder. Everything about one project sits in one place and survives a restart. `conversations.ensure(id)` materialises the folder for an accounts-minted id; old single-file conversations migrate into folders on first load. The lesson echoes the rest of the codebase: decide who owns identity (accounts mints the id), then make every other component a follower — the agent just creates a folder for whatever id it's handed.

### Skills in three tiers

The agent has *skills* — named, reusable procedures the model invokes via the native `Skill` tool — owned at three levels. **System** skills ship read-only inside the repo (`plugins/datafye`) and upgrade with the agent. **User-global** skills the agent authors for the user and reuses across every project. **Per-project** skills live in a project's `.claude/skills`. The first two are delivered as local plugins (`--plugin-dir`); the third via the engine's `project` setting-source. A meta-skill, `author-skill`, teaches the agent to write a new skill into the right scope, so "make me a skill that sets up my momentum project" just works; `GET /v1/skills` lists them, and running one is a normal chat turn.

We deliberately leaned on the engine's native skill machinery instead of hand-rolling it: Claude is post-trained to use the `Skill` tool well, and quality comes first. But the `SKILL.md` files are plain markdown — engine-agnostic *artifacts* — so if the agent ever runs on a different model engine, only the *loader* changes, not the skills. A wrinkle worth remembering: the `claude` CLI ships its own bundled developer skills (`update-config`, `loop`, …) that surface alongside ours, and the blunt switches to hide them (`--bare`, `--disable-slash-commands`) also kill *our* skills or the `Skill` tool itself — so we leave the bundled ones be (harmless for a developer audience).

### Memory that survives sessions

The agent keeps durable facts as plain markdown it writes and reads itself — no database, no special tool. Two scopes: **global** (cross-project: the user's preferences and reusable lessons) and **per-project**. The mechanism is pure convention, driven by a protocol in the system prompt: only the one-line `MEMORY.md` *indexes* (and the small `CLAUDE.md` notes) are always in context; the detailed memory files are read on demand when an index line looks relevant. That keeps the per-turn cost flat (~450 tokens, mostly the fixed protocol) even as the store grows.

Per-project memory is **portable** for free: it rides inside the project's own archive, so it needs no route of its own. The cross-project half used to travel too, over `/v1/memory/export` and `/import`, and that pair was **withdrawn in DAT-325** — merging one user's memory into a box that already had its own turned out to be the hardest part of the feature and the least wanted. Fleet memory was deliberately in neither: it is read-only and replaced wholesale on upgrade, so a copy of it would silently diverge. See *A Project You Can Take With You (DAT-293/300)*.

The interesting decision was *not* to use the CLI's own auto-memory. It sounds like leaving sophistication on the table — until you look: auto-memory is scoped per-git-repository with **no global tier** (so a "2% stop on everything" preference learned in one project is invisible in the next), it stores under `~/.claude`, and its "recall" is just the first 200 lines of a `MEMORY.md` prefix — the *same* index-plus-on-demand shape we built. So we run one explicit model we control (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`) that fits our two-scope, folder-per-project layout. The honest limitation: *whether* to remember and *what* to fetch are both model judgments guided by the protocol, not a guaranteed retrieval engine — a future RAG layer over the same markdown files is the planned upgrade for scale.

### Commentary: A Live Activity Feed

While Claude works, it calls a lot of tools — reading files, grepping, running shell commands, hitting the Datafye environment. Streaming every one of those to the user would be noise. So `_tool_commentary()` filters: only *meaningful background work* — `Bash` commands and MCP calls — becomes a human-readable commentary line ("Running: datafye foundry local provision ...", "Querying the Datafye environment"). File-level tools (Read/Edit/Grep) are too granular and are skipped.

Each commentary line is both emitted live as a `commentary` SSE event *and* appended to the conversation's on-disk commentary log, so the activity rail can be replayed when a user reopens a project (`GET /v1/conversations/{id}/history` returns both `messages` and `commentary`, each timestamped with `at` so the frontend can interleave them). We used to cap that log at 400 entries (`_MAX_COMMENTARY`); we removed the cap. The commentary trail is the *analytics record* accounts persists — a long session's early activity is exactly the part you don't want silently dropped — so it now grows unbounded.

The tool-label commentary entries also carry the **raw detail** behind each tool line, so the frontend's "Tool Detail" toggle can replay the exact command and output when a project is reopened — not just while a turn is live. At `tool_use_start` the entry is stamped with the `tool_id` + a formatted `command` (`_tool_command_text`, mirroring the frontend's own `toolCommandText`); at `tool_result`, `conversations.attach_tool_output` finds that entry by `tool_id` and attaches the output, **capped at 2000 characters** (with an `output_error` flag when the tool errored). None of this needs a new endpoint — it rides through `/history` on the commentary entries — and the accounts Conversation view reads the same fields. This reverses the earlier "live-only, never persisted" design: the persistence cost is bounded (2000 chars a tool), and being able to reopen a project and still see *what the agent actually ran* is worth it.

### Narration routing: two registers in one conversation

The agent narrates as it works ("Provisioning the SIP dataset…", "Running the backtest…") and then gives a final answer. Left alone, all of that text lands in the Conversation as one run-on wall — the play-by-play tangled up with the actual reply. We separate the two by watching the *shape* of the stream, and the frontend renders them as two registers of one conversation: the machine's activity in a dim per-turn **activity rail**, the reply at full weight below it.

The insight: a text burst that is **followed by a tool call** is almost always work-narration — Claude saying what it's about to do — whereas the **final trailing burst**, the one with no tool call after it, is the actual reply. So `/v1/chat` buffers unrouted text as a **list of distinct blocks** (`pending_blocks`) — deliberately *not* a single concatenated string. When a tool call arrives, each buffered block is flushed as **its own** commentary line at **`kind="narration"`** (`append_commentary(.., "narration")`) — a distinct kind from the machine tool-labels (`muted`/`notable`/`check`/`error`) so the frontend can render the agent's own voice a shade brighter than a canned "Working in the Datafye environment". A multi-sentence narration shows up as one rail line per sentence instead of a run-on blob with the sentences jammed together at the periods (the bug we got from string concatenation).

Whatever blocks are still buffered when the turn ends (the `ResultMessage` branch) are the reply: joined with `\n\n` into `conversation_text`, emitted as `content`, persisted as the assistant message. And a subtle guarantee: if a turn ends **on a tool call with no trailing prose**, `conversation_text` falls back to the SDK's `ResultMessage.result`, so the Conversation **always gets a closing message** — a turn never ends silently on an action (a tool call is not a reply). `prompt.py` cooperates: short high-level action lines while working (no commands/flags/filenames, no "Let me…" openers), a plain final message, and an explicit instruction to always close the turn with it. The lesson: you can route a stream by its *structure* (what follows what) without the model tagging each chunk — and a small server-side fallback is cheaper insurance than hoping the model never forgets to sign off.

### The live token ticker

While a turn runs, the frontend's status bar shows an ephemeral ticker — `<action> · <elapsed>s · <tokens> tokens` — that answers "is it alive, and what is this costing right now". Elapsed time the frontend can count on its own, but tokens it can't: the authoritative `usage` event only arrives at turn end. So the streamer emits a lightweight **`ticker` event once per model round**, read off each `AssistantMessage.usage`. What that number *means* has since changed twice over: it started as a running tally of fresh input+output tokens, and it now reports the conversation's **context size**, for reasons worth reading in [Attributing Cost Step by Step](#attributing-cost-step-by-step) below. The durable *thinking content* is a separate thing: it streams as the existing `thinking` event and renders as a collapsible line in the activity rail (and is persisted now too, see [Thinking, Made Visible and Made Safe](#thinking-made-visible-and-made-safe-dat-139)). The ephemeral ticker and the durable reasoning are deliberately kept apart — one is pinned to the status bar and thrown away, the other lives in the transcript.

### Surviving a Dropped Connection: Turns Run in the Background

Originally a chat turn *was* the HTTP response — the SDK loop streamed straight into the open `POST /v1/chat` connection. That coupling had a nasty consequence: if the client's connection dropped mid-turn (a flaky network, the laptop sleeping, the user switching to another project), the turn was cancelled and its work lost — and there was no way to reconnect to a turn already in flight.

So a turn now runs as a **background task, decoupled from the HTTP response**. `POST /v1/chat` mints a `turn_id`, starts the task, and returns a stream that simply *drains a buffer* the task fills (`_Turn`/`_turn_emit`/`_run_turn`/`_drain_turn`, tracked in a `_turns` registry). Every SSE frame is tagged with a monotonic `id: <seq>`, and the very first frame is a `turn` event carrying the `turn_id`. Two new endpoints make the buffer reconnectable:

- **`GET /v1/chat/resume?turn_id=&after=<seq>`** replays the buffered frames after `<seq>`, then continues live — so a client that dropped at seq 40 reconnects and picks up at 41 with no gap and no overlap. If the buffer has already been evicted (or the turn never existed), it 404s and the client falls back to reloading `/history`.
- **`POST /v1/chat/stop?turn_id=`** cancels the task; `_run_turn` `aclose()`s the SDK generator so `query()`'s subprocess dies promptly, then emits a `Stopped` + `done` so the turn ends cleanly.

The key semantic flip: **a dropped connection no longer cancels the turn.** That's *why* Stop had to become an explicit endpoint — the old "just close the socket" cancel no longer works. To bound abandoned (and still-billing) turns, a watchdog (`_turn_sweeper`) cancels a running turn with **no consumer for 300s** and evicts finished buffers after 120s. The 300s window is deliberately generous: the frontend *parks* an in-flight turn when the user switches projects (detaching without ending it) and resumes it on switch-back via `resume?after=-1`, so a parked turn has to outlive a detour. The buffer/drain/resume/stop algorithm is unit-tested (replay-from-offset with no gap/overlap, concurrent consumers, stop → `Stopped`+`done`+`aclose`); the live wire behaviour is a deploy-time check.

### Reflecting the Environment Back to the Frontend

> **Superseded (DAT-234, DAT-235)** — the `descriptor` and `env_status` events described here no longer exist. Deployment state is read by polling `/health`, and the agent PATCHes the descriptor to accounts itself instead of routing it through the browser. Two things in this section still hold: the `env_type`-not-`type` rule below governs every remaining frame, and the "no change to report" versus "the thing is gone" problem is what a polled block solves for free. The story of why the shape was wrong is in [State Is Not an Event](#state-is-not-an-event-dat-234-dat-235).

The agent can spin up a Datafye environment, but the frontend needs to *show* what's running — which datasets, which symbols, backtest vs paper-trading, which broker. Rather than try to track that state by parsing the agent's own tool calls (fragile), we read it from the source of truth: after each chat turn, `_fetch_deployment_state()` makes a best-effort call to the deployed environment's deployment REST API (`GET .../deployment/{descriptor,datasets,symbols}` at `DATAFYE_AGENT_DEPLOYMENT_API_URL`). If no environment is up — connection refused, 404, no descriptor — it returns `None`. The `descriptor` call is load-bearing; `datasets` and `symbols` are enrichment and tolerated to fail.

Early on, a `None` read emitted *nothing* — and that turned out to be a bug: after a user tore down a foundry or switched datasets, the panel kept showing the *old* environment (SIP lingering after a move to Crypto) because no event ever arrived to correct it. So a `None` read now emits a **CLEARED** `env_status` — `status:'idle'`, `env_type:None`, empty dataset/symbol lists — which resets the panel. A still-running environment simply re-asserts itself on the next turn's read. The lesson: "no change to report" and "the thing is gone" are different messages, and a stateful UI panel needs the second one explicitly.

On success the agent emits two SSE events:

- **`descriptor`** — the raw deployment-descriptor YAML text, which the frontend relays verbatim to accounts (accounts keeps the canonical record of what each project deployed).
- **`env_status`** — a parsed, frontend-friendly summary: `{status, env_type, datasets, symbols, broker, mode}`. `mode` is the descriptor's `mode` (`backtest`/`paper`); `env_type` is the friendly label ("Foundry" for backtest, "Trading" for paper).

There's a gotcha buried in that payload that cost us a confusing afternoon, so it's worth writing down: **the environment-type field is keyed `env_type`, not `type`.** Every SSE frame is `{type: <event-name>, ...payload}` — `sse_event()` sets `type` to the event name (`env_status`, `descriptor`, etc.). If the payload *also* carried a `type` key, the spread would clobber the frame discriminator and the frontend's event router would mis-dispatch the message. Renaming the field to `env_type` sidesteps the collision entirely. The general rule: never put a `type` key in an SSE payload that gets spread into a frame whose discriminator is also `type`.

### Naming a Project From Its First Message

When a new conversation arrives it only has a provisional name — `deduce_name()` just grabs the first few words of the first message, which reads like a truncated sentence rather than a title. So on the **first turn of a new conversation** the agent fires `generate_title()`: a single cheap, direct Anthropic call (`POST https://api.anthropic.com/v1/messages` over `httpx`, using the haiku model from `DATAFYE_AGENT_TITLE_MODEL`, default `claude-haiku-4-5`) that summarizes the first message into a short Title-Case label. The agent renames the project on disk and emits a `title` SSE event (`{conversation_id, name}`) that Yukti adopts in place of the provisional name. This is deliberately the *one* spot where the agent talks to the model directly instead of through the Claude Agent SDK — title generation is a cheap one-shot summary that doesn't need tools, the agent loop, or the expensive reasoning model. It's also fully best-effort: no key, an API error, or an empty reply all return `None`, and the provisional `deduce_name` label simply stays.

### Deliverables You Can Take Away

Sometimes a turn produces something the user wants as a *file* — a CSV of backtest trades, a generated report, an exported chart. The workspace already has an `uploads/` folder, but that's for context flowing *into* the agent; a deliverable is the opposite direction. So each project gets a separate **`outputs/`** folder, and the convention is simple: the prompt tells the agent to write anything the user should be able to download into `outputs/`, and to keep scratch/working files elsewhere so only real deliverables surface.

Two endpoints expose the folder — `GET /v1/conversations/{id}/outputs` lists what's there (`{name, type, size, modified_at}`), and `GET /v1/conversations/{id}/outputs/{filename}` streams one file back as a `FileResponse`. Both are JWT-gated, and the download path is **path-safety-guarded**: the filename arrives off a URL, so `output_file_path()` resolves it and refuses anything that lands outside `outputs/` — the same `..`-can't-escape discipline the folder-delete uses.

The nice touch is that the frontend doesn't have to poll to discover new files. `/v1/chat` snapshots the `outputs/` folder *before* the turn and diffs it *after*, emitting an **`artifact` SSE event** (`{name, type, size}`) for each new or changed file. So the moment the agent finishes writing a deliverable, a download chip can appear. The diff is best-effort and wrapped so it can never break the turn.

### Counting Tokens Honestly (Per-Turn Usage)

Usage — tokens and cost — matters here because it drives billing and the hosted-tier quota meter. The naïve way to read it is the single `usage` field on the final result, and that's what we did first. The problem: a real agent turn isn't one model call. Claude reads a file, calls a tool, reasons again, calls another — a *multi-step* turn — and the flat `usage` number **undercounts** all of that.

So we now attribute usage from `ResultMessage.model_usage`, the CLI's per-model breakdown (`modelUsage`: model id → that model's totals for the turn). We build one delta per `(stage × model)` (`_usage_delta_from_model_entry` + `_accumulate_turn_usage` over `_TURN_USAGE_FIELDS`), idempotency-keyed per model so a re-emitted total doesn't double-count. If the CLI emits no `model_usage` at all, we fall back to the old flat read — degrade, don't crash.

There's a second leak the sidecars caused. The agent makes a few *cheap direct Anthropic calls* outside the SDK loop — `generate_title`, `classify_lifecycle`, and now `analyze_satisfaction` (all on the Haiku `TITLE_MODEL`). Those tokens never show up in `model_usage` because they aren't part of the agent subprocess's turn. So each takes an optional `usage_sink` list, appends its own `{model, usage}`, and `/v1/chat` folds those deltas into the turn total (tokens counted; cost left at 0, since the direct API response doesn't price them). Finally, `conversations.set_last_message_usage` stamps the per-turn usage onto the assistant message, so `/history` can hand the accounts Conversation view a per-message token+cost figure. The lesson is a general one for metering an agent: **the bill is the sum of every model call the turn touched, including the little ones you make off to the side** — read the per-call breakdown, not the headline number.

### The Number That Could Go Missing Without Anyone Noticing (DAT-341)

All of that attribution lives inside a `try` whose stated purpose is that usage tracking can never break a turn. Read that sentence twice, because it carries a second meaning nobody intends: a bug in there is **invisible**. The turn answers normally, the user sees nothing wrong, every other check in the sanity suite passes, and the only symptom is a number that quietly isn't there.

Not hypothetical. The sibling Sutra agent — same code shape, same `try` — lost this exact path **twice**. First a `NameError` (`_USAGE_FIELDS` lives in `conversations`, not `main`). Then a `TypeError`, when a revert dropped an argument at all three call sites and left the parameter in the signature. The second was worse than a missing number: the throw aborted the per-model loop partway, so a multi-model turn recorded only its **first** model. Usage was **under-counted**, not merely un-reported — and under-counting is the failure you cannot catch by looking at the number, because a plausible number is exactly what you get.

Datafye has the identical structure, so DAT-341 (the defensive half of that pair; the per-call classification port is DAT-319) does two things.

**`logger.warning` became `logger.exception`.** A warning line tells you the block failed; it does not tell you *where*, and this block does five separate things after the accounts report. Without a traceback the next person gets to bisect a path that only runs on real turns costing real money. One word of code, and it is the difference between a five-minute diagnosis and a day of them.

**`tests/sanity_e2e.py` now asserts that usage arrived** — and *where* it asserts is the whole point. Nothing in `tests/` had ever checked this, because nothing but a real turn runs the path at all. The obvious assertion is on the persisted totals, and the obvious assertion is the wrong one: Sutra had exactly that guard, and it stayed green through **both** incidents, because `add_usage` writes those totals on the line *before* the failing call. So the new check targets the **tail** of the block — the per-turn roll-up tagged onto the reply by `set_last_message_usage`, which runs after all three accounts reports — so a throw anywhere in between fails it. The predicates were run offline against a healthy `/history` and against both failure shapes, and the `TypeError` shape (totals present, model attribution present, reply untagged) is caught by the tail assertion **only**.

The transferable rule: **an assertion at the top of a block proves the block was entered; only an assertion at the bottom proves it finished.** Any best-effort block that swallows its own exceptions needs its test at the far end of it.

Two things checked rather than assumed, because this is a fork and the two agents have drifted. This fork keys usage by `by_stage_model` (`conversations.py:383`), and the predicate accepts `by_model` too so it survives the DAT-319 port; and `/history` hands back the raw stored messages, so `messages[].usage` rides through untouched.

⚠️ **Datafye was never hit by Sutra's `TypeError`, and this must not be "ported" as a code fix.** Verified by walking the AST of both `origin/main` and `origin/2.0`: the signature takes six parameters and all three call sites pass six. Datafye never had the incomplete revert because it never had the apportionment that revert was undoing. What travels between the two agents is the *defence* — the traceback and the tail assertion — not a change to the call.

⚠️ **The end-to-end run is still outstanding.** `sanity_e2e` spends real money on several Opus turns, and it was not run on the branch (`girish/dat-341-usage-failures-invisible`, PR #59, open). The assertions are wired in and the predicates are proven to discriminate; nobody has yet watched them go green against a live agent.

### Attributing Cost Step by Step

Per-turn usage tells you what a turn cost. It doesn't tell you *what in the turn* cost it, and on a twenty-minute build turn that is the question you actually want answered. So each model round now emits a **`step`** commentary badge into the activity rail carrying two figures. **`new`** is what this request appended to the prompt: the previous step's reply plus its tool results. **`carried`** is the prefix re-read from cache, and it is the interesting one, because it accrues on *every* step whether or not anything new happened, and it is what makes a long turn expensive. `new` is deliberately the sum of uncached input *and* cache creation rather than cache creation alone, because a span under the API's minimum cacheable prefix is silently not cached and bills as ordinary input; keeping the two apart would make identical work look different depending on where a cache boundary happened to fall.

**The trap worth writing down: an `AssistantMessage` is not a model round.** The SDK emits one message *per content block*, and every message of a round repeats that round's *same* usage object. Counting messages therefore produced a badge per block (2-4 identical badges in a row, observed on Sutra where this shipped first) and inflated the step number along with them. A round is now detected by the usage object **changing**, which works because the figures grow monotonically as the prompt grows, so an unchanged object means we are still inside one round. The good part of that story: the same repeat had been quietly double-counting the old live ticker for as long as the ticker had existed, and nobody noticed until duplicate badges made it visible. A *display* bug exposed a *metering* bug that had been wrong all along, which is a decent argument for putting your numbers somewhere a human will actually look at them.

**There is deliberately no per-step output figure.** What reaches us at `message_start` is a placeholder; the API docs show `output_tokens` there as literally 1, 2 or 3. The real count lands at the *end* of the same step's stream, on `message_delta`, which the SDK does not surface to us here. Storing the placeholder under a name that reads like an output count was judged worse than storing nothing at all, because a number that looks authoritative gets trusted and then quietly poisons everything downstream of it. Whole-turn output stays correct via `model_usage`; only the per-step granularity is missing, and it is missing *visibly*.

The live ticker changed meaning as a consequence. It used to sum `input_tokens + output_tokens` per round, which was reasonable before prompt caching and nonsense after: once the prefix is cached the first term is only the uncached remainder (single digits) and the second is that placeholder, so the ticker read in the **tens** on a turn whose context had already reached 64K. It now reports **context size** (`new + carried`, the whole prompt at that step), which is exact and needs no accumulation at all. The SSE field is still named `tokens` so an older client keeps working, but what it carries is different. Context size is also stored as a **latest value** (`conversations.set_context_tokens`), pointedly *not* as one of the additive usage fields: a later turn's prompt already contains the earlier turns, so summing context across turns counts the same context over and over.

**Tool weight now counts the call as well as the result.** The rail used to weigh only what a tool handed back, which is exactly backwards for the tools that cost the most. For `Write` and `Edit` the model generates the whole file into the *call's* input and the result is a one-line acknowledgement, so a result-only figure reported roughly nothing for the single most expensive thing in the step. Tool-label entries now carry `call_tokens` (measured off the call's JSON, since that is the form it takes in the prompt, escaping and all) alongside `result_tokens`. And the result is weighed on the **full** content, before `_DETAIL_OUTPUT_CAP` truncates it to 2000 chars for display, because the whole result is what lands in the prompt and gets re-read on every remaining round of the turn. Both are rough 4-chars-per-token estimates; an exact count would mean a `count_tokens` API call per tool call, which is absurd for a display badge.

One last plumbing detail: the `step` is stamped on **every** commentary entry of a round, not just on the badge. One round can emit several rail lines (narration flushes one line per block), so the grouping has to be recorded at the source rather than inferred from how the rail happens to render. It is an identity, not a dense index, so gaps are fine. A diagnostic came along for the ride: `DATAFYE_AGENT_LOG_USAGE=1` dumps the raw per-round usage object and the usage-bearing stream events, which is how you find out what fields the bundled CLI actually passes through. It is off by default (one line per model round is hundreds per build turn) and logged at **INFO** on purpose: the service runs at INFO, so a debug-level line would be silently swallowed and the diagnostic would look *broken* rather than *disabled*.

### A Subagent Is Not the Agent (DAT-138)

A subagent's messages arrive on the *same* stream as the main thread's, carrying **their own conversation's** usage, and the only thing that tells them apart is `parent_tool_use_id` (`None` means the main thread). Folding them into one sequence interleaved two independent contexts: the step number jumped around, and the context appeared to **shrink** mid-turn, which is impossible for a real prompt and is the tell that you are reading two things at once. So only the main thread is measured. The subagent's tokens are still billed and still counted, since they arrive in `ResultMessage.model_usage`, and its tool calls still count toward the turn's tool metric; nothing about the accounts totals changes.

Both the badge **and the content** are suppressed, and the second half is the part that isn't obvious. Gating only the badge leaves `pending_blocks` (the narration buffer, see [Narration routing](#narration-routing-two-registers-in-one-conversation)) thread-blind: the subagent's prose piles into the same buffer as the main agent's and flushes into the rail as if Yukti had said it, interleaved and out of order with respect to either thread. The rail is the main agent's account of itself, and delegated work is represented there by the one tool line that spawned it.

Which brings us to why delegation is off entirely. `Task` was already absent from `INTERNAL_TOOLS` on the harness-only grounds described [earlier](#the-claude-agent-sdk), and the stronger reason is now recorded next to it: **a subagent does not inherit `prompt.py`.** It runs on the SDK's default agent prompt, so every rule this agent carries about audience, plain language, ASCII punctuation and short action lines is simply absent for delegated work, and whatever it produces lands unfiltered in a user-facing surface. It also spends its own containment benefit: a subagent exists so that its exploration stays *out* of the main context, and then a large report lands in that context anyway. The general lesson is that a tool inherited from a harness comes with the harness's assumptions about who is reading the output, and those assumptions do not travel.

### Thinking, Made Visible and Made Safe (DAT-139)

Reasoning is now requested explicitly: `thinking={"type": "adaptive", "display": "summarized"}`. Adaptive thinking is the model's default; what is *not* the default is getting the text back. On Opus 5 `display` defaults to `omitted`, so thinking blocks were arriving with an empty string, the emit was skipped, and the reasoning was invisible in the rail while still being billed at output rates. `display` controls visibility only and does not change the bill, so the old state of affairs was the worst of both: paying for reasoning and showing none of it.

Two things then had to happen to that text. It is **ASCII-folded** (`_ascii_fold`) at the append site, because `prompt.py`'s plain-ASCII rule governs what *the agent* writes, and this is the API summarizer's prose, which no prompt instruction reaches (observed thinking is full of em dashes), while accounts stores the commentary trail ASCII-encoded. Note *folding*, not stripping: a dropped em dash welds two clauses into one unreadable sentence, and a dropped accent beats a dropped letter, so the map turns an em dash into `" - "` and an ellipsis into `"..."`, then falls back to NFKD decomposition (which leaves the base letter behind) before it removes anything at all. And the text is now **persisted** as a `thinking`-kind commentary entry rather than being live-only, so it replays from `/history`. Reasoning that is billed but leaves no trace is exactly the record you want back when you reopen a project a week later and ask why it did that.

### Reading the Room (Inferred Satisfaction)

We'd like to know whether a project is going well for the user without making them fill in a star rating. So after the stream ends, `analyze_satisfaction` — another cheap Haiku sidecar, same shape as `classify_lifecycle` — reads the last few turns of the transcript and infers a **1-5 rank plus a short reason**. `_report_satisfaction_to_accounts` then POSTs *only that derived signal* (never the raw conversation) to `POST /accounts/{u}/projects/{id}/satisfaction` with `source=inferred`, forwarding the caller's JWT — the same self-scoped agent→accounts write the usage reporter and the ConnectTrade user-cred write-back already use, so no new credential is involved. `conversations.set_satisfaction` caches it agent-side, and a `"user"` source is **sticky**: an explicit rating from the human always wins over the model's guess and won't be overwritten by the next inference.

The inferred read isn't the only path. The model can also record an **explicit** rating the user gives directly, through a `submit_satisfaction` tool — and it can log free-form **feedback** mid-conversation through a `submit_feedback` tool, instead of making the user hunt for the app's Send-feedback button. Both live in an in-process SDK-MCP server that `_build_reporting_mcp` stands up per turn (using the SDK's `create_sdk_mcp_server` / `@tool`), and both report to accounts forwarding the *user's own JWT* — the same self-scoped write the usage and inferred-satisfaction reporters already use, so the agent never holds a Slack or JIRA credential (accounts does the routing). `submit_feedback` POSTs to `POST /accounts/{u}/feedback`, and when accounts opens a tracking ticket it hands back a **`ticket`** key (provider-neutral; `jira` is kept as a fallback for older builds) that the tool surfaces to the user as "A tracking ticket was opened (`DAT-NNN`)". `submit_satisfaction` writes `source=user`, which is sticky and outranks the model's inferred guess on both sides.

One guard that got dropped along the way: the usage, satisfaction, and feedback reporters used to only fire for project ids with a `proj-` prefix. That excluded a **reconciled** browser-local project — one whose create failed and was later imported into the registry through accounts' reconcile endpoint. Since accounts is the authority on what's registered, the reporters now accept **any** id (an unregistered one simply 404s and the best-effort call logs it), and the post-stream satisfaction gate keys on a **forwarded identity** (the caller's JWT plus username) instead of the id prefix — so it still cleanly skips a self-hosted run with no accounts behind it.

The one subtlety worth writing down is *when* these tools exist. The server is attached only when the turn can actually route to accounts — a platform user with a forwarded JWT. A self-hosted run with no accounts behind it gets neither tool, and the prompt tells the model to fall back to pointing the user at the in-app option. So the same agent binary behaves correctly whether it's a managed sandbox or someone's own box: it offers the in-conversation shortcut exactly when the shortcut can work, and never dangles a tool that would fail. The prompt carries matching FEEDBACK and SATISFACTION sections — offer to log only after the user agrees, capture a rating only when the user genuinely gives one, and never fish for either.

### Answering Questions About Datafye Itself

Most of the time the user is building *with* Datafye. But sometimes they ask *about* it — "what datasets does Datafye support?", "does it do options?". The system prompt now carries a **REPRESENTING DATAFYE** section that puts the agent in a product-expert Q&A posture for exactly those moments: answer as the authoritative Datafye expert, grounded in the on-disk docs (`{docs_dir}`); guard against confusing the user or inventing capabilities; say so gracefully when it genuinely can't answer; and stay honest rather than over-promising. It's the same "the docs are on disk, use them" philosophy pointed at a different job — being the product's knowledgeable representative, not just its build tool.

A small but load-bearing prompt rule sits alongside it: **use plain ASCII punctuation, everywhere.** No em/en dashes, no curly quotes, no ellipsis character — in chat replies *and* in the activity/progress lines. The reason isn't stylistic: non-ASCII characters break the accounts `resultJson` storage downstream, so a stray em dash in a reply can corrupt what accounts persists. Cheaper to forbid the characters at the source than to sanitize everywhere they might land.

### Knowing Whether the Box Can Actually Do Anything (DAT-198)

"Running" used to mean this Python process answers `/health`. That is a real fact, and it is almost useless: the agent can be perfectly healthy on a box whose foundry is half-built, wedged, or absent. On u1 the gap put a user's request onto a box three minutes into its first provision.

The detail that stings is that the agent *already knew*. Fifteen seconds before the provision started it logged `Datafye API MCP: NOT REACHABLE ... tool calls requiring the deployment will fail`. The information existed and nothing consumed it — which is a more common failure than missing information, and a lot harder to notice, because every component is individually doing its job.

So `/health` now republishes a `foundry` block, and the model is handed the state and the reason in its prompt rather than being left to discover the situation by colliding with it. Mid-operation it is told explicitly not to start, apply or provision, because a second operation on one foundry is precisely what corrupts it. On a failure it is pointed at the failure report, told to quote the real error, and told **not** to rebuild automatically — the broken environment is the only evidence of why it broke.

Two distinctions in the reader are load-bearing, and both are the same shape: refusing to collapse two different answers into one.

**`unknown` is not `absent`.** A missing state file means *we do not know*; `absent` means *we know there is no environment*. Those demand opposite responses, and a fresh box legitimately produces the first — the boot unit is ordered after the agent, so the agent answers `/health` before anything has written a state at all. Absence only becomes meaningful after a grace period, and this process cannot judge that: it does not know when the box booted. Accounts does. So the agent reports what it sees and declines to invent a verdict.

**Reading never raises.** It sits on the `/health` path, which has to answer when everything else on the box is broken. An agent that cannot report its own health is indistinguishable from a dead instance — and telling those apart is the single thing accounts most needs.

⚠️ **For a while the block reported `unknown` on every box, because nothing wrote that state file** — expected at the time, not a defect to chase. Both writers had been removed deliberately (see the postscript below and the DAT-199 story that follows). That gap is now closed, and it did not close by putting the writers back: readiness is *derived* by whoever asks rather than stored by whoever moved last. See [Readiness, Derived](#readiness-derived-dat-198-finished) below for how the three inputs combine and which branches of the truth table are the opposite of what you would guess.

A postscript on ownership, because it cost a design round. The first implementation had the *deployment engine* record intent on every lifecycle command. It reads plausibly — the command is the thing acting — and it is wrong, with a mundane counterexample: someone SSHes in to debug, runs `stop`, and the engine writes down that this environment is meant to be stopped. The box reboots and the boot service faithfully leaves the foundry down, permanently. A debugging action promoted into standing policy. **"An operation is running" is a fact about a process; "this box should have a running foundry" is a decision somebody made** — and the component performing an action is very often not the one that decided it should happen. Desired state belongs to accounts, where the user's request actually arrives; the agent reads it and reports.

### The Foundry That Nobody Built (DAT-170)

Here is a small horror story about a comment.

The hosted AMI is baked by running the installer with `--ami-cleanup`, a flag that
deliberately skips foundry provisioning. That skip is correct: provisioning pulls
images, starts containers and writes instance-specific state under `~/.rumi`, and
snapshotting any of that into a shared AMI would hand every future sandbox one
sandbox's leftovers. So the installer skipped it, and left a comment explaining what
would happen instead:

> Each per-user sandbox provisions its own foundry at first boot.

Nothing implemented that sentence. There was a `first-boot.sh`, which made it look
implemented, but that script is for the standalone/marketplace AMI: it reads EC2 user
data and hard-codes `--mode standalone`, and no systemd unit ran it on a hosted box
at all. Meanwhile `prompt.py` was telling the agent the exact opposite of the truth —
*"your sandbox already has one, so you almost never need `provision`"* — and the
installer's own warning text was confidently asserting a third thing, that the agent
provisions on demand, which it never did either.

So a brand-new sandbox had no environment, an agent that had been told not to make
one, and three files each describing a different system. The gap survived because
every individual statement was plausible and no two of them were ever read together.

The first fix was a hosted first-boot one-shot, `datafye-foundry-firstboot.service`,
running `install/first-boot-foundry.sh`. It provisioned an empty foundry — Platform
plus the API system, no datasets — which is precisely the state the prompt already
described, so the prompt did not have to change; it just became true.

Three decisions inside it were right and have survived every rewrite since.

**It keys on real state, not on a marker.** The obvious way to write a "first boot"
script is to touch a sentinel file when it is done and bail out if the sentinel
exists. That would have been a bug of the same family as the one being fixed: a
marker written before the work succeeded locks the box out of ever retrying, so a
single failed provision produces a sandbox that is permanently empty and *believes it
has already handled that*. Instead it asks `foundry local status` whether a foundry
is actually there. The pleasant side effect is that the unit is safe to leave enabled
forever: an ordinary reboot, or a wake from dormancy, costs a fast no-op, and a boot
after a failure retries by itself.

**It runs the CLI as the `datafye` user, always.** This looks like a detail and is
actually a trap with teeth. The `rumi` user is in `wheel` but not in `docker`, so as
any other user `foundry local status` cannot reach the Docker socket — and it did
not report a permission problem, it reported *"not provisioned"*. That is a confident
false negative indistinguishable from a genuinely empty box, and acting on it means
provisioning on top of a live environment, which collides and fails. A status command
that cannot tell "absent" from "I am not allowed to look" is worse than one that
errors out.

**It rides the companion-refresh loop.** The script lives in the install directory and
is executed from there by a systemd unit, which puts it in exactly the category that
bit us before: files a box only receives when its AMI is baked. Adding it to the loop
that already refreshes `upgrade-check.sh` means a fix to it reaches the fleet through
an ordinary auto-upgrade instead of requiring a re-bake.

Failure is deliberately non-fatal. The agent is genuinely useful with no foundry —
chat, docs, code and memory all work — so the unit logs loudly to the journal and
leaves the agent running rather than taking the whole box down over an environment
the user may not have asked for yet. The one thing it must not do is fail *silently*,
because silence is how the original gap survived: a missing foundry left no trace
anywhere, and the first person to notice was a user whose agent was confidently
acting on a false assumption.

The transferable lesson is about where truth lives. A comment describing a step in
*another* file is not a mechanism, it is a hope. If a promise spans two files, put the
thing that keeps it somewhere a test or a boot will exercise — and when you find one
claim that is wrong, go and read every other place that claims something about the
same subject, because they will not agree either.

### The Second Half of That Fix (DAT-199)

The first-boot unit solved the boot it was named after and nothing else, and the two
things it left behind turned out to matter more than the thing it fixed.

The first is that it was **hosted-only**. A user who provisions their own box stops
and starts it like anyone else, and hits the identical failure — so half the fleet
had a mechanism and half had a comment. The second is subtler and nearly shipped as a
disaster. A separate ticket existed for the *wake* case: restore the environment when
a dormant box comes back. Two tickets, two obvious homes, two scripts. And on
2026-08-09 a sandbox called u1 showed exactly what that costs: the first-boot unit
started a provision, the agent fired a `start` three minutes into it, an `apply`
landed on top of both, and the environment had to be rebuilt from scratch. Twice.
**Two boot-time actors mutating one foundry was already the incident.** Adding a
second on purpose would have moved it from every fresh boot to every wake.

So the two became one: `datafye-foundry-boot.service`, installed in **every** mode,
running on **every** boot. The rename mattered more than it sounds. "first-boot"
described one of the two jobs the file did, and a name that disagrees with behaviour
is precisely the drift that produced DAT-170 in the first place.

**What it does not do is the interesting part.** An earlier version of this work had
every lifecycle command write down what the environment *ought* to be. That shipped,
and was reverted a day later, because of one scenario: an engineer SSHes into a box
to debug something and runs `foundry local stop`. The engine dutifully records
"intended: stopped". The box reboots. The boot service reads the record and leaves
the foundry down — forever. A debugging action had been promoted into standing policy
by a component with no way to tell the two apart.

The line that fell out of that is worth carrying to other systems: **"an operation is
in flight" is a fact, "this box should have a running foundry" is a policy.** The CLI
knows the first and cannot know the second. Intent is formed where the user's request
actually arrives — in the accounts service — and is pushed down to the box as a
replica, never a record. So the boot service *reads* intent, *interrogates* reality,
*reconciles*, and stores nothing at all. Absence of a recorded intent means running,
because a sandbox exists to host a foundry, and that default is what lets the unit be
correct today while the push half is still unbuilt.

Two rules keep it from doing harm, and both are the kind you only write down after
watching something helpful cause damage:

- **Reconcile additively only.** If intent says stopped but the foundry is serving,
  somebody started it by hand. Never tear down live work to satisfy a record.
- **Never act while something else owns the environment**, and exit *successfully*
  when you decline. A boot unit parked behind a seventeen-minute provision is
  indistinguishable from a hung boot, and a red unit in `systemctl status` is a
  signal worth reserving for the boots where something is genuinely broken.

Two implementation details are worth the space because both are cases where the
obvious thing is silently wrong.

**The script cannot take the lock, and must not pretend to.** The engine's mutual
exclusion is a Java `FileChannel.tryLock()`. The shell's equivalent is `flock`. They
look interchangeable and are not: on Linux `tryLock` maps to **fcntl** record locks
while `flock(1)` uses **flock(2)**, and those are *independent lock namespaces*. A
shell `flock` on the same file succeeds against a held Java lock — mutual exclusion
that reports success and provides nothing, which is worse than none, because now
you believe you have it. So the script does not lock. Every operation it performs goes
through the CLI, which takes the real lock for its duration; the script's own check is
only a courtesy that avoids starting a command destined to be refused, and names the
current holder in the journal. The gap between checking and acting is closed by the
lock, not the check.

**It refuses to trust a verdict it could have trusted.** `foundry local status` prints
a tidy `Overall: HEALTHY`, and skipping the reconcile when it says so is free
performance. It is also wrong: that verdict keys on the deployment API answering, and
an environment with one dead service still reports HEALTHY. Taking the shortcut would
make the unit blind to exactly the partial state it exists to repair. So the serving
decision stays in one place — the per-service prober inside `start`, which asks each
service for an *answer* and relaunches only the dead ones — and the only judgement the
shell makes for itself is whether an environment exists at all. A healthy box pays a
few seconds for that; a broken one gets fixed.

The last change is one line of behaviour with a lot behind it: a fresh box is now left
**running** rather than provisioned-and-stopped. Under the readiness model a box must
end up matching intent, and intent is running — so stopping it made every fresh box
permanently unready and the prompt's "your sandbox already has one" false on precisely
the boxes that had just built one. The original reason for stopping (keeping a box out
of the app-less wake state, where `--restart unless-stopped` faithfully restores
containers with no applications inside them) has not gone away; it moved to where it
belongs, which is stopping the apps cleanly *before* the box stops rather than leaving
them stopped for hours in case it does.

### Stopping the Environment Before the Box (DAT-125)

For most of this system's life, "stop the sandbox" meant exactly one thing: accounts
called StopInstance on a live box and the lights went out. That is a perfectly good way
to stop a web server. It is a bad way to stop a box hosting a running foundry, because
it pulls the floor out twice over.

The first way is the one you would predict. The Rumi applications are killed mid-write,
so a transaction log can be left unflushed — the environment's own record of what
happened, cut off mid-sentence.

The second is worse because it is *delayed*. Nothing ever marked the containers as
stopped, so on the next boot Docker's `--restart unless-stopped` did precisely what it
promises and faithfully brought every container back up, with no applications inside
them. The box is alive, the containers are alive, and nothing is running in them. That
is the app-less wedge of DAT-171, arriving hours later, produced by a restart policy
behaving perfectly correctly. u1 demonstrated it live: the idle monitor stopped that
sandbox **sixteen minutes into a provision**.

The fix spans three repos — accounts learns to ask, the agent learns to answer, and the
deployment engine learns to actually finish a stop when one application misbehaves. The
agent's half is `POST /v1/foundry/stop`, called immediately before StopInstance, for
both the idle `Dormant` stop and a deliberate user Stop. And the interesting part is
not that it stops the foundry. It is what it says back.

**The reply is a decision, not a result.** There are four statuses, and only one of them
changes what accounts does:

| status | what happened | what accounts does |
|---|---|---|
| `stopped` | the environment came down cleanly | stop the box |
| `absent` | there is no foundry here | stop the box |
| `failed` | the stop did not complete, but nothing is in flight | stop the box, loudly |
| `busy` | another operation owns the environment | **abort the stop** |

The asymmetry is the whole design, and it is worth sitting with, because the instinct is
to treat `failed` and `busy` as the same kind of bad news. They are not. An environment
mid-provision must not be cut off — that is the u1 incident, and interrupting it costs a
rebuild. But a stop that merely *failed* protects nothing by keeping the box up: the
damage, if any, has already happened, and the alternative is a sandbox that can never
stop cleanly and therefore **bills forever with nobody watching**. So `failed` still
stops the box, at WARNING, because that log line is the only trace that a box went down
without a clean stop. Refusing to act on a failure is not caution; it is just a slower,
more expensive failure.

One implementation detail carries a transferable lesson. **`busy` is decided from the
DAT-183 in-flight marker, never from the lock's refusal text.** The tempting shortcut is
right there: the operation lock refuses with a perfectly clear sentence, and matching on
it is three lines. But that sentence is written for *humans*, and it lives in another
repo. Keying on it would create a cross-repo contract with no compiler behind it — the
kind that survives every test suite and breaks the day somebody improves the wording.
The marker exists precisely to answer this question, so it is what gets asked.

The engine half is the same lesson in a different key: `stop` no longer aborts when one
application refuses to shut down, and falls back to the container inventory when the
deployment API cannot say what is deployed. The API *is* one of the applications — so
the box that most needed stopping was exactly the box where the stop did the least.

### Readiness, Derived (DAT-198 finished)

The DAT-198 reader shipped ahead of its data and spent a while reporting `unknown` on
every box in the fleet, because both writers of the state file it read had been
deliberately removed. That is now closed, and the closing is more interesting than the
original design, because the answer was not "put the writers back". It was to stop
storing readiness at all.

Readiness is now **derived**, from three inputs that no single component owns:

- **Intent** — what accounts decided, pushed down to the box and cached on disk.
- **In flight** — the DAT-183 marker plus a liveness check: is somebody mid-operation
  right now.
- **Observed** — are the applications actually *answering*.

`derive()` combines them and is a pure function, deliberately, because the truth table is
the part that is easy to get subtly and confidently backwards. Three of its branches are
the **opposite** of the obvious reading, and each one is a small lesson in what
"healthy" means.

**Intent `stopped` is READY, not unready.** A foundry the user asked to stop is in good
order. Calling it unready leaves the box permanently unhealthy, curable only by starting
an environment the user explicitly did not want — a health check that can only be
satisfied by overriding the user is not a health check, it is a demand. And it stays
ready even if the observation finds it *serving*, because somebody started it by hand:
that is more than intended, not less.

**In-flight beats every observation.** Mid-provision the deployment honestly reports "not
serving", which is indistinguishable from a genuine mismatch. Anything reconciling on
that reading would set about repairing an environment that is being built — which is the
u1 collision exactly, damage produced by something trying to help.

**Absent intent means running.** A sandbox exists in order to host a foundry, so "no
deviation has ever been recorded" and "this should be running" are the same sentence.
`unknown` would leave every fresh box permanently unready; `stopped` would leave it
permanently empty. The default is not a fallback here, it is the statement.

**The observation is refreshed in the background, not on the request**, and that is a
deliberate inversion of the obvious design. Interrogating an environment costs real time
precisely when something is wrong, and `/health` is not a debugging endpoint — it is
polled by accounts for dormancy decisions, by the upgrade cron every minute, and by the
SPA. An agent that goes quiet while it thinks is indistinguishable from a dead instance,
and the one thing this endpoint must never do is make a healthy box look dead. So a loop
refreshes on a timer and `/health` serves the snapshot along with its age. The in-flight
read is cheap enough to do inline, so the fast-moving input stays current and the slow
one is allowed to be a little stale, with its staleness stated.

One lesson from the build is worth recording because it nearly shipped. The first cut of
the health-ping parse assumed the response was a flat array of services. It is not: it
is an object **keyed by service name**, nested under per-system groups. The code ran, the
loop iterated over something, and the answer was quietly wrong. What caught it was not a
test — it was cross-checking the Java prober that had been reading the same endpoint
correctly for months. It is now guarded properly: all nine payloads captured off a live
foundry are replayed through the Python parse in the test suite. **The agent and the CLI
disagreeing about one box's health would be worse than either of them being wrong
alone** — two components confidently contradicting each other is a debugging session
nobody wins.

### Who Is Allowed to Change Their Mind (DAT-214)

Intent belongs to accounts. But *somebody* has to tell accounts that the user wants
their environment gone, and answering that question turned out to be a nice piece of
reasoning: we listed every actor that can mutate a foundry and asked, of each, whether
it is entitled to change **intent** — the standing policy — as opposed to merely acting.

Almost all of them are not.

- **Accounts' explicit stop and start** are decisions about the *box*. Someone who stops
  their sandbox on Friday afternoon fully expects their environment to be there on
  Monday. Letting the box's power switch rewrite the environment's policy would punish
  the user for being frugal.
- **Dormancy** is not a decision at all. It is a cost optimisation the user never asked
  for and mostly never sees. A box that wakes and declines to restore what nobody chose
  to lose is the clearest possible reductio.
- **The Yukti SPA's Stop** is box-scoped for the same reason as accounts'.
- **An operator's `foundry local stop` while debugging** is explicitly not a policy
  statement, and this codebase has already paid for pretending otherwise — that is the
  reverted design from DAT-199.

Which leaves exactly one actor that may legitimately change intent: **the user, speaking
through the model.** It is the only participant in the conversation, so it is the only
one that can possibly know. And it was, of course, the one with no way to say so.

**The distinguishing factor is not the command.** This is the crux, and it is why every
"just infer it from the lifecycle command" design fails. `foundry local stop` run because
the user said "shut it down, I'm done for the month" and the same command run because the
model is working around a wedged service are **byte-identical**. There is no flag, no
argument, no telemetry that separates them. The only place the difference exists is in
the sentence the user typed, which is why the agent is the sole production caller of the
intent endpoint, forwarding the user's own JWT on the same self-scoped channel the usage
and feedback reporters already use.

**Two mechanisms, because a prompt rule alone will not hold.** Asking the model to
classify a request as policy *and* remember to take a second action after it has already
performed the first is asking for two things it will sometimes not do — and this codebase
has the receipt. The prompt carefully explained how to run long operations, and the agent
backgrounded a provision anyway, which was then orphaned when the session ended (DAT-185).
A rule the system depends on should not live only in prose that the model is free to
weigh against everything else in its context. So:

- an **explicit tool** the model can call when the user actually states a decision, and
- a **post-stream Haiku sidecar** that classifies the turn and **always runs**, so the
  mechanism does not depend on the model choosing to use it.

They cannot fight: a turn where the tool fired is marked, and the sidecar skips it.
Explicit beats inferred, because the model's own statement is better evidence than an
inference drawn from the same conversation.

**The classifier is deliberately biased towards "no decision"**, and the bias is
asymmetric on purpose. A wrong `stopped` costs the user their environment. A missed one
only means their environment keeps running — which is the default anyway, and the thing
they will notice least. When the two error directions have wildly different prices, a
classifier that is "accurate" is the wrong goal; one that is *cheap to be wrong in* is
the right one. An unrecognised value, unparseable output, an API failure and a missing
key all come back as no decision rather than a guess.

### The Warm Signal: Why a Box Refuses to Sleep (DAT-184, DAT-177)

Accounts stops a box that nobody has **chatted with** for thirty minutes. That is a
perfectly reasonable measure of something, and it is the wrong question. On u1 it
stopped a sandbox sixteen minutes into a foundry provision: nobody had typed anything,
so by the only measure available the box was idle. It was not idle. It was doing the
single most expensive thing it ever does.

The fix is almost embarrassing in hindsight. `/health` already published a field called
`active_proxied_apps`, and accounts already treated a non-empty value as busy in both
places that matter. The agent had always sent `[]`. **The plumbing was live and inert
the whole time**, wired end to end on the consuming side and hardcoded to a lie on ours.
Filling an existing field rather than adding one meant no accounts change and no
coordinated deploy — and it is worth noticing how the bug hid: nobody was going to
discover an empty list was *wrong*, because an empty list is also what a genuinely idle
box sends.

The values are self-describing (`env:data-flowing`, `env:provision`) rather than a bare
`true`, because they surface raw in the admin panel and in logs, where an operator
looking at a box that refuses to sleep needs to know *why* it refuses.

The load-bearing decision is what **does not** count. **An idle or empty foundry reports
nothing at all** — and the pleasing part is that this falls out of the definition rather
than needing a carve-out. An empty foundry has no datasets, so no service reports any
activity, so it reports nothing. If merely having containers up kept a box awake, every
provisioned sandbox in the fleet would be permanently warm and **dormancy would stop
saving anything whatsoever**. A cost-saving mechanism that never fires is worse than no
mechanism, because it also carries the code.

Two more rules in the same spirit. **Unreachable is not warm**: "I could not look" must
not pin a box awake indefinitely on a probe that may never recover, which also matches
how accounts treats an agent *it* cannot reach. And the case that looks lost to that
rule — a box mid-provision whose API is not up yet — is covered by the in-flight signal,
which is local and needs nothing to answer.

The window is **a third of the thirty-minute idle threshold**: long enough that no gap
inside genuinely continuous work reads as cold, short enough that it can never dominate
the dormancy decision. It was chosen *against* the threshold rather than picked, which is
the difference between a constant and a number.

And then the off switch, which is a lovely small trap. Setting the window to `0` disables
environment-based warmth entirely — and that has to be handled **on the agent's side**,
because the platform reads `activeWithinSeconds == 0` as "use my default of 300". Forward
the zero and you would get a *shorter* window instead of none: reaching for the off switch
and being handed the opposite. Whenever you pass a user-facing knob through to another
system's API, go and check what that system thinks your sentinel value means. Zero, empty
string and null are the three most commonly overloaded values in software, and every layer
is entitled to its own opinion about them.

### A Reading User Is Still a User (DAT-169)

The warm signal keeps a box alive for active *work*. This one keeps it alive for a
present *person*, and they are genuinely different problems.

Accounts measures idleness from `last_chat_activity_at`, and that field only ever
advanced when a chat turn ran. So a user reading a backtest result, studying a scorecard,
or simply thinking for half an hour looked **exactly** like a user who had closed the tab
— and their box dormed underneath them, mid-thought.

`POST /v1/activity` is the agent's half: it bumps the same timestamp a turn does, without
running one. One assignment, no I/O, because every open tab calls it on an interval and
anything heavier would be a permanent per-user background load whose entire purpose is to
say "still here".

**Deliberately the same field, not a peer.** The temptation is to add
`last_presence_at` alongside it and let accounts take a `max`. But the monitor's actual
question is "when was this box last of use to somebody", and reading answers it every bit
as well as typing does. Two fields would mean two things to keep in sync, two places to
forget, and a `max` computed forever, in exchange for a distinction nobody consuming it
needs.

**⚠️ Visible tabs only — and the agent cannot enforce it.** That half of the contract
lives in the frontend, which gates on `document.hidden`, stops the interval when the tab
goes away, and self-clears on sign-out. It has to, because a hidden tab that kept pinging
would pin every abandoned browser session's box awake forever, and dormancy would stop
saving anything — the same failure mode as a foundry that counts as warm just for
existing, arrived at from the other direction. Worth being honest about this shape when
you meet it: a rule whose enforcement lives in a component you do not control is a
convention, not a guarantee, and the only defence is to write it down where both halves
can see it.

### The Rule We Wrote Down Three Times and Still Broke (DAT-203)

There is a rule this codebase keeps rediscovering: **never offer, or forbid, a capability
the surface does not actually control.** It was learned from `AskUserQuestion` (offered to
the model, no UI to answer it, so questions vanished), then from the `Task` family (offered,
but a subagent does not inherit the prompt), and then from background execution — where the
prompt had *suggested* `&` and `nohup`, the agent took the suggestion, and a provision was
orphaned when the session ended. That third one was fixed by writing an absolute prohibition
into `prompt.py`: never background anything, no exceptions, three reasons given.

The prohibition was correct, well-argued, and could not possibly work.

Because the thing doing the backgrounding was never the model. When a Bash command outlives
its timeout, the harness does not kill it — it **moves it to the background**, returns a
task id and an output file, and lets the turn carry on. No rule addressed to the model can
prevent that; the model isn't the actor. We had written a rule governing the wrong party and
then relied on it.

What that costs is visible in a real incident. On u1 the model ran `start`, the harness
backgrounded it at the 600-second default, and the returned message — a timeout notice — is
very nearly indistinguishable from completion. The model had no way to check: there is no
`BashOutput` here, no `KillShell`, and the `Task` tools are deliberately absent. So it polled
the output file, saw nothing (these commands go long stretches without writing), concluded
the operation was done, and fired `apply` on top of a `start` that was still running. Both
failed. The environment was destroyed twice over.

The fix turned out to be one environment variable. The 600 seconds was never a hard limit —
it is the *default* of `BASH_MAX_TIMEOUT_MS`, and it is configurable. Raising it to thirty
minutes, comfortably past the seventeen-minute cold provision, means the harness has no
reason to background the command in the first place.

That is the shape worth keeping. **When a prohibition fails, check whether you were
prohibiting the right actor** — the durable fix removes the *reason* for the behavior rather
than adding another sentence forbidding it. The prompt rule stays, because the model
genuinely should not detach things; it just no longer has to carry weight it was never able
to bear.

Three details, each a small lesson of its own.

**Only the ceiling moves, not the default.** `BASH_DEFAULT_TIMEOUT_MS` applies to *every*
command, so raising it would mean an ordinary hung command — a curl to a dead host — blocks
the turn for half an hour. The ceiling is opt-in: it only takes effect when the model asks
for a long allowance, which the prompt tells it to do for environment work specifically. A
limit and a default are different knobs, and the temptation to move them together is how you
turn a targeted fix into a general liability.

**The old cap was invisible because it clamped instead of refusing.** Asking for 900 seconds
under a 600-second ceiling got you 600 seconds and no error at all. Silent clamping is the
same failure mode as the empty output file and the hardcoded `active_proxied_apps: []`
elsewhere in this system: a value that is *plausible* is far more expensive than one that is
obviously broken, because nothing prompts anyone to look.

**And it was verified, not reasoned about.** Published reports claim these variables are
inert in some versions, so the behavior was tested against the actual binary in both
directions: with the cap below the command's runtime it backgrounded exactly at the cap, and
with the cap above it the same command ran to completion in the foreground. That check
matters more than usual here, because ⚠️ **the Claude Code CLI is unpinned and the installer
skips it entirely when a binary already exists** — so a box's harness can be any version that
was current the day it was built, and it will never move again. A fix that depends on harness
behavior sits on ground that drifts per box.

### Letting Somebody See It (DAT-202, agent half)

Giving the box Node meant the model could finally *build* a dashboard. It still could
not show anyone. Worker instances have no public IP; everything reaches them through
the jump server's nginx, so an app on `localhost:8501` is invisible to the person who
asked for it, and the Ship step of the lifecycle had nothing behind it.

The obvious design — the model asks accounts to register a route per app, accounts
calls the provisioner, nginx gets a new block, something removes it later — is the one
we did not build. It has a registry to keep correct, a removal path that must run on
every failure mode, and orphaned routes when it doesn't.

Instead: **a reserved port band the jump server already routes straight through**. The
model binds a port in the band and the app is reachable. No registration, no
allocation service, nothing to clean up, and nothing to leak — the routes exist whether
or not anyone uses them. It is Sutra's refine-preview mechanism, reused deliberately
rather than reinvented, which also inherits its hard-won lesson (below).

**The warm signal is where the interesting design is.** A user watching a dashboard is
not idle, but nothing on the box would have noticed: they are not chatting, and the app
is not the environment. So a running app now reports `compute:<name>` — filling the
exact label space DAT-184 reserved and left empty.

The mechanism is a marker file plus a probe, and the split between them matters. **The
marker is a claim; a listening port is the fact.** Only markers whose port actually
answers count. A crashed app stops keeping the box awake immediately, an abandoned
marker is inert, and nothing has to be reliably cleaned up for the system to stay
correct. That is the whole reason this is a probe and not a registry: *prefer a design
where being out of date is self-correcting over one where it requires discipline.*

And the probe checks **both loopback and the private interface**, which is Sutra's
RUMI-369 lesson arriving pre-paid. An app bound only to the private IP is reachable
through the jump server — it is genuinely running, genuinely visible to the user — but
a loopback-only check calls it dead and the idle monitor stops the box out from under
someone who is looking at the screen. Reusing a mechanism means reusing its scar tissue,
which is most of the value.

**On authentication, the decision is the interesting part.** The band routes straight
through, so the URL is not protected by anything. The choice (Girish) was that auth is
the *user's* to require and the *app's* to implement, rather than something the platform
imposes. That is defensible — these are the user's own tools on their own sandbox — but
it only stays defensible if the model says so, so the prompt tells it in as many words:
anyone with this URL can open it, put protection inside the app if the content warrants
it, and tell the user what you did and did not protect. An unauthenticated URL the user
knows about is a choice; one they assume is private is a trap.

⚠️ **This is the agent half only.** nginx on the jump server still has to route the band
to the box. Worth recording how we learned that: both `datafye-accounts` and
`nvx-accounts` pass `proxyInfo = null` at launch, so *neither* product wires a band
through the provisioner — Sutra's must be static bastion config. The prior art we were
told to copy turned out to have a piece that lives somewhere else entirely, and finding
that out was most of the work.

### A Runtime the Product Had Already Promised (DAT-201)

The workspace has lifecycle tracks. Ask for a dashboard, an app or a tool and the
project routes through Explore → Design → Build → **Ship**. That stepper had been
rendering for months on a box with no JavaScript runtime on it at all. The product was
describing work it could not do.

The failure that surfaced it was smaller and more embarrassing than "cannot build a
dashboard". The model reached for a bundled skill's palette validator — a little script
that checks colour contrast — found no Node, said so, and then *proceeded on the
documented values instead of checking its own work*. It did the honest thing available
to it. The environment had simply removed the option of verifying.

Installing it is unremarkable: a pinned tarball into `/opt`, symlinks into
`/usr/local/bin`, exactly as Maven was already done. Pinned rather than latest, because
we had just spent a day discovering that a runtime which silently differs per box is a
bug you cannot reproduce.

Two details were worth more thought than the install itself.

**The root-owned trap, met for the third time.** `/opt/datafye/agent/venv` is root-owned
by design — that is what makes fleet memory read-only. Node's install tree is root-owned
for the same reason. And npm's default global prefix points straight into it, so
`npm install -g` would produce an `EACCES` the model cannot fix and cannot distinguish
from "Node is broken". So the installer gives the `datafye` user its own prefix. The
interesting part is *where*: in `~datafye/.npmrc`, not a profile script, because a
model's Bash command is not a login shell and `/etc/profile.d` would never reach it. The
same reasoning drove a second change — `main.py` puts that prefix's `bin` on `PATH`,
since the SDK subprocess inherits `os.environ` and nothing else would make a
freshly-installed global tool runnable by the next command. **Where a setting lives is
part of whether the setting works.**

**And the thing we chose not to do.** The ticket suggested a small pre-installed
baseline so the first build is not a cold npm fetch, which is a reasonable ask that we
did not fulfil. Pre-warming a framework means *choosing* one — React, Vue, Svelte, or
none — on evidence that only ever showed the model wanting to run a single JavaScript
file. And every project's `node_modules` lands on the same root volume: the runtime is
209 MB once, but a framework app is 100 MB+ *per project*, and unlike the runtime that
number multiplies.

So the prompt tells the model the truth instead: Node is here, a first `npm install`
hits the network and is not instant, and for a chart it already has matplotlib and for a
small page plain HTML with a `<script>` tag needs no build step at all. **Telling the
model what is expensive is cheaper than pre-paying for a guess about what it will
want** — and if evidence later shows one stack dominating, warming the npm cache for it
is a two-line change made on data.

The disk arithmetic is now written down rather than assumed, which is really an argument
for DAT-178: this box still runs everything off one root volume, and it just acquired a
dependency tree that grows per project.

### One Line of `pip install`, and What It Was Really About (DAT-210)

The per-project Python environment worked exactly as designed. The model made a venv,
found pandas, numpy, scipy and matplotlib waiting for it, and got straight to work.
Then it did this:

```
./.venv/bin/pip install -q requests
```

An HTTP client. Needed by every single REST call to our own API. Absent. A few seconds
on a fast box, minutes behind a proxy or on a cold cache — and paid again in every new
project, before the user's first question gets any attention.

Adding it is a one-word change. The interesting question is why the model had to find
out by failing, and the answer is that **two things had to agree and nothing made them
agree**: a list in a shell installer, and a sentence in a prompt describing that list.
They were written at different times by different reasoning, and nothing but care kept
them in step.

So they now read the same file. `install/quant-stack.txt` is the list; the installer
installs from it, and the prompt renders from it. Adding a package is one line in one
place.

**The drift is asymmetric, and that shapes the fallback.** Telling the model something
is installed when it is not costs a failed import and a retry — annoying, recoverable.
Telling it something is absent when it is present costs a pointless install in every
project forever. Both are bad, but they are not equally bad, so when the file cannot be
read at all the prompt names only the original four rather than guessing at the current
list. **Understating makes the model check; overstating makes it assume.** Where you
cannot be right, be wrong in the direction that gets corrected.

The other half was deciding what else belongs. The ticket floated `pyarrow`,
`statsmodels` and `tabulate`, and the temptation with a list like that is to take all of
it — each one is defensible in isolation, and disk is cheap. Except it is inherited by
every project on a box with a single root volume, so "each one is defensible" is exactly
how a 292 MB baseline becomes a gigabyte.

Measuring instead of arguing took four minutes and settled it:

| package | incremental |
|---|---|
| `requests` | 4 MB |
| `tabulate` | 0 MB |
| `statsmodels` | 55 MB |
| `pyarrow` | **132 MB** |

`requests` and `tabulate` are free and evidenced — the second because
`DataFrame.to_markdown()` raises without it, and an agent whose output is a chat message
wants markdown tables. `pyarrow` is 45% again on top of the entire baseline for a
storage format we do not need when CSV works. `statsmodels` was never actually reached
for; it just sounded plausible for a trading product.

Both omissions are now **stated in the prompt**, which matters more than the omission
itself: an absent package the model knows about is a `pip install` it can make
deliberately, while an absent package it does not know about is a failed import and a
guess about whether the environment is broken. The measured numbers live in the file, so
the next person to want `pyarrow` argues with figures rather than re-deriving them.

### The Confidently Wrong Lesson (DAT-209)

An agent looking at a broken environment said this:

> *"The SIP container logs are completely empty, which means the apps never actually
> launched."*

It is a good inference. It is also false: Rumi services write to log files *inside*
the container and never to stdout, so a perfectly healthy service shows an empty
`docker logs`, exactly like one that never started. The agent acted on it — and then
did something worse than acting on it. It **wrote the rule into its own memory**, as
a durable lesson for next time.

Two turns later it caught itself, but only by luck: a later check happened to
contradict it.

The striking part is that we already knew. The trap was written down, carefully, in a
human-facing diagnostics note — a place the model cannot read. So it rediscovered the
trap the expensive way, on a user's environment, and briefly institutionalised the
opposite of the truth.

**Memory turns a one-off mistake into a policy.** That is the whole hazard, and it is
specific to systems that learn. A wrong inference costs you one turn. A wrong
inference *written down* costs you every future turn that consults it, and it is
applied with more confidence each time precisely because it is now "remembered"
rather than "guessed". A durable false rule about diagnosis is worse than no rule at
all.

So the fix has two halves, and it would be incomplete with either one missing.

**Give it the facts.** The fleet-memory bank had shipped as an empty scaffold since it
was built — the feature existed and had nothing in it. It now carries the diagnostic
traps: empty `docker logs` proves nothing; containers that are "Up" are *machines*
running `sshd` and can be holding no applications whatsoever; the only thing that
settles it is asking for data and seeing data; the real error is already written to
`~/.datafye/logs` before you start theorising. Facts the model can reach beat facts it
must re-derive, every time.

**And raise the bar for writing one.** The memory protocol now separates two things
that had been treated identically: an *observation* about this user's setup, which is
cheap to record and cheap to be wrong about, and a *general rule* about how the
platform behaves, which is expensive to be wrong about. A rule may not be written from
a single observation or a plausible inference; it has to say how it was verified; and
if fleet memory disagrees, fleet memory wins.

Note the asymmetry that makes this work: **the cost of writing down a wrong rule is
much higher than the cost of failing to write down a right one.** The right one will be
re-derived next time at the cost of a few tool calls. The wrong one silently corrupts
every diagnosis that follows. When the error costs are that lopsided, the correct bar
is not "is this probably true" but "could I show someone why".

A smaller thing shipped alongside, from the same session's evidence: the model had
guessed the hostname `local-foundry-dev-api-rest.datafye.local`, which does not exist,
and probed three candidates before finding the real one. The prompt now simply lists
them. It is worth noticing that this is the same bug in a cheaper costume — a fact the
system knows for certain, left for the model to reconstruct.

### The Turn That Died Because It Looked At Its Own Work (DAT-204)

A user spent thirty-seven minutes on an earnings analysis. At the end of it the model
read back a chart it had drawn, to check the layout — a habit that had already caught two
real collisions in that same session. The turn died on the spot, with an error about JSON
and a buffer size. The next message came back "Could not reach the agent". Only the second
retry recovered, and the work survived only because the analysis had been written to files
along the way.

The mechanism is unglamorous. The CLI writes one JSON message per line; the SDK frames
those lines and refuses any single message larger than a megabyte. The refusal is raised
out of the **read loop** — not out of the tool call. So it does not fail the read and let
the model try something else; it ends the conversation's turn and everything in it.

**The blast radius did not match the mistake**, and that is the part worth generalising. A
tool call is a small, recoverable unit: it can fail, the model reads the failure, adapts,
continues. A turn is a large, unrecoverable one. This bug took an error that belonged to
the first category and reported it in the second, and the cost of the mismatch was
everything the user had done that hour rather than one wasted step.

Three changes, because none of them is enough alone.

**Raise the ceiling.** Sixteen megabytes instead of one — far above any legitimate result.
This makes the reported incident impossible. It is also, on its own, a false comfort: a big
enough payload still blows any finite cap, and the cap has to stay finite or a runaway
result trades a lost turn for a lost process. Verified rather than assumed, by driving the
real transport: two megabytes dies at the default and passes at sixteen, and twenty
megabytes still dies at sixteen. There is always a payload big enough.

**Refuse before you read.** A `PreToolUse` hook checks a file's size and, past half the
buffer, denies the read with a message explaining what to do instead — `head -c` a log,
summarise a data file in Python, check an image's dimensions rather than reading the image.
A denial costs one tool call; the alternative costs the turn. The threshold is *half* the
buffer rather than the whole of it because the framer bounds the encoded message: JSON
escaping and the envelope make it bigger than the file on disk, and base64 for an image
adds a third again. Half absorbs both without arithmetic that goes stale the moment the
envelope changes.

⚠️ **The hook fails open, deliberately.** It runs before every single `Read`. A guard that
breaks reading would be far worse than the bug it prevents, so an unstattable path, an
unfamiliar input shape, a permission error — all of them allow the read and let the CLI
decide, exactly as before the guard existed. When you insert yourself into a hot path, the
question is not "is my check correct" but "what happens when my check is wrong".

**And say something true when it happens anyway.** The raw error names our transport and
reads like data corruption, which sends the reader looking in entirely the wrong place. It
now says that a step produced more output than one message can carry, that anything already
written to files is safe, and to ask for a smaller piece. Everything else keeps its own
wording, because a message that is merely technical beats one that is confidently wrong.

**A postscript that changed what we thought we were fixing.** None of the obvious vectors
reproduce on a current CLI — it already refuses huge text files, truncates bash output and
downsizes images. Chasing why led somewhere more useful: `_find_cli` prefers the CLI
**bundled inside the SDK** over anything on `PATH`. So the harness version is not the one
the installer carefully installs; it is whatever `claude-agent-sdk` pins in
`requirements.txt`. A whole class of "why does the box behave differently from my laptop"
lives in that gap, and we had been reasoning about the wrong binary — including, one commit
earlier, in this very repository's notes about DAT-203.

### Calling It What Everyone Else Calls It

Accounts mints **project** ids. The SPA shows **projects**. The user thinks in
**projects**. Inside this agent, the same entity was a **strategy** — in the folder
names, the function names, the environment variables, and the memory scope the model
reads on every turn.

That was defensible once, when the thing really was a trading strategy. It stopped being
defensible when the product grew: a project can now be a dashboard, a piece of research,
a small tool. The word had quietly become narrower than the thing it named, which is the
kind of drift nobody notices because each individual use still reads fine.

So it is `project` everywhere now: `<state>/projects/<id>/`, `project_dir`,
`projects_base`, `DATAFYE_AGENT_PROJECTS_DIR`, PROJECT memory, per-project skills.

Two decisions inside it are worth keeping.

**No back-compat, deliberately.** There is no migration from the old `strategies/`
directory and no fallback for the old environment variables — and the *older*
`conversations/<id>.json` migration went too, rather than being left as the one surviving
legacy path pointing at a directory nothing else mentions. This ships to freshly
provisioned boxes. ⚠️ An upgraded box carrying `strategies/` comes up with **no projects
at all**: the data is still on disk, but nothing reads that path. That is a real
operational consequence, and it is written down where the person doing the release will
find it, because "rename it and migrate quietly" is the option that produces a silent
half-state.

**`conversation_id` stays.** It is the accounts-minted id threaded through `/v1/chat` and
the legacy `/v1/conversations` endpoints — an API name, not the vocabulary this was
about. Renaming it would churn the wire format for no gain, so the inconsistency is
deliberate and is recorded *as a decision* rather than as unfinished work. There is a
difference between a rename you did not finish and a rename you chose to stop, and only
one of them should tempt the next person.

### What the Bank Was For (DAT-176)

Fleet memory had been built for weeks and contained nothing. The scope rendered as
absent, which is exactly what an empty bank *should* look like — and also exactly what a
missing feature looks like. Seeding it with the diagnostic traps was the obvious half.

The instructive half was the rule that came with it: **a platform workaround belongs in
fleet memory, not the prompt.** The prompt is paid on every single turn; a workaround
only matters when the model is doing the specific thing it applies to. Moving them trades
an always-on cost for an on-demand one.

Then the actual work turned out to be neither writing nor moving, but *checking*. The
candidate list had been drawn up weeks earlier, and the tickets shipped since had moved
underneath it. Six items went in; two did not survive contact:

- **"On DEGRADED, deprovision and rebuild"** is now the *opposite* of correct. DAT-197
  made `start` converge, and the prompt teaches converge-first precisely because a
  rebuild destroys deployed datasets and the history already downloaded. Copying the list
  faithfully would have reintroduced the behaviour two tickets were spent removing.
- **"Run the CLI as `datafye`"** is an operator fact. The agent already runs as
  `datafye`; it would have been noise in the model's context forever.

And a trap worth naming, because it will recur: **a Done ticket tells you that work
finished, not which way it went.** DAT-107 is titled *"crypto quotes return empty —
investigate and fix (crypto quotes must work)"* and is marked Done. Its commit is
`Signal that crypto has no quotes`. The provider has none; the resolution was to make the
API *say so*. Reading the title would have deleted a true warning. DAT-101 is the same
shape — Done, with the platform fix explicitly deferred, so the constraint it documents
is still live.

The honest accounting: this saved 78 tokens a turn. The trigger line and the new index
entry ate most of what the moved block freed. The gain was never really the tokens — it
was that the content is now verified, and that two pieces of confidently wrong guidance
did not get promoted into a durable bank.

### Nobody Was Checking That the Three Surfaces Agreed

There are three descriptions of how this system works: **the code**, **the prompt**, and
**the docs**. The code is the truth. The prompt is what the model believes. The docs are
what the model is told to consult when it doesn't know. Nothing had ever compared any two
of them.

A full audit of the prompt against the code found **five wrong claims**. The sharpest was
a hostname: the `/openapi` example pointed at `local-foundry-dev-api-**rest**.datafye.local`,
which does not exist. That is the *exact* mis-guess DAT-209 was filed about — and it was
sitting forty lines from the block added that same day to stop the model guessing it. The
fix and the bug coexisted happily, because nothing read the whole file.

Another told the model that readiness "is recorded by whatever last changed the
environment" — the design that was built, shipped, and then deliberately reverted. The
prompt was teaching an architecture we had rejected.

And one was pure self-contradiction: the prompt instructs "PLAIN ASCII PUNCTUATION ONLY,
no em dashes" while itself containing fifty-two of them. Models imitate the register of
their instructions, and non-ASCII output is precisely what forced `ESCAPE_NON_ASCII` onto
the accounts store. An instruction the prompt visibly disobeys is worse than no
instruction, because it teaches the opposite of what it says.

A second pass, against the docs on disk, mostly vindicated them — the
REST-reference-is-stubs claim, crypto having no quotes, every CLI command named, and the
hostnames, which match the docs exactly. In 183 hostname occurrences across the docs, the
phantom `-api-rest` appears **zero** times. **Cross-checking the docs would have caught
the bug outright.** The right answer was already written down, in a place the model is
told to read, and no process ever compared the two.

The generalisable point is about *rates*, not incidents. Four stale claims had surfaced
earlier the same day purely as side effects of unrelated work. Nine wrong claims in a day,
eight of them found by accident, is not bad luck — it is the signature of a surface that
nothing audits. **Every ticket changes the world the prompt describes without touching the
prompt.** So the prompt now gets read in full whenever a batch lands, and
`tests/test_prompt_audit.py` pins every finding, including a blanket non-ASCII sweep.
⚠️ It did not exist for a day after this sentence first claimed it did — see *The
Safeguard That Did Not Exist* below, which is the more useful half of this story.

⚠️ One correction belongs here, because it is the same failure in miniature. The PR that
introduced that test claimed it "grows to 21 assertions". It did not: two string-anchored
insertions into the test file had silently failed to match, so those checks were never
added and never ran. The suite reported ALL PASS because there was nothing there to fail.
**A silent no-op edit and a successful edit look identical unless you check the result**,
and "the tests passed" is worth nothing if the test you added is not in the file. The
count is now verified by counting the `ok` lines the run actually prints.

### One Lifecycle, Two Readers (DAT-216)

`datafye foundry local status` shipped, became the first command anyone should run
against an environment, and was never documented — not a reference page, not a mention in
any guide. DAT-200 then added the `IN PROGRESS` and `PARTIAL` verdicts, so even the
vocabulary was undocumented. Meanwhile the environment guides opened with `provision`,
addressed to someone standing up their own machine.

That left the agent in an awkward spot. It is told to consult the docs; the docs walked it
straight into the one command it must never run. The first fix was to tell the model *not*
to take lifecycle advice from the docs — a divergence note, written the same day.

That was the wrong shape, and the better framing was a single sentence: **there is no
reason the model should work differently from a human, except that a human has to boot the
foundry.**

So the docs now state the recommended way to work for everyone — provision **once**, then
`status`, `apply` and the idempotent `start` to change and repair in place, with an
explicit warning that reprovisioning is not a repair but a demolition. And the prompt
shrank: the model simply joins that same lifecycle at step 2, because step 1 is already
done for it.

The divergence note went away. It had been a workaround for a documentation gap, and once
the gap was closed there was nothing left for it to work around. **When two components
need different instructions, it is worth asking whether the difference is real or whether
one of them is just under-documented** — here, the genuine difference was exactly one step
long.

`start.md` got a correction in the same pass: it had listed "the deployment is currently
stopped" as a *prerequisite*, which predated `start` becoming idempotent. The command that
repairs things was documented as requiring the thing to be off.

### A Note on Where All This Stands

The whole arc above — the graceful stop, derived readiness, intent through the model, the
warm signal, the presence heartbeat, the foreground-command ceiling, the oversized-result
guard, the seeded fleet bank, Node, the app port band, the project rename and the prompt
audits — went out in **RC 2.0.37** and was verified on a live sandbox (see *The Box
Arrives* below). What followed it (the app-server exception, the band move, the harness
reporting, the environment column, the per-app markers, the intent-classifier fix, the
broker redirect, the upgrade wedge, the wedged-environment readiness fix and the retirement
of the deployment events) went out in **RC 2.0.46** and is **released but almost entirely
unverified on a box**, so the paragraph below still applies to it — a released fix is only
true of a sandbox once that sandbox's auto-upgrade has run and somebody has looked. The
full ledger, including what is deferred and what is merely unverified, is in *Where This
Stands, and What the Next Person Picks Up* at the end of this arc.

Agent changes travel in an agent release, so a fleet box only gets them when that release
is published and the auto-upgrade picks it up. Until then the code is true of the
repository and not yet true of any sandbox, which is a distinction this project has
learned to state out loud: **a fix that exists only in `main` has the same effect on a
user as a fix that does not exist.**

Two things make that harder than usual this time.

⚠️ **The components must move together — but not in an order you choose.** A box carrying
the new agent but an old CLI has the boot reconciler without the converge `start`, and
that combination degrades to launch-everything, which fails on a partially-running
environment. The instinct is to sequence the releases; **there is no sequence to get
right.** A Datafye RC is a *single build chain* — platform, CLI, MCP server, samples,
deploy engine and the agent all built at one version by one trigger — so within a release
this skew cannot occur. (`datafye-accounts` is the one exception: its own `1.0` line, its
own deploy.)

The real skew vector is the one the single chain does not cover: **the agent auto-upgrades
between RCs on its own cron**, so a long-lived box can end up carrying an agent newer than
the CLI and deploy engine baked into it. A freshly provisioned box has neither problem.
Reasoning about a release order that does not exist produced confident, wrong advice here
before the build chain was checked — *ask how the thing is actually built before designing
around how you assume it is built.*

⚠️ **And for once, auto-upgrade is not enough.** The project rename means a box still
carrying `strategies/` will come up with no projects at all — its data intact on disk and
unread. Any box with real project data has to be **reprovisioned rather than upgraded**,
which is the opposite of how agent changes normally reach the fleet, and precisely the
kind of thing that is obvious in the repository and invisible on the box.

A related honesty: a growing list of acceptance criteria across these tickets is
unverifiable without a running hosted sandbox — the dormancy run, the intent push, the
heartbeat, the readiness round-trip, the raised timeout ceiling against the *bundled* CLI,
the Node install, the warm signal from a live app, and the fleet block appearing in a real
prompt. They are not forgotten and they are not done; they are queued behind one box.

### The Box Arrives, and Four Things Fall Over

RC 2.0.37 was cut and a sandbox provisioned. Most of the queue above passed on the first
try: the boot reconciler left an empty foundry *running*, the old first-boot unit was
properly retired, `DATAFYE_AGENT_PINNED=false` on a baked box (the fix that had silently
frozen the entire fleet), Node and the quant stack, the fleet memory bank answering a
question only it could answer, `active_proxied_apps: []` on an idle provisioned foundry,
and the readiness transition rendering all the way through to the accounts console.

Then four defects, and **not one of them was findable without the box.** That is the
finding, more than any of the four.

**The app you cannot start.** The prompt told the model to serve an app on the preview
band and hand the user a URL. DAT-185 forbade backgrounding "not for environment
operations, not for anything else". There is no third option — a foreground server holds
the conversation open for as long as the app lives — so the band, the marker, the warm
signal and the jump-server route had all been built around a hole where the app itself
should be. It was found only because writing the end-to-end test required a legal first
step and there wasn't one. Each section was correct alone; **the contradiction lived
*between* them, a hundred and fifty lines apart, where no review of either would see it.**

The fix was not a blanket exception but a reading of what the ban is *for*. All three of
its reasons — you cannot await it, kill it, or see it finish — are supervision problems,
and none applies to a server: orphaning is the required behaviour, finishing is failure,
and liveness is the listening port the warm signal already probes. So: **detaching is
forbidden because you cannot supervise what you detached, and an app server is the one
case where the port is the supervision.** The prompt now hands the model a test rather
than a taxonomy — *if it produces a result, run it in the foreground; if it answers on a
port, detach it.*

**The band nobody could use.** Asked to serve on 8080, the model hit `Address already in
use`. `rumi-solace` publishes 8080 and `rumi-influxdb` publishes 8086 on every box, empty
foundry or not. The band came from Sutra, where it is correct — there is no Datafye
platform underneath it there. **Reusing the mechanism was right; reusing the numbers
carried an assumption that did not survive the move.** It went to 10010-10019: out of the
80xx neighbourhood entirely rather than shuffled within it, and starting at 10010 rather
than 10000 because 10000 is Webmin's conventional default and putting our first port where
something else conventionally lives is the exact mistake being fixed.

**The harness that recommends what the prompt forbids.** Testing the raised timeout
ceiling with `sleep 700` produced a refusal from the *tool layer*, offering two remedies:
`Monitor`, which this agent does not have, and `run_in_background: true`, which is the
technique that orphaned a provision on u1. The ban listed only shell constructs (`&`,
`nohup`, `setsid`), and `run_in_background` is a **tool parameter** — so a model obeying
its own harness was not obviously breaking the letter of the rule. It refused anyway and
said why, which is the wording working under direct pressure and not a reason to leave the
hole. Fifth instance of *never offer, forbid, or rely on a capability the surface does not
control* — and the first where the conflicting advice arrives in an **error message**, which
no amount of tool-list curation can reach.

**A version that was never measured.** "The bundled CLI is 2.1.85" had been written into a
ticket, a correction to that ticket, and `CLAUDE.md`. It is 2.1.228. The number had been
read off the local dev venv, which carries SDK 0.1.51 while production resolves
`>=0.2.128,<0.3` — a trap that was *already documented in the same ticket*, item 4, and
walked into while writing the correction above it. **A version derived from a pin range is
a guess about what resolution will do, not a fact.** `/v1/bom` now reports the harness, so
it is a number anyone can read instead of one people infer.

### The Safeguard That Did Not Exist

The worst of it was not in the code.

`CLAUDE.md` and `PROJECT.md` had said for a day that `test_prompt_audit.py` pinned every
finding from the prompt audit, "including a blanket non-ASCII check, so they cannot come
back quietly". **The file was never committed.** The checks had been written as a
throwaway during that session, run once, and then documented as though they had been
committed.

So nine findings sat unguarded behind a sentence saying they were guarded — which is
**strictly worse than saying nothing**, because a stated safeguard stops anyone looking for
one. "I ran the checks" and "the checks exist" are different claims, and only the second
belongs in a document.

Written for real, it failed twice on its first run. The em-dash sweep had left 9 warning
signs and 3 arrows, so the prompt was still teaching by counterexample the very thing it
forbids. And the port band still contained platform-occupied ports. **Both had been
recorded as already handled.**

It renders the real prompt through `build_system_prompt` rather than grepping the source,
because the quant stack, the bash ceiling and the preview base are all composed at build
time and a source-level check would pass while the rendered prompt was wrong. And every
check is run against the historical bug it guards, reintroduced deliberately — the wrong
hostname, the reverted readiness wording, an em dash, a renamed marker field — because this
repository has already shipped a suite whose assertions silently never matched and passed
vacuously. **A green test is evidence of nothing until you have watched it go red.**

### The Probe That Reproduced the Bug It Was Written to Fix (DAT-215)

The fix for "nobody knows which harness a box has" was `harness.py`: `GET /v1/bom` now
carries a `harness` block saying which Claude Code CLI runs turns, where it came from
(`bundled` or `path`), the SDK version that chose it, and the PATH CLI's version when it
differs.

On the first real box it reported `cli_version: null`, while `path_cli_version` from the
same subprocess call reported `2.1.228`. Running the bundled binary by hand a minute
later took 0.996 seconds and printed the version. So the report was not merely wrong, it
was **unfalsifiable**: nothing recorded whether the probe had timed out, exited non-zero,
or failed to execute at all. A module written because *a fact nobody can read is one
people guess about* had produced, one level down, a fact nobody could read. **An unknown
that cannot say why is barely better than no field.**

Three things came out of that, and each is a small general rule.

**Say why.** `cli_version_error` now carries `timed out after Ns`, `exit N: <stderr>`, or
the exception, and is logged at WARNING when set.

**Size the timeout for the cold case, because you will only ever measure the warm one.**
The bound went from 10 seconds to 60. The bundled CLI is a ~308 MB Bun binary, and its
first exec on a box has to fault the whole thing in from a cold EBS volume before Bun
even starts. A warm re-run takes about a second, **which is exactly what makes this easy
to under-size: every measurement you take by hand is warm, because taking it is what
warms it.** Nothing waits on this probe, so a generous bound costs nothing.

**Cache success, never failure.** The first cut cached unconditionally, which pinned the
wrong answer in for the life of the process. This probe is *most* likely to fail on its
first call: cold binary, cold page cache, a box still settling after boot. Retrying costs
one subprocess on a page nobody polls.

**...and then "retry until it works" turned out to be its own bug (DAT-501).** "A page nobody
polls" is true of a healthy fleet, not of an attacker: `/v1/bom` is unauthenticated, and on a box
whose CLI can *never* answer (no AVX, a broken binary, no CLI at all) nothing was ever cached and
there was no lock, so every request forked the 300 MB binary and fifty concurrent requests forked
fifty. The rule that fixed one failure mode had quietly reopened the one the cache was invented to
close. Now only one probe runs at a time (a request that finds one running gets the last answer
rather than waiting), a failure is kept for 60 s, and a success for the process's life. The lesson
is the general one about caches in front of expensive work: **decide what happens on failure AND
under concurrency, not just on success**; a cache that only remembers good news is a retry loop
anyone can drive. Caught by code review of the Rumi Support Agent's port of this module (RUMI-527),
which is a nice argument for reviewing a port as carefully as an original.

And the number itself: the bundled CLI is **2.1.228**, running under SDK **0.2.136**. The
figure that had been written into a ticket, a correction to that ticket, and `CLAUDE.md`
was 2.1.85, read off a local dev venv carrying SDK 0.1.51. **A version derived from a pin
range is a guess about what resolution will do, not a fact.** The pin that was blocked on
measuring it is now writable: `claude-agent-sdk==0.2.136`.

One question the ticket also settled: the CLI the installer puts on `PATH` is **not** the
harness and never was. Nothing in the agent invokes it. It stays as the SDK's fallback for
some future version that ships without a bundle, which is cheap insurance, and its ~300 MB
of duplication is now written down against DAT-178 so the trade-off is a decision rather
than a discovery.

### The Command That Failed Every Time, and Would Never Have Been Found

The model's first command of its first app was `ss -ltn`, exactly as the prompt tells it
to run. It failed. The next command used `/usr/sbin/ss` and everything worked.

systemd hands a service a minimal `PATH` with no `/usr/sbin` in it, and `ss` is what the
prompt calls for **twice per app**, once to pick a free port and once to verify the bind.
So the very first instruction in the app workflow was broken on every box, and the app
still came up every time, because the model recovered.

**That is the whole reason this is interesting.** Nothing failed. No exception, no error
rate, no alarm. The cost was one wasted round trip per app for the life of the product,
paid in tokens and latency, and the only way to find it was to **read a transcript**. A
self-correcting agent quietly absorbs the defects in its own environment, which is
wonderful for reliability and terrible for observability, and it means transcript reading
is not a nicety but a distinct class of testing.

The fix went on `PATH` (`_EXTRA_BIN_DIRS` in `main.py`) rather than into the prompt as
`/usr/sbin/ss`. The path is a property of the box, not of the instruction, and the next
sbin tool the model reaches for would hit the same wall.

### One Marker, Two Dashboards (DAT-221)

The keep-awake marker was one file per **project**, so a project could keep only one app's
worth of the box awake. A user with two dashboards had one of them invisible to the warm
signal, and stopping the tracked one let the idle monitor dorm the box while the other was
still serving a page they had open. **The band holds ten ports precisely so several apps
can run at once, so a one-per-project marker contradicted the reason the band exists.**

How it was found is the part worth keeping. **The model noticed.** It flagged that the
keep-awake mechanism tracks one app at a time, repointed the marker to the survivor when
the first app was stopped, and wrote a note in that project's `CLAUDE.md` to remember the
untracked port. It used **project memory as a substitute for a mechanism that did not
exist**, and it was right to, and it should never have had to. Behaviour that depends on
the model spotting an infrastructure gap is not a guarantee, and the workaround was being
paid for in tokens on every single turn.

The fix is one marker per app, `.datafye-app-<port>.json`, globbed. A **file per app
rather than a list in one file**, deliberately: starting an app writes one file and
stopping it deletes one file, so two apps never read-modify-write anything shared and
neither can lose the other's entry. The self-healing property stays per app, so a stale
marker whose port is dead is ignored on its own without taking a live sibling with it.

The glob deliberately also matches the older single `.datafye-app.json`. That costs
nothing and closes a real window: an agent upgrade while an app is running would otherwise
orphan that app's marker and let the box go cold with the user's page open, **the exact
failure being fixed, caused by the fix**. Entries dedupe by port so a leftover legacy
marker cannot report one dashboard twice.

### "Kill the App" Is Not "Stop My Environment" (DAT-222)

A user asked Yukti to build a page, then said *"cool, kill the app"*, and later *"stop the
first app"*. The post-stream intent classifier read that as a standing decision about
their **environment** and recorded `foundryIntent=stopped` in accounts. The admin console
then showed "ready Foundry, intent: stopped" for a foundry nobody had asked to stop.

That is not cosmetic. `foundry-boot.sh`'s rule is that intent `stopped` means do nothing,
whatever the observation. So the next time that box dormed and woke, the foundry would
stay down and the user would have lost an environment they never asked to lose, which is
precisely the harm the classifier's bias towards "no decision" exists to prevent.

**Neither feature was wrong on its own.** The classifier was written when the only thing a
user could ask to stop *was* the environment. DAT-202 and DAT-219 then gave the model the
ability to run user-facing web apps, and with them **a whole new noun that "stop"
attaches to**. Every negative example in the classifier's prompt was an environment
operation performed as a step in work, so nothing in it separated an app from the platform
underneath it. This is the same shape as DAT-219's contradiction and DAT-225's wedge:
**the defect lives in the composition, and reviewing either half alone finds nothing.**

Two changes. The classifier is now told plainly that an app is not the environment, with
the phrasings it actually failed on. And **it logs its own reason whenever it decides**.
The `reason` field had always been requested from the model and always thrown away, so the
misfire left nothing behind saying what it thought it heard; the only evidence was a
changed field in another service. **A decision that can leave somebody without an
environment has to be able to explain itself.**

### A Redirect to a Domain That Does Not Exist (DAT-224)

`broker.py` defaulted `BROKER_REDIRECT_URL` to
`https://developer.datafye.io/broker-callback.html`, and that domain **does not resolve at
all**. The installer never sets the override. So every box in the fleet used the dead
value: a user linking a brokerage was sent through ConnectTrade's OAuth flow to a host
that answers nothing. That is the first step of the entire trading path.

The default was correct once. The workspace and the public site were one app on
`developer.datafye.io`; the workspace was later extracted into Yukti on its own domain and
the old host retired, and this default was left behind with nothing pointing at it.

**It survived because nothing fails until a real user links a real brokerage.** The agent
builds the URL, hands it to ConnectTrade, and returns 200. Every test short of completing
an OAuth round trip passes. The one component that would notice is the **user's browser**,
at the far end of a redirect nobody on our side observes.

The lesson is sharper than "keep your config current": **a default pointing at a domain we
no longer own is worse than no default.** An unset value would have failed loudly at
startup, in front of whoever deployed it. A stale one fails silently, in front of a
customer, at the worst possible moment.

The same pass retired the dead host from 14 README references (including a tier table that
told self-hosting readers to point `developer.datafye.io` at their own agent), `CLAUDE.md`,
`PROJECT.md`, and the nginx placeholder page the installer writes. And how it surfaced is
worth remembering: somebody pulled on a mismatch between a CNAME and a `CLAUDE.md` **in a
different repository**. The documentation discrepancy was the visible end of a broken
product path.

### The Upgrade That Took the Box Down and Kept Trying (DAT-225)

An upgrade to 2.0.39 wedged a box. `git` refused the agent tree with *"detected dubious
ownership"*, the installer died at step 7 under `set -e` with the agent already stopped at
step 4, and the once-a-minute cron then repeated that identically for as long as anyone
watched. The agent never came back.

Three independent faults, each harmless alone:

1. **`cp -a` preserves ownership.** In the AMI-bake path, `/opt/datafye/agent/app`
   inherited whoever owned the build checkout rather than root, so every later upgrade ran
   `git` there as root from cron, and git refuses a repository owned by another user. Fixed
   by chowning the tree to root after the copy (which is what it should have been anyway,
   since root ownership is what makes the tree read-only to the agent) and by passing
   `-c safe.directory` on the git calls, **scoped per call rather than written globally**
   so the exemption cannot outlive the command or widen to a repository we did not put
   there.
2. **A stop with no way back.** The installer stops the agent at step 4 and starts it at
   step 11, with `set -e` and nothing in between to restore it. Any failure anywhere in
   that span left the box down. There is now a trap that restarts the previous agent on a
   non-zero exit, cleared just before the deliberate start so the normal path is untouched.
   The old code is still on disk when an install dies partway, so starting it restores a
   working agent.
3. **A retry rule that read our own damage as permission.** `upgrade-check.sh` treated an
   unreachable `/health` as "nothing to protect, proceed", which is correct in isolation
   and exactly wrong when the thing that made `/health` unreachable was this script.
   Failures now back off 1, 5, 15, 30, 60 minutes and log why. It never gives up entirely,
   because a fix published upstream must still be able to reach a wedged box unattended.

The composition is the lesson. A stop-then-start with no failure path, plus a gate that
interprets our own outage as a green light, turns a one-line git complaint into indefinite
downtime. If you keep one sentence from this section, keep the second fault's: **never
take a service down at a point from which the script cannot guarantee it comes back.**

And the second-order one, which shapes how any fix like this ships: **a fix for something
that breaks upgrades cannot arrive by upgrade.** Boxes already carrying the bad ownership
need a re-bake or a manual `chown`, exactly like the `--pin` bug before it.

### A Wedged Environment That Called Itself Ready (DAT-226, DAT-217)

The accounts panel showed **ready** for a box whose CLI said **DEGRADED**: containers up,
deployment API not answering, services needing a relaunch. It also showed no environment
type at all.

**`derive()` short-circuited on intent.** The `intent == stopped` clause returned READY
before looking at the observation at all, so any environment on a box with intent stopped
read as ready, wedged or not. The clause is right about what it was written for. A foundry
the user asked to stop is in good order, and it is still ready when found *serving*,
because that is **more than intended rather than less**. But "broken" is neither more nor
less than intended. Nobody asked for it, and it should never have been folded in with the
other two.

It was doubly misleading here, because the intent itself was wrong: DAT-222 had read "kill
the app" as a decision to stop the environment. **A misclassified intent silenced the one
signal that would have exposed it.** Two bugs from the same session, one hiding the other.

**`observe()` could not tell two silences apart.** A quiet deployment API is all the HTTP
probe sees, so a cleanly stopped foundry and one whose containers are up with a dead API
produced the same answer. There is now an `OBSERVED_ABSENT` distinct from `OBSERVED_DOWN`,
established by asking the CLI: one subprocess, and only on the path where something is
already known to be wrong. Under intent stopped, ABSENT is ready and DOWN is not.

**The type went blank because it is read from the deployment API, which was down.** The
environment type is a property of what is **provisioned**, not of whether it answers, and
it cannot change without a rebuild, so it is now remembered once read. Going blank hid it
exactly when somebody is staring at a broken box asking what kind it is.

That type is DAT-217's half: `/health`'s foundry block carries `env_type` as `foundry`,
`trading`, or `null`, inferred from `GET /deployment/systems` because a trading environment
stands up `datafye-broker-stocks-system` and a foundry never does. It is matched on a
**substring**, since system names carry the version (`datafye-api-system-2.0.37`) and
equality would break silently on the next release. And `null` means *could not tell*, never
*there is no environment*, which is the distinction the whole readiness block exists to
preserve.

The best thing to come out of this change was a habit. **Printing the whole truth table
caught a regression this change introduced**: `intent=running` with nothing provisioned
fell through to UNKNOWN, where the old collapsed-DOWN behaviour had correctly said NOT
READY. It has its own branch now. **A truth table is worth printing in full every time it
is touched, because the row you break is never the row you were thinking about.**

### State Is Not an Event (DAT-234, DAT-235)

For most of this agent's life, the way the workspace learned what environment it had was
this: you sent a message, the agent finished the turn, and on its way out it read the
deployment and pushed two frames down the same stream your reply had just arrived on —
`env_status`, a parsed summary of what was deployed, and `descriptor`, the raw YAML for the
browser to relay onward to accounts.

It worked, in the sense that the panel usually showed the right thing. But look at what was
actually going down that pipe. Every other frame on it is *a thing that happened during the
turn*: some text, a thought, a tool result, a cost badge, a lifecycle stage, a deliverable.
Those two were **photographs of the box**, taken at whatever moment the turn happened to
end, sent down a stream whose only real qualification was that it was already open.

The symptom follows from the shape, and it is completely undramatic, which is why it
survived so long: **a workspace that had not run a turn knew nothing at all about its
deployment, and one that had knew something that might be minutes old.** Open a project you
last touched yesterday and the panel sits blank until you say something. Provision a
dataset over SSH and the workspace never hears about it. Nothing errors, nothing looks
broken — you simply have to *talk to the agent* to find out what the box has, which is a
strange precondition for a fact the box could be asked directly at any moment.

The descriptor half had a second problem stacked on the first, and it is the better story.
The descriptor is a fact the **agent** holds and **accounts** needs to record: a
server-to-server write between two components on the same network. It was being routed
**through the user's browser**. The agent emitted it, the SPA caught it, the SPA PATCHed it
onward. So the record was kept only when a tab happened to be open, happened to stay open
past the end of the turn, and happened to complete the PATCH — and every headless or
CLI-driven change was never recorded at all. It is rather like posting a letter to your
neighbour by handing it to whoever walks past your door. It usually arrives, and you will
never be able to explain the days it does not.

So both frames are gone, along with `_derive_env_status`, which had been quietly
maintaining a second, independently-derived view of an environment the readiness block
already describes. The descriptor now goes agent → accounts directly, on the same
forwarded-JWT channel that usage, satisfaction, feedback and foundry-intent already use, at
both points the agent reads the deployment (mid-turn when an environment-changing tool
finishes, and at turn end). And deployment state is read the way state ought to be read: by
**polling `/health`**, whose `foundry` block carries readiness, environment type, datasets
and — since DAT-233, on the same once-a-minute pass — the descriptor's symbols, broker and
mode. That block now refreshes every 20 seconds rather than every 60, because the snapshot
`/health` serves is the binding constraint on freshness, *not* the reader's poll: a UI
asking every 15 seconds against a 60-second snapshot is reading one value four times over.
Lowering it is safe because the observation loop sleeps *after* each pass, so passes can
never stack — and a slow pass, which is what a dead service produces, pushes the next one
out. It self-limits exactly when something is wrong.

One casualty is worth defending, because on paper it reads as a loss. There used to be a
`transitioning` frame that put "Applying..." on the screen while an environment change ran.
It came from **guessing at a tool name** — the agent watched what the model was about to
call and inferred the box was busy. The poll replaces it with the operation *actually* in
flight, read from the DAT-183 marker on disk, and that half is not subject to the
observation lag at all: it is read live on every `/health` call. A guess was traded for a
fact.

Two smaller things landed under the same rule about what `/health` is allowed to be. It now
reports **`agent_version`**, read once at import out of the installer's `bom.json`, so
"which build is that box on?" stops being an SSH question. Caching it is not a shortcut but
an exactness: an upgrade replaces the code and restarts the service, so the version cannot
change under a running process. And ⚠️ **an absent `agent_version` is an answer rather than
a gap** — it means that box has not upgraded since before the field shipped, which is
precisely what you were trying to find out. The rule both obey is the one that has kept
this endpoint honest since DAT-198: **`/health` is polled every minute by the upgrade cron,
by accounts for dormancy and by the SPA, so it may carry only facts that cost no more than
reading a variable.** Anything expensive belongs on `/v1/bom`, or behind the background
observation loop.

The general lesson is short enough to carry into any system with a stream in it: **state
that exists continuously should be polled; an event stream should carry what happened, not
what is.** The tell that you have the shape wrong is exactly the one here — *the reader's
knowledge depends on whether some unrelated activity recently occurred*. If a panel only
knows something because a turn ran, a build finished or a job was submitted, what you have
built is a cache with no invalidation and a refresh policy made of coincidence.

A footnote on how cheap this was to do properly. **Yukti is not released and has no users**,
so both frames could simply be deleted — no deprecation window, no dual-write, no
compatibility shim for a client that had to keep working. That window closes exactly once,
and the version of this same fix shipped a year later would have been three releases and a
feature flag. Which is the real argument for looking hard at the *shape* of your events
before anything depends on them.

### A Project You Can Take With You (DAT-293/300)

Until this session, a Datafye project was something that happened to be on a particular
box. Accounts held a record of it; the box held the thing itself — the code, the
conversation, the project's memory, the uploads, the deliverables. If the box went away, or
the user needed to move to a bigger one, the record survived and the work did not. DAT-293
is the agent half of fixing that: four routes over one new module, `project_archive.py`,
that turn a project — or the user's cross-project memory — into a versioned zip and back.

```
GET|POST /v1/conversations/{id}/export | /import
```

Accounts calls them and bundles the resulting zip with its own project record, so a project
travels as **one file**. Worth noting what these bytes do *not* do: they never go near the
message bus. This is a bulk transfer between two components sitting on the same network,
and the way you discover a message channel's frame limits is by sending a 400 MB project
through one.

**Then the interesting part, which is that almost none of this module is about writing
zips.** Export is short. Import is long, and nearly all of its length is refusals, because
an archive arriving over HTTP is **untrusted input that happens to describe a filesystem**.
It refuses zip-slip in each of its dialects (a `..` segment, a doubled separator, a name
that only looks relative), a project id that is itself a path, an upload past the size
ceiling, an archive that expands past the expansion ceiling — a zip bomb is small, so the
compressed size bounds nothing on its own — and, the one worth dwelling on, a memory
archive carrying anything at all except the memory directory and the user's `CLAUDE.md`.

That last check is an **allow-list rather than a containment check**, and the reason is a
good lesson in how a perfectly reasonable security check can be aimed at the wrong thing.
The natural instinct is "make sure every entry lands inside the base directory" — which is
exactly what the project import does, correctly. But the user's memory is archived relative
to the **state root**, because the two things it holds live in different places
(`<state>/memory/**` and `<state>/CLAUDE.md`, one level apart), and the state root also
holds `credentials.bin`, every other project on the box, and `plugins/user/skills` — where
a planted file is not merely written, it is **executable by the agent on the next turn**.
So: ⚠️ **staying inside the base directory is not a sufficient check when the base is the
state root.** The destination has to be *named*, not merely bounded. Extraction stages into
a temp directory first, so an archive that is refused halfway has not already written half
of itself into the live tree.

**The guard that was on the wrong door.** `_require_safe_project_id` is now shared by export
and import. Import had it from the first commit; export did not, and `export_project("..")`
cheerfully archived the state root — reproduced, at seven entries: `credentials.bin`,
`broker_user.json`, the user's skills, other projects.

⚠️ And then a correction, because the first version of this note overstated it. The HTTP
route does **not** let that through. `/v1/conversations/%2e%2e/export` is normalised before
it ever reaches routing and 404s — measured **with and without** the guard, identically. So
the honest description is that the guard is defence in depth for callers of the *function*,
and that the thing which had actually been keeping the export endpoint safe was **an
untested property of the web framework's URL handling**. Nobody chose that. Nobody wrote it
down. It would have held until a refactor, a proxy in front, or an internal caller reaching
the function directly. A security boundary you did not know you had is a security boundary
you cannot keep. (The allow-list also deliberately mirrors the accounts-side
`isSafeProjectId`: two components disagreeing about which ids are legal is the kind of gap
that only announces itself under attack.)

**Three things about writing the zip that the standard library will let you get wrong
quietly.** Members are added by hand in `_add_member`, from `ZipInfo.from_file` metadata
(mode and mtime preserved, with `strict_timestamps=False` clamping both ends of what the
zip format can actually represent), with content **streamed** through
`z.open(info, "w")` + `copyfileobj` rather than read into memory.

- ⚠️ A bare `ZipInfo` you construct yourself carries no `external_attr`, so every member
  came out `0600` and every executable in the project was broken on restore. The permission
  bits are not a nicety; for a project that includes scripts they are part of the thing
  being backed up.
- ⚠️ A `ZipInfo` also carries **its own** `compress_type`, which defaults to STORED no
  matter what you opened the `ZipFile` with. So `info.compress_type = ZIP_DEFLATED` is
  load-bearing, and the symptom of omitting it is nothing but an archive several times
  larger than it should be — which nobody notices until it trips the size ceiling.
- ⚠️ **`ZipFile.write` is not all-or-nothing.** A failure part way through leaves a
  *committed, truncated* member in the archive. So a member that fails mid-write is named
  in the manifest's `partial_files` rather than being quietly dropped from the count, and
  the manifest is written **last** — so what it says is what the archive holds, not what we
  intended to put in it. An inventory taken before the loading is finished is a wish list.

**"Merge" has to be true of the files that are always on.** Memory import merges rather than
replaces, because the target box may already hold memory this user's agent learned after the
export. That is easy to say and has two awkward files in the way.

`MEMORY.md`, the index, is line-unioned — but keyed on the **link target**, not on the whole
line. Deduping whole lines looks right and is subtly wrong: an entry whose *description* had
been edited since the export no longer matches textually, so every restore re-added it as a
second, stale pointer to the same file. Appended entries go under an `## Imported` heading,
and choosing when to add that heading has its own trap: checking whether the heading appears
anywhere in the body suppressed it on every import after the first, which filed new entries
under whatever section the user had most recently added. The check is on whether the **last**
section is already `## Imported`.

`CLAUDE.md` is prose, and prose has no safe line-wise merge — union two paragraphs and you
get neither. So the live file wins, and the archive's copy is kept beside it via
`_keep_beside` under a numbered name, **inside `memory/`** — which is the detail that makes
it a real answer rather than a polite one, because that is the directory the next export
carries. Put it anywhere else and the copy you preserved is lost at the next hop.

⚠️ **"Already there" means "there before we touched it", and unreadable means precious.**
This is the bug in this arc that best deserves remembering. The preserve-the-live-file rule
was gated on whether the file existed — and `main.py`'s lifespan calls `ensure_user_memory()`
at **startup**. So on any actually-running agent the file always existed, the rule always
fired, and a restored user's real notes always went to `CLAUDE.imported.md`: a file nothing
reads and `export_user_memory` does not archive, so the second migration hop lost them
outright. The unit test passed the whole time, because it unlinked the file first — a state
no running agent has ever presented. The fix is `_has_real_content` / `_index_has_entries`,
which ask whether there is *real content* as opposed to the scaffold template, and which
treat an **unreadable** file as having content. That last choice is the conservative one on
purpose: folding "I cannot look at this" into "there is nothing here worth keeping" is how
you overwrite the thing you were protecting.

Two smaller repairs came out of the same work. `conversations.list_conversations` now skips
dot-prefixed directories, because a retargeted `.import-<id>.tmp` looked like a perfectly
good project: it appeared twice in the listing during the swap, and a crash mid-import left
an undeletable phantom behind. And `note_orphan_staging_dirs()` sweeps **both**
`<state>/projects` and `<state>` — the memory import stages one level up, which the project
listing never walks, so hooking the warning into the listing covered half the cases and said
nothing about the other half. ⚠️ A warning that silently covers half its cases is worse than
no warning, because it is also a claim of coverage.

Finally, the upload path, which is a small lesson about where a limit has to sit.
`main._read_capped_body` streams the request against the ceiling. The version that does not
work is the obvious one: `await request.body()` and then check the size — by which point the
whole multi-gigabyte upload is in memory and the limit is decorative. The version that
*almost* works is streaming into a list of chunks and `b"".join`-ing at the end, which holds
both the chunk list and the joined result at once: a body at the 512 MB cap peaked near 1 GB
of RSS. The ceiling bounded the upload and not what the upload cost, which is the same miss
one layer down. It accumulates into a single `BytesIO`.

⚠️ One note for whoever next runs `tests/project_archive_api.py`, which starts a **real**
agent process: it asserts that a **subject** mismatch is refused, not an audience one — this
agent runs `verify_aud=False`, being a single product. Its JWKS URL derives from
`ACCOUNTS_URL` with no override, and `/health` wants a generous probe timeout locally,
because answering it resolves the deployment and MCP hosts.

### Where This Stands, and What the Next Person Picks Up

The section above (*A Note on Where All This Stands*) explains why "merged" and "true of a
box" are different claims in this project. Here is the current ledger, written so it stays
useful after everyone has forgotten the session that produced it.

**Released.** **RC 2.0.46** is cut and green across the whole build chain — platform,
deploy engine, CLI, samples, agent, MCP and docs — with `datafye-mcp-api@2.0.46` published
to npm. It was cut from `a4159f7`, so it carries everything this arc has been waiting on:
DAT-224, DAT-225, DAT-226, the sbin `PATH` fix and the harness-probe fixes, plus
`agent_version` on `/health`, DAT-233's descriptor facts, the 20-second observation
interval, and DAT-234/DAT-235's retirement of the deployment events. The line that used to
sit here — *everything after DAT-222 needs the next RC* — is now spent; a fleet box is
still only carrying it once its auto-upgrade cron has run.

**Merged but not yet verified on a box.** DAT-219 AC5, DAT-220 AC3, DAT-221, DAT-224,
DAT-225, DAT-226, DAT-203, and DAT-234. Three of those carry a wrinkle worth stating:

- ⚠️ **DAT-234's user-visible behaviour has NEVER been observed on a box, and could not
  have been** — the polled deployment panel needs an RC that contains it, and 2.0.46 is
  the first one there has been. The removal half is proved by the code being gone; the
  replacement half — a workspace that has run no turn at all showing its deployment
  correctly, and a CLI-driven change appearing without one — is entirely unwitnessed. It
  is the first thing to look at on the next sandbox.
- **DAT-222 is only half verified.** The false-positive direction was confirmed ("kill the
  app" no longer records `stopped`). The other direction, that a genuine *"shut my
  environment down for the week"* still registers, is outstanding, and it matters more than
  it looks: **a classifier that had been broken into permanent silence would also pass the
  half that was checked.** Every "we made it stop misfiring" fix needs the positive case
  re-proved.
- **DAT-203 must be tested with `python3 -c "import time; time.sleep(700)"`**, never with
  `sleep`, which the harness blocks outright before it ever reaches the shell (see DAT-218).
- **DAT-293 (export/import) is merged with both suites green** — 84 unit checks in
  `tests/project_archive.py` and `tests/project_archive_api.py` against a real agent
  process — but green here proves the agent half only. The end-to-end claim is *a project
  leaves one box and arrives on another*, and that runs through accounts, so it is not
  proved until it has been done between two sandboxes with accounts bundling the zip.

**Known and deliberately deferred**, all four being corners of the same upgrade path:

- **DAT-227.** The descriptor fetch catches only `ConnectException` and
  `SocketTimeoutException`. It misses the `SocketException` thrown when containers are up
  with no applications behind them, and the bare `RuntimeException` from a non-200/503
  response.
- **DAT-228.** A stopped upgrade names the API system after **the CLI's own version**. The
  fix is to read `datafye.local.deployment.version`, which is already written into the
  environment config and never read back. Blocked on **RUMI-400** for `read_config.sh` and
  `LocalProvisioner.readConfig`.
- **DAT-229.** An upgrade with nothing deployed calls the environment "stopped", fails on a
  missing container, and then advises deprovision plus provision when the correct answer is
  simply provision.
- **DAT-231.** Deployment-versus-environment terminology: the UI surfaces are done; CLI
  output, `prompt.py`, the fleet memory bank, the failure reports and the docs guides are
  not.

**Not filed anywhere yet**, so they live here until they are:

- The `upgrade-check.sh` idle gate learns "is work in flight?" **only from `/health`**, so
  an unreachable agent means *proceed* even while `foundry-boot.sh` is holding a provision
  that has nothing to do with the agent process. It should read the **DAT-183 marker off
  disk**, which needs no agent at all to answer and which `warmth.py` already consults for
  the same question.
- DAT-215's deliberate omission is now unblocked and **still unwritten as of 2.0.46**:
  `requirements.txt` says `>=0.2.128,<0.3` to this day, so what a box resolves is still a
  guess about what resolution will do. The exact pin to write is
  `claude-agent-sdk==0.2.136`, the version production actually resolved.
  *Update:* written, and then some. `requirements.txt` now pins `claude-agent-sdk==0.2.152`
  and the installer refuses a box that does not match; see
  [The Fleet That Was Right by Luck](#the-fleet-that-was-right-by-luck-dat-486-dat-485-dat-487).

### Bootstrap: How the Agent Learns Who It Is

A freshly-launched agent is a blank slate. It doesn't know its username, it doesn't have the key to decrypt its own credentials, and it has no Anthropic key to talk to Claude. So it doesn't pretend otherwise — it boots into an **awaiting-bootstrap** holding state. In that state exactly two endpoints answer: `GET /health` (so accounts can see it's alive and not yet bootstrapped) and `POST /bootstrap`. Every user-facing endpoint returns HTTP 503, enforced by a single `require_bootstrapped` FastAPI dependency. Nothing runs against a `None` identity.

The accounts service drives it out of that state. Once the instance is reachable, accounts calls `POST /bootstrap` with an **accounts-signed JWT** in the `Authorization: Bearer` header (`purpose=agent-bootstrap`, verified against the accounts JWKS). The token carries two claims:

- `user_id` — the agent's identity from this moment on.
- `creds_key` — the Fernet key for the encrypted credentials store. It is `base64url(HMAC-SHA256(K_master, username))`, where `K_master` is an accounts-side secret the agent never sees. The agent receives the *derived* key, not the master secret.

The handler configures auth, opens the credentials store with `creds_key`, syncs the Anthropic key, exports the rest of the stored credentials into the process environment (`_apply_credentials_env()`, so the CLI's `${VAR}` substitution resolves), and leaves the holding state. It's idempotent for the same user — accounts re-pushes after a restart and the agent just re-binds to the same identity — but a bootstrap for a *different* user is rejected with a 409. An agent is one user's agent for life.

Why a push instead of the agent reading its own EC2 `Name` tag from instance metadata (the old model)? Two reasons. First, it keeps accounts as the single source of truth — the same design principle that runs through the whole sandbox plane: the agent *receives*, it never *asks*. Second, it lets accounts hand the agent its credentials-store key without that key ever being derivable from anything on the instance itself. A leaked EBS snapshot is just an encrypted blob; the key lives only in accounts and in the running process's memory.

### Credentials Management

User credentials (data provider API keys, broker credentials, and the Anthropic key itself) live in an encrypted on-disk store, opened at bootstrap with the delivered `creds_key`. Updates flow through one channel:

- **The accounts push**: The frontend's Settings modal writes to the accounts service; accounts then pushes each changed value to the agent via `POST /v1/credentials/update` (body `{provider, value}`). The store auto-persists on write. The old direct-write `POST /v1/credentials` endpoint is gone — it returns 410 Gone with a pointer to accounts, so any stale caller fails loudly instead of writing values the next push would clobber.
- **Local-dev seed**: For local development, env vars (`DATAFYE_AGENT_*`) seed the store the first time it is created. In production the store starts empty and accounts fills it in.

The agent's system prompt is rebuilt on every chat request, so credential changes are immediately reflected in what the agent tells the user it can do.

### "Only accounts can reach it" was never true (DAT-511, DAT-510, DAT-554)

For a long time, several of the agent's routes rested on one quiet assumption: *in production, only accounts can reach this URL.* It is a comfortable thought, and it was false. The jump server forwards every request for `<username>.app.datafye.io` to the box, and the hostname is just the username. So anything the agent served without asking "who are you?" was served to the whole internet. Three fixes, each closing one version of that assumption, and each teaching something slightly different.

**A signature says who made a token, not what it is for (DAT-511).** The user routes accepted any token accounts had signed for this user. But accounts signs *lots* of tokens with the same key: a 90-day deployment token that sits in the agent's own environment (where any tool the model runs can read it), MCP tokens, the box's own bootstrap token. The old check refused exactly one purpose by name, which is a denylist, and a denylist silently admits every purpose invented after it was written. The fix is an allowlist: only a sign-in session counts as the user. If you remember one thing from this, make it that: **a security check should name what it accepts, never what it refuses.**

**The credential push now carries proof (DAT-510).** `POST /v1/credentials/update` replaces a box's keys, and it took anyone's word. Now accounts signs each push with a short-lived token that is bound to the exact bytes of the body (a hash of the body lives inside the signed token), so a token lifted off the wire cannot carry a different value, and each token works once. It shipped in two steps on purpose: first a "report" mode that checked and logged but still accepted, so nothing broke while accounts learned to sign; then "enforce", once the logs showed every real push arriving signed. Rolling out a security check is like changing the locks on a building people are still walking through: hand out the new keys before you change the lock.

**Even a status page can say too much (DAT-554).** `/health` had no secrets in it, so it felt harmless. It did carry the username, which credentials were set, when the user last chatted, and the symbols and broker of their trading setup. That is a profile of a person, readable by a stranger. Now the anonymous answer is just "alive, and bootstrapped or not", and the rest goes to three callers: accounts (with a two-minute `agent-health` token), the user's own session, and the box's own upgrade checks (with a token only root can read).

Two design choices here are worth borrowing:

- **"Is this caller on the same machine?" is not an identity.** The first draft trusted any request from `127.0.0.1`. But a proxy on the box (nginx on a self-hosted install, or a little web app the model built) also connects from `127.0.0.1`, and then *everyone* it relays looks local. So the box's own scripts prove themselves with a secret file instead: root makes a fresh token at every agent start, and the agent keeps only its hash, so the model (which runs as an ordinary user) can read the hash but never the token.
- **"I don't know" must never read as "idle".** Accounts and the upgrade cron both decide things from `/health`: stop this box, restart this agent. If a token check fails and the busy fields are simply missing, a naive reader treats a missing "running turns" as zero, and stops a box in the middle of someone's work. So the body says `detail: false` out loud, and every reader treats that as "unknown, do nothing". A missing number is not the number zero.

This is the same contract as the N5 support agent's, which had been through two reviews already. Porting a reviewed design beat inventing a fresh one: it arrived with answers to questions (a switch the model could flip, a thread pool a stranger could fill) we had not thought to ask yet.

**Credentials have to escape the agent's memory to be useful.** A subtle but important detail: storing a credential in the encrypted store isn't enough. The Datafye CLI provisions environments from YAML deployment descriptors that use shell-style substitution — `polygon_api_key: ${POLYGON_API_KEY}`. The CLI is a *subprocess* the agent spawns, and it reads those variables from the process environment. If the values only live in the agent's in-memory store, the CLI sees blank substitutions and provisioning silently produces a dataset with no API key.

So `_apply_credentials_env()` walks the store and exports every data-provider, broker, and GitHub credential into `os.environ` — and it does this on bootstrap *and* after every `/v1/credentials/update` push, so a key the user adds mid-session takes effect on the next provision without a restart. Two wrinkles worth knowing:

- **Historical renames are exported under both names.** Polygon became Massive, and a descriptor in the wild might reference either, so the store key `massive_api_key` is exported as *both* `POLYGON_API_KEY` and `MASSIVE_API_KEY`. The map lives in `_CREDENTIAL_ENV_MAP`.
- **⚠️ Precision Alpha has NO credential here, and used to.** `palpha_api_key` was a store key exported as `PALPHA_API_KEY`/`PRECISION_ALPHA_API_KEY`, with a Settings field in Yukti and a line in the credential summary. It was removed because it described something that never existed: PA access is an account-level AWS role that **Datafye Ops** configures on the agent box, so there is no user-supplied key. The cost of the pretence was concrete — the summary line `Precision Alpha API key: NOT configured` read as a hard blocker, and on two separate runs the agent spent several steps reasoning its way back out of one before it would provision anything. A credential check that cannot succeed is worse than no check. ⚠️ The field still exists in `datafye-accounts`' ADM `Credentials` entity; it is inert, and removing it there is a replicated-state schema change on the service holding every user's credentials, so it was left alone.

  ⚠️ **Still true after DAT-401/402, and worth being precise about why.** Precision Alpha now does require something in the environment before a palpha deployment can be provisioned — but it is a **Datafye deployment token**, not a PA key, and the agent mints it for itself from the user's own forwarded session (`_ensure_deployment_token`). So there is still nothing to ask the user for, nothing in Settings, and nothing in `/credentials/status`. That distinction is the whole lesson of DAT-399: the problem was never that a value was needed, it was that the value could not be obtained by the person being asked for it.
- **Unset means unset.** When a credential is absent from the store, `_apply_credentials_env()` *pops* its env vars rather than leaving stale values behind — so revoking a key in Settings actually de-provisions it from the next CLI run.

This generalises the trick the Anthropic key already used (`_apply_anthropic_key()`); the Anthropic key stays on its own path because it additionally *validates* against the Anthropic API, which the others don't.

**ConnectTrade credentials are a special case.** Most credentials are symmetric — one key, one user, done. ConnectTrade has two layers: a *client* identity (who Datafye is, as a ConnectTrade tenant) and a *user* identity (who this particular sandbox's human owner is inside that tenant). They have very different lifetimes:

- **Client creds** (`client_id` / `client_secret`): the same for every sandbox. **Accounts is now the source** — it pushes them into the encrypted store (`connecttrade_client_id`/`connecttrade_client_secret`) right after bootstrap, exactly like the platform Anthropic key (see datafye-accounts `pushPlatformConnecttradeClient`). The `DATAFYE_AGENT_CONNECTTRADE_CLIENT_ID/_SECRET` env vars are now a *local-dev seed only*, so nothing has to be baked into AMIs or shipped in env files.
- **User creds** (`user_id` / `user_secret`): lazy-minted on the first `POST /v1/broker/connections` call by hitting ConnectTrade's `POST /users`, persisted in the encrypted store, **and written back to accounts** so accounts holds the full set. `_write_back_user_creds` does a best-effort `PUT /accounts/{username}/credentials/{provider}` for each, forwarding the caller's JWT (a self-scoped write — the same agent→accounts pattern the usage reporter uses, no new credential). It's non-fatal: the minted creds already work locally, and a failed write self-heals — accounts' drift-reconcile re-pushes on the next sync, and the next mint after a sandbox rebuild rewrites them. This closes the old "orphaned ConnectTrade user after a sandbox rebuild" gap: because accounts now holds the user creds, a rebuilt sandbox gets them back by the ordinary credential push.

The broker module binds the same shared `credentials` dict that the rest of the service uses, so env-provided creds, accounts pushes via `/v1/credentials/update`, and lazy-provisioned user creds all converge in one place.

## Architecture Decisions & Why

### Why Per-User Instances (Not Shared)?

Three reasons:
1. **Security**: Each user's broker credentials, API keys, and algo code live in their own process
2. **State isolation**: The agent's session, working directory, and environment are user-specific
3. **Resource control**: One user's heavy backtest doesn't starve another's chat

The tradeoff is operational complexity — you need orchestration to spin up/down instances. But for algo development with real financial credentials, isolation isn't optional.

### Why Local Docs Instead of an MCP Server?

The docchat backend uses a GitBook MCP server for documentation. We deliberately chose to put the docs on disk instead:
- **Faster**: No HTTP round-trips for every doc lookup
- **Reliable**: No dependency on GitBook's uptime
- **Complete**: The agent can Glob and Grep across the entire doc set, not just search by query

The docs are synced from the `datafye-docs` repo.

**This decision stands for the agent, and is being revisited for a second consumer
(DAT-418, 2026-11).** The Claude-connector design puts a remote client model in front of
this box — one with no filesystem, for which "on disk" is not an option at all. For *that*
consumer the docs come from GitBook's own hosted MCP (`docs.datafye.io/~gitbook/mcp`, which
is public and unauthenticated), wrapped to bound its output. The agent keeps reading
`/opt/datafye/docs` and nothing above changes.

Worth noting how the three reasons hold up against the new consumer, because two of them
weaken and one does not:

- **Faster** — true for the agent, where a lookup is a local file read. Not a distinction
  for a remote client, where either path is a network hop.
- **Complete** — ⚠️ **this is the reason that survives intact, and it is the strongest.**
  GitBook offers `searchDocumentation` and `getPage`: query-and-read, with no Glob and no
  Grep. A client model cannot sweep the corpus the way the agent can, so a question best
  answered by "grep for this symbol everywhere" has no good remote equivalent. The
  connector design does not solve this; it accepts it.
- **Reliable** — survives. GitBook becomes a third-party dependency on the critical path of
  every docs question, so the connector degrades to this box's on-disk copy when GitBook is
  unreachable rather than treating the hosted index as the only path.

Full reasoning and the spike that settles it: `docs/DATAFYE-CONNECTOR-DESIGN.md` §5.

### Why Python-Only Algos (Not SDK/Java)?

The Datafye platform has a Java-based Algo SDK for high-performance, integrated projects. We're not using it here because:
- The target user may not know Java
- Python is the lingua franca of quant finance
- Data Cloud Only mode (REST/WebSocket APIs) is more accessible
- SDK-based algos can be added later as a separate path

### Why Conversational Dataset Config (Not Forms)?

A dropdown can't capture "I want to use daily OHLC and EMA data for US tech stocks, plus some alternative sentiment data." The agent can. It understands intent, maps it to the right datasets and schemas, and applies them to the running foundry — all in one conversation. This is particularly important for users who don't know what datasets exist or what schemas they need.

## The Algo Development Flow

Here's what a typical session looks like from the agent's perspective:

1. **User describes idea**: "I want to build a mean-reversion project on AAPL and MSFT"
2. **Agent determines data needs**: SIP dataset, ohlc-1d and sma-1d schemas, symbols AAPL and MSFT
3. **Agent checks credentials**: Massive API key configured? Yes → proceed. No → "Please add your Massive API key in Settings"
4. **Agent builds descriptor**: Creates a YAML deployment descriptor
5. **Agent applies the dataset**: The sandbox boots a **pre-provisioned empty foundry** (API + MCP up, no datasets), so the agent ADDS its dataset to the running foundry (`datafye foundry local dataset add` / `apply`) rather than running `provision` — a fresh `provision` collides with the already-running platform and fails (DAT-93). Only **one dataset at a time**: switch datasets with `dataset remove`/`dataset add`, not deprovision+reprovision
6. **Agent writes algo code**: Creates Python files in the workspace
7. **Agent tests**: Downloads historical data, runs the algo, collects results
8. **Agent presents results**: Returns, win rate, trade count — the agent also renders these inline in the conversation as a **scorecard table** (for both Backtest and Validate/paper results), and the frontend shows them in the scorecard panel and charts
9. **Iteration**: User says "try a shorter lookback period" → agent modifies and re-tests
10. **Simulated trading**: If broker is configured, the agent switches the running environment to a trading (paper) configuration via `apply` (cross-mode `--morph`), not a fresh provision

### Sizing the box before you fetch (the foundry resource guard)

A foundry runs on a fixed-size sandbox, and a historical fetch or tick replay can be enormous — a day of combined trades-and-quotes ticks for a liquid name is gigabytes. Two failure modes hurt us. The gentle one: the fetch is bigger than the box's RAM or disk, so it thrashes or fills the disk. The nasty one: the history service runs with a **fixed 2 GB heap** (`-Xmx2g`), and a combined-ticks one-day buffer over roughly **1.3 GB OOMs that heap and writes zero data** — the job appears to run, then leaves you with nothing, and *resizing the box does not help* because the heap is fixed regardless of instance size.

So the prompt carries a **RESOURCE GUARD** block. Before any sizeable fetch/replay the agent must estimate the worst case (a high-volume trading day, not an average one) for both peak memory and disk, read the box's real limits with `free -m` and `df -h`, and only proceed if it fits with headroom (peak under ~70% of RAM, at least ~5 GB disk free). If it won't fit, the agent **stops and asks the user to resize to a named instance size first** rather than launching a job that will fail. And it knows the hard OOM rule as a special case: for the combined-ticks-over-1.3 GB situation, resizing is *not* the answer — the fix is to fetch trades and quotes separately, or split the symbol set.

The empirical numbers behind all this — per-symbol-per-day byte rates, the sizing formula, an instance-size map, and worked examples — don't belong inline in the prompt (they'd bloat every turn and go stale). Instead they live in a **bundled cheat sheet**, `reference/foundry-resource-cost-cheatsheet.md`, that ships with the app clone. `main.py` computes `CHEATSHEET_PATH` and passes it to `build_system_prompt(cheatsheet_path=...)`; the guard block just tells the agent to read that file on demand when it needs the actual figures. The numbers were measured empirically against a real Yukti project (foundry 2.0.28, 2026-07-17), and the cheat sheet notes to re-measure if the `-Xmx2g` heap or the foundry version changes. The lesson: encode the *policy* ("estimate, check, ask before you overflow") in the always-on prompt, but push the *data* it reasons over into a versioned reference the agent reads only when it's actually sizing a fetch.

### The lifecycle stepper is intent-aware (the agent owns it) — *superseded by DAT-319, below*

> **History.** Everything in this section was removed by DAT-319. It is kept because the reasoning
> that built it is the reasoning that took it apart: see *What Each Call Did, Not Where the Project
> Is* right after it.


The workspace shows a progress stepper for the project, but there is **no single
global pipeline**. We used to ship one hard-coded six-stage list
(`Idea→Design→Build→Backtest→Validate→Deploy`) and force every project through it —
which is nonsense for a project that's just a dashboard or a quick research chat. A
dashboard has nothing to backtest; a "what does this indicator mean?" chat has no
build at all.

So the lifecycle became **per-project and agent-driven**. After each turn,
`classify_lifecycle()` (a cheap haiku call) reads the conversation and returns
`{intent, track, stage}`: it infers the project's *intent* (algo, signal,
dashboard, app, tool, chat, research…), maps that to a *track* — the ordered list
of stages that intent actually goes through — and reports which *stage* the turn
landed in. The frontend just renders whatever track it's handed.

The built-in tracks (`conversations.py`):
- **algo / signal** → `Explore → Design → Build → Backtest → Validate → Deploy`
  (for a signal, "Deploy" means *publish* rather than go-live trade)
- **dashboard / app / tool** → `Explore → Design → Build → Ship`
- **chat / research** → no stepper at all

The first stage is **Explore** (renamed from "Idea"). The intent vocabulary is
*open*: faced with a novel build intent the agent can compose its own track around
the common `Explore → Design → Build` spine plus an artifact-appropriate tail. The
project record now persists `intent` + `track` next to `stage`/`maxStage`, and both
the `stage` SSE event and `/history` replay carry them so the frontend always knows
which steps to draw. The old `STAGES` constant survives only as a back-compat alias
for the algo track. The lesson: a "lifecycle" that's right for one artifact type is
wrong for the next — let the agent that understands the project decide its shape,
and keep the UI a dumb renderer of whatever it's told.

### What Each Call Did, Not Where the Project Is (DAT-319)

The intent-aware stepper above was a better answer to the wrong question. It asked *where is this
project?* and answered with a position on a track: this algo is in Backtest. People do not work like
that. They backtest, notice something odd, go back and redesign the entry rule, explore a new
dataset, rebuild, backtest again. It is a spiral, not a staircase, and a position on a staircase is
wrong most of the time you look at it.

Worse, that position did a second job it was never fit for: **it decided where the money went.**
Every turn's entire cost was filed under the stage the project had reached. A turn that spent
$3 of Opus redesigning the strategy, in a project the classifier had parked at Backtest, was billed
as backtesting. The breakdown told you where the stepper thought you were, not what you paid for.

So the question changed from *where is the project?* to *what did this call do?* That second
question has a lovely property: **it has a right answer, and the answer never changes.** A call that
read three files and wrote a strategy module was Build, and nothing that happens an hour later can
make it not have been. That is what makes it safe to classify a twelve-hour turn a minute at a time.

The mechanics live in `activity.py`, and they are deliberately boring:

- Each model call's thinking, text and **tool names** (never tool inputs, which would put user data
  through a classifier) are buffered by `message_id`, the same id the metering gateway records.
- Every 25 calls, or whenever the oldest one is 30 seconds old (60 before DAT-482), one cheap Haiku call labels the
  whole batch, and the labels go to the gateway's `POST /gateway/label`. The gateway holds each
  usage record until its label arrives (DAT-317), so the record it finally delivers to accounts says
  what the call was for.
- The vocabulary is one flat set: **Explore, Design, Build, Backtest, Validate, Deploy.** The agent's
  own little sidecar calls (titling, satisfaction, the classifier itself) are labelled **Platform**
  without asking anyone, because paying a classifier to label the classifier would be a comedy.

Three things worth stealing from how this was built.

**The agent classifies; it does not apportion.** The obvious next step is to split each turn's cost
across the activities its calls did. The Sutra agent built exactly that, then deleted it in its last
commit (SUT-114, `af4c72c`): the SDK reports usage per model *per turn*, so any per-activity split
the agent computes is an estimate, and the gateway is already measuring every call exactly. **When
something downstream has the measurement, don't ship an estimate that competes with it.** The agent's
own usage stays per model per turn, and accounts files it under a placeholder until it learns to read
the gateway's per-call activity (DAT-318). DAT-319's ticket was written before Sutra learned this, and
says otherwise; the port follows what Sutra learned, and the PR says so out loud.

**A word that means "broken" must keep meaning broken.** The gateway files anything it never got a
label for as `unclassified`. That word is an alarm: if it grows, labelling has stopped working. So
everything that could leak into it without anything being wrong has a home of its own. The sidecars
get `Platform`. A conversation that never becomes a project, a one-off analysis, a question about
Datafye itself: all of that is `Explore`, defined wide on purpose. A self-hosted box with no gateway
is not classified at all (that would spend the user's own key on a report they did not ask for), and
the workspace calls that state `unlabelled`, a different word, because it is normal. **An alarm that
fires for normal reasons is an alarm nobody reads.**

**Name the trap in the prompt, then test the trap.** The plain reading of these words pulls the wrong
way in predictable places. Re-running a backtest carefully *feels* like validation, and isn't.
Explaining what going live would take *sounds* like Deploy, and isn't. So the classifier prompt names
each trap outright, and `tests/activity_classifier.py` puts exactly those cases in front of a real
model three times over: 12 of 12, every run, for about a cent. A classifier that is right once and
wrong twice is not fixed.

**The review found three more, and all three were already live in the Sutra agent.** They share a
root: the labeller was built as if a model call were a single moment, when it is really a stretch of
time watched by two clocks. The SDK tells the agent about a call block by block as it streams; the
gateway writes the call's record only when the stream *ends*. So a flush could land in the middle of a
call, classify it from its thinking alone (missing the tool name, the strongest signal), push a label
for a record that did not exist yet, and then pay to classify the rest of the same call again. The fix
is to treat a call as open until something proves it finished: the stream's own `message_stop`, the
next call starting, or the turn ending.

The second was quieter. The only thing that ever asked "is a batch due?" was a new model message
arriving. During a five-minute backtest no message arrives, so the labels for everything before it sat
there while the gateway's three-minute hold ran out, and those calls landed in `unclassified`: the
alarm word, fired by the agent's single most common kind of long-running work. The question is now
asked on a clock. The third was a reply field nobody read: the gateway says `in_flight` when a record
is mid-delivery and *might* need the label after all, and the agent was dropping it on the floor.

The lesson is the one under all three. **When two systems describe the same event, find out when each
of them thinks it happened.** Every one of these bugs passed a careful offline test, because the test
fed the labeller whole calls at whole moments, which is the one thing production never does.

And one bug that was caught before it was written, because the other agent had already paid for it:
`main.py` has a route handler called `activity()`, the heartbeat behind `POST /v1/activity`. Write
`import activity` at the top of that file and the import succeeds, the module loads, every test of the
module passes, and then the `def activity()` further down quietly rebinds the name. The first real turn
dies with *'function' object has no attribute 'Collector'*. The Sutra agent found that with a green
unit run and a red end-to-end one. Here it is imported as `activity_labels`, and a test checks that the
alias is still the module, which a mutation (use `activity.Collector` directly) proves it catches.

### A list that cannot say what it left out (DAT-370)

The first labelled run on u1 went well, mostly. Seventy-six model calls, labels arriving in time, the
gateway happy. And six calls filed `unclassified`, in two clumps of three. The agent's log said why,
twice: *Activity classification returned 2 labels for 3 call(s); discarding the batch so nothing is
mislabelled.*

That discard was deliberate, and it was right about the danger. The classifier was asked for a JSON
list "one per call, in the same order", and a list of two for three calls is like a seating chart with
one name rubbed out: you know someone is missing, you cannot tell who, and sliding everyone along one
seat bills one call's cost under another call's activity while looking perfectly healthy. So the agent
threw the whole batch away rather than guess, and never asked again. Safe, and lossy.

The fix changes the question rather than the guesswork. The classifier now answers **by number**,
`{"1": "Build", "3": "Design"}`, so a missing answer is a missing *key*: it costs exactly that call and
nothing else. And any call still without a usable label is asked about again **on its own**, where
there is only one seat to put the name in. Review then found the classic second bug in a retry loop: it
kept going after a timeout, so eight slow re-asks could hold the batch's *good* labels past the
gateway's three-minute hold, and a re-ask that timed out was forfeited even though the gateway still
held its record. Now the first failure stops the loop and the unfinished calls go back in the queue.
**An answer that is wrong is not retried; an answer that is missing always is.** The rerun on 2.0.54
labelled every call except the session's opener.

**Design an answer format that can say what it left out.** Positional output is fine until the producer
miscounts, and a model will eventually miscount. Keys make an omission local and visible; positions
make it global and silent.

**And read the exit code, not the last line.** Partway through this, the test suite printed `all checks
pass`, and it was wrong. Three tests still stubbed the old return value, so the LAST async test crashed
with a `TypeError`. That crash killed the run before the remaining checks (and the summary) ever ran,
and the "all checks pass" being read was from an earlier run. The suite's exit code was 1 the whole
time. A green summary only means something if the thing printing it got to the end; `echo $?` is the
one line that cannot lie about that.

### The Fleet That Was Right by Luck (DAT-486, DAT-485, DAT-487)

The goal was plain bookkeeping: every cost the workspace shows for a turn should trace back to something the metering gateway measured. It ended up being a lesson about which program is really running on a box, which is the question [The Probe That Reproduced the Bug](#the-probe-that-reproduced-the-bug-it-was-written-to-fix-dat-215) started asking and never quite finished.

**The pin that was a coin toss made once.** The SDK runs the Claude Code it bundles
(`claude_agent_sdk/_bundled/claude`) ahead of anything on PATH, so the SDK version *is* the
harness: `claude-agent-sdk==0.2.152` means Claude Code 2.1.259. For months the requirement was a
range, `>=0.2.128,<0.3`, the installer only installed what was missing, and `pip install -r` never
upgrades a requirement that is already satisfied. So every box froze at whatever was newest the day
it was first built and stayed there through every upgrade. Picture a fleet of cars that each got
whatever engine was in stock that week, with nobody ever opening a hood again.

It worked, and that is the uncomfortable part. Claude Code **2.1.277 and later** report a resumed
session's `model_usage` and `total_cost_usd` as a running total for the whole session rather than
for the turn. Every box predated that, so every box reported per turn: **correct by luck.** The next
fresh bake could have started double-counting with nothing to say so.

Now the installer **fails closed**. It will not finish unless the installed SDK equals the pin *and*
the bundled CLI reports the version the SDK says it bundles (its `_cli_version`, read from the SDK
instead of being written down a second time). The PATH copy is pinned too, warn-only, since nothing
runs it. `/v1/bom` already carried the `harness` block, which is how anyone can now check.

**The fix that was reverted.** Along the way a local probe, on a laptop with a newer CLI, showed
cumulative usage on a resumed turn, and a fix that turned running totals back into per-turn deltas
was written and merged (#72, #73). Every deployed box was on the older harness and already reported
per turn, so on production it would have subtracted numbers that were never cumulative. It was
reverted (#74) before it shipped. This is the DAT-215 lesson again, one level up: that one was a
version read off the wrong venv; this was a *behaviour* read off the wrong binary. **Verify the
runtime version on a production box before you assert how production behaves.**

**The calls that cost nothing (DAT-485).** The agent makes a few model calls of its own, straight to
`/v1/messages`: the title, the satisfaction read, the activity classifier, and the environment-intent
safety net. They were reported at **$0**. Small, but a cost report with a known hole teaches people to
distrust all of it. `pricing.py` now prices them the way the gateway does: a **copy** of the gateway's
price table, the gateway's own arithmetic, and the price of the model that **answered**
(`answered_by`) rather than the one that was asked for. Copies drift, so a parity test checks the
agent against a gateway checkout. On the Sutra side of the same work, the agent's report and the
gateway's agreed to within two micro-dollars ($8.927538 against $8.927536).

**Every call wears its project's badge (DAT-314, DAT-312).** Each call carries `x-gateway-project-id`
and the session, so the gateway files cost under the project that spent it. The proof that counts
was two projects running at once on one box (on the Sutra twin, 136 calls), every call landing under
its own project.

**The hold is not the latency.** The labeller flushes every 30 seconds but **reports** a 60-second
cadence, and the gateway holds each record for three times what it is told. Reporting the honest 30
gave a 90-second hold, and one classifier call that timed out and retried ran straight past it, so
those calls were filed `unclassified` for good. The flush age decides how fast a label lands; the hold
is only the net for a label that is late. **Don't tighten a safety net because the normal path got
faster**: the slow path it catches did not.

**A default you write down is a default you can never change (DAT-487).** The agent now uses the npm
MCP server when nothing says otherwise. The tempting installer change was to write `npm` into
`agent.env` when no `--mcp-server` was given. But every later upgrade carries `agent.env` forward, so
that box would keep *this* release's default forever, and a later release that changes the default
would never reach it. The installer persists only an **explicit** `--mcp-server`; empty means "the
agent's current default". It is the same trap as the SDK range above wearing different clothes: a
value captured once at install time and then mistaken for a decision.

## Broker Integration

Eventually a project has to touch real money — or at least money-shaped money (paper trading). That means connecting the user's brokerage account. We don't want to be in the business of collecting and storing broker OAuth tokens ourselves, so we punt that to **ConnectTrade**, a broker-aggregator that speaks a single API and handles the OAuth dance for every supported broker.

The agent exposes four endpoints under `/v1/broker/*`:

- `GET /v1/broker/brokers` — returns the list of brokers Datafye supports. This mirrors the `StocksBroker` enum in `datafye-roe` (ALPACA, LIGHTSPEED, TASTYTRADE, TRADESTATION, TRADEZERO, WEBULL) so the frontend and the trading engine can't drift apart.
- `GET /v1/broker/connections` — proxies ConnectTrade's `GET /connections` and flattens the response to `{connection_id, broker, status, type, accounts}` so the frontend doesn't have to know ConnectTrade's wire format.
- `POST /v1/broker/connections` — takes `{type, broker}`, validates the broker, and calls ConnectTrade's `POST /connections` with the broker pre-selected and our `redirect_url` set. ConnectTrade returns a `connection_request_url`; we remap that to `authorization_url` and hand it back to the caller.
- `DELETE /v1/broker/connections/{id}` — proxies the delete.

### Who opens the popup?

A subtle design point: the agent only *produces* the OAuth URL. It does **not** open a browser window. Two reasons — a backend process literally can't open a browser window on the user's machine, and even if it could, browsers only allow popups in response to a user gesture (a click). So the flow is: frontend clicks "Connect Alpaca" → calls `POST /v1/broker/connections` → gets back `authorization_url` → opens the popup itself. The agent's job ends at producing the URL.

### Data flow

```
frontend                agent                        ConnectTrade
   │  POST /v1/broker/connections
   │ ───────────────────▶
   │                        POST /connections
   │                        (with client+user creds,
   │                         broker, redirect_url)
   │                       ──────────────────────────▶
   │                       ◀──────────────────────────
   │                        connection_request_url
   │ ◀───────────────────
   │  authorization_url
   │
   │  window.open(authorization_url)  [user gesture]
   ▼
(user completes OAuth on ConnectTrade's hosted UI)
```

The default `redirect_url` is `https://yukti.datafye.ai/broker-callback.html` — a static page that just signals the parent window that OAuth finished.

We use `permission_mode="bypassPermissions"` which means the agent can execute anything. This is necessary for CLI operations and Python execution, but it means:
- A malicious prompt could potentially access the host system
- The per-user isolation is critical — each user gets their own EC2 instance in a Rumi private cloud

### Session Memory Has Limits

The Claude Agent SDK session stores conversation history, but there's a context window limit. Long algo development sessions might hit it. The SDK handles this with automatic context compression, but be aware that very early conversation context might get summarized or dropped.

### Credential Rotation

If a user updates their API key in Settings while an environment is running with the old key, the environment won't automatically pick up the new key. The agent would need to re-provision. This is a known edge case.

### ConnectTrade Gotchas (Learned the Hard Way)

Two surprises from wiring up the broker module that are worth writing down so the next person doesn't spend a Saturday on them:

1. **`user_secret` can go stale.** We observed a case where a previously-working `user_secret` stopped authenticating — ConnectTrade would reject it with an auth error even though nothing on our side had changed. The recovery path is: call ConnectTrade's `rotate-secret` endpoint to mint a fresh secret, overwrite the one in `broker_user.json`, and retry. The agent doesn't do this automatically yet; if you see auth failures on a previously-working sandbox, rotate first, blame yourself second. (Moving user-secret storage into the accounts-manager will let us rotate once and fan out to every sandbox the user owns, instead of per-sandbox manual fixes.)
2. **A brokerage account can only be linked to one ConnectTrade user per tenant.** If `POST /connections` comes back with a 409, the instinct is "my request is malformed." It usually isn't. It means another ConnectTrade user in the Datafye tenant has already linked that same Alpaca (or Lightspeed, or whatever) account. This shows up in practice when a developer tests with their personal Alpaca account across multiple sandbox users — the second sandbox gets a 409 that looks like a code bug but is actually ConnectTrade doing the right thing. Surface this to the user as "this brokerage account is already linked to another Datafye user," not as a generic error.

## Deployment

The agent runs **natively** on the host (not in a Docker container). This was a deliberate decision — the agent uses the Datafye CLI to spin up Datafye environment containers via Docker, and Docker-in-Docker is painful. Since the whole instance is dedicated to one user, there's no isolation benefit from containerizing the agent. The AMI is the packaging.

Two deployment modes:
- **Hosted**: Pre-baked AMI in a Rumi private cloud. Each user gets a sandbox instance at `{username}.app.datafye.io`, proxied through a jump server with wildcard SSL. Managed by the datafye-accounts service (elastic stop/start based on activity). The AMI carries no user-specific data — identity, credentials, and the Anthropic key are all delivered at runtime by accounts over HTTP (`POST /bootstrap` and `POST /v1/credentials/update`).
- **Standalone (Marketplace)**: Minimal AMI with a first-boot script. User provides DNS via EC2 user data; everything downloads and installs on first boot.

The installer no longer takes an `--anthropic-key` flag, and `first-boot.sh` no longer reads an Anthropic key out of EC2 user data. The Anthropic key now arrives the same way every other credential does — over the accounts credentials channel — for *both* hosted and standalone. That collapses what used to be two key-delivery paths into one and lets the installer do something simpler: it just **always starts the agent**, which boots into the awaiting-bootstrap holding state and waits for accounts to push it identity and credentials. There's no longer any "do we have a key to start with?" branch in the install flow. (`pyyaml` was added to `requirements.txt` to parse the deployment descriptor — originally for the `env_status` event, and still what `foundry.py` uses to derive the readiness block's symbols, broker and mode.)

The agent source is open source — the value is in the Datafye platform, not the glue code. Power users can fork and customize the prompt, add tools, tweak behavior.

### The disk that grew and bought nothing

For most of its life the sandbox had one disk. A 32 GB root held the OS, the agent, the docs, the samples, the workspace, and — the part nobody thinks about until it matters — `/var/lib/docker`. That last one is not a detail. The foundry's history service writes every tick and every OHLC bar into a Docker *named volume*, and a Docker named volume lives inside Docker's data-root. So "the market data store" and "the operating system" were the same 32 GB.

You can live with that for a long time. A few hundred symbols of minute bars is single-digit gigabytes. Then someone asks for a year of minute bars across the whole NYSE + NASDAQ universe — 8,502 symbols, about 178 GB — and the shape of the problem changes from "tight" to "impossible".

So a 128 GB volume was provisioned for exactly that job. Here is what the box looked like afterwards:

```
/dev/nvme1n1    128G  1004M  127G   1% /home/rumi     <-- owned by 'rumi', mode 755
/dev/nvme0n1p1   32G    25G  7.8G  76% /              <-- unchanged
```

Net usable gain: **zero bytes**. The new volume mounted at `/home/rumi`, owned by a user the agent isn't; the `datafye` user got `Permission denied` and there is no passwordless sudo. And root — where the store actually was — was never touched. A hundred and twenty-eight gigabytes of correctly-provisioned, correctly-attached, correctly-mounted, completely useless disk.

This is a good lesson to keep, because nothing *failed*. Every component did its job. The resize API resized. EC2 attached. The base AMI mounted. The failure was that **the volume that grew was not the volume the data was on**, and no single component was in a position to notice.

The fix has three parts, and the interesting thing about all three is how little new machinery they needed:

0. **Prune old CLI versions.** Not glamorous, and it turned out to be the thing that decided the root size. The Datafye CLI installs to `/usr/local/opt/datafye/cli/versions/<v>/` — on *root*, outside `/opt/datafye` — at **~560 MB a version**, and nothing had ever deleted one. On a 32 GB root that is invisible; on an 8 GB root it fills the disk in five or six upgrades. Sutra has the identical structure and survives it only because the Rumi CLI is ~84 MB, seven times smaller — which is a good reminder that "the sibling does it this way" is evidence about the sibling, not about you. The installer now keeps `current` plus one spare, pruning only after the replacement is on disk and executable.

1. **Declare `/dev/sdb` in the packer template.** That is all. The base Rumi Worker AMI already knows how to mount it at `/home/rumi` — Sutra and Rumi Support had both been through this and neither installer does a `mkfs`, an `/etc/fstab` edit, or a mount. Adding the device to the block-device mappings is what makes it appear.

2. **Move Docker's data-root onto it.** One line of `daemon.json`. This is the whole ticket: it is where the tick data lives, so it is the thing that has to be on the disk that can grow.

3. **Bind-mount `/opt/datafye` and `/home/datafye` onto it.** Not relocate, not symlink. Both paths are baked into the docs, the agent's own system prompt, systemd units, and the CLI's foundry provisioning — and a symlink would additionally break `docker run -v` source resolution, which the foundry depends on. A bind mount is a path that is simultaneously where it always was and somewhere else entirely, which is precisely what was wanted.

Two details that look like polish and are not.

**The mounts go in `/etc/fstab`, not just a live `mount --bind`.** Datafye sandboxes go dormant: the box is stopped and started routinely, invisibly, by the accounts service. A mount that only exists until the next boot is a mount that silently vanishes — and takes `/opt/datafye/agent`, the running agent's own install directory, with it.

**Every step is idempotent, and that is load-bearing rather than tidy.** This installer re-runs on every auto-upgrade, on a live box, while a user's foundry is running. `relocate_docker_data_root()` returns early when `docker info` already reports the target. Without that early return, an ordinary version bump would stop Docker out from under a user's running containers. Rumi Support learned this one first; the code here is deliberately close to theirs.

And then the sizing, which is where it stops being a design exercise. The root volume is **8 GB**, and that is not a number anyone picked. accounts calls the `AwsProvisioner.launchServiceInstance` overload that takes no `rootVolumeSize`, and that path computes:

```java
final int bootVolumeSize = rootVolumeSize > 8 ? rootVolumeSize : (rumiVolumeSize > 0 ? 8 : 32);
```

The moment accounts asks for a data volume, it also asks EC2 for an 8 GiB root. EC2 rejects a root smaller than the AMI's snapshot. So an AMI baked with a 16 GB root — which is what a reasonable person would choose for headroom — makes **every provision fail at `RunInstances`**, with an error that says nothing about AMIs. The provisioner also throws on an explicit `rootVolumeSize <= 8`, so there is no escape hatch upward either.

Worth dwelling on *how* that was found. The javadoc on the overload accounts calls describes the behaviour; the constant in `SandboxCost` mirrors it; both say 8. But the number that EC2 actually receives is computed at line 5717 of `AwsProvisioner`, in a different overload, four call-hops away. Reading the layer that *describes* behaviour instead of the layer that *performs* it is a recurring way to be confidently wrong, and it is worth the extra two minutes every time.

The natural instinct on hearing this is to bake a roomier root anyway — 32 GB, say — and let accounts' 8 GB request quietly shrink it. That is not a thing EC2 does. A launch cannot ask for a root smaller than the AMI's snapshot, so baking 32 does not give you a 32 GB root; it gives you a box that will not launch at all. And the escape hatch is barred from the other side too: the overload that *does* accept a `rootVolumeSize` throws on any value `<= 8`. Eight, or no data volume. There is no third option, which is why the CLI pruning stopped being housekeeping and became load-bearing.

The same coupling runs the other way and is the deploy hazard: the AMI id and `datafye.accounts.aws.rumi.volume.size` live in the same `config.xml` and **must move together**. Flip the volume size to 32 against a pre-DAT-178 AMI and accounts asks for an 8 GB root against a 32 GB snapshot — every provision rejected. Leave it at 0 against a DAT-178 AMI and the AMI's own data volume still attaches, but the per-account `agentVolumeSize` floor and the data half of the cost model quietly stop working. Rumi Support hit the first version of this and had every provision rejected until the ordering was fixed.

The data volume itself is **32 GB**, and unlike the root that one genuinely was a choice — a modest one, deliberately. It covers a foundry's images plus a few hundred symbols of history, which is what a normal session does. It does not cover a year of minute bars for the whole listed universe, and it is not supposed to: `Account.agentVolumeSize` raises it at provision, and `POST /sandbox/resize-disk` grows it in place on a live box. Both of those had been built and shipped months earlier and neither had ever done anything useful, because on a single-volume AMI the `data` half of a disk API has no disk to act on. Splitting the volumes is what turned two dormant features on — which is a nice illustration of how a capability can be fully implemented, fully documented, and still not exist.

Finally, the agent had to be told. The prompt's resource guard used to say "check `df -h`". On a one-volume box that was unambiguous; on a two-volume box it shows both filesystems and the interesting one is not `/`. So the guard now says `df -h $(docker info --format '{{.DockerRootDir}}')` — ask Docker where its data is and measure *that*. Reading the wrong line costs you a refused fetch that would have fit, or a started fetch that cannot finish.

## Sending your environment to the cloud, as you (DAT-305)

Your foundry lives on your sandbox, and your sandbox goes to sleep when you stop chatting. That's fine
for a backtest. It's no good for paper trading you want running over the weekend. So Yukti can now
deploy the project's environment to Datafye's cloud: four small tools that talk to the accounts
deployment API.

The interesting design choice is *whose* request it is. The agent already holds the user's own session,
forwarded on every turn for usage and feedback reports, so it uses that and mints nothing of its own.
That one decision answers three questions for free. The deployment belongs to the user, not to "the
agent". Whether they may deploy is accounts' call (an admin grants it per account) and the agent doesn't
need to know the rule. And when accounts says no, the model can relay the reason in accounts' own words,
because that's what comes back. **Borrow the caller's authority rather than inventing your own, and a
lot of policy stops being your code.**

A provision takes 20 to 30 minutes, longer than anyone wants a tool call to block. So
`deployment_progress` takes a bounded look at the job's event stream (two minutes by default) and
reports what happened in that window, with an offset to pick up from. The job runs on accounts whether
the agent watches or not. A turn can end halfway through a deploy and nothing is lost: next time,
`list_deployments` shows where it got to. **When the work outlives the conversation, the conversation
should only ever be a window onto it.**

## Receive-Only Integration with `datafye-accounts`

The agent is a **receive-only worker** in the Datafye sandbox plane. The shape of its role: it **receives** credentials and JWTs, it **does** work, it never **asks** accounts for anything. Accounts is the only writer in the relationship. This section captures how that integration is wired.

### Identity bootstrap — by push, not by metadata

An earlier design had the agent read its own EC2 `Name` tag from the Instance Metadata Service at startup and derive its credentials-store key from the EC2 instance ID. That was scrapped. The agent no longer touches AWS metadata at all — there is no `identity.py`.

Instead, identity arrives by **push** (see [Bootstrap: How the Agent Learns Who It Is](#bootstrap-how-the-agent-learns-who-it-is) above). Accounts calls `POST /bootstrap` with a signed JWT carrying `user_id` and `creds_key`. The agent has zero identity until that call lands.

The push model is strictly better than reading IMDS:

- **The credentials-store key never lives on the instance.** With the old instance-ID-derived key, anyone with the instance ID could reconstruct the key. The new key is `HMAC-SHA256(K_master, username)` — `K_master` is an accounts-side secret, so the key is *only* derivable inside accounts. The agent gets the finished key over an authenticated channel and holds it in memory.
- **No "refuse to start" failure mode.** The old agent crashed if the `Name` tag was missing. The new agent always starts; if no bootstrap has arrived it simply sits in the holding state answering `/health` — which is exactly what accounts needs in order to know it should push.
- **One trust anchor.** Identity, the credentials-store key, and every later credential all flow through the same accounts-signed channel. There's no second mechanism (IMDS) to reason about or secure.

### Encrypted on-disk credentials store

The agent doesn't have a Rumi store (it's Python/FastAPI, not a Rumi application). Credentials live in a single binary file:

- Path: `~/.datafye/agent/credentials.bin` (mode 0600)
- Format: msgpack
- Encryption: `cryptography.fernet`. The Fernet key is the `creds_key` delivered in the bootstrap push — `base64url(HMAC-SHA256(K_master, username))`. It is held in memory only and never persisted to disk.
- Threat model: defends against casual filesystem inspection and against leaked EBS snapshots (the snapshot is an opaque encrypted blob; the key isn't on it and can't be derived from it). Does not defend against an attacker with shell on the running instance — at that point they can read process memory anyway. That's acceptable; encryption-at-rest is one layer of many.
- Replaces the old `~/.datafye/agent/broker_user.json` plain-JSON file. On first load the store migrates any existing ConnectTrade user creds out of that file and deletes it.
- A `generation` value (a short deterministic hash of the contents) is computed on load and on every write, and exposed in `/health`.

### Endpoint shape

- **`POST /bootstrap`** — accounts-only. Establishes identity + credentials-store key from a signed JWT. Idempotent for the same user, 409 on rebind.
- **`POST /v1/credentials/update`** — accounts-only push, body `{provider, value}`. Updates the in-memory store and persists to `credentials.bin` atomically. Returns 204. A push to `anthropic_api_key` also re-syncs and re-validates the Anthropic key.
- **`GET /health`** — reports `bootstrapped`, `anthropic_key_status`, `credentials_generation`, `last_chat_activity_at`, `running_jobs`, `active_proxied_apps`. `username` and `credentials_generation` are `null` until bootstrapped. Accounts polls this for idle detection and cache-loss recovery (if `credentials_generation` drifts from what accounts last pushed, accounts re-pushes everything — see the [datafye-accounts PROJECT.md](../datafye-accounts/PROJECT.md) idle-monitor section). `last_chat_activity_at` is **seeded to boot time, not 0**: the accounts idle-monitor treats `0` as "never active" and skips it, so a provisioned-but-never-chatted agent would otherwise live forever; seeding to boot makes its idle clock start ticking immediately.
- **`POST /v1/credentials`** — removed; returns 410 Gone. The frontend no longer writes credentials directly to the agent; all writes go through accounts.
- **`/v1/conversations*`** — the agent's chat-layer conversation store (history replay via `GET /v1/conversations/{id}/history`). The id-minting `POST`/list `GET` are legacy/unused now that accounts is the authoritative project registry; the agent materialises a local record for an accounts-minted id via `conversations.ensure()` on the first chat turn. `DELETE /v1/conversations/{id}` permanently removes the project's agent-side folder via `conversations.delete()` (204, or 404 if the agent never materialised it) — guarded by a path-safety check that refuses to `rmtree` anything resolving outside the projects base, so a malformed or hostile id like `..` can't escape. Accounts deletes its own project-registry record separately.
- **`GET|POST /v1/conversations/{id}/export`|`/import`** — the DAT-293 portability pair (the user-level `/v1/memory/*` pair was withdrawn in DAT-325), both behind `require_bootstrapped` + `require_self_jwt`. Export streams a versioned zip (`FileResponse` from a temp dir cleaned up in a `BackgroundTask` *after* the response, since removing it earlier truncates the download); import takes the zip as the raw body, stages it, and merges or installs it. The id is always the **caller's** — accounts mints it on the target box and the record inside the archive is retargeted — so importing into another account is just a different id. See *A Project You Can Take With You*.
- **JWT validation** on `/v1/chat`, `/v1/credentials/status`, `/v1/broker/*`, and the export/import routes: verify the accounts-signed JWT against accounts' JWKS and check `sub == the agent's bootstrapped username`. Reject otherwise. ⚠️ Note the audience claim is **not** checked (`verify_aud=False`) — this is a single-product token, and `tests/project_archive_api.py`'s negative case is therefore a *subject* mismatch, not an audience one.

**A startup route guard keeps a broken agent from looking healthy.** A module-level check at the bottom of `main.py` walks `app.routes` and asserts that the load-bearing trio — `GET /health`, `POST /bootstrap`, `POST /v1/chat` — are all registered, raising `RuntimeError` at import if any is missing. The failure mode it defends against is subtle: if a mis-applied edit clobbered a route's decorator, the agent would still boot and serve `/health` 200 while silently 404'ing `/bootstrap`, so accounts' idle-monitor would see "Running" and never realise the agent can't actually be bootstrapped. Crashing loudly at boot turns that invisible degradation into an obvious failure.

**Clock skew bit us at bootstrap.** The very first JWT an agent ever sees is the bootstrap token, minted by accounts moments before. If the accounts host's clock runs even a few seconds ahead of the agent's, that token's `iat` (issued-at) lands in the agent's *future*, and PyJWT rejects it with "token is not yet valid (iat)" — a 401 that makes a perfectly correct bootstrap fail intermittently and undebuggably. The fix is to pass `leeway=_CLOCK_SKEW_LEEWAY_SECONDS` (default 60s, env `DATAFYE_AGENT_JWT_LEEWAY_SECONDS`) to *both* `jwt.decode` calls in `auth.py` (`verify_bootstrap_token` and `require_self_jwt`), so small clock differences on any time-based claim (iat/nbf/exp) are tolerated. Lesson: any time you verify a freshly-minted token on a *different* host from the one that signed it, budget for clock skew — distributed clocks are never exactly equal.

### Why this shape

- **No agent → accounts calls** means no shared secret to bootstrap a request, no IAM-signing layer, no fallback mode when JWTs aren't available. Background tasks use the cached credentials, kept fresh by accounts' push plus the generation-counter recovery mechanism.
- **The agent never sees its own credentials before they're pushed.** Even on first boot the store is empty until accounts (driven by the user's Settings activity) pushes values in. That's by design — accounts is the source of truth.
- **No "stale cache + no user connected" race.** Credentials only change when the user takes action; the user is by definition online during that action; the push lands on the live agent before the user disconnects.

### Smaller follow-ups already on the list

- SDK-based algos (Java / Datafye SDK path alongside Python)
- Live trading (currently capped at simulated/paper)
