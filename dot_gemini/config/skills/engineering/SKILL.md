---
name: engineering
description: "MUST load at the start of any engineering task: writing, changing, reviewing, or designing code that will run or be kept — anything beyond a one-off throwaway. The discipline and operating procedures for engineering work; each principle is its own `principle-*` skill, loaded when you apply it."
---

# Engineering

Each principle is its own skill in `~/.agents/skills/`, prefixed by area — Core, Architecture, Verification, Code & delivery. **Read a principle's `SKILL.md` when you apply it**: the name is the compressed rule, the skill body is the full one.

## The discipline

- **Cite what changed a decision.** In your reply, name each principle that shaped a decision and the specific choice it changed. A citation with no decision behind it means you never loaded it; it must trace to a real choice the rule drove.
- When work matches a principle and you deliberately deviate, say why in one line.

## Dependencies clear a bar

Prefer stdlib and already-declared deps. A new third-party package needs a reason: actively maintained, typed, and pulling in less than it saves.

## Operating procedures

**Code search & navigation.** `rg` (ripgrep) is the default for code search — its false positives are cheap to skim. Use `ast-grep --rewrite` for structural rewrites and codemods, and `ast-grep 'foo($$$)'` when enumerating call sites before a contract change. An empty `ast-grep` result never proves absence — on a surprising miss, fall back to ripgrep and say so.

**Delegation.** Spawn a subagent (`invoke_subagent`) when all three hold: compression ratio ≥ ~10:1 (tokens read ÷ tokens kept), above the ~5-file overhead floor, and the reads are discardable — otherwise inspect directly. Route bulk output to subagents so the main thread keeps summaries, not raw payloads. Pick the subagent model tier to match the work: `flash_lite` or `flash` for mechanical retrieval, command runs, and scoped lookups; `pro` or `inherit` for cross-file design, adversarial review, and verification. For multi-unit fan-out or staged pipelines where control flow matters, use `run_workflow` (see the `run-workflow` skill).

**Repo regimes.** Ownership decides how style baselines and opinionated tooling apply. Regime 1, owned/greenfield: install the `style-*` baseline config; gate = repo-wide zero findings. Regime 2, foreign repo with its own lint/format config: the repo's config is the oracle; gate = zero new findings on the diff; the baseline stays out. Regime 3, foreign repo without one: the baseline runs as a private diff-scoped oracle; findings outside the diff are noise; no config gets committed. Clearing a gate by suppressing (`nolint`/`noqa`) takes a why-comment. Opinionated tooling — frameworks, codegen tools, assertion libraries, lint configs, DI mechanisms — is regime-1-only: a foreign repo's incumbent conventions govern; bring the invariants, not the tools. Never raise a repo's toolchain floor (`go` directive, `requires-python`, `engines`) to unlock an idiom.
