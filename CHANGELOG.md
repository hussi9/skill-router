# Changelog

## v2.4.0 — 2026-11-28

### Eval suite and eval-driven fixes

- `scripts/eval/run_eval.py`: one command, markdown + JSON scorecard. Drives the real hook in a
  throwaway HOME over 139 labelled public prompts (labelled by an AI agent; not yet human-reviewed),
  with and without layer 1; measures routing and ranker top-1/top-3, silence on chat, external
  suggestion usefulness / false rate / precision, hook latency and listing characters. `--live`
  uses a read-only copy of your setup; `--mine N` adds transcript prompts. Runs in CI
  (`.github/workflows/eval.yml`) with gates.
- Public fixture, before → after: routing top-1 43.0 → 55.1 %, top-3 46.7 → 59.8 %, silent on
  installed-fit prompts 34.6 → 15.0 %, false "Consider installing" 12.1 → 3.7 %, suggestion
  precision 37.5 → 57.1 %, useful suggestions 56.2 → 50.0 % (one fewer), p95 latency 90 ms both.
- Path detection: everyday work verbs with an object (use, plan, summarize, transcribe, pick, …)
  and requests in a later clause count as work. A bare go-ahead is SKIP.
- External suggestions: installed skills compete with their enriched triggers; an outside skill
  needs the 2× margin whenever an installed skill has distinctive evidence.
- `listing_plan.py` counts the names of collapsed skills (it under-reported by ~6k chars) and
  keeps the plan within budget.
- `replay_test` drops `GIT_CONFIG_COUNT/KEY_n/VALUE_n` as a set (the tampered-.git test failed
  on machines that export them).
- Plugin icon; `lint.yml` no longer checks files and headings removed in v2.0.


### Claude Code plugin

- The session-start "Fits your recent work, not installed" line is now opt-in (`SKILL_ROUTER_SESSION_ONLINE=1`); it matched on generic words. Per-prompt external discovery replaces it. `doctor` finds `task_brief` in plugin hooks.
- The repo is now a Claude Code plugin and its own marketplace: `.claude-plugin/plugin.json`,
  `.claude-plugin/marketplace.json` (plugin `skill-router`, source `./`), the skill at
  `skills/skill-router/SKILL.md`, and every hook in `hooks/hooks.json` via `${CLAUDE_PLUGIN_ROOT}`.
  Install: `claude plugin marketplace add hussi9/skill-router && claude plugin install skill-router@skill-router`.
  `claude plugin validate .` passes.
- The root `SKILL.md` is generated for legacy symlink installs (`scripts/sync_skill_md.py`, checked by tests).
- `scripts/paths.py`: code is found from its own location; `SKILL.personal.md` resolves from
  `$SKILL_ROUTER_PERSONAL_FILE`, `~/.claude/skill-router/`, the copy beside the code, then the legacy
  path. State stays in `~/.claude/skill_router_*` (not the plugin cache, not `CLAUDE_PLUGIN_DATA`,
  which uninstall deletes).
- `install_hooks.py` refuses to add settings.json hooks while the plugin is enabled (`--remove` still
  works) and now recognises `task_brief.py`/`startup_maintenance.py` hooks as its own. `doctor.py`
  reads plugin hooks, and fails `hooks wired once (plugin)` when legacy copies remain.
- The router's own skill is excluded under its plugin name `skill-router:skill-router` too.
- `startup_maintenance.py` / `catalog_store.py` (change-aware catalog + index rebuild) brought in from
  the live install; two project-overlay tests skipped until `build_index.build(catalog=...)` lands.
- SessionStart now runs the heavy refresh chain once at startup, async, instead of on every
  resume/clear/compact; `build_catalog.py` is no longer run twice.

### Discovery, layer 1: your usage ranks your skills

- `scripts/preference.py`: usage store `~/.claude/skill_router_usage.json` from the router log,
  `skill_usage.log` and an incremental transcript backfill (Skill `tool_use` only), deduped, bare names
  mapped to installed plugin names. Score = recency-weighted frequency × outcome success; pins,
  demotions and boosts in `~/.claude/skill_router_prefs.json`.
- `index_match.rank` applies it as a bounded tie-break (±8 % max), so it reorders near-ties and the
  shortlist but never beats a clearly better match. Off with `SKILL_ROUTER_NO_PREFER=1`.

### Discovery, layer 2: skills you do not have

- `scripts/external_discovery.py`: offline BM25 index over uninstalled catalog entries, sharing df
  with installed skills; refreshed in the background (catalogs weekly, skills.sh now refreshed
  automatically). Suggests at most two skills, with source URL and install command, only for work
  prompts with no confident installed domain skill and only when the candidate clearly out-scores
  the best installed one; never repeats within a session; never installs. `SKILL_ROUTER_EXTERNAL=0`
  turns it off. Replaces the token-overlap path, which fired on discussion turns and repeated the same
  generic suggestions, and was suppressed exactly when a shortlist showed coverage was weakest.
