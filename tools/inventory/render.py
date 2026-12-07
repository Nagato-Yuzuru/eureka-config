"""The per-machine artifacts, as text, from a machine's `Resolved` list and its
`ResolvedSkill` list — and the `.chezmoidata.json` file that feeds them into chezmoi
(`uv run render`).

Every artifact is one line per package in key order, in the exact syntax the
consumer reads: Brewfile lines, dnf names and repos, mise `[tools]` entries,
`uv tool install` specs, upstream installer and update commands, `<command> <recipe>` for
refresh-completions, `<mise tool> <command>...` for its --changed filter, and zsh
`<command> <recipe>` words for lazy-completions.zsh. The skills render to one artifact of
their own, mise `[skills]` entries.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from inventory.inventory import Inventory
from inventory.model import (
    DOCS,
    Cask,
    CoprRpm,
    Formula,
    Mise,
    RepofileRpm,
    Resolved,
    ResolvedSkill,
    Rpm,
    Upstream,
    Uv,
)

RENDERED_FILE = ".chezmoidata.json"
SCHEMA_DIR = ".schema"  # .schema/<data file stem>.json, what each `#:schema` line names


def brewfile(rs: Iterable[Resolved]) -> list[str]:
    return [
        f'cask "{r.name}"' if isinstance(r.spec, Cask) else f'brew "{r.name}"'
        for r in rs
        if isinstance(r.spec, Formula | Cask)
    ]


def dnf_list(rs: Iterable[Resolved]) -> list[str]:
    return [r.name for r in rs if isinstance(r.spec, Rpm | CoprRpm | RepofileRpm)]


def dnf_repos(rs: Iterable[Resolved]) -> list[str]:
    """`copr owner/project` / `repofile <url>`, one per line; a shared repo repeats per
    package (the install script's commands are idempotent)."""
    out = []
    for r in rs:
        match r.spec:
            case CoprRpm(copr=copr):
                out.append(f"copr {copr}")
            case RepofileRpm(repofile=url):
                out.append(f"repofile {url}")
    return out


def mise_tools(rs: Iterable[Resolved]) -> list[str]:
    """Entries of mise's `[tools]` table. Arrays are spelled the way mise (toml_edit)
    writes them back, so its rewrites do not drift from the render."""
    out = []
    for r in rs:
        if isinstance(r.spec, Mise):
            name, version = json.dumps(r.name), json.dumps(r.spec.version)
            fields = [f"version = {version}"]
            if r.spec.minimum_release_age:
                fields.append(f"minimum_release_age = {json.dumps(r.spec.minimum_release_age)}")
            if r.spec.components:
                comps = ", ".join(json.dumps(c) for c in r.spec.components)
                fields.append(f"components = [{comps}]")
            if len(fields) == 1:
                out.append(f"{name} = {version}")
            else:
                out.append(f"{name} = {{ {', '.join(fields)} }}")
    return out


def uv_tools(rs: Iterable[Resolved]) -> list[str]:
    """`uv tool install` arguments: the PyPI name, `@<version>` when one is declared."""
    return [
        f"{r.name}@{r.spec.version}" if r.spec.version else r.name
        for r in rs
        if isinstance(r.spec, Uv)
    ]


def upstream_installs(rs: Iterable[Resolved]) -> list[str]:
    """One installer command per line, guarded by what it creates. They are the bootstrap
    tools, so the install script runs them before anything that needs them."""
    return [
        f'[ -x "{r.spec.creates}" ] || {r.spec.command}' for r in rs if isinstance(r.spec, Upstream)
    ]


def upstream_updates(rs: Iterable[Resolved]) -> list[str]:
    """One update command per line, for each upstream tool that declares one, run only where
    it is installed: a missing tool is the install script's to supply, not a failure."""
    return [
        f'if [ -x "{r.spec.creates}" ]; then {r.spec.update}; fi'
        for r in rs
        if isinstance(r.spec, Upstream) and r.spec.update
    ]


def completions(rs: Iterable[Resolved]) -> list[str]:
    """`<command> <recipe>` for every package installing here that declares one."""
    return [f"{cmd} {recipe}" for r in rs for cmd, recipe in sorted(r.completions.items())]


def mise_completions(rs: Iterable[Resolved]) -> list[str]:
    """`<mise tool name> <command>...` per mise-backed package with recipes — the map
    `refresh-completions --changed` reads to turn $MISE_INSTALLED_TOOLS into the
    commands whose completions a mise install session made stale."""
    return [
        f"{r.name} {' '.join(sorted(r.completions))}"
        for r in rs
        if isinstance(r.spec, Mise) and r.completions
    ]


def lazy_completions(rs: Iterable[Resolved]) -> list[str]:
    """Key and value of a zsh associative array, each quoted as one word."""
    return [
        f"{shlex.quote(cmd)} {shlex.quote(recipe)}"
        for r in rs
        for cmd, recipe in sorted(r.lazy_completions.items())
    ]


ARTIFACTS: dict[str, Callable[[Iterable[Resolved]], list[str]]] = {
    "brewfile": brewfile,
    "dnf_list": dnf_list,
    "dnf_repos": dnf_repos,
    "mise_tools": mise_tools,
    "uv_tools": uv_tools,
    "upstream_installs": upstream_installs,
    "upstream_updates": upstream_updates,
    "completions": completions,
    "mise_completions": mise_completions,
    "lazy_completions": lazy_completions,
}


def mise_skills(skills: Iterable[ResolvedSkill]) -> list[str]:
    """Entries of mise's `[skills]` table, which fetches each from GitHub and links it into
    the agents' skill directories."""
    out = []
    for s in skills:
        fields = [f"source = {json.dumps(f'github:{s.repo}')}", f"path = {json.dumps(s.path)}"]
        if s.ref:
            fields.append(f"ref = {json.dumps(s.ref)}")
        out.append(f"{json.dumps(s.name)} = {{ {', '.join(fields)} }}")
    return out


SKILLS_ARTIFACT = "mise_skills"


def render(name: str, rs: Iterable[Resolved]) -> str:
    return "".join(f"{line}\n" for line in ARTIFACTS[name](rs))


def render_skills(skills: Iterable[ResolvedSkill]) -> str:
    return "".join(f"{line}\n" for line in mise_skills(skills))


def render_machine(inv: Inventory, machine_id: str) -> dict[str, str]:
    rs = inv.resolved(machine_id)
    return {name: render(name, rs) for name in ARTIFACTS} | {
        SKILLS_ARTIFACT: render_skills(inv.skills(machine_id))
    }


def render_data(inv: Inventory) -> str:
    """JSON text for `.chezmoidata.json`: `{"rendered": {<machine>: {<artifact>: text}}}`."""
    payload = {"rendered": {mid: render_machine(inv, mid) for mid in inv.machines}}
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def _no_null(node: Any) -> Any:
    """TOML cannot write null: drop the `null` branch pydantic adds for `X | None` fields."""
    if isinstance(node, dict):
        if isinstance(node.get("anyOf"), list):
            rest = [b for b in node["anyOf"] if b != {"type": "null"}]
            if len(rest) == 1:
                node = {**{k: v for k, v in node.items() if k != "anyOf"}, **rest[0]}
            else:
                node = {**node, "anyOf": rest}
        return {k: _no_null(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_no_null(x) for x in node]
    return node


def schemas() -> dict[str, str]:
    """`<data file stem>.json` -> JSON Schema (draft 2020-12), straight from the document
    types — the editor's view of the same constraints `render` enforces. Needs no data,
    so it can be regenerated while a data file is still broken."""
    out = {}
    for name, doc in DOCS.items():
        schema = _no_null(doc.model_json_schema())
        schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", **schema}
        out[f"{Path(name).stem}.json"] = json.dumps(schema, indent=2, sort_keys=True) + "\n"
    return out


def write_if_changed(content: str, path: Path) -> bool:
    """Write `content` to `path` only when it differs from disk; return whether it changed."""
    if path.exists() and path.read_text() == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return True


def write_tree(files: Mapping[str, str], out_dir: Path) -> list[str]:
    """Bring `out_dir` to `files`: write what differs, remove what is not in `files`,
    touch nothing else. Returns the paths it changed."""
    changed = stale(files, out_dir)
    for rel in changed:
        path = out_dir / rel
        if rel in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(files[rel])
        else:
            path.unlink()
            for parent in path.parents:
                if parent == out_dir or any(parent.iterdir()):
                    break
                parent.rmdir()
    return changed


def stale(files: Mapping[str, str], out_dir: Path) -> list[str]:
    """Paths whose on-disk content differs from `files` — missing, changed, or extra."""
    on_disk = (
        {str(p.relative_to(out_dir)): p.read_text() for p in out_dir.rglob("*") if p.is_file()}
        if out_dir.exists()
        else {}
    )
    return sorted(
        rel for rel in files.keys() | on_disk.keys() if files.get(rel) != on_disk.get(rel)
    )
