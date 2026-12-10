# Agent harness configs

This repo configures two agent harnesses: Claude Code (`dot_claude/`) and Antigravity (`dot_gemini/`). Guidance both need has one source:

- a whole skill both can use lives in `dot_agents/skills/`, with a `symlink_<name>` in `dot_claude/skills/`;
- a passage inside a per-harness file lives in a `.chezmoitemplates/agent-*` partial that each copy includes.

A harness directory holds only what that harness needs said differently: its tool names, its subagent and hook mechanics. When you change guidance in one harness's copy, make the same change in the other's, or move the passage to a shared source. When a capability exists in one harness only (a subagent definition, a hook), name the gap in your report.
