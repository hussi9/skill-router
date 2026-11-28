---
name: skill-router
description: Use when a [skill-router] route card or a "Consider installing" line appears in the turn, when no card appeared on a non-trivial task, when a route looks wrong, or when the user asks to find a skill. Routes every prompt to the right installed skill (ranked with your own usage), pairs it with a process skill, tiers enforcement, briefs sub-agents, and suggests uninstalled skills only when nothing installed fits.
---
<!-- Generated from skills/skill-router/SKILL.md by scripts/sync_skill_md.py for legacy ~/.claude/skills/skill-router installs. Edit the source, not this file. -->

# Skill Router (v4.2)

Routing runs from hooks. A `UserPromptSubmit` hook classifies every prompt
and injects a **route card** before your first action. Your job is to
*follow the card*, not to compute one.

## The route card

```
[skill-router] This is a BROKEN task — 2-step chain.
[skill-router] Chain: mac-doctor → superpowers:systematic-debugging
▶ mac-doctor  (inherit, in-session)
▶ superpowers:systematic-debugging  (inherit, in-session)
[skill-router] Gates before done: simulator screenshot
[skill-router] Memory: mac_crash_root_cause  (read from your project's memory/ directory)
[skill-router] IRON RULE: call Skill(skill="mac-doctor") before any Edit/Write/Task.
```

- **First `▶` is the domain skill** — one of yours, or a plugin's. Load it first.
- **Second `▶` is the process skill** (debugging, planning, TDD). Load it next.
- **Gates** are completion conditions from the project. Check every one before "done".
- **Memory** names the memory file for this project. Read it before deciding.

## Two tiers

| Line on the card | Meaning |
|---|---|
| `IRON RULE: …` | **hard** — Edit/Write/Task are denied until the skill is loaded. BROKEN path, and project routes with gates. |
| `Soft route: …` | **soft** — nothing is blocked. If you finish without loading it, the Stop hook asks once; answer by loading it or by one line `[skill-router] skipped <skill>: <reason>`. |

Wrong route either way: `python3 ~/.claude/skills/skill-router/scripts/router_override.py "<reason>" --session-id "<current session id>"`.
The user can also write `[no-router]` in their message.

## How the card is decided

1. **Project route** in `SKILL.personal.md` (`@economicalai`, `capgo`, …) — deterministic.
2. **Jev** (TypeSafe System One, `jev_choose.py`, ~0.4 s, cached) reads the whole enriched index (`~/.claude/skill_index.json`) in one call — no lexical pre-filter, so typos do not matter — and answers two Choice questions: domain skill, process skill. Confidence ≥ 0.8 routes; anything lower is silence (a 0.5–0.8 `Possible fit:` line exists behind `SKILL_ROUTER_JEV_SUGGEST=1`, off by default — it was right one time in three). When Jev answers, only Jev puts a skill on the card; a skill already loaded this session is never carded again.
3. **Fallback** when Jev fails or passes 1.2 s: lexical rank of the index (~50 ms), then a small model (Gemini Flash-Lite, ~1 s, cached) over the top candidates.
4. **Process table** (`~/.claude/skills/skill-router/references/routing-tables.md`) supplies the process leg on the fallback path only.

Questions, discussion and harness noise get no card. Silence is an answer.

## Which model does the work (v4.2)

The same Jev call answers a fourth question, **work tier**: `light`
(grep, list, summarise, rename, one fixed rule across files), `standard`
(routine work against a clear spec) or `heavy` (design, root cause, security,
anything ambiguous). Same 0.8 gate; below it, or `heavy`, nothing changes.

| Where | What happens |
|---|---|
| Sub-agent dispatch | The `Task`/`Agent` hook judges the sub-agent's *own* prompt and sets `model`: light → `haiku`, standard → `sonnet`, else inherits the session. An explicit `model=` in your call always wins. |
| Route card | `Work: light (jev 0.91) → sub-agents dispatch on haiku` — one line, only when the tier moves the model. Delegate the bulk part; it will come back on Haiku. |
| Quota strained | When the status line has reported a 5-hour or weekly window ≥ 80 % and the work is light/standard, the card adds one line pointing at Kimi: `bash ~/.claude/skills/skill-router/scripts/kimi_offload.sh [--tier light] "<task>"` — a second `claude -p` on Moonshot (K2.7-code for light, K3 1M otherwise). Run it from Bash and use its output. Heavy work never goes to Kimi. Once per half hour per session; at ≥ 95 % the bar drops from 0.8 to 0.5. |

