# skill-router eval — v2.4.0 before eval-driven fixes

- commit `916c3d5` · mode **fixture** · 2026-11-28 10:07 PST
- cases: 139 ({'installed': 107, 'none': 16, 'external': 16}) · labels: grok-bot-2026-11-28
- deterministic hook path: Jev/LLM off, embedder off, holdout off, offline

| metric | layer 1 on | layer 1 off |
|---|---|---|
| routing top-1 (what the hook shows) | 43.0% | 42.1% |
| routing top-3 | 46.7% | 45.8% |
| ranker top-1 (index_match alone) | 58.9% | 57.9% |
| ranker top-3 | 81.3% | 81.3% |
| silent on installed-fit prompts (miss) | 34.6% | 34.6% |

| external suggestions | value |
|---|---|
| useful when nothing installed fits (n=16) | 56.2% |
| false suggestion when an installed skill fits | 12.1% |
| false suggestion on chat/questions | 0.0% |
| precision (useful / all prompts with a suggestion, n=24) | 37.5% |
| silent on chat/questions (no card, no list) | 93.8% |

**"Maybe relevant" lines**: 0 shown · precision – (line names a labelled skill) · 0 on chat/questions

**Hook latency** (n=139, subprocess wall clock incl. Python start-up): p50 90 ms · p95 96 ms · max 106 ms

**Skill listing** (1% of a 1M-token context = 40,000 chars): 63,516 chars now → 39,982 after listing_plan (128 of 219 user skills name-only)

False / off-target suggestions:
- `in-008` 'typescript throws 40 generic constraint errors after upgrading to 5.6' → fp-errors
- `in-013` 'make the settings screen look less generic, it looks like every AI app' → web-review
- `in-023` 'turn this screenshot of a website into a react component' → ui-from-screenshot
- `in-029` 'build an MCP server that exposes our internal ticket API to Claude' → lumen
- `in-034` 'build a voice agent that answers phone calls' → agentphone, placecall
- `in-044` 'review the architecture of this service for scaling problems' → telegram-bot-builder, monopoly
- `in-050` 'plan the migration from REST to GraphQL before we write code' → api-integration-architect, api-patterns
- `in-068` 'write a blog post about our open source release' → open-source-marketing
- `in-075` 'improve this system prompt, the model ignores instructions' → llm-application-dev-prompt-optimize, system-prompt-lookup
- `in-076` 'build an eval harness for our RAG answers with an LLM judge' → ai-engineering-toolkit, llm-ops

Routing misses (layer 1 on), first 25:
- `in-004` 'postgres query on the orders table takes 9 seconds, make it fast' → shown nothing; expected one of ['postgresql-optimization']
- `in-005` 'the slow query log shows a seq scan on invoices, add the right index' → shown nothing; expected one of ['postgresql-optimization']
- `in-006` 'lighthouse says LCP is 6s on the landing page, speed it up' → shown nothing; expected one of ['web-performance-optimization']
- `in-007` 'the bundle is 4MB and first load is slow, cut it down' → shown ['superpowers:systematic-debugging']; expected one of ['web-performance-optimization', 'react-best-practices']
- `in-010` 'playwright e2e test for login is flaky on CI, stabilize it' → shown nothing; expected one of ['playwright-skill', 'playwright', 'systematic-debugging', 'debugger']
- `in-013` 'make the settings screen look less generic, it looks like every AI app' → shown ['better-layout', 'superpowers:writing-plans']; expected one of ['design-taste-frontend', 'impeccable', 'frontend-design', 'minimalist-ui']
- `in-016` 'the color palette is muddy, pick better colors with proper contrast' → shown nothing; expected one of ['better-colors', 'theme-factory']
- `in-017` 'fix the typography scale and font pairing on the blog' → shown ['ui-ux-pro-max']; expected one of ['better-typography', 'frontend-design']
- `in-020` 'build a 3d product viewer with three.js on the homepage' → shown ['copywriting', 'superpowers:writing-plans']; expected one of ['3d-web-experience', '3dviz-pro-max']
- `in-022` 'pick a UI component library for a new react admin app' → shown nothing; expected one of ['pick-ui-library', 'frontend-design']
- `in-024` 'build a native expo screen with a tab bar and stack navigation' → shown ['hig-components-layout', 'superpowers:writing-plans']; expected one of ['building-native-ui', 'frontend-mobile-development-component-scaffold', 'mobile-design']
- `in-028` 'add stripe billing portal so users can cancel their plan' → shown ['churn-prevention', 'superpowers:writing-plans']; expected one of ['stripe-integration']
- `in-030` 'write a cloudflare worker that proxies and caches our API' → shown ['superpowers:writing-plans']; expected one of ['cloudflare-workers-expert']
- `in-031` 'call the gemini API with structured output from our node backend' → shown nothing; expected one of ['gemini-api-integration']
- `in-032` 'use the anthropic claude API with tool use in python' → shown nothing; expected one of ['claude-api']
- `in-034` 'build a voice agent that answers phone calls' → shown ['mobile-design', 'superpowers:writing-plans']; expected one of ['voice-ai-development']
- `in-036` 'load a hugging face dataset and push a cleaned split' → shown nothing; expected one of ['hugging-face-datasets']
- `in-037` 'design a multi-cloud architecture across aws and gcp for failover' → shown ['superpowers:systematic-debugging']; expected one of ['multi-cloud-architecture', 'cloud-architect']
- `in-044` 'review the architecture of this service for scaling problems' → shown nothing; expected one of ['architect-review', 'architecture', 'improve-codebase-architecture']
- `in-045` 'set up a git worktree so I can work on two branches at once' → shown ['superpowers:writing-plans']; expected one of ['using-git-worktrees']
- `in-046` 'create a feature branch and a draft PR for the auth work' → shown nothing; expected one of ['create-branch', 'github', 'finishing-a-development-branch']
- `in-047` 'write a good commit message for these staged changes' → shown ['superpowers:writing-plans']; expected one of ['commit']
- `in-050` 'plan the migration from REST to GraphQL before we write code' → shown nothing; expected one of ['writing-plans', 'plan-writing', 'brainstorming']
- `in-051` 'execute the plan in docs/plan.md step by step' → shown nothing; expected one of ['executing-plans', 'subagent-driven-development']
- `in-052` 'brainstorm features for a habit tracking app' → shown nothing; expected one of ['brainstorming', 'multi-agent-brainstorming', 'product-inventor']
