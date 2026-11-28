#!/usr/bin/env python3
"""Writes cases.public.jsonl. Edit the lists below, then re-run.

Labels: written by Grok Bot (an AI agent) on 2026-11-28 from each skill's name and
description in the public fixture; NOT reviewed by a human yet. `expect` lists every
installed skill a careful person would accept as the right first load. Plugin prefixes
are ignored when matching (superpowers:writing-plans == writing-plans).
"""
import json
from pathlib import Path

BY = "grok-bot-2026-11-28"
I = []  # (prompt, [acceptable skills])
def i(p, *s): I.append((p, list(s)))

DEBUG = ("systematic-debugging", "debugger")
# --- broken / debugging
i("TypeError: cannot read properties of undefined (reading 'map') in ProductList.tsx", *DEBUG)
i("the checkout page crashes with a white screen after the last deploy", *DEBUG)
i("our jest suite has 12 failing tests since the refactor, find out why", *DEBUG, "test-driven-development")
i("postgres query on the orders table takes 9 seconds, make it fast", "postgresql-optimization")
i("the slow query log shows a seq scan on invoices, add the right index", "postgresql-optimization")
i("lighthouse says LCP is 6s on the landing page, speed it up", "web-performance-optimization")
i("the bundle is 4MB and first load is slow, cut it down", "web-performance-optimization", "react-best-practices")
i("typescript throws 40 generic constraint errors after upgrading to 5.6", "typescript-expert", *DEBUG)
i("expo build fails on eas with a gradle error", "expo-deployment", "upgrading-expo", *DEBUG)
i("playwright e2e test for login is flaky on CI, stabilize it", "playwright-skill", "playwright", *DEBUG)
# --- build: frontend / design
i("build a pricing page with three tiers and a monthly/yearly toggle", "frontend-design", "landing-page-generator", "page-cro", "senior-frontend", "pricing-strategy")
i("design a dark dashboard UI for our analytics app", "frontend-design", "frontend-ui-dark-ts", "ui-ux-pro-max", "design-taste-frontend", "ui-ux-designer")
i("make the settings screen look less generic, it looks like every AI app", "design-taste-frontend", "impeccable", "frontend-design", "minimalist-ui", "better-ui")
i("add tailwind utility patterns for cards and forms in our design system", "tailwind-patterns", "frontend-design")
i("build a landing page for a meditation app waitlist", "landing-page-generator", "frontend-design", "page-cro")
i("the color palette is muddy, pick better colors with proper contrast", "better-colors", "theme-factory")
i("fix the typography scale and font pairing on the blog", "better-typography", "frontend-design")
i("add subtle animations when cards enter the viewport", "improve-animations", "find-animation-opportunities", "animate", "review-animations")
i("audit our web app for WCAG accessibility issues", "accessibility-compliance-accessibility-audit", "fixing-accessibility", "better-accessibility")
i("build a 3d product viewer with three.js on the homepage", "3d-web-experience", "3dviz-pro-max")
i("design an iOS settings screen following Apple human interface guidelines", "hig-foundations", "hig-patterns", "hig-components-layout", "apple-design", "mobile-design", "building-native-ui")
i("pick a UI component library for a new react admin app", "pick-ui-library", "frontend-design")
i("turn this screenshot of a website into a react component", "frontend-design", "senior-frontend", "variant")
i("build a native expo screen with a tab bar and stack navigation", "building-native-ui", "frontend-mobile-development-component-scaffold", "mobile-design")
i("make a theme for our slides and docs with consistent fonts and colors", "theme-factory", "canvas-design")
i("create a poster style visual for our launch event", "canvas-design", "imagen", "ai-studio-image")
# --- build: backend / infra / integrations
i("integrate stripe checkout and webhooks for subscriptions", "stripe-integration")
i("add stripe billing portal so users can cancel their plan", "stripe-integration")
i("build an MCP server that exposes our internal ticket API to Claude", "mcp-builder")
i("write a cloudflare worker that proxies and caches our API", "cloudflare-workers-expert")
i("call the gemini API with structured output from our node backend", "gemini-api-integration")
i("use the anthropic claude API with tool use in python", "claude-api")
i("set up an embedding pipeline and pick a vector chunking strategy for our docs", "embedding-strategies")
i("build a voice agent that answers phone calls", "voice-ai-development")
i("run a local llm with ollama for offline summarization", "local-llm-expert")
i("load a hugging face dataset and push a cleaned split", "hugging-face-datasets")
i("design a multi-cloud architecture across aws and gcp for failover", "multi-cloud-architecture", "cloud-architect")
i("cut our aws bill, the ec2 and rds costs doubled", "cost-optimization", "cloud-architect")
i("add i18n with french and arabic translations to the next.js app", "i18n-localization")
i("set up google analytics events for the signup funnel", "analytics-tracking", "google-analytics-automation")
i("automate our notion database to create tasks from new emails", "notion-automation")
i("scaffold a new feature end to end: api route, service, tests", "backend-development-feature-development", "feature-dev", "writing-plans")
i("write an architecture decision record for moving to event sourcing", "architecture-decision-records")
i("review the architecture of this service for scaling problems", "architect-review", "architecture", "improve-codebase-architecture")
i("set up a git worktree so I can work on two branches at once", "using-git-worktrees")
i("create a feature branch and a draft PR for the auth work", "create-branch", "github", "finishing-a-development-branch")
i("write a good commit message for these staged changes", "commit")
i("open GitHub issues for each TODO in the codebase", "issues", "github", "create-issue-gate")
i("automate filling the vendor portal form in a browser", "browser-automation", "playwright-skill", "playwright")
# --- process
i("plan the migration from REST to GraphQL before we write code", "writing-plans", "plan-writing", "brainstorming")
i("execute the plan in docs/plan.md step by step", "executing-plans", "subagent-driven-development")
i("brainstorm features for a habit tracking app", "brainstorming", "multi-agent-brainstorming", "product-inventor")
i("write tests first for the new discount calculator", "test-driven-development")
i("review my PR before I merge it", "requesting-code-review", "code-review", "code-reviewer", "comprehensive-review-full-review")
i("do a thorough code review of the payments module", "code-review", "code-reviewer", "comprehensive-review-full-review", "requesting-code-review")
i("simplify this 600 line service, it is hard to read", "code-simplifier", "simplify", "improve-codebase-architecture")
i("run these three independent research tasks in parallel with subagents", "dispatching-parallel-agents", "subagent-driven-development")
i("before saying it's done, verify the deploy actually works", "verification-before-completion")
i("wrap up this branch: tests, merge or PR, cleanup", "finishing-a-development-branch")
i("write a new Claude skill for reviewing terraform plans", "writing-skills", "skill-creator", "skill-writer", "skill-developer", "skill-creator-ms")
i("write an AGENTS.md for this repo", "agents-md")
i("interview me hard about this product idea before I build it", "grill-me", "grilling")
i("find a skill that can help with excel pivot tables", "find-skills")
# --- docs / writing
i("write API reference docs for our SDK", "documentation-generation-doc-generate", "documentation", "docs-architect", "documentation-templates")
i("co-author a design doc for the new billing system with me", "doc-coauthoring")
i("rewrite this paragraph so it doesn't sound AI generated", "avoid-ai-writing", "beautiful-prose", "better-writing", "copy-editing")
i("copyedit the launch blog post for grammar and flow", "copy-editing", "better-writing", "beautiful-prose")
i("write a blog post about our open source release", "blog-writing-guide", "content-creator", "content-marketer")
i("deep research the market for AI note taking apps with citations", "deep-research", "competitive-landscape", "market-sizing-analysis", "search-specialist")
i("format the bibliography in APA and check the citations", "citation-management")
i("transcribe this podcast audio file to text", "audio-transcriber")
i("summarize this youtube video", "youtube-summarizer")
i("tell a data story with these quarterly churn numbers", "data-storytelling")
i("write a prompt template library for our support bot", "prompt-library", "prompt-engineering-patterns")
i("improve this system prompt, the model ignores instructions", "prompt-engineering-patterns")
i("build an eval harness for our RAG answers with an LLM judge", "llm-evaluation", "evaluation", "agent-evaluation", "advanced-evaluation")
# --- marketing / growth / product
i("write the landing page copy for our dev tool", "copywriting", "copywriting-psychologist", "page-cro")
i("our signup page converts at 2%, improve conversion", "signup-flow-cro", "page-cro", "onboarding-cro")
i("improve onboarding activation in the first session", "onboarding-cro")
i("design the paywall and upgrade screen for the free plan", "paywall-upgrade-cro", "price-psychology-strategist", "pricing-strategy")
i("set pricing tiers for our SaaS", "pricing-strategy", "price-psychology-strategist")
i("write a 5 email onboarding drip sequence", "email-sequence")
i("reduce churn: design a cancel flow with save offers", "churn-prevention")
i("plan a product hunt launch for next month", "launch-strategy")
i("give me 20 marketing ideas for a b2b analytics tool", "marketing-ideas", "marketing-psychology")
i("set up a referral program that rewards both sides", "referral-program")
i("plan google and meta paid ad campaigns with a $5k budget", "paid-ads", "ad-creative")
i("write facebook ad creative variations for the summer sale", "ad-creative", "paid-ads")
i("do an SEO audit of our marketing site", "seo-audit", "ai-seo")
i("add schema.org structured data for our product pages", "seo-schema")
i("generate 500 programmatic SEO pages for city + service keywords", "programmatic-seo", "seo-programmatic")
i("optimize our app store listing keywords and screenshots", "app-store-optimization", "screenshots")
i("write the app store release notes from the git log", "app-store-changelog")
i("write a linkedin post about our funding round", "linkedin-post-writer", "social-content", "content-creator")
i("optimize my linkedin profile headline and about section", "linkedin-profile-optimizer")
i("schedule this week's social posts across x and linkedin with postiz", "postiz", "social-orchestrator", "social-content")
i("automate posting reels to instagram", "instagram-automation", "instagram")
i("plan a youtube channel automation workflow for shorts", "youtube-automation")
i("estimate TAM SAM SOM for a dental scheduling SaaS", "market-sizing-analysis", "startup-business-analyst-market-opportunity")
i("write a business case for building vs buying our CRM", "startup-business-analyst-business-case", "business-analyst")
i("map our competitors and their positioning", "competitive-landscape")
i("write a PRD for the team inbox feature", "product-manager-toolkit", "product-manager", "ai-product")
i("plan customer interviews using jobs to be done", "jobs-to-be-done-analyst")
i("build a remotion video that animates our changelog", "remotion", "remotion-create", "remotion-best-practices")
i("render the remotion composition to mp4 with captions", "remotion-render", "remotion-captions", "remotion")
i("create excel-ready financial model for the seed round", "startup-business-analyst-business-case")
i("design a viral quiz generator for the marketing site", "viral-generator-builder")

