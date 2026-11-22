# Claude Code token usage: best practices

Owner of this fact set. Last verified 2026-11-22 from the owner's own transcripts
(skill-router usage meter) and the replay pilot. Dollars are **API-equivalent**: a weight
for comparing setups, not a bill (the plan is Ultra with extra usage off, so spend draws
weekly limits).

## What actually costs tokens (measured, 7 days to 2026-11-21)

- About $3,586 API-equivalent: Opus 57%, Fable 26%, Sonnet 16%.
- **78% of main-session cost is re-reading context**: cache reads 51%, cache writes 27%.
  New output is a small slice.
- **85% of main-session cost comes from turns averaging over 150K tokens of context.**
- Every turn re-sends the whole conversation. Session length matters more than model
  choice.
- Fable and most automated `claude -p` / SDK runs ($882) were the YouTube Studio pipeline:
  a deliberate owner choice (youtube-v2 I-193), not a leak.

## Rules, biggest lever first

1. **Keep sessions short.** One session per task. Run `/compact` at milestones and `/clear`
   (or start a new session) before unrelated work. A session past ~150K context costs
   several times more per turn.
2. **Keep raw output out of the main chat.** Send wide reads and searches to the `Explore`
   subagent (pinned to Sonnet, read-only) or to context-mode. Read files by line range,
   not whole. Print answers, not logs.
3. **Keep startup load small.** Turn connectors on only for the session that needs them
   (Vercel, Ahrefs, Semrush, Airtable, IBKR, Indeed and Canva are off by default). Keep
   MEMORY.md index lines under 150 characters and split project notes into index files.
   Skill pruning was tested and is not worth it: the skill list is capped at about 1% of
   the window.
4. **Stop per-turn injections.** `CLAUDE_MEM_DISABLE_FILE_CONTEXT=1` stops claude-mem from
   adding memory to every Read, Bash and Grep. claude-mem startup is limited to 15
   observations and 3 sessions. `SUPERPOWERS_SKIP_SESSION_INJECT=1` plus the
   `superpowers-quiet.sh` hook stops the plugin's start-up text.
5. **Auto-compact at 400K** (`autoCompactWindow: 400000`). Do not go back to the old 140K
   cap: it compacted too often. Do not leave it near 1M: sessions grew to 500K+ per turn.
6. **Default model: Opus 1M** (`"model": "opus[1m]"`, no `advisorModel`). Use cheaper
   models only through subagents with an explicit `model`, for work they are proven on
   (search, read-only exploration).
7. **Thinking off by default** (`alwaysThinkingEnabled: false`). Raise effort for the
   one hard task, not for the whole session.
8. **Watch automated runs separately.** `claude -p` and SDK jobs have no person
   correcting them. Count them apart and give them caps.

## Model routing: what we tried and why Opus stays

| Setup | Result |
|---|---|
| `opusplan[1m]` (Opus plans, Sonnet does) | Replaced 2026-11-21 |
| Sonnet + Opus advisor, as shipped | Blind replay of 6 past tasks, Haiku judge: Opus better 4, unsure 2, Sonnet better or tied 0. Sonnet cost 52% ($2.56 vs $4.92). The advisor fired only on the 2 largest tasks (1 call each) |
| Sonnet + Opus advisor, nudged to consult it | Same 6 tasks: Sonnet better 1, Opus better 2, unsure 3. Cost 76% ($3.45 vs $4.57). Advisor fired on the 3 larger tasks (5 calls); on big tasks the cost came close to Opus |
| Opus 1M (current, 2026-11-22) | Owner chose Opus after the first run. The nudged run narrows the gap but n = 6 with a weak judge proves neither way |

The advisor caveat: when the advisor does fire, it re-reads the whole transcript uncached
at Opus input price. One test call was 92,426 input tokens for a one-line answer (U-1).

**Rule for changing the default:** do not move off Opus without replay evidence. That means
a stronger judge than Haiku (the pilot's judge disagreed with itself on 2 of 6 tasks) and
at least 10 judged tasks per task class. Observed ok rates alone are not proof: hard work
went to Opus on purpose.

## Measuring

- `python3 scripts/cli.py usage --days 7`: cost by model, task class and session, plus
  advice (none until each model has 30 turns in a class).
- `python3 scripts/cli.py dashboard`, then the **usage · models** view
  (`http://127.0.0.1:8790/#usage`): daily cost, top sessions, advisor calls, replay evidence.
- `scripts/replay_test.py`: blind paired replay of past tasks ([replay-test.md](replay-test.md)).
- Method and fields: [usage-meter.md](usage-meter.md).

## Settings in force (undo paths)

| Setting | Where | Undo |
|---|---|---|
| `model: opus[1m]`, no advisor, `autoCompactWindow: 400000`, `alwaysThinkingEnabled: false` | `~/.claude/settings.json` | `~/.claude/.archive/settings.pre-*.2026-11-2*.json` |
| Explore subagent on Sonnet, read-only | `~/.claude/agents/Explore.md` | Move the file to `.archive/` |
| Connectors off by default | claude.ai connector settings | Turn on per session from the + menu |
| claude-mem and superpowers injections off | env in settings, `~/.claude-mem/settings.json`, `~/.claude/hooks/superpowers-quiet.sh` | `~/.claude/.archive/*.2026-11-21.*` |

## Not done yet

- No per-run quality signal for subagents, so no subagent model advice (U-3).
- The quality signal is coarse: corrections and tool errors miss silent mistakes.
- The replay sample is small (6 tasks). Re-run with a stronger judge before any change.
