# Dummy Agent

A persistent-memory LLM agent with self-learning capabilities: tool-calling
loop, context compression, full-text search, cross-session memory, skill
system, error learning, plan-and-criteria tracking, and user-supervised
self-improvement.

> 中文版: [README_CN.md](./README_CN.md)  |  What's new: [WHATS-NEW-DEC3.md](./WHATS-NEW-DEC3.md)

## Quick Start

**1. Clone and enter the directory**

```bash
git clone https://github.com/liuxzcas/dummy.git
cd dummy
```

**2. Configure environment variables**

| Variable | Required | Description |
|----------|----------|-------------|
| `DUMMY_API` | Yes | API key (DeepSeek / OpenAI / any compatible service) |
| `DUMMY_AGENT_BASE_URL` | No | API base URL, default `https://api.deepseek.com` |
| `DUMMY_AGENT_MODEL` | No | Model name, default `deepseek-v4-flash` |
| `DUMMY_BASH_PATH` | No | git-bash path for the terminal tool (falls back to WSL/cmd on other machines) |

> Compatible with **any OpenAI-format LLM API** (DeepSeek / OpenAI /
> local Ollama / vLLM, etc.) — just set the variables above.
> Requirement: the endpoint must support tool calling.

**3. Install dependencies**

```bash
# Windows
python -m pip install -r requirements.txt

# Linux / macOS
python3 -m pip install -r requirements.txt
```

> **Ubuntu 23.04+**: `pip install` may fail with
> `externally-managed-environment` (PEP 668). Use a venv instead —
> dependencies then live in `.venv/` inside the project:
>
> ```bash
> python3 -m venv .venv
> source .venv/bin/activate
> pip install -r requirements.txt
> ```

> **Safe to ignore**: `WARNING: The script dotenv is installed in
> '/home/<user>/.local/bin' which is not on PATH`. This concerns
> *command-line entry-point scripts*, not Python modules. dummy uses
> `import dotenv`, which is unaffected. (It only means you'd need
> `python3 -m pytest` instead of a bare `pytest`.)

**4. Launch**

| Platform | Command |
|---|---|
| Windows | double-click `start.bat` (auto-detects git-bash for the terminal tool) |
| Linux / macOS | `bash start.sh` (or `./start.sh`) |
| any | `python main.py` / `python3 main.py` |

Optional flags:

| Flag | Effect |
|---|---|
| `--autopilot` | Auto-approve every tool confirmation (dangerous commands still blocked, `/p` still works) |
| `--mode=A` / `--mode=B` | How to handle unverified inferences in a plan. **A** (default): show them, keep going. **B**: show them and wait for your reply |
| `--trace` | Diagnostic output trace — who printed each line and when |

`start.sh` enters the project directory, probes for a usable Python
(`python3` → `python`), and checks dependencies before launching — so
runtime artifacts always land inside the project.

Type messages directly to start a conversation; the agent calls tools
automatically. After each reply, a usage line shows model / tokens /
cache hit rate / cost / window usage.

> **First run** asks for the API base URL / model interactively if not
> already set via environment variables or `.env`.

## Commands

| Command | Purpose |
|---------|---------|
| `/search <keyword>` | Full-text search over history + archived tool output (EN/ZH) |
| `/memories` | List remembered facts; `/memories del <id>` to remove |
| `/skills` | List skills; `/skills show <name>` full content; `/skills del <name>` remove |
| `/lessons` | List learned lessons; `confirm <id>` verify; `del <id>` remove; `retire <id>` / `restore <id>` (Phase 3 Step 5); `-a` include retired |
| `/improve <tool>` | Self-improvement: analyze a tool's errors and propose a fix (needs approval; auto-rollback on failure) |
| `/mode [a\|b\|status]` | Switch how unverified plan inferences are handled (A = note and proceed, B = wait for you) |
| `/workspace` | Show the garage working area; `/workspace clean` wipes it |
| `/history` / `/history del <n>` | View current session history / delete a record |
| `/sessions` / `/sessions del <id>` | List sessions / delete a session (cascades its data) |
| `/resume` | Resume the most recent session |
| `/reset` | Start a fresh session |
| `/tools` | List available tools |
| `/help` | Show all commands |

## Memory Management (/memories)

When a conversation ends, noteworthy facts are extracted automatically
(write-time distillation: same-topic merge, exact-value preservation,
conflict overwrite) and injected into future sessions on demand.
`/memories` lets you view and manage them:

```
/memories
🧠 记忆 (3 条):
  [3] [偏好·用户明说] 用户偏好中文交流 (conf=0.9, hits=4, 来自 a1b2c3d4)
  [2] [项目·模型推断] 测试框架为 pytest (conf=0.8, hits=2, 来自 9f8e7d6c)
```