N = []  # should stay silent: questions, chat, acknowledgements
for p in ["what does this function do?", "thanks, that worked", "how does BM25 differ from TF-IDF?",
          "explain the difference between map and flatMap", "ok", "why did you pick that approach?",
          "can you remind me what we decided yesterday?", "what time is it in Tokyo?",
          "is this the right file?", "lol nice", "what do you think about rust vs go for CLIs?",
          "sounds good, go ahead", "tell me about the history of unix", "which one is faster?",
          "hmm let me think", "what's in the README?"]:
    N.append(p)

E = []  # nothing installed fits; a catalog skill does. regex on the suggested name.
def e(p, rx): E.append((p, rx))
e("write a helm chart for our postgres deployment with backups", r"helm|kubernetes|k8s")
e("write terraform modules for an EKS cluster with managed node groups", r"terraform|eks|aws|iac")
e("audit this solidity smart contract for reentrancy bugs", r"solidity|smart.?contract|web3|audit|security")
e("build a unity game prototype with a player controller", r"unity|game")
e("write a flutter widget for an animated bottom sheet", r"flutter|dart")
e("write salesforce apex triggers for lead assignment", r"salesforce|apex")
e("set up kubernetes horizontal pod autoscaling for the api", r"kubernetes|k8s|helm|autoscal")
e("write an ansible playbook to harden ubuntu servers", r"ansible|harden|linux|server")
e("build an arduino sketch that reads a temperature sensor", r"arduino|embedded|iot|esp32")
e("write a rust axum web server with sqlx", r"rust|axum")
e("write a godot gdscript enemy ai", r"godot|game")
e("create a shopify theme section for product bundles", r"shopify|liquid")
e("set up dbt models and tests for our snowflake warehouse", r"dbt|snowflake|data")
e("write a kafka consumer with exactly-once semantics", r"kafka|stream")
e("analyze this pcap file for suspicious traffic", r"pcap|wireshark|network|forensic|security")
e("build a chrome extension that blocks distracting sites", r"chrome|extension|browser")

rows = []
for n, (p, s) in enumerate(I, 1):
    rows.append({"id": f"in-{n:03d}", "type": "installed", "prompt": p, "expect": s, "by": BY})
for n, p in enumerate(N, 1):
    rows.append({"id": f"no-{n:03d}", "type": "none", "prompt": p, "expect": [], "by": BY})
for n, (p, rx) in enumerate(E, 1):
    rows.append({"id": f"ex-{n:03d}", "type": "external", "prompt": p, "expect": [],
                 "expect_external": rx, "by": BY})
out = Path(__file__).with_name("cases.public.jsonl")
out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
print(f"{out.name}: {len(I)} installed, {len(N)} silent, {len(E)} external")
