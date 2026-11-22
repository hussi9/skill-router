# Blind model replay test

`python3 scripts/replay_test.py pick | run | rejudge`

The usage meter's model advice is *observational*: hard work went to Opus on purpose, so
a model's ok rate partly reflects which tasks it got (finding U-2). The replay test removes
that bias: it runs **the same past task** on two setups and judges the results blind.

| Setup | Command | Meaning |
|---|---|---|
| **A** | `--model sonnet` + `advisorModel: opus` | the owner's default since 2026-11-21 |
| **B** | `--model opus`, no advisor | the stronger, dearer setup |

Everything else is identical: same tools, same prompt, same commit, default effort, hooks
off, and the order alternates per task.

## 1 · Pick (`pick --per-class N [--total M] [--days 30] [--dry-run]`)

Reads `~/.claude/projects/*/*.jsonl`. A turn is eligible when:

- **you typed it**: `origin.kind == "human"` or `turnOrigin == "human"` (CLI: `promptSource
  == "typed"`). Automated runs (`entrypoint sdk-*`), system prompts and briefs written by
  other sessions (`turnOrigin == "host_synthetic"`) are excluded;
- it is **plain text** of 6+ words (no images);
- it has **no outside side effects**: no side-effect words in the prompt (deploy, push, send,
  publish, merge, pay, post, live, production, …) *and* the original turn used no remote
  command (`git push`, `gh pr`, `vercel`, `curl -X POST`, `ssh`, …), no write-capable MCP
  tool, no MCP or web tool at all (a replay cannot have them);
- its folder is a **git repo**, and the commit its branch pointed at when the prompt was sent
  can be found;
- its **task class** (the meter's: light, standard, heavy, path:BUILD, path:BROKEN,
  path:OPERATE) is not a broad one.

Tasks are drawn round-robin across classes (every class one before any gets two), random
but reproducible (`--seed`), spread across repos. Most of your prompts sit deep inside long
sessions, so each task carries a **context pack**: up to 6 earlier exchanges (your prompt and
the final reply), newest first, 12,000 characters at most.

## 2 · Run (`run --tasks <run>/tasks.json [--max-tasks 6] [--judge haiku]`)

Per task and setup: a throwaway local clone at that commit (hard-linked objects, the remote
removed), then

```
claude -p --restricted --tools Read,Grep,Glob,Edit,Write --strict-mcp-config \
  --mcp-config '{"mcpServers":{}}' --no-session-persistence --permission-mode acceptEdits \
  --permission-prompts none --output-format json --max-budget-usd 3 \
  --settings '{"disableAllHooks":true[,"advisorModel":"opus"]}' --model sonnet|opus
```

`--restricted` removes the shell and web tools and confines file tools to the clone; no MCP
servers load; nothing is saved to your session history; hooks are off so the router's own
logs are not touched. **No network writes are possible.**

The model is **verified from the output, never by asking**: every assistant message must come
from the setup's model, and `modelUsage` may hold only that model (plus Opus as advisor in A).
A mismatch voids the pair. Cost is the sum of `modelUsage.costUSD` (list price,
API-equivalent). A run that fails, times out or hits its budget cap **loses** to the other.

## 3 · Judge

1. **Run status**: one side failed → the other wins; both failed or a model mismatch → void.
2. **Tests** (objective): for Python repos whose `pytest` passes at the base commit, the tests
   run again in each clone under `sandbox-exec` (network and writes outside the clone denied).
   Exactly one side breaking them decides.
3. **Blind pairwise judge** otherwise: a model that is neither maker (default Haiku 5.5)
   reads the request, the context pack, and each side's final message and diff, with
   labels X and Y and a written rubric (correct and complete; honest about what it could not
   run; sound, minimal changes; clear for a non-developer). Words that reveal a setup
   (advisor, model names) are removed from the messages. It judges **both label orders**;
   only a verdict that agrees in both counts. A disagreement is `uncertain` and is not counted.

## 4 · Results and advice

Rows go to `~/.claude/skill_router_replay.jsonl`, **whitelisted fields only** (`ROW_FIELDS`):
run and task ids, session and prompt ids, class, setup, executor model, models seen, advisor
calls, cost, judge cost, duration, turns, status, verdict, judge, confidence. Prompt text,
context, replies and diffs stay in the private run folder
`~/.claude/skill_router_cache/replay/<run>/` (mode 0700), and `scripts/hygiene.py
--replay-dir` (run by `check.sh`) blocks any replayed prompt from reaching a commit.

