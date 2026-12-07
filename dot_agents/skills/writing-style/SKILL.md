---
name: writing-style
description: Draft or revise human-facing text for the user to review and edit. Triggers on Chinese or English prose, docs, reports, and GitHub writing (issues, PRs, reviews).
---

# Writing Style

Draft structured prose for the user to review before sending.

## Core Principles

- **Facts over verdicts**: Lead with concrete mechanisms, scope, or numbers; keep defining modifiers (`blocking call`, `in-memory cache`). Evaluative words (`clean`, `优雅`, `显著`) are fine when backed by a nearby fact or obvious shared context; if deleting the adjective leaves an empty claim, replace it with the fact.
- **Match scale to the change**: Keep language proportional to what actually happened. Describe small changes in plain, small words rather than stacking adjectives or grand terminology.

## Workflow

1. Infer language (`zh` / `en`) and register (`casual` / `formal`) from context, then read the matching reference file once.
2. Draft for low review cost:
   - Put an explicit placeholder (`[待补充: ...]` / `[TODO: ...]`) wherever a fact, number, or example is missing.
   - Write plain, slightly under-written drafts so the user adds personal emphasis instead of cutting fluff.
   - List open assumptions or uncertain claims in a short note below the draft.
3. Verify before returning:
   - Every unstated fact or number is a placeholder, with zero invented details or opinions.
   - Evaluative words are backed by facts or clear context, and wording matches the actual scale of the change.
   - The draft stops on the last concrete fact, with no closing aphorism or generic wrap-up.
   - Every sentence matches the loaded reference's register and guardrails.

## Route Table

Read only the target language file and follow the section for the inferred register.

| Language | Register | Reference | Section |
| --- | --- | --- | --- |
| 中文 | Casual (syncs, retrospectives, personal notes) | [references/zh.md](references/zh.md) | `## Casual` |
| 中文 | Formal (reports, tech blogs, external docs) | [references/zh.md](references/zh.md) | `## Formal` |
| English | Casual (reviews, discussions, lightweight PRs/issues) | [references/en.md](references/en.md) | `## Casual` |
| English | Formal (large/high-risk PRs, RFCs, external docs) | [references/en.md](references/en.md) | `## Formal` |
