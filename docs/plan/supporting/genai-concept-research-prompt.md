---
type: project-brief
description: "Reusable deep-research prompt to research and improve the Personal Assistant Agent concept (GenAI project): context database, skills, browser actions, personalisation, local models, evaluation, scope."
area:
  - ai-and-ml
status: active
tags:
  - llm
keywords:
  - genai
  - personal-assistant
  - research-prompt
  - agents
updated: 2026-10-14
---

Agent prompt for a deep-research run on the [[genai-connected-life-assistant]] concept, written 2026-10-14 after the teachers called the first concept too simple. Attach `output/proposals/Personal_Assistant_Agent_Proposal_v2.pdf` when running it. Update the constraints block if a project decision changes.

# GenAI concept research prompt

## Prompt

You are a research partner for a university Generative AI project. Research the current state of the art and comparable systems, then propose concrete, defensible improvements to the concept below. Today is October 2026: verify everything against current sources.

## Course context
- Howest MCT, "Generative AI" (MTS5), pair project: Rodrigo Sousa and Andrei-Rareş Dobrescu.
- The teachers rejected the first concept (read email, build a schedule) as too simple. It needs more depth.
- Requirements: a working prototype that combines several course techniques (transformers, diffusion, vector databases/RAG, agents, MCP, fine-tuning), a dataset or pipeline, motivated design choices and an evaluation. Both partners must be able to defend every part.
- Dates: intermediate defence 17 Nov 2026 (5 min status + 5 min questions); prototype and a ~3-page report due 6 Dec 2026; final demo (10 min + 10 min questions) in the exam period.
- Capacity: two students, part-time, about 7 weeks.

## Current concept: "Personal Assistant Agent" (proposal v2, attached if available)
A local, multi-purpose personal assistant that learns its user and keeps track of everyday life for them. Four systems:
1. **Context database** fed by every source (Gmail, WhatsApp, Google Calendar, Revolut, documents/photos, voice notes, web pages, conversations). Three layers: append-only archive, then a temporal knowledge graph (entities and facts with valid-from/valid-until, linked to their source), then curated Markdown memory (USER.md, MEMORY.md, people files, daily notes condensed nightly). Context is assembled per step to a token budget.
2. **Skill system** modelled on Hermes Agent: SKILL.md folders (Agent Skills format), progressive loading, and skills the agent creates and patches after multi-step tasks, dead ends or corrections. Action skills need user approval.
3. **Action layer**: APIs where they exist; otherwise a Playwright-controlled Chrome profile (booking sites, Leho, forms).
4. **Learning loop**: approvals, edits and corrections update memory, create skills, and train a weekly personal LoRA adapter.

Every obligation becomes an "open loop" tracked until closed. There is a multi-agent orchestrator with specialists (communication, booking, bills, study, documents), a heartbeat and scheduled jobs, and an action gateway in code (rules, preview, log, undo). Inspiration: Hermes Agent and OpenClaw.

## Hard constraints (do not propose around these)
- **Fully local:** open models via Ollama on a laptop with an RTX 4070 Laptop GPU (8 GB VRAM) and 32 GB RAM, about 8k context on 9B models. No cloud LLM.
- **Stack:** Python, Pydantic AI, SQLite.
- **Email** uses the user's own Gmail account; there is no separate assistant address.
- **WhatsApp** works both ways (read chats as context, answer for the user, and chat with the assistant) through a linked-device bridge, because the official Business API can't access personal chats.
- **Leho** (Howest's Canvas-based platform) has no API or connection: browser only.
- **Revolut** is read-only through Enable Banking's free restricted mode. Payments are never executed, only prepared.

## Research questions
1. **Prior art.** How do Hermes Agent, OpenClaw and other personal agents (open source and commercial) handle personal context and memory, procedural skills, proactivity, browser actions and permissions? What should we borrow, and what should we avoid?
2. **Context database.** Temporal knowledge graph vs vector memory vs Markdown files. Entity resolution across sources (the same person on WhatsApp and email). Context assembly for small context windows. Which memory benchmarks and methods are credible?
3. **Skill learning.** Research and systems where agents learn, verify and update reusable skills or workflows. How do we measure that skills help, and how do we stop bad skills from spreading?
4. **Personalisation.** Is a weekly personal LoRA adapter (SFT and/or preference tuning from approve/edit/reject signals) feasible and useful on an 8 GB GPU with a 4B model? How do we show specialisation measurably? What are the alternatives (memory-only, retrieval of past examples)?
5. **Local models.** Which ≤9B models available in Ollama are currently best at tool calling, structured output and web/GUI agent tasks? Give current benchmark evidence and realistic expectations.
6. **Browser agent.** Accessibility tree vs screenshots vs hybrid. Replaying learned flows. Robustness to site changes. Controlling Chrome locally. Bot detection and terms-of-service issues.
7. **Integration feasibility.** WhatsApp linked-device bridges (risks, ban likelihood, policy). Gmail API scopes for reading and sending in an unverified test app. Enable Banking with Revolut (consent duration, data available). Any blockers we missed.
8. **Safety.** Prompt-injection defences for agents with tools and browsers (patterns and research systems), permission models, and benchmarks we could reuse.
9. **Evaluation.** How to build a realistic synthetic "life month" for two personas (student, freelancer), how to evaluate proactive and learning assistants, and which metrics, baselines and ablations are credible and doable in 7 weeks.
10. **Scope.** What to stage or cut so a working, impressive prototype exists by 17 Nov and 6 Dec without losing the depth the teachers asked for.

## Output
- **Top 10 improvements**, ranked by impact on grade/depth versus effort.
- **Improved concept:** a one-paragraph pitch, the main research question and a testable hypothesis.
- **Per research question:** findings with sources, a recommendation, effort (S/M/L) and risk.
- **Prior-art comparison table:** system, memory, skills, actions, permissions, local?, what to borrow.
- **Recommended stack:** exact models, libraries and versions, with reasons. Verify each against official docs.
- **Revised evaluation plan:** datasets, baselines, ablations, metrics, targets.
- **Staging plan:** what must work by 17 Nov and by 6 Dec, plus an ordered cut list.
- **Risks and questions to ask the teachers.**

## Rules
- Cite every factual claim (prefer official docs, papers, repos) and date-check it.
- Mark each claim verified or unverified. Flag vendor marketing claims. Never invent benchmark numbers.
- Keep facts separate from recommendations.
- Respect the hard constraints. If one blocks a good idea, say so and give the closest alternative.
- Be concise and scannable: bullets and tables, no filler.