| Field | Meaning |
|-------|---------|
| `[id]` | Memory ID, used for deletion |
| `[category]` | Category: preference / project / tech / other |
| `· 来源` | **Who said it** — `用户明说` (user stated it) / `模型推断` (model inferred it) / `来源不明` (pre-2026-12-02 data) |
| `conf` | Confidence (0~1) |
| `hits` | Times injected into context |
| `来自` | Source session id (first 8 chars) |

**Why the source label matters**: a model that gets something wrong can
write its own guess into memory, where it later reads back as "the user
wants this". Measured once (2026-12-01): the model invented a layout spec,
stored it as `[偏好] conf=0.95`, and would have followed it every session
after. Now extraction must mark provenance, code downgrades anything
unmarked to `模型推断`, and `偏好` is forced to come from the user.

## Plan & Criteria

For complex tasks the agent writes a plan before acting and checks it
before delivering:

```
## 目标       one-line deliverable
## 读到的     facts seen directly, with source (file / line)
## 推断       conclusions it derived, assumptions not verified
## 步骤       each step carries a criterion: 命令: / 量: / 计数:
```

- **Write / read via dedicated modes** — `write_file(path="_plan.md",
  plan=True, ...)` and `read_file(plan=True)`. Path and filename are
  decided by the tool (per-session isolation), so the model never has to
  guess where the plan lives.
- **The 读到的 / 推断 split matters** — a fact the model only half-read
  and a conclusion it invented look identical once mixed together. Kept
  apart, an unverified premise becomes visible before it costs 45 rounds
  of rework.
- **Inference checkpoint** — when a plan contains 推断 items, they are
  surfaced at the first tool gap. Mode A shows them and continues; mode B
  waits for your reply. The checkpoint never judges whether an inference is
  right — that stays with you and the model.
- **Budget reminder** — at the halfway mark of the tool-call budget, the
  agent is told how many calls it has used. Measured (2026-12-03): without
  this it finished 3 deliverables that never left the working directory.

## Skill System (/skills)

Turn recurring workflows into reusable skills that the agent selects
automatically by task:

- **Format**: SKILL.md (YAML frontmatter: name/description/type + steps);
  **atomic skills** (single capability, reused across workflows) +
  **workflow skills** (steps reference atomic skills, lightweight orchestration)
- **Triggering**: a skill index (name + description) is injected into the
  system prompt each turn; the LLM matches the task, reads the SKILL.md
  via read_file, and executes the steps
- **Creating**: just say "turn XX into a skill" — the agent runs the
  create-skill flow (interview boundaries → generate → auto-validate →
  save); the new skill is immediately available
- **Built-in skills**: create-skill, search-literature, organize-notes,
  write-summary, literature-review (literature-review workflow)

## Error Learning (/lessons)

Learn from mistakes to avoid repeating them:

- **Generation**: when you correct the agent (strong correction signal
  detected) or a tool errors, an instant reflection distills a one-line
  rule lesson into the lessons store
- **Injection**: each turn, relevant lessons are retrieved and injected
  (≤5, relevance-based, pending ones marked "待验证")
- **Management**: `/lessons` to view (retired ones are hidden);
  `/lessons confirm <id>` to verify; `/lessons del <id>` to remove
- **Applicability & retirement** (Phase 3 Step 5): each lesson carries an
  `applies_when` clause written by the model at generation time and shown
  alongside the lesson at injection — so the model can tell that a rule tied
  to "a 30-second timeout cap" no longer applies once the cap becomes 120s.
  The code never parses it (judgement stays with the model). Stale rules can
  be shelved with `/lessons retire <id>` (kept for the record, not injected;
  `/lessons restore <id>` undoes it). `hits` now counts **retrieval matches**
  only — not fallback padding.

## Self-Improvement (/improve)

Fix its own defects under your supervision (e.g. a tool that keeps
failing):

- **Detection**: when a tool's error count ≥3 and error rate >30%, the
  agent hints "type /improve X to analyze and fix" (once per session)
- **Flow**: `/improve <tool>` → LLM read-only root-cause analysis
  (proposal: change list + verification plan) → **you approve** → modify
  → auto-verify (syntax → import → pytest → bootstrap gates)
- **Safety**: auto-rollback on failure (git + backup, double insurance)
  plus lesson recording; forbidden files (.git etc.) are never touched;
  every attempt is logged to `logs/self-improve.jsonl`

## Interrupt & Confirm