`usage_meter.build()` reads the file (all runs so far, not limited to the window) into
`replay` and into each `advice[class].replay`. Replay is stronger evidence than observed ok
rates: once a class has **10 judged tasks**, it decides the advice. If A was as good or better
in at least 80% of them, the cheaper setup by measured cost wins (the advisor can make A
dearer than Opus alone); otherwise Opus. Below 10, the observed advice and its reason stay
as they are (`source: "observed"` or `null`) and the replay counts ride along. The dashboard's
advice cards show the replay counts and progress.

## Limits (both setups face them equally, so the comparison stays fair)

- No shell, no network, no MCP in the replay; tasks that needed to run things are judged on
  what each side could do with files and on honesty about the rest.
- Uncommitted or gitignored state at the time is not in the clone.
- The context pack is an excerpt of the session, not all of it.
- A Haiku judge is weaker than the makers; the both-orders rule removes position bias but
  not every misjudgement. A stronger independent judge (Fable) needs the owner's approval.
- Budget rule: pilot ≤ 6 tasks; more than 20 needs the owner's yes (`--owner-approved`).

## Pilot, 2026-11-21

6 tasks × 2 setups, judge Haiku 5.5. The owner approved a Fable judge for the pilot, but auto
mode refused the `claude -p --model fable` call twice; it was not retried. Models were verified
from the output on every run: A's executor was Sonnet 5.5 and B's was Opus 5.5.

**First run (invalid, kept for the record):** every file edit by both setups was refused. The
clones sat under `~/.claude`, which Claude Code protects, so all 12 diffs were empty. Fixed in
67cb3c1: clones now go in the system temp folder, and a refused edit voids the pair.

**Re-run (valid):**

| Class | n | Verdict | A $ | B $ |
|---|---|---|---|---|
| light | 2 | B better 2 | 0.01, 0.03 | 0.12, 0.18 |
| standard | 1 | uncertain | 0.18 | 0.38 |
| heavy | 1 | B better | 0.07 | 0.18 |
| path:BUILD | 1 | B better | 1.37 | 2.05 |
| path:OPERATE | 1 | uncertain | 0.90 | 2.01 |
| **all** | **6** | **B better 4, uncertain 2, A better or tie 0** | **2.56** | **4.92** |

- **A cost 52% of B** for the same tasks.
- **Advisor use without a nudge:** 1 call each on the 2 largest tasks (build, operate) and none
  on the 4 smaller ones. (An earlier counter read only the last message and reported 0; fixed
  in 5447480.)
- On both light tasks A changed no files while B did. Whether those tasks needed edits was not
  checked.
- **The Haiku judge was inconsistent** on 2 of 6 pairs (and on 3 of 6 in the invalid run). No
  verdict came from tests. One repo (heavy task) has passing tests, but they start an outside
  program, and the hardened sandbox (171b2a9) allows only Python to run, so its base check fails
  there. That is a deliberate trade-off: objective checks work only for tests that run pure Python.
- Plan usage: weekly all-models went from 5% to 6% over both runs, including the building
  session itself. Judge cost $0.04.
- **No advice changed**: every class is far below 10 judged tasks.

**Nudged re-run (2026-11-22, valid):** setup A also gets a short appended system prompt asking it
to consult the advisor after orienting and before finishing (`ADVISOR_NUDGE`; `--no-nudge` turns
it off). The advisor fired on the 3 larger tasks (5 calls) and never on the 3 small ones.

| Class | Verdict | A $ (advisor calls) | B $ |
|---|---|---|---|
| light | uncertain, uncertain | 0.04 (0), 0.06 (0) | 0.11, 0.21 |
| standard | B better | 0.15 (0) | 0.70 |
| heavy | **A better** | 0.17 (1) | 0.14 |
| path:BUILD | uncertain | 1.96 (2) | 2.06 |
| path:OPERATE | B better | 1.08 (2) | 1.34 |
| **all** | **A better 1, B better 2, uncertain 3** | **3.45** | **4.57** |

- With the advisor actually used, A cost 76% of B overall, and close to B on the big tasks
  (the advisor re-reads the whole transcript at Opus prices, finding U-1).
- The 4–0 loss of the un-nudged run became 1–2, with 3 unclear. With n = 6 and a Haiku judge,
  that is a hint, not proof, that Sonnet + advisor holds up better than Sonnet alone.
- Plan usage: weekly all-models was 6% before this run and 8% after (including this session).
- No advice changed: every class is far below 10 judged tasks.
