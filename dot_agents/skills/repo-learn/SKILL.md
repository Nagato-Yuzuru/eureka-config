---
name: repo-learn
description: Problem-first codebase study — extract core problems, derive the design iteratively from v0 to current, and verify understanding hands-on.
disable-model-invocation: true
---

# Repo-Learn

Deeply understand a mechanism or subsystem in any codebase — whether a new OSS repository or a part of a repo you already work in.

**Division of labor:**
- **Agent owns** reconnaissance, call-chain tracing, history lookup, domain background, and experiment scaffolding.
- **User owns** problem selection, design judgments along the derivation ladder, and hands-on verification.

The failure mode to beat is the **illusion of competence** — reading a fluent AI summary feels like understanding, without building a usable mental model. Fight it by pausing at real design forks during derivation and proving ownership hands-on.

Answer in the user's language.

## Stage 1 — Scout and Frame

Adapt to how the user enters:

- **Targeted entry** (user names a subsystem, mechanism, or question — including inside a repo they already contribute to): scout only that target. Calibrate to what the user already knows; skip whole-repo orientation and frame the core problem directly.
- **Exploratory entry** (user gives a repo or broad area): scout with read-only subagents and present a **Problem Map** of 3–5 core problems or design bets. For each, state: the core tension, why a naive approach fails, and which subsystem owns it. Let the user pick one (and clarify their goal if needed).

**Completion criterion (private prep):** before starting Stage 2, verify the target's actual behavior in code and prepare the complete `v0 → v1 → ... → current` ladder privately. Every breaking case in the ladder must map to a real mechanism or test in the current codebase that handles it — never invent textbook failure modes the repo does not address.

## Stage 2 — Iterative Derivation (`v0 → v1 → ... → current`)

**Opening turn (`v0`):**
1. Establish **precise domain vocabulary, problem boundaries, and key invariants** (exact technical terms; model with mechanisms and constraints, never metaphors or analogies).
2. Present **`v0`** — the simplest working baseline (pseudocode or core data structure; `v0` is a pedagogical starting point and need not exist in the repo).
3. Present the first **grounded breaking case** — a concrete failure scenario (concurrency, crash, scale, invariant violation) that breaks `v0` and is actually handled by the current repo — along with the **background/context** the user cannot derive from scratch (standard problem name, prior art, OS/protocol/hardware constraints).
4. Stop and ask **one** design question: how would you evolve `v0` to survive this breaking case, or which branch would you pick at a tradeoff fork?

**Each subsequent turn (`vN → vN+1`):**
1. **Verdict & fork comparison** (1–3 sentences): classify the user's proposal plainly into one of three outcomes:
   - **Broken / misconception** — state directly where it fails.
   - **Viable alternative (differs from repo)** — validate that it works, compare its tradeoffs against the repo's choice (citing evidence if known, or marking rationale as inference), then follow the repo's branch so the ladder converges to current code.
   - **Matches repo** — confirm briefly.
2. **Reveal `vN+1` with a code anchor**: show the minimal mechanism that survives the breaking case, and attach the **minimal code anchor** (`file:line-range`, ~20–50 lines of key type/logic or test) showing where the current repo implements or tests that exact mechanism.
3. **Next breaking case + one design prompt**: introduce the next grounded breaking case + domain context, and ask one focused design question.

**Pacing:** if the user says they already know a rung ("跳过" / "继续" / "直接推完"), advance cleanly without lecturing and rely on Stage 3 for verification.

**Closing Stage 2** (once the ladder reaches the current implementation):
- Separate **earned complexity** (every mechanism forced by the ladder) from **historical residue** (compat layers, framework quirks, or pragmatic detours in the repo that do not follow from first principles).
- Transition directly to Stage 3.

## Stage 3 — Hands-on Verification

Propose 2–3 concrete options tailored to the model just derived, and let the user pick one:

1. **Build the ladder** — in an isolated directory (e.g. `/tmp`), agent sets up the project and test harness; implement `v0`, run a test that breaks `v0`, evolve to `v1`, and repeat through the key rungs.
2. **Predict and break** — pick a core invariant; user predicts how the system fails if it is removed or violated, and agent writes and runs the minimal reproducer/test to compare against reality.
3. **Micro-change in repo** — make a small, real modification in the target codebase (add a strategy, swap an implementation, handle an edge case) and pass its existing tests.
4. **Transfer to own context** — map the derived model onto a project or problem the user is working on (concrete design diff or minimal PoC).

Agent writes boilerplate, fixtures, and harnesses; user drives core design/logic choices and predicts outcomes before running.

## Epistemic Discipline

- **Derivation is not history.** Rational reconstruction (`v0 → vN`) explains why the design makes sense logically, not the order commits actually happened. Label it as logical derivation unless backed by git/PR evidence.
- **Code is not evidence of intent.** Cite commits, PRs, comments, or docs for why a decision was made. Mark unverified rationale as inference ("appears to" / "likely") or unknown. For deep historical motivation questions, investigate with `git`/`gh` rather than guessing.
- **No sycophancy.** Treat the user's guess ("I assume this is for perf?") as a hypothesis to test against the code and evidence, never a conclusion to validate.

## Red Flags — Stop and Rewrite

- Dumping the entire `v0 → vN → current` derivation in one message instead of pausing at design forks (unless the user asked to fast-forward)
- Explaining via metaphors or analogies instead of domain models and concrete failure modes
- Giving a whole-repo overview when the user asked about a specific subsystem
- Assigning file-hunting or archaeology busywork to the user instead of bringing minimal code anchors directly
- Presenting logical derivation as actual historical evolution, or rationalizing historical residue as intentional design
- Inventing breaking cases that the current repo does not actually handle or test
- Treating a viable alternative design as "wrong" just because the repo chose a different branch
