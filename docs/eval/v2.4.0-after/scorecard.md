# skill-router eval — v2.4.0 after eval-driven fixes

- commit `58c02d8` · mode **fixture** · 2026-11-28 10:08 PST
- cases: 139 ({'installed': 107, 'none': 16, 'external': 16}) · labels: grok-bot-2026-11-28
- deterministic hook path: Jev/LLM off, embedder off, holdout off, offline

| metric | layer 1 on | layer 1 off |
|---|---|---|
| routing top-1 (what the hook shows) | 55.1% | 54.2% |
| routing top-3 | 59.8% | 58.9% |
| ranker top-1 (index_match alone) | 58.9% | 57.9% |
| ranker top-3 | 81.3% | 81.3% |
| silent on installed-fit prompts (miss) | 15.0% | 15.0% |

| external suggestions | value |
|---|---|
| useful when nothing installed fits (n=16) | 50.0% |
| false suggestion when an installed skill fits | 3.7% |
| false suggestion on chat/questions | 0.0% |
| precision (useful / all prompts with a suggestion, n=14) | 57.1% |
| silent on chat/questions (no card, no list) | 100.0% |

**"Maybe relevant" lines**: 0 shown · precision – (line names a labelled skill) · 0 on chat/questions

**Hook latency** (n=139, subprocess wall clock incl. Python start-up): p50 82 ms · p95 90 ms · max 106 ms

**Skill listing** (1% of a 1M-token context = 40,000 chars): 63,516 chars now → 39,996 after listing_plan (148 of 219 user skills name-only)

False / off-target suggestions:
- `in-008` 'typescript throws 40 generic constraint errors after upgrading to 5.6' → fp-errors
- `in-034` 'build a voice agent that answers phone calls' → agentphone, placecall
- `in-044` 'review the architecture of this service for scaling problems' → telegram-bot-builder, monopoly
- `in-050` 'plan the migration from REST to GraphQL before we write code' → api-integration-architect
- `ex-002` 'write terraform modules for an EKS cluster with managed node groups' → azure-validate, azure-aks
- `ex-013` 'set up dbt models and tests for our snowflake warehouse' → altimate-code, sql-sentinel

Routing misses (layer 1 on), first 25:
- `in-004` 'postgres query on the orders table takes 9 seconds, make it fast' → shown nothing; expected one of ['postgresql-optimization']
- `in-006` 'lighthouse says LCP is 6s on the landing page, speed it up' → shown ['copywriting']; expected one of ['web-performance-optimization']
- `in-007` 'the bundle is 4MB and first load is slow, cut it down' → shown ['superpowers:systematic-debugging']; expected one of ['web-performance-optimization', 'react-best-practices']
- `in-010` 'playwright e2e test for login is flaky on CI, stabilize it' → shown ['browser-automation']; expected one of ['playwright-skill', 'playwright', 'systematic-debugging', 'debugger']
- `in-013` 'make the settings screen look less generic, it looks like every AI app' → shown ['better-layout', 'superpowers:writing-plans']; expected one of ['design-taste-frontend', 'impeccable', 'frontend-design', 'minimalist-ui']
- `in-016` 'the color palette is muddy, pick better colors with proper contrast' → shown nothing; expected one of ['better-colors', 'theme-factory']
- `in-017` 'fix the typography scale and font pairing on the blog' → shown ['ui-ux-pro-max']; expected one of ['better-typography', 'frontend-design']
- `in-020` 'build a 3d product viewer with three.js on the homepage' → shown ['copywriting', 'superpowers:writing-plans']; expected one of ['3d-web-experience', '3dviz-pro-max']
- `in-024` 'build a native expo screen with a tab bar and stack navigation' → shown ['hig-components-layout', 'superpowers:writing-plans']; expected one of ['building-native-ui', 'frontend-mobile-development-component-scaffold', 'mobile-design']
- `in-028` 'add stripe billing portal so users can cancel their plan' → shown ['churn-prevention', 'superpowers:writing-plans']; expected one of ['stripe-integration']
- `in-030` 'write a cloudflare worker that proxies and caches our API' → shown ['superpowers:writing-plans']; expected one of ['cloudflare-workers-expert']
- `in-031` 'call the gemini API with structured output from our node backend' → shown ['native-data-fetching']; expected one of ['gemini-api-integration']
- `in-034` 'build a voice agent that answers phone calls' → shown ['mobile-design', 'superpowers:writing-plans']; expected one of ['voice-ai-development']
- `in-037` 'design a multi-cloud architecture across aws and gcp for failover' → shown ['superpowers:systematic-debugging']; expected one of ['multi-cloud-architecture', 'cloud-architect']
- `in-044` 'review the architecture of this service for scaling problems' → shown nothing; expected one of ['architect-review', 'architecture', 'improve-codebase-architecture']
- `in-045` 'set up a git worktree so I can work on two branches at once' → shown ['superpowers:writing-plans']; expected one of ['using-git-worktrees']
- `in-046` 'create a feature branch and a draft PR for the auth work' → shown nothing; expected one of ['create-branch', 'github', 'finishing-a-development-branch']
- `in-047` 'write a good commit message for these staged changes' → shown ['superpowers:writing-plans']; expected one of ['commit']
- `in-051` 'execute the plan in docs/plan.md step by step' → shown ['writing-plans']; expected one of ['executing-plans', 'subagent-driven-development']
- `in-052` 'brainstorm features for a habit tracking app' → shown nothing; expected one of ['brainstorming', 'multi-agent-brainstorming', 'product-inventor']
- `in-053` 'write tests first for the new discount calculator' → shown ['superpowers:writing-plans']; expected one of ['test-driven-development']
- `in-056` 'simplify this 600 line service, it is hard to read' → shown nothing; expected one of ['code-simplifier', 'simplify', 'improve-codebase-architecture']
- `in-059` 'wrap up this branch: tests, merge or PR, cleanup' → shown nothing; expected one of ['finishing-a-development-branch']
- `in-062` 'interview me hard about this product idea before I build it' → shown nothing; expected one of ['grill-me', 'grilling']
- `in-063` 'find a skill that can help with excel pivot tables' → shown ['google-analytics-automation']; expected one of ['find-skills']

## Before → after

| metric | before | after |
|---|---|---|
| routing_pref_on.top1 | 43.0 | 55.1 |
| routing_pref_on.top3 | 46.7 | 59.8 |
| routing_pref_off.top1 | 42.1 | 54.2 |
| routing_pref_off.top3 | 45.8 | 58.9 |
| ranker_pref_on.top1 | 58.9 | 58.9 |
| ranker_pref_on.top3 | 81.3 | 81.3 |
| ranker_pref_off.top1 | 57.9 | 57.9 |
| ranker_pref_off.top3 | 81.3 | 81.3 |
| external.useful | 56.2 | 50.0 |
| external.false_when_installed_fits | 12.1 | 3.7 |
| external.false_on_chat | 0.0 | 0.0 |
| external.precision | 37.5 | 57.1 |
| silent_on_chat | 93.8 | 100.0 |
| shortlist.lines | 0 | 0 |
| shortlist.precision | None | None |
| latency.p50 | 90 | 82 |
| latency.p95 | 96 | 90 |
| listing.after | 39982 | 39996 |
