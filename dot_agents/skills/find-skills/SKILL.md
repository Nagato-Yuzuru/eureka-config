---
name: find-skills
description: Find an agent skill someone else has published, and install it. Use when the user asks "is there a skill for X", "find a skill that…", or wants a capability that an installable skill might already provide.
disable-model-invocation: true
---

# Find Skills

Search with the `skills` CLI. Never run `skills add -g` or `skills update`: user-level skills are declared in the user's dotfiles, and those two write past the declaration; `update` also overwrites skills this machine has changed.

## Find

```bash
skills find <query> [--owner <owner>]
```

Use two or three specific words (`react testing`, not `testing`), and try a synonym before giving up. <https://skills.sh/> ranks the same catalogue by installs.

## Vet before recommending

A skill is instructions an agent will follow, so a search hit is not a recommendation.

1. Read its `SKILL.md`, and any script it tells the agent to run, on GitHub.
2. Prefer the vendor of the tool it is about, then widely installed skills (1K+). Under 100 installs or an unknown author: say so.
3. Check that it fits how the user works. A skill that calls `npx`, `pip` or another tool this machine blocks needs changing, and a skill that needs changing is a fork, not an install: say that instead of installing it.

Present what survives: the name, what it does, where it comes from, its install count, and the GitHub URL of its directory.

## Install

Installing is the user's call. Ask which scope they want unless they said, and never install at user level by command.

**User level (every project).** Declared in the user's dotfiles (`chezmoi source-path`). Give the user the entry and where it goes; edit the file only if they ask you to.

- The skill comes with a tool that `.chezmoidata/packages.toml` declares: add it to that package.

  ```toml
  skills = [{ repo = "owner/repo", paths = ["skills/name"] }]
  ```

- It belongs to no package: a group in `.chezmoidata/skills.toml`.

  ```toml
  [skills.group-name]
  on = ["darwin", "linux"]
  repo = "owner/repo"
  paths = ["skills/name"]
  ```

`chezmoi apply` installs it for every agent; `mise run upgrade-skills [name...]` updates it from upstream.

**Project level (this repository).** Use what the repository already uses, and bring no new manager into it:

| The repository has | Install with |
| --- | --- |
| a mise config (`mise.toml`, `.mise.toml`, `.config/mise/`) | `mise skills add <GitHub URL of the skill's directory>`, then `mise skills sync` |
| `skills-lock.json` | `skills add <owner/repo@skill>`, without `-g` |
| neither | nothing: tell the user the two options and let them choose |

`mise skills add -n <URL>` changes nothing and prints the entry it would write, in any directory: a way to check that the URL names a skill.

## Nothing found

Say so, and do the task directly. If it is something the user does often, offer to write a skill for it.