Knobs: `SKILL_ROUTER_SUBAGENT_MODEL=0` (never set a dispatch model),
`SKILL_ROUTER_KIMI=quota|always|off` (default `quota`),
`SKILL_ROUTER_QUOTA_HIGH=80`, `SKILL_ROUTER_QUOTA_CRITICAL=95`.
`~/.claude/skills/skill-router/scripts/quota.py` prints what the router currently believes.
The whole router stands down under `SKILL_ROUTER_OFF=1` (the Kimi child sets it).

## Sub-agents

Every `Agent(...)` dispatch gets the parent's route appended to its prompt
(skill, gates, memory) and its model set from the work tier above, and
`SubagentStart` briefs the agent with the skills paired to its type.
Enforcement never reaches inside a sub-agent.

## When there is no card

Non-trivial task, no `[skill-router]` line? Run the fallback yourself:
`python3 ~/.claude/skills/skill-router/scripts/router.py <<< "the prompt"`.
If that is silent too, routing may be dead: `python3 ~/.claude/skills/skill-router/scripts/doctor.py`.

## How discovery works

Two layers feed one route card.

1. **Your skills, ranked by your usage.** `preference.py` builds a usage store
   (`~/.claude/skill_router_usage.json`) from every Skill call: the router log,
   `skill_usage.log` and a one-time, incremental backfill of Claude Code
   transcripts. Score = recency-weighted frequency (30-day half-life) × test
   outcomes after the skill loaded, plus optional pins/demotions in
   `~/.claude/skill_router_prefs.json` (`{"pin": [...], "demote": [...]}`). The
   ranker uses it only to break near-ties: at most ±8 % of a skill's score, so a
   clearly better match always wins.
2. **Skills you do not have.** A background SessionStart job keeps an offline
   catalog of uninstalled skills (antigravity, Anthropic marketplace, skills.sh),
   screened with risk heuristics. Only when no installed domain skill clears the
   routing bar does the card add at most two lines:

```
[skill-router] Consider installing `helm-charts` (online:antigravity): Create, manage, and deploy Helm charts… — <source URL>
[skill-router]   install (review the source first): <install command>
```

When you see one: mention it to the user with the source link; do not install
it yourself, and carry on with the best installed skill or none. Installing is
the user's decision, after they review the source.

## Find an external skill

When the user asks to find a skill or extend capabilities, use the integrated manual discovery command with short public search terms:

```sh
python3 ~/.claude/skills/skill-router/scripts/find_skills.py --query 'react performance' --out /tmp/skill-search-new --rank
```

Search queries go to skills.sh; `--rank` additionally sends the query and source descriptions to the configured JEV provider. Never pass private conversation history automatically. The command checks the installed index, inspects pinned public SKILL.md sources, and returns candidates with provenance, popularity metadata and structured inspection failures. JEV ranks at the unchanged **0.8** threshold and can abstain. Results require source review and cannot invoke or install a skill. Installation is a separate user-directed action. See `~/.claude/skills/skill-router/docs/find-skills.md` for bounds, options and partial-result handling. This command does not change prompt hooks or the current installed-skill routing policy.

## Maintenance

| Command | When |
|---|---|
| `~/.claude/skills/skill-router/scripts/doctor.py` | routing feels dead, or after a Claude Code upgrade |
| `~/.claude/skills/skill-router/scripts/build_index.py --enrich` | you installed or edited a skill |
| `~/.claude/skills/skill-router/scripts/index_match.py --all "<prompt>"` | a route looked wrong — see the ranking |
| `~/.claude/skills/skill-router/scripts/learn.py --show` | what has been learned |
| `~/.claude/skills/skill-router/scripts/check.sh` | after editing any routing logic |
| `~/.claude/skills/skill-router/scripts/preference.py --show` | which skills your usage ranks first |
| `~/.claude/skills/skill-router/scripts/external_discovery.py "<prompt>"` | what external skill would be suggested, and why |
| `~/.claude/skills/skill-router/scripts/skill_safety.py --dupes` | byte-identical skills installed under several names or agents |
| `~/.claude/skills/skill-router/scripts/listing_plan.py` | keep the skill listing inside Claude Code's budget |

Project routes, projects, gates: `SKILL.personal.md` (kept outside the plugin at `~/.claude/skill-router/SKILL.personal.md`, so updates never touch it). Full tables and protocols: `~/.claude/skills/skill-router/references/routing-tables.md`.
