# Claude Code plugins

This folder holds local plain plugins and their marketplace, `local-mods`.

Our mods (Claude Code plugins whose behaviour is a TypeScript hooks module)
live in their own repository,
[cc-cockpit](https://github.com/Nagato-Yuzuru/cc-cockpit), a marketplace with
its own toolchain and CI: `cockpit` (interface additions, such as a context
window meter above the prompt) and `word-keys` (zsh's word keys in the prompt
box, with CJK and Thai split by dictionary).
`claude-managed.d/local-mods.json.tmpl` registers that marketplace too. Claude
Code installs its plugins from GitHub and tracks its latest commit.

| Plugin                   | What it does                                                                                                        |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------- |
| [`jbcontext`](jbcontext) | Air Context semantic code search, per repo: the `context-search` skill, and session hooks that keep the index fresh |
| [`ty-lsp`](ty-lsp)       | ty as the Python language server, run through `uv` so a project's pinned ty wins over the global one                |

## jbcontext: enabled per repo

Indexing uploads code chunks to JetBrains, so the plugin is off by default
(`claude-managed.d/jbcontext.json`) and turned on per repository:

```sh
jbcontext index                                          # once, in the repo
claude plugin enable jbcontext@local-mods --scope local  # writes .claude/settings.local.json
```

The first index is by hand on purpose: the plugin's session hooks run
`jbcontext index --only-incremental`, which refreshes an existing index and
skips a repository that has none, so no full upload ever starts unattended.

Claude Code reads the main worktree's local settings from every linked
worktree, so one enable covers them all. Where the plugin is off, nothing of it
loads: no skill, no hook, no `jbcontext` run. `claude plugin disable
jbcontext@local-mods --scope local` turns it back off; `jbcontext remove-index`
deletes what was uploaded.

`tools/vendor/jbcontext.py` owns `.claude-plugin/plugin.json` and
`skills/context-search/`, and the jbcontext pin in `.chezmoidata/packages.toml`
that the CLI is installed at: the skill is the one released with that version,
and the plugin's version mirrors it. Edit none by hand; the vendor-sync PR moves
them together.

## ty-lsp: runs the project's own ty

The server starts as `uv run --directory "$CLAUDE_PROJECT_DIR" --no-sync ty
server`, so a project that pins ty gets its pinned version, and uv resolves the
binary from the project's environment and config. That is code the repository
controls, run as soon as a Python file is opened. Claude Code's workspace trust
is the boundary, as it is for the project's hooks and MCP servers, and as an
IDE's trust is for its language servers. `--no-sync` keeps the start from
installing anything.

## How it is wired

```
claude/mods/                          repo-only (.chezmoiignore: claude/)
├── .claude-plugin/marketplace.json   the "local-mods" marketplace: lists every plugin
└── <plugin>/                         a plain plugin
    └── .claude-plugin/plugin.json

dot_claude/symlink_mods.tmpl          ~/.claude/mods -> this folder
claude-managed.d/local-mods.json.tmpl registers ~/.claude/mods and cc-cockpit, enables each plugin
```

Claude Code reads the plugins in place through the link: there is no copy to
keep in sync, and an edit here is what the next session loads.

## Change or add a plugin

1. Start a session with the plugin loaded from its folder:

   ```sh
   claude --plugin-dir ~/.claude/mods/<plugin>
   ```

   This copy replaces the installed one for that session.

2. Check the marketplace and the plugin:

   ```sh
   claude plugin validate ~/.claude/mods
   claude plugin validate ~/.claude/mods/<plugin>
   ```

3. For a new plugin, add it to `.claude-plugin/marketplace.json` and to
   `enabledPlugins` in `claude-managed.d/local-mods.json.tmpl` as
   `<plugin>@local-mods`, then `chezmoi apply ~/.claude/settings.json`.

A new mod with a hooks module goes to cc-cockpit, not here.

## References

- [Create a mod](https://code.claude.com/docs/en/plugins/mods/create.md)
- [Mods reference](https://code.claude.com/docs/en/plugins/mods/reference.md)