- In normal mode, terminal and read_file ask for confirmation as shown. Creating, overwriting or appending a deliverable with write_file requires **y** to allow or **n** to reject; diff previews support **d** for the full diff. Internal `_plan.md` runtime metadata remains exempt from confirmation. Preview mode still blocks writes.
- On a Windows console or a foreground Linux terminal (including SSH with a TTY), submit `/p` to stop further tool dispatch or `/status` to see the current stage. Work already underway may continue. A model request may still finish in the background.
- Text submitted while busy is considered at the next safe boundary. Use `/inbox` to review unsent notes, `/inbox send` to send them, or `/inbox clear` to discard them. Unsent notes are kept only for the current process.
- If busy input is unavailable, the CLI shows a notice. You can still use `/p` at confirmation prompts. Autopilot keeps the existing dangerous-command checks.

On Linux, run `bash start.sh --help` for commands or `bash start.sh --mode=B` for interactive confirmation. Submit busy input with Enter. The listener uses canonical terminal input and leaves pipes and redirected stdin alone. Set `DUMMY_NO_INTERRUPT_LISTENER=1` to disable it.

## Optional evidence lookup

The model can use the read-only `lookup_context` tool for active memories, local dialogue snippets, or current-session activity. Each turn allows three attempts and up to 2,400 characters of new evidence. History retains call arguments and status. Lookup bodies are supplied only on request copies during the turn.

## Session recovery

Use `/activity` for a local summary of retained tool observations. A syntax check applies only to the recorded write. Missing observations cannot rule out external effects.

Use `/task set <goal>` while idle to save a session goal without starting work. Inspect it with `/task`. Processed mid-turn notes are saved alongside the goal and sent with future model requests. Use `/task revise <complete goal>` to replace both. `/task clear` removes the current task ID, goal, notes and tracked file versions; that ID cannot be switched back to. It preserves the current conversation, actual files and pending attempts. Other suspended tasks remain available. To keep a task for later, use `new` or `switch`; to close it, use `done` or `cancel`. Ordinary turns do not replace the saved goal. A written request for preview only is not an enforced read-only mode.

Use `/task new <goal>` to suspend the current task and start a fresh conversation in the same session. Use `/task list`, `/task amend <id> <complete goal>` and `/task switch <id>` to inspect, revise and return to suspended work. Switching never executes a tool. Explicit tasks have separate relative working directories and suspend global memory, lessons and cross-session history lookup. Absolute paths, shell access and external systems remain shared. Clearing the goal restores ordinary recall.

Use `/task preview on [id]` to allow only file reads and task activity lookup for the current or specified task. The setting survives restart. Use `/task preview off [id]` to lift the restriction without granting approval. Manual commands and internal bookkeeping remain available. On return, Dummy checks previously observed file versions locally and flags changes that require a fresh read.

Use `/task back` to suspend the current task and return one level, or `/task back preview` to return in preview mode. Use `/task done` or `/task cancel` to close the current task and return one level, becoming idle at the root. Check the return order with `/task list` and closed tasks with `/task history`. Returning does not start work.

Changes to a tracked input block writes to other files until you read the input again. For independent work, `/task independent <output path>` excludes the currently flagged inputs for the next turn’s first write attempt to that path. It cannot override a changed target, preview mode or approval requirements.

Use `/pause` to persist a hold on the current session. After `/resume <id>`, use `/recovery` to inspect pending operations. Verify their effects independently before using `/resolve <attempt-id>`. This records your acknowledgement without retrying the action. Pending attempts block further model tool calls.

Other sessions using the same database also check for pending writes. Writes to the same file are blocked. Distinct file targets and read-only lookups can proceed. Terminal commands and older writes without a known target are treated as potentially overlapping. Wait for the original operation to finish or resume its session to investigate. Resolve pending attempts before deleting a session. This protection covers registered tool calls only and cannot prevent changes by external programs.

`/continue` releases a pause and waits for a new instruction. `/cancel` ends further agent execution in this session. Use `/reset` to start another one. Neither command undoes external effects. `/p` still interrupts only the current turn. Unsent inbox notes remain in memory only.

## Project Structure