- `scripts/skill_safety.py`: order-independent folder fingerprints, multi-agent skill roots and risk
  heuristics adapted from surenode-ai/skill-discovery (Apache-2.0; see `third_party/skill-discovery/`).
  Risky candidates are never suggested. `build_catalog.py` marks content-identical entries with
  `duplicate_of`.
- `scripts/listing_plan.py`: a `skillOverrides` plan that keeps the router and your most-used skills
  described and collapses the rest to `name-only`, to fit Claude Code's skill-listing budget.

## v2.3.0 — 2026-11-21

### Blind model replay test

- **`scripts/replay_test.py pick | run | rejudge`**: replays the owner's own past tasks on two setups,
  A = Sonnet + Opus advisor (the default) and B = Opus, in throwaway clones at the commit the
  session was on (`claude -p --restricted`: file tools only, no shell, web, MCP, hooks or saved
  session), verifies each model from the output, records cost from `modelUsage`, and judges each
  pair blind: run status, then offline tests under a seatbelt sandbox, then a pairwise judge in both
  label orders (only consistent verdicts count). Only prompts the owner typed, in a git repo, with no
  outside side effects (screened on prompt words and on the original turn's tools). See
  `docs/replay-test.md`.
- **Advice**: `usage_meter` reads `~/.claude/skill_router_replay.jsonl`; at 10 judged tasks per class,
  replay decides the advice (the cheaper setup if A is not worse in 80%, else Opus). Below that,
  advice is unchanged. New fields `replay`, `advice[cls].replay`, `advice[cls].source`; nothing removed.
- **Dashboard**: advice cards show replay progress, verdict counts and cost per task; a banner shows
  the replay totals. All existing panels and API fields unchanged.
- **Privacy**: result rows are whitelisted ids, classes, models, costs and verdicts; prompts, replies
  and diffs stay in a private 0700 folder; `hygiene.py --replay-dir` (in `check.sh`) blocks replayed
  prompts from commits.
- **Pilot** (6 tasks, re-run after a first run whose edits were all refused): Opus better 4,
  uncertain 2, Sonnet better or tie 0; A cost $2.56 vs B $4.92. A made no advisor calls; the
  Haiku judge was inconsistent on 2 pairs. No advice changed.

## v2.2.0 — 2026-11-21

### Usage meter and model advice

- **`cli.py usage [--days N] [--json]`** (`scripts/usage_meter.py`): reads Claude Code transcripts and
  prices every assistant message at published API rates (API-equivalent dollars, a weight, not a bill).
  Reports cost by model, advisor share, cost and ok rate per task class (Jev work tier or router path),
  and sub-agent cost by agent type. Messages are counted once per `message.id`; advisor iterations are
  priced at the advisor's model.
- **Model advice**: per class, the cheapest model whose ok rate is within 5 points of the best, with at
  least 30 turns per compared model; otherwise none. Only interactive owner prompts count; broad classes
  never get advice. `learn.py` stores the 30-day summary under `models` (`SKILL_ROUTER_NO_METER=1` skips).
- **Measured** (owner history, 2026-11-21): 7 days = 2,896 turns, about $3,611 API-equivalent (main $2,653,
  sub-agents $959, automated SDK runs $882). No task class had enough comparable evidence for advice yet.
  See `docs/usage-meter.md`.
- Advisory only: no model is changed. 22 new tests.
- **Live dashboard `usage · models` view** (header switch or `/#usage`): 1/7/30-day toggle, cost by model,
  main / sub-agent / automated / advisor split, plan-limit chip from the status line snapshot, expandable
  task-class rows with per-model n / ok rate / $ per turn, advice cards with progress toward the evidence bar,
  a daily chart and the costliest sessions and sub-agents. `GET /api/usage?days=1|7|30` computes in a
  background thread with a 10-minute cache and never holds up `/api/state`. All existing panels and
  `/api/state` fields are unchanged. 16 more tests.

## v2.1.0 (public) — 2026-11-02

### Wave 3: MCP server

- **`mcp/server.py`**: a stdlib stdio MCP server with read-only tools `route`, `find_skill`, `audit_skills`
  and `listing`. It runs the router outside hook mode and uses Jev only when a key is available. See `mcp/README.md`.

### Wave 4: per-project skill visibility

- **`visibility plan|apply|undo`**: a per-project plan that sets unused user skills `name-only` through
  `skillOverrides` so the project's used skills keep their descriptions. Dry run by default; `apply`
  writes only the project's `settings.local.json` with a backup and `undo`. Plugin changes and the
  budget fraction are suggestions only.
- **Measured**: the 80% bar was not met (names count: 0 of 3 projects; names free: 1 of 3 passes the gate,
  needing 93 overrides; a second needs 217 and fails it; sub-agent usage included), so it ships as a dry-run planner. See `docs/visibility.md`.
- **Doctor line**: an advisory `skill visibility` line read from the cache `plan` writes; it never
  scans transcripts and never fails.

### Wave 2: skill doctor

- **`skill audit`** (`python3 scripts/cli.py audit [--format text|md|html] [--out FILE] [--no-jev]`): listing
  tokens, unused skills, shown-but-never-loaded, overlaps (keyword, or Jev when a key is set), name-match flags
  and a 0-100 score. Read-only; it recommends and never changes a skill. See `docs/skill-audit.md`.
- **Doctor line**: `scripts/doctor.py` prints one advisory `skill audit` line (keyless, never a failure).

### Wave 1.x: follow-ups

- **Hygiene gate**: `scripts/hygiene.py` runs as a `check.sh` step and scans tracked files against a
  git-ignored pattern file for personal identifiers and real prompts.
- **Doctor live-install drift**: doctor compares the scripts the installed hooks run (and the modules they
  import) with the repo and prints a non-destructive rsync preview and apply line (no `--delete`).
- **Doctor gate mode** (`--gate` or `SKILL_ROUTER_DOCTOR_GATE=1`): machine-state checks (live drift, pinned
  sub-agents, agent registration) print `[warn]` and do not fail; `check.sh` Health uses it. Plain
  `doctor.py` still fails on them.
- **Opt-in payload shape capture**: records the keys and value types of hook payloads, never the values.
- **Bash hook shell pre-filter**: non-test commands skip the Python path, 74.1 to 5.3 ms per command.
- **Holdout and quiet window**: the holdout keeps warning lines, and the quiet window ages on suppressed
  repeats.

### Jev top three / keyless layers

- **Jev's top three below the bar** (`Choice.ranked`, `router.jev_shortlist_line`): Jev already returns a
  probability for every skill; when its best pick is under 0.8 the router names its three most likely skills for
  Claude to choose. In-sample with the work gate, the right skill reaches Claude on 10/27 hard tasks (was 2) and
  38/74 everyday ones (was 11); 0 of 6 chat controls got a line. Lines stay within 200 characters (~185 typical).
  On by default; `SKILL_ROUTER_JEV_SHORTLIST=0` turns it off. Jev cache version 3.
- **Keyless:** typo correction (on), a keyword + local-semantic shortlist (off by default, below the bar), and a
  `rank_skills` op on the embedding daemon. Full numbers: `docs/no-key-routing.md`.
- **Work gate**: extra lines appear only on work turns (`index_match.work_signal`); 0 of 6 chat controls got one
  in the eval.

### Wave 1: outcomes and measurement

Self-measurement; not yet released.

- **Outcomes log** (`scripts/outcomes.py`): records which skills were shown, loaded, followed by green or red tests
  or corrected. Names and hashes only. See `docs/outcomes.md`.
- **Holdout**: `SKILL_ROUTER_HOLDOUT` (default 10 %) silences the router on a deterministic slice of turns so lift
  can be measured. Turns without a prompt id are never held out.
- **Distillation dataset** (`scripts/jev_dataset.py`): Jev decisions kept as training rows
  (`SKILL_ROUTER_FEATURES_FILE`) for a local chooser.
- **`skill-router stats`** (`python3 scripts/cli.py stats [--days N]`): follow rate by mode, holdout lift with n
  (a turn is known with any test result or a correction), tokens injected per shown line.
- **Stop-hook skip-line fix.**

## v2.0.3 (public) — 2026-11-02

- Identifier checks use `fullmatch` (a trailing newline no longer passes `$`).
- skills.sh entries are validated because of the **file** they came from, not their self-declared `source`.

## v2.0.2 (public) — 2026-11-02

- **Registry data is untrusted**: skills.sh `owner/repo` and skill ids must match a plain-identifier pattern or the
  row is dropped; the install command is built with `shlex.quote`; descriptions are flattened to one bounded line
  with control and invisible characters removed. The router re-validates every skills.sh entry on load and rebuilds
  the command itself, so a tampered cache file cannot put text of its choosing on the card.

## v2.0.1 (public) — 2026-11-02

- **skills.sh cache fails closed**: if the audits page cannot be read, the build writes nothing and the previous
  screened cache stays (before, every skill became `unaudited` and a flagged one could slip back in).
- `SKILL_ROUTER_REQUIRE_CLEAN=1` suggests only skills an audit partner explicitly passed.

## v2.0.0 (public) — 2026-11-01

First public release of the line developed internally as v4.x. Version numbers here are the public ones.

- **Jev documented end to end** (`docs/jev.md`): what it decides, the 0.8 gate, tier → sub-agent model,
  fallback chain, cost/latency, exactly what leaves the machine, every knob.
- **Portable**: no machine-specific paths. `settings-hooks.json` uses `$HOME`; the memory index is derived from
  the home directory (`SKILL_ROUTER_MEMORY_INDEX` overrides); card text no longer names a path.
- **Clean checkout passes the gate**: the test that audits your live `~/.claude/agents` is opt-in
  (`SKILL_ROUTER_CHECK_LIVE=1`).
- **Privacy**: benchmark inputs that contain real prompts are git-ignored and kept local; published evidence
  carries hashes only.
- **skills.sh suggestions** (`scripts/skills_sh_catalog.py`, `docs/skills-sh.md`): opt-in cache of the all-time,
  trending and hot leaderboards plus security audits, used only when nothing installed fits. Flagged skills dropped,
  popularity breaks ties but never beats a better match, categories by keyword with optional Jev refinement
  (`--refine`), per-category top list in `docs/skills-sh-top.md`. Public HTML pages only (not `/api/`, which
  robots.txt disallows), polite and bounded.
- Internal history below is unchanged (v4.2 and earlier).

## v4.2 — 2026-09-22

- **Work tier → model** (`jev_choose.py` question `tier`): the same Jev call now says whether the
  work is `light` / `standard` / `heavy`. Same 0.8 gate. `Choice.model` maps it to `haiku` /
  `sonnet` / `inherit`; heavy and unsure both inherit — a wrong downgrade is invisible, a wrong
  inherit only costs money.
- **Sub-agent model is set at dispatch** (`task_brief.py`, PreToolUse `Task|Agent`,
  `updatedInput.model`): `jev_choose.tier_only()` judges the sub-agent's own prompt in one small
  cached call (~200 input tokens). Explicit `model=` in the call, `[no-router]` in the prompt, or
  `SKILL_ROUTER_SUBAGENT_MODEL=0` leave it alone. Decisions logged as `subagent-model`. The
  installed hook command now carries `SKILL_ROUTER_HOOK_MODE=1` so tests stay offline.
- **Quota feed** (`statusline.sh` → `~/.claude/skill_router_cache/quota.json` → `quota.py`):
  the status line is the only thing Claude Code tells the model id and the Pro/Max rate-limit
  windows; it now writes them on every redraw. Stale after 15 min.
- **Kimi offload** (`kimi_offload.sh`): a second `claude -p` on Moonshot (K2.7-code for light,
  K3 1M otherwise), router hooks off inside it, no MCP servers, key from env → cached env.json →
  Doppler `MOONSHOT_API_KEY`. The card points at it only when a window is ≥ 80 % used
  (`SKILL_ROUTER_QUOTA_HIGH`) and the work is light/standard, at most once per band per half
  hour per session; `SKILL_ROUTER_KIMI=always|off` overrides. Heavy work never leaves the
  session model. Offloads logged as `kimi-offload`. In the critical band (≥ 95 %) the nudge bar
  drops to 0.5 — measured: that band on user prompts is small commits/pushes, exactly what Kimi
  should absorb when the subscription is nearly gone.
- **Measured** (`docs/jev-eval-2026-09-22/`): on 93 real sub-agent dispatches Jev called 11 light
  (≥ 0.8, every one a read-only inventory → haiku is right), 3 standard (plan tasks Claude had
  itself put on sonnet/haiku), 43 heavy (reviews, audits); it agrees with the direction of all 38
  explicit `model=` choices Claude made. On 150 real user prompts light/standard ≥ 0.8 is 2 % —
  the card line is rare by design. Median 327 ms / 467 ms.
- **Card lines**: `Work: <tier> (jev x.xx) → sub-agents dispatch on <model>` only when the tier
  moves the model; the quota line also prints on a turn that earned no card, when the turn is
  work (not QUESTION). Session route JSON and `chain-start` log carry `work` / `model`.
- `SKILL_ROUTER_OFF=1` stands every hook down (router, iron rule, task brief, sub-agent brief,
  session brief, skill invoked). `SKILL_ROUTER_CACHE_DIR` relocates the Jev cache for tests.
- `refresh_env.py` also caches `MOONSHOT_API_KEY`.

## v4.1 — 2026-09-21

- **Jev chooses over the whole index** (`jev_choose.py`): one TypeSafe System One call, two Choice
  questions (domain, process) + path, no lexical pre-filter. On 63 real prompt→skill pairs:
  39/63 right (lexical → Gemini top-8 was 10/66), and routes at ≥ 0.8 were right 32 of 34.
  Median 416 ms, max 771 ms, ~12.3k input tokens (~$0.0005) per uncached prompt.
- **Confidence-gated card**: ≥ 0.8 route, below that silent. The 0.5–0.8 `Possible fit:` line is
  built but off by default (`SKILL_ROUTER_JEV_SUGGEST=1`): right 6 of 18, and it would print on
  35 % of turns that needed no skill. Option keys (`d0…`, `p0…`) map back to index names; unknown
  keys are dropped.
- **Token discipline**, each measured on 150 real turns that needed no skill:
  when Jev answers the regex table no longer adds a process leg (cards 34 % → 15 % of such turns);
  a skill already loaded this session is never carded again (`skill_invoked.py` records loads per
  session); the router never routes to its own skill (it was the #1 load, 46 of 215); advisory
  lines are dropped when a card would pass 1,000 chars; harness "(Re-invocation of /…" turns are skipped.
- **Previous assistant turn in state** for prompts ≤ 15 words only — measured: helps short
  follow-ups ("yes" → the skill just offered), hurts long prompts.
- Slash commands, harness builtins and agents are never offered to Jev (measured, see docs).
- Index larger than one Choice (255) is split across questions, not truncated.
- **Disabled plugins are no longer indexed or treated as installed** (`build_catalog.disabled_plugins`,
  used by the catalog and by the router's own skill/agent validity check): 46 `vercel:*` entries
  could be chosen but never loaded. A route naming an archived or disabled agent keeps its skill
  and runs in-session instead of failing doctor (`integration-specialist`, archived 09-14).
- Falls back to lexical + Gemini on any failure; a wall-clock timeout (1.2 s — Jev latency is
  bimodal, ~0.3 s or ~3 s) falls back to lexical only, never to a second model call. Hook turns only, so
  tests, calibration and doctor stay offline. `SKILL_ROUTER_JEV=0` turns it off, `=1` opts a probe in.
- `refresh_env.py` caches `TYPESAFE_API_KEY`; a missing secret no longer costs the other keys.
  Doctor reports the Jev stage.
- Eval scripts and results: `docs/jev-eval-2026-09-21/`.

## v4.0 — 2026-09-07

- **Enriched skill index** (`build_index.py`, `index_match.py`): every invokable skill indexed by
  "use when" triggers, keywords and project aliases; small-model enrichment cached per skill version.
  Domain skills now lead the chain; the v3 table supplies the process leg.
- **Small-model tie-break** (`llm_classify.py`): Anthropic Haiku → Gemini Flash-Lite, cached, ~1 s,
  only on low confidence. `claude -p` measured at 3.5 min inside a hook and rejected.
- **Route card**: gates and memory file per project; `projects:` block in SKILL.personal.md.
- **Tiered enforcement**: hard on BROKEN and gated project routes; soft elsewhere (Stop asks once,
  logs `soft-skip`).
- **Sub-agent hand-off**: `task_brief.py` (PreToolUse Task|Agent, `updatedInput`) and the parent
  route in every SubagentStart brief.
- Learner: `soft_skips`, `unused_90d`. Doctor: index, model stage, hand-off hook.
- Precision: evidence gate (no generic-word primaries), name-miss dock, project conflict demotion,
  statement-vs-request detection. Calibration: 99.1 % path, 100 % skill (was 95.4 % / 64.2 %).
- SKILL.md 2,388 → ~450 words; full tables moved to `references/routing-tables.md`.
- Repairs: routes to archived skills removed; over-broad triggers (`testflight`, `briefing`) narrowed;
  `agent_skills.json` pruned and repaired.


All notable changes to skill-router. Newest first.

## Unreleased

### Added
- **Self-improvement loop** — `scripts/weekly-analysis.sh` orchestrates all three analysis scripts in one command (`learn-from-history.py` → `audit-dispatch.py` → `learn-chains.py`). Run manually or automate via the included launchd/crontab template. Appends a timestamped digest to `~/.claude/skill_router_weekly.log`.
- **`setup/launchd-weekly.plist`** — macOS launchd template. Substitute `{{SKILL_ROUTER_PATH}}` and `{{HOME}}` with one `sed` command, copy to `~/Library/LaunchAgents/`, load with `launchctl`. Fires every Monday at 9am. Equivalent Linux crontab line documented in `docs/self-improvement.md`.
- **`docs/self-improvement.md`** — complete guide to the feedback loop: what each script measures, what to do when numbers are bad, how named chain auto-promotion works, full macOS + Linux setup instructions, and a 7-question FAQ covering "no log entries", "chain not firing", log file locations, and safe run frequency.
- **`learn-chains.py --apply` clarified** — the `--apply` flag appends proposals with placeholder `when:` keywords to `SKILL.personal.md`. The doc now explicitly states you must edit the `when:` values before they fire — the script fills in steps and models automatically but can't know your phrasing.

### Fixed
- **Ghost-skill deadlock** — routing table entries that referenced non-existent skills (`system-design`, `typescript-expert`, `mobile-developer`, etc.) caused a permanent iron-rule deadlock: the hook blocked all edits until the skill ran, but `Skill()` failed because the skill doesn't exist. Fixed by replacing every ghost entry with the nearest installed skill, and adding belt-and-suspenders: the `PreToolUse` hook now auto-clears state if `remaining[0]` resolves to a ghost, so no deadlock survives even if one slips through.
- **Parallel-chain `Stop` hook deadlock** — multi-domain BUILD chains wrote all steps (including parallel agent-dispatched ones) to `remaining`. Since agent-dispatched steps never call `Skill()` in the parent session, the `Stop` hook blocked turn end forever. Fixed: `remaining` now only tracks in-session Skill() calls; parallel fan-out steps are in `all` but not `remaining`.
- **Framework compliance errors routed as BUILD** — prompts like "Suspense violations" or "static generation failed" were classified BUILD (new feature) instead of BROKEN (fix needed). Added `violations`, `failed`, and `suspense`/`static-render` patterns to `BROKEN_RE` so they route to `superpowers:systematic-debugging`.
- **`feature-dev:feature-dev` flagged as ghost skill** — the `feature-dev` plugin uses a `commands/` layout instead of `skills/`, so the catalog scanner missed it. Extended `_skill_catalog()` to also scan `plugins/cache/.../commands/*.md`.

### Added
- **Strict `[skill-router]` announcement format** — `SKILL.md` now mandates a verbatim template: every line is `[skill-router]`-prefixed, includes `Models:` / `Thinking:` summaries, and ends with per-step `▶` markers (`in-session`, `via Agent`, `parallel via Agent`). The format is greppable from the transcript; the audit script reads structured `chain-step` JSONL events (the `▶` lines are human-readable proof, not the script's source).
- **Format docs propagated** to `references/multi-domain-chaining.md`, `references/named-chains.md`, `references/dispatch-protocol.md`, and `docs/how-it-works.md`. Single source of truth lives in `SKILL.md` → "ANNOUNCEMENT FORMAT".
- **Line count update** — `SKILL.md` grew from 218 → 266 lines (+22%) to absorb the verbatim format templates. README, `docs/README.md`, and `docs/how-it-works.md` updated to `~265` to keep the claim honest.
- **`scripts/learn-chains.py`** — addresses the "named-chain-as-corpus" gap. Reads `~/.claude/skill_router_log.jsonl`, finds chains the router has re-derived 3+ times, proposes named-chain entries you can paste (or `--apply`) into `SKILL.personal.md`. The first concrete step toward learned routing.
- **`scripts/audit-dispatch.py`** — addresses the "Dispatch Protocol is instruction not enforcement" gap. Scores recent chains: of every chain that was announced, how many had complete per-step dispatch logged? Compliance score with verdict (healthy / partial / broken).
- **`references/dispatch-protocol.md`** — full event schema + skip-pattern catalog. Detail moved out of SKILL.md.

### Changed
- **SKILL.md trimmed 298 → 218 lines** (-27%). Detail-heavy DISPATCH PROTOCOL, NAMED CHAIN LOOKUP, CATALOG CHECK, THINKING DEPTH sections are now ~10-line summaries that reference the deeper protocol docs in `references/`. Easier for the router itself to follow consistently.

### Added (earlier in this release)
- **README user-friendliness pass:**
  - Stronger one-line benefit at the top (vs feature-first opening)
  - Statusline preview in README so people see the visible value before installing
  - Common Questions section answering 7 first-timer questions (load failures, disable, claude.ai support, custom skills, logging)
  - Project section linking CHANGELOG + CONTRIBUTING + LICENSE
  - Inlined `intellectronica/agent-skills` into the "Works with" table
- **Doc breadcrumbs** — every `docs/*.md` now has a top-line back-to-README link plus sibling navigation
- **`docs/how-it-works.md` TL;DR** — one-sentence summary of the 4-step pipeline at the top
- **CONTRIBUTING.md** with file-map, what-we-want / what-we-don't-want, PR checklist
- **GitHub Actions lint workflow** (`.github/workflows/lint.yml`) — validates SKILL.md frontmatter, statusline runs cleanly, no planning docs at root, known-skill-repos has canonical entries, CHANGELOG has Unreleased section, Claude + Codex flavors have parity on core sections
- **Codex flavor lane table** now includes default Reasoning + Thinking columns matching Claude flavor
- **Statusline `✦saved` badge** when an active chain came from a saved-chain match
- **Thinking-depth column** in routing tables: `none / think / think-hard / ultrathink`. Router pre-pends the keyword to dispatch prompts for steps that need extended thinking.
- **`references/thinking-depth.md`** — full rules + community-skill alternatives (intellectronica/agent-skills `ultrathink`, etc).
- **`intellectronica/agent-skills`** + **`wasabeef/claude-code-cookbook`** added to `references/known-skill-repos.md` so catalog check can find their `ultrathink` and `think-hard` skills.
- **Statusline `🧠 ultra/hard/think`** indicator when an extended-thinking step is in flight.
- **Per-step model + thinking resolution** for saved chains documented in `references/named-chains.md` (lookup-from-routing-table behavior, `chain.model` global override, `steps[].model` per-step override).
- **`AGENTS.md` named-chains support** in the Codex flavor — synced with Claude flavor's named-chain semantics.
- **Codex DISPATCH PROTOCOL** — Codex flavor now also supports per-step model enforcement.

### Fixed
- **Statusline `extra` field mismatch** — removed dead `\textra` parsing on `skill_usage.log` (no hook ever wrote that field). Catalog-upgrade ✓ marker now sourced from `skill_router_log.jsonl` instead.
- **f-string escaping bug** in statusline Python that broke router segments when invoked via bash double-quoted heredoc.
- **`settings-hooks.json` documentation** — hook now has comments explaining which log file is written by the hook vs by the router itself.

## v1.1 (2026-04-28) — `b8d5d93`

### Added
- **DISPATCH PROTOCOL** in `SKILL.md`: chain steps that need a different model than the parent session are now launched via the `Agent` tool with `model:` set explicitly. The Model column is now enforced, not advisory.
- **`~/.claude/skill_router_log.jsonl`** — router writes structured events (chain-start, chain-step, chain-end) for the statusline to consume.
- **Statusline router segments** — `🔀 router` (active in last 30s), `🔀 R<N>` (session count), `▶ <chain> <step>/<of>` (live chain progress).

## v1.0 (2026-04-28) — `9740052`

### Added
- **Doc rewire** matching canonical OSS pattern (`anthropics/skills`-style): tight README, `docs/` for deep content, `references/` for runtime-loaded protocol docs only.
- **`docs/how-it-works.md`** — single end-to-end design + value doc replaces the sprawling earlier ARCHITECTURE.md.
- **`docs/customizing.md`** — overrides + named chains.
- **`docs/proof.md`** — verbatim chain announcements from real sessions.
- **README dropped from 335 → 63 lines.** Total doc surface 1306 → 629 lines, no overlap.

### Removed
- 5 internal planning docs at the repo root (CODEX_ADAPTATION_PLAN, IMPLEMENTATION_PLAN, PRODUCT_POSITIONING, ROUTING_CONTRACT, skill-router-core, the old ARCHITECTURE.md) → moved to `.archive/`.

## Earlier

- **`4486098`** — Real-session proof PNGs added to `assets/proof/`.
- **`4e1ab72`** — Repo renamed `skills-master` → `skill-router`. Named chains feature shipped (saved sequences in `SKILL.personal.md` win over computed). New references docs (catalog-check, multi-domain-chaining, named-chains, known-skill-repos).
- **`e43ee39`** — Go-live hardening, audit blockers fixed.
- **`90cc25a`** — Repo cleanup, archived internals.
- **`fb923dd`** — Initial release.

## v3 — routing that is actually connected (2026-09-05)

The router had been inert for months. Everything around it looked healthy: unit
tests green, docs accurate, calibration claiming 100%. Two independent faults,
either of which alone produces total silence.

### Fixed — why nothing was routing

- **Hooks were absent from `settings.json`.** The engine had no caller. They
  survived only in a `.bak` from June. `scripts/install_hooks.py` now installs
  them by merging beside other tools' hooks (Sentigent, gstack, the formatter)
  rather than replacing arrays, and is idempotent.
- **Demotions never expired.** Two reasoned overrides ever removed a skill from
  routing permanently. `systematic-debugging`, `writing-plans`, `brainstorming`,
  `requesting-code-review` and `frontend-design` had all been silently killed —
  the entire BROKEN path and most of BUILD. Tallies are now timestamped and
  expire after `DEFER_TTL_DAYS`; untimestamped legacy entries are ignored.
- **`test-runner` was announced as a skill.** It is a sub-agent. `Skill(skill=
  "test-runner")` fails, and the IRON RULE then blocks every edit waiting for a
  call that cannot succeed. Sub-agents are no longer in the skill catalog;
  `valid_agent()` checks them separately.
- **The `PostToolUse` chain read stdin four times.** Four shell hooks on the
  same matcher each began with `cat`; only the first saw the payload, so a
  successful invoke never cleared a demotion. One process now does all four
  jobs.
- **The test suite read live user state**, so a demotion recorded during real
  work changed what the tests asserted. Hermetic now — which is how a green
  suite coexisted with a dead router.

### Changed — efficiency

- **Model column is `inherit`.** It used to name `sonnet`/`opus`, written when
  the parent was always Sonnet. On a Fable or Opus session the dispatch
  protocol read that as "fan out to a sub-agent" and shipped every routed step
  to a weaker model. Depth now comes from `thinking`, which composes with any
  model.
- **The IRON RULE block is 4 lines, down from 9.** It is injected on every
  routed turn, so each line is a permanent context tax.

### Added — using all 395 skills instead of 20

- **`build_catalog.py`** inventories every invokable skill: user, project,
  plugin (newest version only), slash-commands, and the 17 built-ins that live
  nowhere on disk and so could never be routed to. Descriptions are synthesized
  for files without frontmatter. Rebuilds every `SessionStart`.
- **`catalog_match.py`** ranks the catalog lexically per prompt and appends one
  advisory `Specialist available:` line. Pure stdlib, ~5ms, no daemon — the
  embedder it replaces had been dead for months, taking the semantic layer with
  it. Three gates keep it silent when unsure.
- **Project routes** in `SKILL.personal.md`, parsed and enforced. Generic triage
  cannot tell "ship the next one" (a YouTube short) from "submit the build"
  (Scrollbook); a name that means exactly one project can.
- **Sub-agent routing.** A `SubagentStart` hook briefs every dispatched agent on
  the skills that fit its job, from `agent_skills.json` or derived from the
  agent's own description. Verified live: a dispatched agent quoted the brief
  back. The documented `skills:` frontmatter preload was tested and did not
  work on 2.1.263.
- **IRON RULE stands down inside sub-agents.** The parent's pending skill
  belongs to the parent's turn; enforcing it inside an agent blocked every edit
  with no way to satisfy it.
- **`doctor.py`** — six checks, end to end. This outage would have shown as one
  failing line.
- **`check.sh`** — the whole gate locally, no metered CI.

### Accuracy

| | before | after |
|---|---|---|
| Path accuracy (109 prompts) | 67.0% | 100% |
| Skill accuracy | 43.3% | 100% |
| Unit + hook tests | 16 failing | 104 passing |

## v3.1 — it learns, and the learning lives outside the repo (2026-09-07)

Routing was generic: it knew what kind of work a prompt was and which
installed skill was about that domain, and nothing about how this user
actually works. Everything personal now accumulates in
`~/.claude/skill_router_learned.json`, regenerated at every session start by
`scripts/learn.py`, never committed, never hand-edited. The earlier path that
appended learned chains into `SKILL.personal.md` is retired.

### Added

- **Structured signals.** The router logs a `prompt` event (keywords only,
  never text) with `session_id` + `prompt_id`; the Skill hook logs an `invoke`
  event with the same ids. The join says "these words led to that skill",
  which is the one thing the router could never learn from its own
  announcements.
- **Triggers** — keyword → skill, advisory, consulted only when the table and
  the matcher are both silent. Support ≥ 3, precision ≥ 0.6.
- **Handovers** — what you run after what, within a session. Delivered as a
  `PostToolUse` nudge after a Skill call. Verified to reach the model on this
  Claude Code version by injecting a token and having the model quote it
  back. Fires only for habits ≥ 50% with n ≥ 3.
- **Chains** — recurring 3–4 step flows, shown at announcement time as "your
  usual flow from here".
- **Discovery, installed** — the catalog is diffed against the last run; a new
  skill is announced at the next session start, once.
- **Discovery, online** — the four known catalogs (now 2,400 entries) are
  refetched weekly in the background and ranked against the user's own recent
  prompt keywords. Nothing is suggested until 20 prompts of signal exist.
- **Session brief** — a foreground `SessionStart` hook prints at most three
  lines about what changed. Silent otherwise; runs on startup/resume only.
- `learn.py --compact` drops the dead embedder's neighbour dumps: 4.0 MB →
  248 KB, 2,474 events that informed nothing.
- `doctor.py` check 8: the overlay is being regenerated.

### Fixed

- **The router was being taught by its own test suite.** Every test run,
  doctor smoke prompt and manual probe wrote a chain-start event no Skill
  call would follow; the learner read those as announcements the user
  ignored and drove systematic-debugging's follow rate to zero. Logging is
  hook-mode only now, and the learner ignores unstamped announcements from
  the structured era.
- Sub-agent briefs filter hand-set pairings against what is installed, so an
  archived skill is never named to an agent that cannot ask what happened.
- A missing integration specialist (`connect-apps` archived) degrades to the
  generic plan step instead of silencing the whole prompt.
- Online suggestions dedupe by bare name, so `superpowers:*` is not offered
  back as an install; packaging words are excluded from the interest profile.
- Tests are hermetic against the overlay. One expected an embedder rescue
  that the user's real follow rates now refuse.
