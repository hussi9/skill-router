# Usage meter and model advice

`python3 scripts/cli.py usage [--days 7] [--json]`

The meter answers two questions from your own Claude Code history: **what does each
kind of task cost, per model**, and **which model has been enough for it**.

## How it works

1. **Reads transcripts.** Every assistant message in `~/.claude/projects/*/<session>.jsonl`
   and each sub-agent transcript (`<session>/subagents/agent-*.jsonl`) carries its model
   and token usage. Messages split across rows are counted once (by `message.id`).
2. **Prices them** at published API rates (Opus 5.5 $4/$20, Sonnet 5.5 $2/$10,
   Haiku 5.5 $0.10/$0.50 up to 100K prompt tokens, Fable 5.2 $8/$40 per million;
   cache reads and 5m/1h cache writes included). Subscriptions are not billed per
   token, so this is **API-equivalent dollars**: a weight for comparing, never a bill.
   Advisor calls (`advisor_message` iterations) are priced at the advisor's model and
   reported apart.
3. **Groups by turn and task class.** A turn is one prompt (`promptId`). It joins the
   router's records by session and prompt id: a confident Jev work tier (light,
   standard, heavy) is the class, otherwise the router path (BUILD, BROKEN, OPERATE).
4. **Marks quality.** A turn is *ok* unless your next prompt reads as a correction
   (keywords such as wrong, broken, revert, still, again) or the turn hit repeated
   tool errors. Only router keywords are used, never prompt text.
5. **Advises.** Per class, the cheapest model whose ok rate is within 5 points of the
   best one, and only when every compared model has at least 30 turns. Otherwise:
   no advice.

`learn.py` stores the 30-day summary under `models` in
`~/.claude/skill_router_learned.json` at every session start.
`SKILL_ROUTER_NO_METER=1` turns that off.

## On the live dashboard

`python3 scripts/cli.py dashboard` has a **usage · models** view (header switch, or open
`http://127.0.0.1:8790/#usage`). It reads `GET /api/usage?days=1|7|30`, which runs `build()`
in a background thread, caches each window for 10 minutes, serves the previous result while
refreshing, and answers `{"status": "computing"}` until the first result exists. It never
holds up `/api/state` or the live stream. The response also carries `quota`: the status
line's last plan-limit snapshot (`five_hour`, `seven_day` percent used, `model`, `age_s`,
`stale` after 15 minutes; no session id).

`build()` fields used by the view, beyond the ones above:

| Field | Meaning |
|---|---|
| `cost.total` | main + sub-agents |
| `cost.by_model_all` | main executor cost plus sub-agent cost, by model family; main-session advisor cost stays in `cost.advisor`, so `sum(by_model_all) + advisor = total` |
| `daily` | one row per UTC day of the window: `day`, `total`, `advisor`, `by_model` |
| `top_sessions` | the 10 costliest sessions: `session_id`, `project` (transcript folder with the home prefix removed), `turns`, `cost`, `main_cost`, `subagent_cost`, `advisor_cost`, `model` (family with the most executor cost) |
| `advisor_calls` | advisor calls in main sessions |
| `min_n` | turns each model needs before a class gets advice (the progress bars) |
| `replay` | paired replay evidence ([replay-test.md](replay-test.md)): `tasks`, `judged`, `runs`, `min_n` (10), `not_worse` (0.8), `setups`, `cost` per setup, `judge_cost`, `classes` per class |
| `advice[cls].replay` | that class's replay counts: `tasks`, `judged`, `a_better`, `b_better`, `ties`, `uncertain`, `void`, `not_worse_rate`, `cost_a`, `cost_b`, `advisor_calls_a`, `advice`, `reason` |
| `advice[cls].source` | where the advice comes from: `replay`, `observed`, or `null` (none) |

## What it does not do (yet)

- **It does not change any model.** The advice is a reading. Sub-agent dispatch
  (`task_brief.py`) still uses the Jev tier map.
- **Observational bias.** Models were chosen on purpose (hard work went to Opus),
  so a model's ok rate partly reflects the tasks it got. Treat observed advice as a
  lead to test, not proof. The **blind replay test** ([replay-test.md](replay-test.md))
  is that test: once a class has 10 judged replay tasks, replay decides its advice. Broad classes (`unknown`, `path:SKIP`) never get advice for this
  reason, and only your own interactive prompts count: automated `claude -p` and
  SDK runs are costed but excluded from advice.
- **The quality signal is coarse.** Corrections and tool errors miss silent
  mistakes; review outcomes are not used yet.
- **No sub-agent advice.** Sub-agent cost is reported by agent type, but there is
  no per-run quality signal for sub-agents yet.

## Privacy

Only ids, timestamps, model names, token counts and router keywords are read into
the result. Prompt and reply text is never kept.