```
main.py           Entry point (CLI)
core.py           Agent orchestration (loop + injections + learning + checkpoints)
llm.py            LLM client (OpenAI-compatible)
interaction_mode.py  A/B switch for unverified-inference handling
stale_locks.py    Startup cleanup of session locks held by dead processes
tools/            Built-in tools (terminal/read_file/write_file/web_search/web_extract/read_image)
turn_context.py   Plan parsing + per-turn facts (criteria / premises / budget)
arg_guard.py      Truncated tool-argument evidence & guidance
session_store.py  SQLite storage + FTS5 search (messages/archive/memories/lessons)
memory.py         Memory extraction (write-time distillation + provenance)
lessons.py        Lesson generation (error learning)
skills_manager.py Skill management (SKILL.md parse/validate/index)
self_improve.py   Self-improvement (detect/propose/verify/rollback)
compressor.py     Context compression (L1 folding + L2 incremental summary)
retention.py      Session archiving / size governance
skills/           Skill library
tests/            pytest suite (~1000 tests, fully mocked)
docs/             Design docs & reports
```

## Documentation

**Start here: [`docs/README.md`](./docs/README.md)** — full navigation, organised by
development phase (folder order = chronological).

- **What changed recently** (plain language, no code):
  [`WHATS-NEW-DEC3.md`](./WHATS-NEW-DEC3.md)
- **Development history** (why things are the way they are):
  `docs/00-overview/development-history.md`
- **Phase 4 implementation report** (plan mechanism, inference checkpoint,
  memory provenance, and the incidents behind them):
  `docs/07-phase4-proactive/phase4-implementation-report.md`
- **Overall design** (incl. §2 "who decides what — code vs model"):
  `docs/00-overview/design.html` / `design-zh.html`
- Phase 3 research & design: `docs/03-phase3-learning/phase3-research.md`
- Memory system design: `docs/02-phase2-memory/memory-system.md`
- Full-text search design: `docs/02-phase2-memory/fts-search.md`
- Regression tests: `python -m pytest tests/ --ignore=tests/manual` (fully
  mocked, zero API cost). Serial run is ~150s; for the daily loop use
  `-n 8 -m "not timing"` (~52s, needs `pytest-xdist`). The 4 tests that
  assert real elapsed time are marked `timing` and must stay serial —
  they are excluded from the parallel run, so run the full serial suite
  before committing.

## FAQ

**Prompted for an API key at launch?** Set the `DUMMY_API` environment
variable to skip the prompt.

**`ModuleNotFoundError: No module named 'dotenv'` after installing
requirements?** The packages were installed for a *different* Python than
the one running dummy. Fix:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

The key is `python3 -m pip` (not a bare `pip`) — that guarantees the pip
and the interpreter belong to the same environment.

**`WARNING: The script X is installed in '~/.local/bin' which is not on
PATH`?** Safe to ignore. It refers to *command-line entry-point scripts*,
not Python modules — `import dotenv` is unaffected. (Only consequence:
use `python3 -m pytest` instead of a bare `pytest`.)

**Can't edit what I type — backspace leaves half a Chinese character,
arrow keys don't move the cursor?** (Linux/macOS, fixed; see below)

`input()` only gets full line editing if the `readline` module is
imported — otherwise it falls back to tty canonical mode, which counts
*columns* and doesn't understand UTF-8 or wide (CJK) characters. dummy
now imports it automatically (`main.py`), and the prompt wraps ANSI codes
in `\001`/`\002` so readline doesn't count them as visible width.

- **Linux / macOS**: built into CPython — nothing to install.
- **Windows**: CPython has no `readline` (it's a POSIX library).
  `requirements.txt` pulls in `pyreadline3` automatically. Without it
  dummy still runs, but the prompt has no line editing.
  **Known limitation**: pyreadline3 doesn't handle CJK character width,
  so cursor alignment with Chinese input may still be slightly off.

**`TypeError: process() takes no keyword arguments` on every message?**
Your `openai` got upgraded to 3.x, which depends on `httpx2` (note the
trailing 2 — it's the pydantic-maintained successor to `httpx`). As of
`httpx2` 2.13.1 its `_decoders.py` calls Google's `brotli` package with
a keyword argument that package's C extension doesn't accept. Fix — any
one of:

```bash
pip install -r requirements.txt     # pins openai<2 (recommended)
pip uninstall brotli                # or: strips the broken code path
pip install brotlicffi              # or: brotlicffi takes the good branch
```

`requirements.txt` now pins upper bounds on every package for exactly
this reason — see the comment block at the top of that file.

**Switch models / providers?** Set `DUMMY_AGENT_BASE_URL` and
`DUMMY_AGENT_MODEL`:

```bash
set DUMMY_AGENT_BASE_URL=http://localhost:11434/v1
set DUMMY_AGENT_MODEL=qwen2.5:7b
python main.py
```

**Local ollama/vLLM stats accurate?** Cost shows "本地 (无 API 成本)"
(local endpoint); window usage resolves per-model via a mapping table.

**Do tests cost money?** The `pytest` suite is fully mocked — zero API
cost.
