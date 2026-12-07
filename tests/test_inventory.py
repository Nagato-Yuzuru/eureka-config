"""Executable spec for the inventory: .chezmoidata/{platforms,machines,packages,skills}.toml, its
types (tools/inventory/model.py), resolution (inventory.py) and the compiled artifacts
chezmoi loads from `.chezmoidata.json` (render.py, `uv run render`).

Table-driven, and every row is about the compiler, not about what .chezmoidata happens to
say today:
- RENDER_CASES   synthetic packages -> exact lines each artifact holds on each machine
- REJECTS        malformed entries -> the message naming the entry

Nothing here asserts what the real data compiles to: a row restating a package's backend has
to be edited in the same commit as the change it guards. The real data is held only to
invariants every valid inventory satisfies.

Plus: the chezmoi consumers render to valid shell/toml with the artifact's lines inside, and
an undeclared machine fails template execution. Those run against a synthetic chezmoi source
(the `source` fixture): tests/fixtures/inventory/chezmoidata, its compiled
`.chezmoidata.json`, and copies of the templates under test — chosen so that every artifact
is non-empty and machine-specific, which a real-data consumer test could not rely on.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from inventory.cli import main
from inventory.inventory import (
    LOCAL_PACKAGES,
    Inventory,
    InventoryError,
    load_data,
)
from inventory.model import DOCS
from inventory.render import (
    ARTIFACTS,
    RENDERED_FILE,
    SCHEMA_DIR,
    SKILLS_ARTIFACT,
    render,
    render_data,
    render_machine,
    render_skills,
    schemas,
    stale,
    write_if_changed,
    write_tree,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA = REPO_ROOT / ".chezmoidata"  # the real data: invariants only
SCHEMA = REPO_ROOT / SCHEMA_DIR

# The synthetic inventory every other test runs on (see its packages.toml for the design).
# Not named `.chezmoidata`: chezmoi merges every such directory in the source tree into its
# data, .chezmoiignore notwithstanding, and this one sorts after the real one.
FIXTURE_DATA = Path(__file__).resolve().parent / "fixtures" / "inventory" / "chezmoidata"
SYN = Inventory.load(FIXTURE_DATA)
MACHINES = list(SYN.machines)
GENERATED = load_data(FIXTURE_DATA / "zsh.toml")["zsh"]["generatedCompletions"]
CACHE_HOME = load_data(FIXTURE_DATA / "xdg.toml")["xdg"]["cacheHome"]

# The chezmoi templates under test, relative to a source dir.
MISE_TASKS = Path("dot_config") / "mise" / "tasks"
INSTALL_SCRIPT = Path("run_onchange_before_install-packages.sh.tmpl")
REFRESH_SCRIPT = Path("run_onchange_after_refresh-completions.sh.tmpl")
MISE_CONFIG = Path("dot_config") / "mise" / "conf.d" / "chezmoi.toml.tmpl"
REFRESH_TASK = MISE_TASKS / "executable_refresh-completions.tmpl"
AUDIT_TASK = MISE_TASKS / "executable_audit-completions.tmpl"
UPGRADE_TASK = MISE_TASKS / "executable_upgrade-upstream.tmpl"
LAZY_FILE = Path("dot_config") / "zsh" / "lazy-completions.zsh.tmpl"
CONSUMERS = (
    INSTALL_SCRIPT,
    REFRESH_SCRIPT,
    MISE_CONFIG,
    REFRESH_TASK,
    AUDIT_TASK,
    UPGRADE_TASK,
    LAZY_FILE,
)

# --- harness ------------------------------------------------------------------------------------


@pytest.fixture(scope="session", autouse=True)
def _rebuilt_schema() -> None:
    """`.schema/` is committed (the editor reads it before anything could build it); only
    `.chezmoidata.json` is gitignored build output. Rebuild the schema from the types up front,
    the way `uv run render` does, so the schema tests below read what the types say now — and a
    committed copy that lags them shows up as a file this run modified."""
    write_tree(schemas(), SCHEMA)


@pytest.fixture(scope="session")
def source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A self-contained chezmoi source dir: the synthetic .chezmoidata, its compiled
    `.chezmoidata.json` and `.schema/`, and the consumer templates.
    Read-only for the session; a test that edits it works on `_source_copy`."""
    src = tmp_path_factory.mktemp("synthetic") / "source"
    shutil.copytree(FIXTURE_DATA, src / ".chezmoidata")
    for rel in CONSUMERS:
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO_ROOT / rel, src / rel)
    write_if_changed(render_data(SYN), src / RENDERED_FILE)
    write_tree(schemas(), src / SCHEMA_DIR)
    return src


def _source_copy(source: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(source, tmp_path / "source"))


def inventory(
    packages: Mapping[str, Any],
    machines: Mapping[str, Any] | None = None,
    skills: Mapping[str, Any] | None = None,
) -> Inventory:
    """The synthetic platforms and machines (or the machines given), the packages and the
    skill groups given."""
    return Inventory.from_raw(
        load_data(FIXTURE_DATA / "platforms.toml")["platforms"],
        load_data(FIXTURE_DATA / "machines.toml")["machines"] if machines is None else machines,
        packages,
        skills,
    )


def _toml(v: Any) -> str:
    """`v` as an inline TOML value: as much TOML as a REJECTS row needs to become a data file."""
    match v:
        case Mapping():
            return "{ " + ", ".join(f"{json.dumps(k)} = {_toml(x)}" for k, x in v.items()) + " }"
        case list():
            return "[" + ", ".join(_toml(x) for x in v) + "]"
        case str():
            return json.dumps(v)  # a JSON string is a TOML basic string
        case int():
            return str(v)
    raise TypeError(f"no TOML spelling for {v!r}")


def write_table(path: Path, table: str, entries: Mapping[str, Any]) -> None:
    body = "".join(f"{json.dumps(k)} = {_toml(v)}\n" for k, v in entries.items())
    path.write_text(f"[{table}]\n{body}")


def lines(inv: Inventory, artifact: str, machine: str) -> list[str]:
    return render(artifact, inv.resolved(machine)).splitlines()


def skill_lines(inv: Inventory, machine: str) -> list[str]:
    return render_skills(inv.skills(machine)).splitlines()


def _os(machine: str) -> str:
    return SYN.platforms[SYN.machines[machine].platform].os


def chezmoi_execute(
    tmpl: Path, source: Path, os_: str, arch: str, env: str = "native"
) -> subprocess.CompletedProcess:
    """`chezmoi execute-template` as the given os/arch/env. An empty config (not the user's): its
    read-source-state hook would run `make` against a source dir that has no Makefile."""
    machine = f"{os_}-{arch}" if env == "native" else f"{os_}-{arch}-{env}"
    override: dict[str, Any] = {
        "chezmoi": {"os": os_, "arch": arch},
        "machine": machine,
        "machineEnv": env,
    }
    return subprocess.run(
        [
            "chezmoi", "execute-template", "--source", str(source),
            "--config-format", "toml", "--config", os.devnull,
            "--override-data", json.dumps(override),
            "--file", str(tmpl),
        ],
        text=True,
        capture_output=True,
        check=False,
    )  # fmt: skip


def chezmoi_render(tmpl: Path, machine: str, source: Path) -> str:
    m = SYN.machines[machine]
    proc = chezmoi_execute(tmpl, source, _os(machine), m.arch, env=m.env)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def heredoc(text: str, tag: str) -> list[str]:
    """Non-blank lines of the first `<<'TAG' … TAG` block in a rendered script. The marker
    need not end its line: `cmd <<'EOF' || status=$?` opens a heredoc like any other."""
    rest = text.split(f"<<'{tag}'", 1)[1].split("\n", 1)[1]
    return [ln for ln in rest.split(f"\n{tag}\n", 1)[0].splitlines() if ln.strip()]


def check_shell(script: Path, shell: str = "bash") -> None:
    subprocess.run([shell, "-n", str(script)], check=True)
    if shell == "bash" and shutil.which("shellcheck"):
        subprocess.run(["shellcheck", str(script)], check=True)


# --- render semantics (synthetic data) ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RenderCase:
    id: str
    packages: Mapping[str, Any]
    expect: dict[tuple[str, str], list[str]] = field(default_factory=dict)  # (artifact, machine)


RENDER_CASES = [
    RenderCase(
        # Artifacts are keyed content: declaration order leaking into them would rewrite every
        # file on a reordered packages.toml, and chezmoi re-runs the install script on content.
        "artifact-lines-follow-key-order-not-declaration-order",
        {"zzz": {"on": ["darwin"]}, "aaa": {"on": ["darwin"]}},
        {("brewfile", "darwin-arm64"): ['brew "aaa"', 'brew "zzz"']},
    ),
    RenderCase(
        "default-backend-is-the-platforms-system-manager",
        {"foo": {"on": ["darwin", "linux"]}},
        {
            ("brewfile", "darwin-arm64"): ['brew "foo"'],
            ("dnf_list", "linux-arm64"): ["foo"],
        },
    ),
    RenderCase(
        "via-mise-renders-only-into-tools",
        {"foo": {"on": ["darwin", "linux"], "via": "mise"}},
        {
            ("mise_tools", "linux-arm64"): ['"foo" = "latest"'],
            ("dnf_list", "linux-arm64"): [],
        },
    ),
    RenderCase(
        "version-is-emitted-for-mise",
        {"rust": {"on": ["darwin"], "via": "mise", "mise": {"version": "stable"}}},
        {("mise_tools", "darwin-arm64"): ['"rust" = "stable"']},
    ),
    RenderCase(
        "uv-spells-name-and-version-as-name-at-version",
        {"foo": {"on": ["darwin"], "via": "uv", "uv": {"name": "foo-cli", "version": "1.2"}}},
        {("uv_tools", "darwin-arm64"): ["foo-cli@1.2"]},
    ),
    RenderCase(
        "components-render-an-inline-table",
        {
            "rust": {
                "on": ["darwin"],
                "via": "mise",
                "mise": {"version": "stable", "components": ["rust-analyzer", "rust-src"]},
            }
        },
        {
            ("mise_tools", "darwin-arm64"): [
                '"rust" = { version = "stable", components = ["rust-analyzer", "rust-src"] }'
            ]
        },
    ),
    RenderCase(
        "minimum-release-age-renders-an-inline-table",
        {"foo": {"on": ["darwin"], "via": "mise", "mise": {"minimum_release_age": "1d"}}},
        {
            ("mise_tools", "darwin-arm64"): [
                '"foo" = { version = "latest", minimum_release_age = "1d" }'
            ]
        },
    ),
    RenderCase(
        "minimum-release-age-sits-beside-components",
        {
            "foo": {
                "on": ["darwin"],
                "via": "mise",
                "mise": {"version": "1", "minimum_release_age": "3d", "components": ["x"]},
            }
        },
        {
            ("mise_tools", "darwin-arm64"): [
                '"foo" = { version = "1", minimum_release_age = "3d", components = ["x"] }'
            ]
        },
    ),
    RenderCase(
        "override-replaces-components-wholesale",  # lists replace, maps merge
        {
            "foo": {
                "on": ["darwin", "linux"],
                "via": "mise",
                "mise": {"components": ["a", "b"]},
                "overrides": [{"when": "linux", "mise": {"components": ["c"]}}],
            }
        },
        {("mise_tools", "linux-arm64"): ['"foo" = { version = "latest", components = ["c"] }']},
    ),
    RenderCase(
        "override-replaces-backend-block",
        {
            "foo": {
                "on": ["darwin"],
                "via": "mise",
                "mise": {"version": "2"},
                "overrides": [{"when": "darwin", "mise": {"name": "npm:foo"}}],
            }
        },
        {("mise_tools", "darwin-arm64"): ['"npm:foo" = "latest"']},
    ),
    RenderCase(
        "name-defaults-to-key-and-the-backend-block-renames",
        {
            "fd": {"on": ["darwin", "linux"], "dnf": {"name": "fd-find"}},
            "macism": {"on": ["darwin"], "brew": {"name": "laishulu/homebrew/macism"}},
            "gopls": {
                "on": ["darwin"],
                "via": "mise",
                "mise": {"name": "go:golang.org/x/tools/gopls"},
            },
        },
        {
            ("brewfile", "darwin-arm64"): ['brew "fd"', 'brew "laishulu/homebrew/macism"'],
            ("dnf_list", "linux-arm64"): ["fd-find"],
            ("mise_tools", "darwin-arm64"): ['"go:golang.org/x/tools/gopls" = "latest"'],
        },
    ),
    RenderCase(
        "cask-renders-cask-line-not-brew",
        {"ghostty": {"on": ["darwin"], "brew": {"cask": "ghostty"}}},
        {("brewfile", "darwin-arm64"): ['cask "ghostty"']},
    ),
    RenderCase(
        "both-system-blocks-may-coexist-and-each-platform-reads-its-own",
        {
            "starship": {
                "on": ["darwin", "linux"],
                "brew": {"name": "starship-formula"},
                "dnf": {"copr": "atim/starship"},
            }
        },
        {
            ("brewfile", "darwin-arm64"): ['brew "starship-formula"'],
            ("dnf_list", "linux-arm64"): ["starship"],
            ("dnf_repos", "linux-arm64"): ["copr atim/starship"],
            ("dnf_repos", "darwin-arm64"): [],
        },
    ),
    RenderCase(
        "os-arch-tag-matches-only-that-arch",
        {"foo": {"on": ["darwin/amd64"]}},
        {("brewfile", "darwin-amd64"): ['brew "foo"'], ("brewfile", "darwin-arm64"): []},
    ),
    RenderCase(
        "override-when-os-changes-backend",
        {
            "uv": {
                "on": ["darwin", "linux"],
                "via": "mise",
                "overrides": [{"when": "linux", "via": "system"}],
            }
        },
        {("mise_tools", "linux-arm64"): [], ("dnf_list", "linux-arm64"): ["uv"]},
    ),
    RenderCase(
        "overrides-merge-in-list-order",
        {
            "foo": {
                "on": ["darwin"],
                "via": "mise",
                "mise": {"version": "1"},
                "overrides": [
                    {"when": "darwin", "mise": {"version": "2"}},
                    {"when": "darwin/arm64", "mise": {"version": "3"}},
                ],
            }
        },
        {
            ("mise_tools", "darwin-arm64"): ['"foo" = "3"'],
            ("mise_tools", "darwin-amd64"): ['"foo" = "2"'],
        },
    ),
    RenderCase(
        "override-may-switch-backend-and-bring-that-backends-block",
        {
            "foo": {
                "on": ["darwin", "linux"],
                "via": "mise",
                "mise": {"version": "1"},
                "overrides": [
                    {"when": "darwin/arm64", "mise": {"version": "2"}},
                    {"when": "linux", "via": "system", "dnf": {"name": "foo-bin", "copr": "a/b"}},
                ],
            }
        },
        {("dnf_list", "linux-arm64"): ["foo-bin"], ("dnf_repos", "linux-arm64"): ["copr a/b"]},
    ),
    RenderCase(
        "override-switches-brew-flavour",  # a deciding field replaces, it does not pile up
        {
            "foo": {
                "on": ["darwin"],
                "brew": {"name": "foo-formula"},
                "overrides": [{"when": "darwin/amd64", "brew": {"cask": "foo-app"}}],
            }
        },
        {("brewfile", "darwin-amd64"): ['cask "foo-app"']},
    ),
    RenderCase(
        "override-replaces-dnf-block",
        {
            "a": {
                "on": ["linux"],
                "dnf": {"copr": "x/y"},
                "overrides": [{"when": "linux/arm64", "dnf": {"repofile": "https://x/y.repo"}}],
            },
            "b": {
                "on": ["linux"],
                "dnf": {"copr": "x/y"},
                "overrides": [{"when": "linux", "dnf": {"name": "b2"}}],
            },
        },
        {
            ("dnf_repos", "linux-arm64"): ["repofile https://x/y.repo"],
            ("dnf_list", "linux-arm64"): ["a", "b2"],
        },
    ),
    RenderCase(
        "overrides-apply-cumulatively-in-order",  # the second only makes sense after the first
        {
            "foo": {
                "on": ["darwin", "linux"],
                "via": "mise",
                "overrides": [
                    {"when": "linux", "via": "system"},
                    {"when": "linux/arm64", "dnf": {"copr": "a/b"}},
                ],
            }
        },
        {("dnf_repos", "linux-arm64"): ["copr a/b"]},
    ),
    RenderCase(
        "dnf-repos-lists-copr-and-repofile-only-for-packages-installed-here-via-system",
        {
            "starship": {"on": ["darwin", "linux"], "dnf": {"copr": "atim/starship"}},
            "vendored": {"on": ["linux"], "dnf": {"repofile": "https://vendor/x.repo"}},
            "mac-only": {"on": ["darwin"], "dnf": {"copr": "nope/nope"}},
        },
        {
            ("dnf_repos", "linux-arm64"): [
                "copr atim/starship",
                "repofile https://vendor/x.repo",
            ]
        },
    ),
    RenderCase(
        "completions-render-command-then-recipe-only-where-the-package-installs",
        {
            "kubectl": {
                "on": ["darwin"],
                "via": "mise",
                "completions": {"kubectl": "kubectl completion zsh"},
            },
            "plain": {"on": ["darwin", "linux"], "via": "mise"},
        },
        {
            ("completions", "darwin-arm64"): ["kubectl kubectl completion zsh"],
            ("completions", "linux-arm64"): [],
        },
    ),
    RenderCase(
        "completions-map-renders-one-line-per-command-sorted-and-keeps-shell-syntax",
        {
            "rust": {
                "on": ["darwin"],
                "via": "mise",
                "completions": {
                    "rustup": "rustup completions zsh rustup",
                    "cargo": "x | grep -q '^n' && clap_stub cargo 'C=zsh cargo' || y",
                },
            }
        },
        {
            ("completions", "darwin-arm64"): [
                "cargo x | grep -q '^n' && clap_stub cargo 'C=zsh cargo' || y",
                "rustup rustup completions zsh rustup",
            ]
        },
    ),
    RenderCase(
        "mise-completions-map-the-mise-name-to-sorted-commands-where-the-package-installs",
        {
            "hugo": {
                "on": ["darwin", "linux"],
                "via": "mise",
                "mise": {"name": "hugo-extended"},
                "completions": {"hugo": "hugo completion zsh"},
            },
            "rust": {
                "on": ["linux"],
                "via": "mise",
                "completions": {"rustup": "rustup completions zsh rustup", "cargo": "y"},
            },
        },
        {
            ("mise_completions", "linux-arm64"): ["hugo-extended hugo", "rust cargo rustup"],
            ("mise_completions", "darwin-arm64"): ["hugo-extended hugo"],
        },
    ),
    RenderCase(
        # their installs never fire mise's hook; the full refresh still generates theirs
        "mise-completions-skip-other-backends-that-completions-keeps",
        {
            "mise": {"on": ["darwin"], "completions": {"mise": "mise completion zsh"}},
            "ruff": {"on": ["darwin"], "via": "uv", "completions": {"ruff": "x"}},
            "plain": {"on": ["darwin"], "via": "mise"},
        },
        {
            ("mise_completions", "darwin-arm64"): [],
            ("completions", "darwin-arm64"): ["mise mise completion zsh", "ruff x"],
        },
    ),
    RenderCase(
        "uv-without-name-or-version-renders-the-key",
        {"foo": {"on": ["darwin"], "via": "uv"}},
        {("uv_tools", "darwin-arm64"): ["foo"]},
    ),
    RenderCase(
        "a-formula-and-a-cask-may-share-a-name",  # two namespaces in a Brewfile
        {"app": {"on": ["darwin"], "brew": {"cask": "x"}}, "x": {"on": ["darwin"]}},
        {("brewfile", "darwin-arm64"): ['cask "x"', 'brew "x"']},
    ),
    RenderCase(
        "a-name-may-repeat-on-other-machines-and-other-backends",
        {
            "a": {"on": ["darwin/arm64"], "via": "mise", "mise": {"name": "t"}},
            "b": {"on": ["darwin/amd64"], "via": "mise", "mise": {"name": "t"}},
            "t": {"on": ["darwin"], "via": "uv"},
        },
        {("mise_tools", "darwin-arm64"): ['"t" = "latest"']},
    ),
    RenderCase(
        "lazy-completions-render-as-quoted-zsh-words-and-survive-a-via-switch",
        {
            "a": {
                "on": ["darwin"],
                "lazy_completions": {"c": "c gen 'zsh'"},
                "overrides": [{"when": "darwin/amd64", "via": "mise"}],
            },
        },
        {
            ("lazy_completions", "darwin-arm64"): ["""c 'c gen '"'"'zsh'"'"''"""],
            ("lazy_completions", "darwin-amd64"): ["""c 'c gen '"'"'zsh'"'"''"""],
            ("completions", "darwin-arm64"): [],
        },
    ),
    RenderCase(
        "a-command-may-have-a-different-recipe-on-each-machine",
        {
            "a": {"on": ["darwin/arm64"], "completions": {"c": "a-recipe"}},
            "b": {"on": ["darwin/amd64"], "via": "mise", "completions": {"c": "b-recipe"}},
        },
        {("completions", "darwin-amd64"): ["c b-recipe"]},
    ),
    RenderCase(  # a tool that updates itself unasked, like mise with auto_update
        "upstream-without-an-update-installs-but-renders-no-update",
        {
            "boot": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {"command": "i", "creates": "$HOME/b"},
            }
        },
        {("upstream_updates", "darwin-arm64"): []},
    ),
    RenderCase(
        "upstream-renders-its-command-guarded-by-what-it-creates",
        {
            "boot": {
                "on": ["darwin", "linux"],
                "via": "upstream",
                "upstream": {
                    "command": "curl https://x/install.sh | sh",
                    "creates": "$HOME/b",
                    "update": "b self update",
                },
            }
        },
        {
            ("upstream_installs", "darwin-arm64"): [
                '[ -x "$HOME/b" ] || curl https://x/install.sh | sh'
            ],
            ("upstream_updates", "darwin-arm64"): ['if [ -x "$HOME/b" ]; then b self update; fi'],
        },
    ),
    RenderCase(  # each installer takes the version its own way; the entry says where
        "upstream-pinned-fills-its-version-where-the-entry-names-it",
        {
            "boot": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {
                    "version": "1.2.3",
                    "command": "curl https://x/i.sh | sh -s -- --version={version} && b gc {version}",
                    "creates": "$HOME/v/{version}/b",
                },
            }
        },
        {
            ("upstream_installs", "darwin-arm64"): [
                '[ -x "$HOME/v/1.2.3/b" ] || curl https://x/i.sh | sh -s -- --version=1.2.3'
                " && b gc 1.2.3"
            ]
        },
    ),
    RenderCase(
        "env-field-accepts-string-or-list-and-combines-with-os-arch",
        {
            "all-linux": {"on": ["linux"]},
            "native-str": {"on": ["darwin", "linux"], "env": "native"},
            "orb-list": {"on": ["linux"], "env": ["orbstack"]},
            "both-list": {"on": ["linux"], "env": ["native", "orbstack"]},
            "orb-arm64": {"on": ["linux/arm64"], "env": "orbstack"},
        },
        {
            ("brewfile", "darwin-arm64"): ['brew "native-str"'],
            ("dnf_list", "linux-arm64"): ["all-linux", "both-list", "native-str"],
            ("dnf_list", "linux-amd64"): ["all-linux", "both-list", "native-str"],
            ("dnf_list", "linux-arm64-orbstack"): [
                "all-linux",
                "both-list",
                "orb-arm64",
                "orb-list",
            ],
            ("dnf_list", "linux-amd64-orbstack"): ["all-linux", "both-list", "orb-list"],
        },
    ),
    RenderCase(
        "override-env-filters-independently-of-when",
        {
            "tool": {
                "on": ["linux"],
                "via": "mise",
                "overrides": [
                    {"when": "linux/arm64", "env": "orbstack", "mise": {"version": "orb-arm64"}}
                ],
            }
        },
        {
            ("mise_tools", "linux-arm64"): ['"tool" = "latest"'],
            ("mise_tools", "linux-arm64-orbstack"): ['"tool" = "orb-arm64"'],
            ("mise_tools", "linux-amd64-orbstack"): ['"tool" = "latest"'],
        },
    ),
]


@pytest.mark.parametrize(
    ("packages", "artifact", "machine", "want"),
    [
        pytest.param(c.packages, artifact, machine, want, id=f"{c.id}:{artifact}@{machine}")
        for c in RENDER_CASES
        for (artifact, machine), want in c.expect.items()
    ],
)
def test_render(packages: Mapping[str, Any], artifact: str, machine: str, want: list[str]):
    assert lines(inventory(packages), artifact, machine) == want


def test_no_packages_renders_nothing():
    inv = inventory({})
    assert {m: render_machine(inv, m) for m in MACHINES} == {
        m: dict.fromkeys([*ARTIFACTS, SKILLS_ARTIFACT], "") for m in MACHINES
    }


# --- validation ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Reject:
    id: str
    packages: Mapping[str, Any]
    match: str  # substring that must appear in InventoryError (path or reason)
    machines: Mapping[str, Any] | None = None  # in place of the synthetic machines
    resolve: str | None = None  # a machine to resolve once the inventory is built
    load: bool = False


REJECTS = [
    Reject("package-not-a-map", {"foo": "brew"}, "packages.foo"),
    Reject("on-tag-not-a-string", {"foo": {"on": [1]}}, "tags are strings"),
    Reject(
        "env-unknown-string",
        {"foo": {"on": ["linux"], "env": "docker"}},
        "unknown env 'docker'",
        load=True,
    ),
    Reject(
        "env-empty-list",
        {"foo": {"on": ["linux"], "env": []}},
        "env list cannot be empty",
        load=True,
    ),
    Reject(
        "env-unknown-list-item",
        {"foo": {"on": ["linux"], "env": ["native", "docker"]}},
        "unknown env 'docker'",
        load=True,
    ),
    Reject(
        "env-orbstack-never-matches-darwin",
        {"foo": {"on": ["darwin"], "env": "orbstack"}},
        "env ['orbstack'] never matches ['darwin']",
        load=True,
    ),
    Reject(
        "env-orbstack-with-darwin-and-linux-flags-dead-darwin",
        {"foo": {"on": ["darwin", "linux"], "env": "orbstack"}},
        "env ['orbstack'] never matches ['darwin']",
        load=True,
    ),
    Reject(
        "override-env-orbstack-never-matches-darwin",
        {
            "foo": {
                "on": ["darwin", "linux"],
                "overrides": [{"when": "darwin", "env": "orbstack", "via": "mise"}],
            }
        },
        "env ['orbstack'] never matches 'darwin'",
        load=True,
    ),
    Reject(
        "machine-arch-invalid",
        {},
        "machines.x.arch",
        machines={"x": {"platform": "brewhost", "arch": "x86"}},
        load=True,
    ),
    Reject(
        "machine-env-invalid",
        {},
        "machines.x.env",
        machines={"x": {"platform": "dnfhost", "arch": "arm64", "env": "docker"}},
        load=True,
    ),
    Reject(
        "machine-env-orbstack-on-darwin",
        {},
        "machines.x: env 'orbstack' is not valid on 'darwin'",
        machines={"x": {"platform": "brewhost", "arch": "arm64", "env": "orbstack"}},
        load=True,
    ),
    Reject("resolved-on-an-undeclared-machine", {}, "machines.nope: not declared", resolve="nope"),
    # --- one thing installed once, one completion generated once, per machine
    Reject(
        "two-packages-install-one-formula",
        {"a": {"on": ["darwin"], "brew": {"name": "x"}}, "x": {"on": ["darwin"]}},
        "packages.x: brew formula 'x' on darwin-arm64 is already installed by packages.a",
        load=True,
    ),
    Reject(  # a clash is per machine: on darwin/arm64 only b installs it
        "two-packages-install-one-cask-on-the-machine-both-reach",
        {
            "a": {"on": ["darwin/amd64"], "brew": {"cask": "y"}},
            "b": {"on": ["darwin"], "brew": {"cask": "y"}},
        },
        "packages.b: brew cask 'y' on darwin-amd64 is already installed by packages.a",
    ),
    Reject(  # the source is where dnf gets it, not what it installs
        "one-rpm-from-two-sources",
        {"a": {"on": ["linux"], "dnf": {"name": "x", "copr": "o/p"}}, "x": {"on": ["linux"]}},
        "packages.x: dnf package 'x' on linux-arm64 is already installed by packages.a",
    ),
    Reject(  # two keys of one [tools] table
        "one-mise-tool-twice",
        {
            "a": {"on": ["linux"], "via": "mise", "mise": {"name": "npm:t"}},
            "b": {"on": ["linux"], "via": "mise", "mise": {"name": "npm:t", "version": "2"}},
        },
        "packages.b: mise tool 'npm:t' on linux-arm64 is already installed by packages.a",
    ),
    Reject(  # two different lines, one tool
        "one-uv-tool-at-two-versions",
        {
            "a": {"on": ["darwin"], "via": "uv", "uv": {"name": "t", "version": "1"}},
            "b": {"on": ["darwin"], "via": "uv", "uv": {"name": "t", "version": "2"}},
        },
        "packages.b: uv tool 't' on darwin-arm64 is already installed by packages.a",
    ),
    Reject(  # two installers, one executable
        "one-upstream-executable-twice",
        {
            "a": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {"command": "a", "creates": "x"},
            },
            "b": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {"command": "b", "creates": "x"},
            },
        },
        "packages.b: upstream executable 'x' on darwin-arm64 is already installed by packages.a",
    ),
    Reject(  # checked on the resolved package, so an override's rename counts
        "a-clash-an-override-makes",
        {
            "a": {"on": ["darwin"]},
            "b": {"on": ["darwin"], "overrides": [{"when": "darwin/amd64", "brew": {"name": "a"}}]},
        },
        "packages.b: brew formula 'a' on darwin-amd64 is already installed by packages.a",
    ),
    Reject(  # both would write the one _c file
        "two-packages-generate-one-commands-completion",
        {
            "a": {"on": ["darwin"], "completions": {"c": "x"}},
            "b": {"on": ["darwin"], "via": "mise", "completions": {"c": "y"}},
        },
        "packages.b.completions.c: the completion for 'c' on darwin-arm64 is already generated"
        " by packages.a",
    ),
    Reject(
        "a-lazy-and-a-generated-completion-for-one-command",
        {
            "a": {"on": ["darwin"], "completions": {"c": "x"}},
            "b": {"on": ["darwin"], "via": "mise", "lazy_completions": {"c": "y"}},
        },
        "packages.b.lazy_completions.c: the completion for 'c' on darwin-arm64 is already"
        " generated by packages.a",
    ),
    Reject(
        "one-package-declares-a-command-both-ways",
        {"a": {"on": ["darwin"], "completions": {"c": "x"}, "lazy_completions": {"c": "x"}}},
        "lazy_completions.c: already in completions",
    ),
    # --- the shape of one package
    Reject("unknown-key", {"foo": {"on": ["darwin"], "nope": "1"}}, "nope"),
    Reject("on-unknown-tag", {"oops": {"on": ["mars"]}}, "unknown tag 'mars'", load=True),
    Reject(
        "on-known-os-unknown-arch",
        {"foo": {"on": ["darwin/x86_64"]}},
        "unknown tag 'darwin/x86_64'",
    ),
    Reject(
        "via-invalid",
        {"foo": {"on": ["darwin"], "via": "pip"}},
        "via must be system|mise|uv|upstream",
        load=True,
    ),
    Reject(
        "mise-block-on-a-system-package",
        {"foo": {"on": ["darwin"], "mise": {"version": "1"}}},
        "mise",
    ),
    Reject(
        "upstream-without-a-command", {"foo": {"on": ["darwin"], "via": "upstream"}}, "upstream"
    ),
    Reject(
        "upstream-without-what-it-creates",
        {"foo": {"on": ["darwin"], "via": "upstream", "upstream": {"command": "x"}}},
        "creates",
    ),
    Reject(
        "upstream-creates-that-escapes-its-quotes",
        {
            "foo": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {"command": "x", "creates": 'a" b'},
            }
        },
        "rendered inside sh double quotes",
    ),
    Reject(
        "upstream-pinned-but-creates-ignores-the-pin",
        {
            "foo": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {"version": "1", "command": "i {version}", "creates": "$HOME/b"},
            }
        },
        "['creates'] never name {version}",
    ),
    Reject(
        "upstream-pinned-but-the-command-ignores-the-pin",
        {
            "foo": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {"version": "1", "command": "i", "creates": "$HOME/{version}/b"},
            }
        },
        "['command'] never name {version}",
    ),
    Reject(
        "upstream-pinned-with-an-update",
        {
            "foo": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {
                    "version": "1",
                    "command": "i {version}",
                    "creates": "$HOME/{version}/b",
                    "update": "b up",
                },
            }
        },
        "a pinned tool has no update",
    ),
    Reject(
        "upstream-names-a-version-it-does-not-set",
        {
            "foo": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {"command": "i {version}", "creates": "$HOME/b"},
            }
        },
        "no version is set",
    ),
    Reject(
        "upstream-spells-the-placeholder-as-sh",
        {
            "foo": {
                "on": ["darwin"],
                "via": "upstream",
                "upstream": {
                    "version": "1",
                    "command": "i ${version}",
                    "creates": "$HOME/{version}/b",
                },
            }
        },
        "spell the placeholder {version}",
    ),
    Reject(
        "brew-is-a-formula-or-a-cask-not-both",
        {"foo": {"on": ["darwin"], "brew": {"name": "a", "cask": "b"}}},
        "a formula ({ name }) or a cask ({ cask }), not both",
    ),
    Reject(
        "dnf-has-one-source",
        {"foo": {"on": ["linux"], "dnf": {"copr": "a/b", "repofile": "https://x/y.repo"}}},
        "the standard repos ({ name }), a COPR ({ copr }) or a .repo file ({ repofile }), one",
    ),
    Reject(
        "unknown-key-inside-a-union-block-is-named",
        {"foo": {"on": ["linux"], "dnf": {"nope": "1"}}},
        "nope",
    ),
    Reject(
        "override-missing-when", {"foo": {"on": ["darwin"], "overrides": [{"via": "mise"}]}}, "when"
    ),
    Reject(
        "override-unknown-tag",
        {"foo": {"on": ["darwin"], "overrides": [{"when": "mars"}]}},
        "unknown tag 'mars'",
        load=True,
    ),
    Reject(
        "override-of-on",
        {"foo": {"on": ["darwin"], "overrides": [{"when": "linux", "on": ["linux"]}]}},
        "on",
    ),
    Reject(
        "override-via-invalid",
        {"foo": {"on": ["darwin"], "overrides": [{"when": "linux", "via": "pip"}]}},
        "via",
    ),
    Reject(
        "override-that-matches-nothing-is-still-checked",
        {
            "foo": {
                "on": ["darwin"],
                "overrides": [{"when": "linux/amd64", "mise": {"version": "1"}}],
            }
        },
        "no mise block on a `via: system` package",
    ),
    Reject(
        "components-empty",
        {"foo": {"on": ["darwin"], "via": "mise", "mise": {"components": []}}},
        "components",
    ),
    Reject(
        "completions-recipe-empty",
        {"foo": {"on": ["darwin"], "completions": {"foo": ""}}},
        "completions",
    ),
    Reject(
        "completions-not-overridable",
        {"foo": {"on": ["darwin"], "overrides": [{"when": "linux", "completions": {"foo": "x"}}]}},
        "completions",
    ),
]


def _from_files(r: Reject, tmp_path: Path) -> Inventory:
    data = Path(shutil.copytree(FIXTURE_DATA, tmp_path / ".chezmoidata"))
    write_table(data / "packages.toml", "packages", r.packages)
    if r.machines is not None:
        write_table(data / "machines.toml", "machines", r.machines)
    return Inventory.load(data)


@pytest.mark.parametrize(
    ("r", "entry"),
    [
        pytest.param(r, entry, id=f"{r.id}-{entry}")
        for r in REJECTS
        for entry in ("constructor", "load")
        if entry == "constructor" or r.load
    ],
)
def test_validation_rejects(r: Reject, entry: str, tmp_path: Path):
    with pytest.raises(InventoryError) as e:
        inv = (
            inventory(r.packages, r.machines)
            if entry == "constructor"
            else _from_files(r, tmp_path)
        )
        if r.resolve is not None:
            inv.resolved(r.resolve)
    assert r.match in str(e.value)


def test_machine_must_name_a_declared_platform():
    with pytest.raises(InventoryError, match="machines.x: unknown platform 'nope'"):
        Inventory.from_raw(
            {"macos": {"os": "darwin", "system": "brew"}},
            {"x": {"platform": "nope", "arch": "arm64"}},
            {},
        )


def test_load_rejects_a_stray_top_level_table(source: Path, tmp_path: Path):
    """A misspelt table would otherwise vanish silently: every document is checked whole."""
    src = _source_copy(source, tmp_path)
    with (src / ".chezmoidata" / "machines.toml").open("a") as f:
        f.write('\n[machine]\nlaptop = { platform = "macos", arch = "arm64" }\n')
    with pytest.raises(InventoryError, match="machine: Extra inputs are not permitted"):
        Inventory.load(src / ".chezmoidata")


def test_platform_system_manager_is_one_we_render_for():
    with pytest.raises(
        InventoryError, match="platforms.debian.system: Input should be 'brew' or 'dnf'"
    ):
        Inventory.from_raw({"debian": {"os": "linux", "system": "apt"}}, {}, {})


# --- the local layer: packages.local.toml -------------------------------------------------------


def _local_data(tmp_path: Path, local: str) -> Path:
    """The synthetic data files with a packages.local.toml beside them."""
    data = Path(shutil.copytree(FIXTURE_DATA, tmp_path / ".chezmoidata"))
    (data / LOCAL_PACKAGES).write_text(local)
    return data


def test_local_layer_adds_packages(tmp_path: Path):
    inv = Inventory.load(_local_data(tmp_path, '[packages.extra]\non = ["darwin"]\n'))
    for m in MACHINES:
        assert ('brew "extra"' in lines(inv, "brewfile", m)) == (_os(m) == "darwin")


def test_local_entry_replaces_the_tracked_one_whole(tmp_path: Path):
    """Like mise.local.toml: a key the local file declares means what the local file says,
    nothing of the tracked entry carries over — not its `on`, its backend, its completions."""
    inv = Inventory.load(_local_data(tmp_path, '[packages.kit]\non = ["darwin"]\n'))
    for m in MACHINES:
        on_darwin = _os(m) == "darwin"
        assert ('brew "kit"' in lines(inv, "brewfile", m)) == on_darwin
        assert not any(line.startswith('"kit" ') for line in lines(inv, "mise_tools", m))
        assert not any(line.startswith("kitc ") for line in lines(inv, "completions", m))


def test_local_entries_are_checked_like_tracked_ones(tmp_path: Path):
    with pytest.raises(InventoryError, match="unknown tag 'mars'"):
        Inventory.load(_local_data(tmp_path, '[packages.oops]\non = ["mars"]\n'))


def test_local_file_rejects_a_stray_top_level_table(tmp_path: Path):
    with pytest.raises(InventoryError, match="package: Extra inputs are not permitted"):
        Inventory.load(_local_data(tmp_path, '[package.extra]\non = ["darwin"]\n'))


# --- skills: a package's own, and the groups of skills.toml -------------------------------------

KIT = {"repo": "o/kit", "paths": ["skills/kit"]}


def test_a_packages_skills_go_wherever_the_package_goes():
    inv = inventory({"foo": {"on": ["linux"], "env": "orbstack", "via": "mise", "skills": [KIT]}})
    want = ['"kit" = { source = "github:o/kit", path = "skills/kit" }']
    for m in MACHINES:
        assert skill_lines(inv, m) == (want if m.endswith("-orbstack") else []), m


def test_a_packages_skills_survive_an_override_that_switches_its_backend():
    inv = inventory(
        {
            "foo": {
                "on": ["darwin", "linux"],
                "skills": [KIT],
                "overrides": [{"when": "linux", "via": "mise"}],
            }
        }
    )
    assert {m: len(skill_lines(inv, m)) for m in MACHINES} == dict.fromkeys(MACHINES, 1)


def test_a_group_places_itself_and_every_path_is_a_skill_named_after_its_directory():
    inv = inventory(
        {},
        skills={
            "g": {
                "on": ["darwin/arm64"],
                "repo": "o/r",
                "ref": "v2",
                "paths": ["skills/zeta", "nested/dir/alpha"],
            }
        },
    )
    assert skill_lines(inv, "darwin-arm64") == [
        '"alpha" = { source = "github:o/r", path = "nested/dir/alpha", ref = "v2" }',
        '"zeta" = { source = "github:o/r", path = "skills/zeta", ref = "v2" }',
    ]
    assert skill_lines(inv, "darwin-amd64") == []


@pytest.mark.parametrize(
    ("packages", "skills", "match"),
    [
        pytest.param(
            {"a": {"on": ["darwin"], "skills": [KIT]}, "b": {"on": ["darwin"], "skills": [KIT]}},
            {},
            "packages.b.skills.0: the skill 'kit' on darwin-arm64 is already installed by"
            " packages.a.skills.0",
            id="two-packages-one-name",
        ),
        pytest.param(
            {"a": {"on": ["linux"], "skills": [KIT]}},
            {"g": {"on": ["linux"], "repo": "x/y", "paths": ["elsewhere/kit"]}},
            "skills.g: the skill 'kit' on linux-arm64 is already installed by packages.a.skills.0",
            id="a-group-and-a-package-one-name",
        ),
        pytest.param(
            {"a": {"on": ["darwin"], "skills": [{"repo": "o/r", "paths": ["a/kit", "b/kit"]}]}},
            {},
            "paths name the skill 'kit' more than once",
            id="one-source-one-name-twice",
        ),
        pytest.param({"a": {"on": ["darwin"], "skills": []}}, {}, "skills", id="empty-list"),
        pytest.param(
            {"a": {"on": ["darwin"], "skills": [{"repo": "o/r", "paths": []}]}},
            {},
            "paths",
            id="no-paths",
        ),
        pytest.param(
            {"a": {"on": ["darwin"], "skills": [{"repo": "github:o/r", "paths": ["s/k"]}]}},
            {},
            "repo",
            id="repo-is-owner-slash-name",
        ),
        pytest.param(
            {"a": {"on": ["darwin"], "skills": [{"repo": "o/r", "paths": ["skills/../k"]}]}},
            {},
            "a directory inside the repository",
            id="path-stays-inside-the-repo",
        ),
        pytest.param(
            {"a": {"on": ["darwin"], "skills": [KIT | {"on": ["darwin"]}]}},
            {},
            "Extra inputs are not permitted",
            id="a-packages-skills-take-no-placement",
        ),
        pytest.param({}, {"g": KIT}, "skills.g.on", id="a-group-needs-on"),
        pytest.param(
            {},
            {"g": KIT | {"on": ["darwin"], "env": "orbstack"}},
            "never matches ['darwin']",
            id="a-groups-env-reaches-its-tags",
        ),
    ],
)
def test_skill_validation_rejects(
    packages: Mapping[str, Any], skills: Mapping[str, Any], match: str
):
    with pytest.raises(InventoryError) as e:
        inventory(packages, skills=skills)
    assert match in str(e.value)


def test_two_machines_may_each_install_a_skill_of_the_same_name():
    """A name is taken per machine: skills of one name that never meet do not collide."""
    inv = inventory(
        {"a": {"on": ["darwin"], "skills": [KIT]}},
        skills={"g": {"on": ["linux"], "repo": "x/y", "paths": ["other/kit"]}},
    )
    assert skill_lines(inv, "darwin-arm64") != skill_lines(inv, "linux-arm64")


# --- real data ----------------------------------------------------------------------------------


def test_real_data_compiles_every_artifact_for_every_declared_machine():
    """All the real data is held to: it passes every check the compiler makes."""
    real = Inventory.load(DATA)
    rendered = json.loads(render_data(real))["rendered"]
    assert set(rendered) == set(real.machines)
    assert all(set(arts) == {*ARTIFACTS, SKILLS_ARTIFACT} for arts in rendered.values())


def test_real_data_is_the_only_chezmoidata_in_the_source():
    """chezmoi reads every `.chezmoidata` directory or `.chezmoidata.<format>` file in the source
    tree, ignored paths included, and merges them over the real data: a test fixture named so
    once pointed every XDG base directory at the fixture's values."""
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout.split("\0")

    def is_data(path: Path) -> bool:
        return ".chezmoidata" in path.parent.parts or path.name.startswith(".chezmoidata.")

    strays = [
        p
        for p in tracked
        if p and is_data(Path(p)) and Path(p).parent != DATA.relative_to(REPO_ROOT)
    ]
    assert strays == []


# --- the synthetic source: what the consumer tests can rely on ----------------------------------

# Artifacts only one kind of system package manager fills; every other artifact, any machine can.
SYSTEM_ONLY = {"brewfile": "brew", "dnf_list": "dnf", "dnf_repos": "dnf"}


def holds(artifact: str, machine: str) -> bool:
    system = SYSTEM_ONLY.get(artifact)
    return system is None or SYN.platforms[SYN.machines[machine].platform].system == system


@pytest.mark.parametrize("artifact", ARTIFACTS)
def test_fixture_artifact_is_non_empty_and_machine_specific_wherever_it_can_be(artifact: str):
    """The premise of every consumer test below. An empty artifact makes `heredoc == lines`
    compare [] with [], and two machines with the same copy let a template that read the wrong
    machine's directory pass."""
    texts = {m: render(artifact, SYN.resolved(m)) for m in MACHINES}
    held = {m: t for m, t in texts.items() if holds(artifact, m)}
    assert held and all(held.values()), [m for m, t in held.items() if not t]
    assert len(set(held.values())) == len(held), "two machines share one copy"
    assert all(t == "" for m, t in texts.items() if m not in held)


def test_fixture_skills_are_non_empty_and_machine_specific():
    """The same premise, for the skills artifact: it comes from two files, and a machine that
    read only one of them, or another machine's copy, has to differ."""
    texts = {m: render_skills(SYN.skills(m)) for m in MACHINES}
    assert all(texts.values())
    assert len(set(texts.values())) == len(texts), "two machines share one copy"
    for m in MACHINES:
        declared = {s.declared.split(".")[0] for s in SYN.skills(m)}
        assert declared == {"packages", "skills"}, m


# --- .chezmoidata.json: compiled data loaded natively by chezmoi --------------------------------


def _artifact_tmpl(tmp_path: Path, artifact: str) -> Path:
    tmpl = tmp_path / "t.tmpl"
    tmpl.write_text(f"{{{{ (index .rendered .machine).{artifact} }}}}")
    return tmpl


def _rendered_with_local(source: Path, tmp_path: Path, local: str) -> Path:
    src = _source_copy(source, tmp_path)
    (src / ".chezmoidata" / LOCAL_PACKAGES).write_text(local)
    assert main(["all", "--root", str(src)]) == 0
    return src


def test_rendered_data_serves_local_packages_layer(source: Path, tmp_path: Path):
    """Rendering after adding packages.local.toml updates .chezmoidata.json with the local entry."""
    src = _rendered_with_local(source, tmp_path, '[packages.extra]\non = ["darwin"]\n')
    got = chezmoi_render(_artifact_tmpl(tmp_path, "brewfile"), MACHINES[0], src)
    assert 'brew "extra"' in got.splitlines()


def test_undeclared_machine_fails_template_render(source: Path, tmp_path: Path):
    # 386 is a real GOARCH that model.py's Arch literal cannot spell, so no machines.toml
    # entry can ever make this machine a declared one.
    proc = chezmoi_execute(_artifact_tmpl(tmp_path, "brewfile"), source, "linux", "386")
    assert proc.returncode != 0
    assert "nil data" in proc.stderr or "no entry" in proc.stderr


# --- JSON Schemas: the types, for the editor ------------------------------------------------------


def schema_for(name: str) -> Any:  # jsonschema ships no types; a Draft202012Validator
    schema = json.loads((SCHEMA / f"{Path(name).stem}.json").read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


@pytest.mark.parametrize("name", list(DOCS))
def test_each_data_file_validates_against_its_schema(name: str):
    """The `#:schema` line at the top of each .chezmoidata file names this file."""
    first = (DATA / name).read_text().splitlines()[0]
    assert first == f"#:schema ../{SCHEMA_DIR}/{Path(name).stem}.json"
    schema_for(name).validate(load_data(DATA / name))


def test_no_schema_offers_the_editor_a_null_it_cannot_write():
    """`X | None` fields come out of pydantic as `anyOf: [{…}, {type: null}]`. TOML has no null,
    so leaving that branch in tells the editor `name = null` is a legal line in a file format
    that cannot express it — which is the whole reason _no_null exists."""
    # The rendered text, not a re-dump of it: json.dumps over a dict of strings escapes the
    # inner quotes, and `"null"` would never match.
    assert [name for name, text in schemas().items() if '"null"' in text] == []


SCHEMA_REJECTS = [
    ("mise-block-on-a-system-package", {"on": ["darwin"], "mise": {"version": "1"}}),
    ("brew-both-flavours", {"on": ["darwin"], "brew": {"name": "a", "cask": "b"}}),
    ("dnf-two-sources", {"on": ["linux"], "dnf": {"copr": "a/b", "repofile": "u"}}),
    ("unknown-tag", {"on": ["mars"]}),
    ("on-empty", {"on": []}),
    ("unknown-key", {"on": ["darwin"], "nope": 1}),
    ("override-of-on", {"on": ["darwin"], "overrides": [{"when": "linux", "on": ["linux"]}]}),
    ("bad-via", {"on": ["darwin"], "via": "pip"}),
    ("completions-empty", {"on": ["darwin"], "completions": {}}),
]


def test_packages_schema_accepts_what_the_types_accept():
    schema = schema_for("packages.toml")
    for c in RENDER_CASES:
        schema.validate({"packages": c.packages})


@pytest.mark.parametrize("package", [pytest.param(p, id=i) for i, p in SCHEMA_REJECTS])
def test_packages_schema_rejects_what_the_types_reject(package: Mapping[str, Any]):
    with pytest.raises(InventoryError):
        inventory({"foo": package})
    assert not schema_for("packages.toml").is_valid({"packages": {"foo": package}})


def test_write_tree_only_touches_what_changed_and_removes_what_left(tmp_path: Path):
    out = tmp_path / "out"
    files = {"a/x": "1\n", "b/y": "2\n", "c": "s\n"}
    assert sorted(write_tree(files, out)) == ["a/x", "b/y", "c"]
    before = (out / "a" / "x").stat().st_mtime_ns
    smaller = {"a/x": "1\n", "c": "t\n"}
    assert write_tree(smaller, out) == ["b/y", "c"]
    assert not (out / "b").exists() and (out / "a" / "x").stat().st_mtime_ns == before
    assert stale(smaller, out) == []


def test_write_if_changed_preserves_mtime_when_unchanged(tmp_path: Path):
    path = tmp_path / RENDERED_FILE
    assert write_if_changed('{"a": 1}\n', path) is True
    before = path.stat().st_mtime_ns
    assert write_if_changed('{"a": 1}\n', path) is False
    assert path.stat().st_mtime_ns == before
    assert write_if_changed('{"a": 2}\n', path) is True
    assert path.read_text() == '{"a": 2}\n'


def test_all_writes_both_outputs(source: Path, tmp_path: Path):
    """One `render` restores whatever was clobbered, in .chezmoidata.json and .schema/ alike."""
    src = _source_copy(source, tmp_path)
    dirty = (RENDERED_FILE, f"{SCHEMA_DIR}/machines.json")
    for rel in dirty:
        (src / rel).write_text("clobbered\n")
    assert main(["all", "--root", str(src)]) == 0
    for rel in dirty:
        assert (src / rel).read_text() == (source / rel).read_text()


def _outputs(src: Path) -> dict[str, str]:
    out = {
        str(p.relative_to(src)): p.read_text() for p in (src / SCHEMA_DIR).rglob("*") if p.is_file()
    }
    if (src / RENDERED_FILE).exists():
        out[RENDERED_FILE] = (src / RENDERED_FILE).read_text()
    return out


def test_all_on_broken_data_writes_neither_output(source: Path, tmp_path: Path):
    """The schema tree needs no data and could be written; `all` still writes nothing when
    the data does not parse, so a failed run leaves no half-updated state behind."""
    src = _source_copy(source, tmp_path)
    for rel in (RENDERED_FILE, f"{SCHEMA_DIR}/machines.json"):
        (src / rel).write_text("clobbered\n")
    (src / SCHEMA_DIR / "zsh.json").unlink()
    with (src / ".chezmoidata" / "packages.toml").open("a") as f:
        f.write('\n[packages.oops]\non = ["mars"]\n')
    before = _outputs(src)
    assert main(["all", "--root", str(src)]) == 2
    assert _outputs(src) == before


def test_render_schema_needs_no_valid_data(source: Path, tmp_path: Path):
    """`uv run render schema` comes from the types alone: it still works — and `all` does not —
    while a data file is broken, which is when the editor needs the schema most."""
    src = _source_copy(source, tmp_path)
    with (src / ".chezmoidata" / "packages.toml").open("a") as f:
        f.write('\n[packages.oops]\non = ["mars"]\n')
    assert main(["all", "--root", str(src)]) == 2
    assert main(["schema", "--root", str(src)]) == 0
    assert sorted(p.name for p in (src / SCHEMA_DIR).iterdir()) == sorted(
        f"{Path(n).stem}.json" for n in DOCS
    )


# --- the consumers: scripts and configs that embed the artifacts --------------------------------

BASH = shutil.which("bash") or "/bin/bash"

# The machines a consumer test runs on: one per branch the template has. No consumer branches
# on arch, and test_install_script_renders_to_valid_shell already shows on every machine that
# templates read that machine's entry from .chezmoidata.json.
PER_OS = list({_os(m): m for m in MACHINES}.values())
ONE_MACHINE = MACHINES[:1]


def stub_bin(tmp_path: Path, scripts: Mapping[str, str]) -> Path:
    """A PATH directory holding one `#!/bin/sh` executable per name, with the given body."""
    stub = tmp_path / "bin"
    stub.mkdir(exist_ok=True)
    for name, body in scripts.items():
        (stub / name).write_text(f"#!/bin/sh\n{body}\n")
        (stub / name).chmod(0o755)
    return stub


def recorder(log: Path) -> str:
    """A stub body appending its argv, one call per line, to `log`."""
    return f'printf "%s\\n" "$*" >> "{log}"'


@pytest.mark.parametrize("machine", MACHINES)
def test_install_script_renders_to_valid_shell(machine: str, source: Path, tmp_path: Path):
    """System packages through this machine's package manager only, then the uv tools."""
    rendered = chezmoi_render(source / INSTALL_SCRIPT, machine, source)
    script = tmp_path / "install-packages.sh"
    script.write_text(rendered)
    check_shell(script)
    if _os(machine) == "darwin":
        assert "dnf" not in rendered
        pkg_block = rendered.split("brew bundle install --no-upgrade --file=-", 1)[1]
        assert heredoc(pkg_block, "EOF") == lines(SYN, "brewfile", machine)
    else:
        assert "brew" not in rendered
        repo_block = rendered.split("copr enable", 1)[1]
        assert heredoc(repo_block, "EOF") == lines(SYN, "dnf_repos", machine)
        pkg_block = rendered.split("xargs -r sudo dnf -y install", 1)[1]
        assert heredoc(pkg_block, "EOF") == lines(SYN, "dnf_list", machine)
    uv_block = rendered.split("uv tool install", 1)[1]
    assert heredoc(uv_block, "EOF") == lines(SYN, "uv_tools", machine)


@pytest.mark.parametrize("machine", PER_OS)
def test_install_script_settles_the_bootstrap_tools_between_the_packages_and_the_uv_tools(
    machine: str, source: Path
):
    """After the system packages, which is where the upstream installers' own dependencies
    come from on a Linux box; before `uv tool install`, which needs the uv they may supply."""
    rendered = chezmoi_render(source / INSTALL_SCRIPT, machine, source)
    want = lines(SYN, "upstream_installs", machine)
    assert heredoc(rendered.split('sh -c "$cmd"', 1)[1], "EOF") == want
    packages = "brew bundle install" if _os(machine) == "darwin" else "sudo dnf -y install"
    assert rendered.index(packages) < rendered.index('sh -c "$cmd"')
    assert rendered.index('sh -c "$cmd"') < rendered.index("uv tool install")


@pytest.mark.parametrize("machine", [m for m in PER_OS if _os(m) == "darwin"])
def test_a_failing_package_manager_does_not_skip_the_rest_of_the_apply(
    machine: str, source: Path, tmp_path: Path
):
    """An unbottled formula is routine on a Tier 3 Mac, and this is a `run_onchange_before_`
    script: aborting on one would skip the bootstrap tools, the uv tools, and every dotfile of
    the apply. The failure still has to reach chezmoi, so the script exits non-zero anyway.

    Run with the package manager stubbed to fail and `sh`/`uv` stubbed to record: what the
    later steps get called with is the behaviour, not the shell spelling that achieves it.
    """
    stub = stub_bin(
        tmp_path,
        {
            "brew": "exit 1",
            "sh": recorder(tmp_path / "sh.log"),
            "uv": recorder(tmp_path / "uv.log"),
        },
    )
    script = tmp_path / "install-packages.sh"
    script.write_text(chezmoi_render(source / INSTALL_SCRIPT, machine, source))
    proc = subprocess.run(
        [BASH, str(script)],
        env={"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode != 0, "a failed package must still reach chezmoi"
    assert (tmp_path / "sh.log").read_text().splitlines() == [
        f"-c {cmd}" for cmd in lines(SYN, "upstream_installs", machine)
    ], "bootstrap installers were skipped"
    assert (tmp_path / "uv.log").read_text().splitlines() == [
        f"tool install {spec}" for spec in lines(SYN, "uv_tools", machine)
    ], "uv tools were skipped"


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_mise_config_renders_the_tools_table(machine: str, source: Path):
    doc = tomllib.loads(chezmoi_render(source / MISE_CONFIG, machine, source))
    assert doc["tools"] == tomllib.loads("\n".join(lines(SYN, "mise_tools", machine)))
    assert "refresh-completions --changed" in doc["hooks"]["postinstall"], (
        "postinstall must stay on the changed-only path — a bare refresh regenerates "
        "every recipe after any mise install session, in any directory"
    )


@pytest.mark.parametrize("machine", MACHINES)
def test_mise_config_renders_the_skills_table_and_links_it(machine: str, source: Path):
    doc = tomllib.loads(chezmoi_render(source / MISE_CONFIG, machine, source))
    assert doc["skills"] == tomllib.loads("\n".join(skill_lines(SYN, machine)))
    assert doc["settings"]["skills"]["global_dirs"] == ["~/.agents/skills", "~/.claude/skills"]
    sync, _, completions = doc["hooks"]["postinstall"].partition(";")
    assert "skills sync -g --prune" in sync, (
        "the links follow every install session, also one that installed no tool: a skill "
        "that moved or left is not in $MISE_INSTALLED_TOOLS"
    )
    assert "MISE_INSTALLED_TOOLS" in completions


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_mise_config_sweeps_lazy_completions_after_an_uninstall(machine: str, source: Path):
    doc = tomllib.loads(chezmoi_render(source / MISE_CONFIG, machine, source))
    assert doc["hooks"]["postuninstall"].endswith('lazy-completions.zsh" sweep')


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_lazy_completions_file_renders_this_machines_recipes(
    machine: str, source: Path, tmp_path: Path
):
    script = tmp_path / "lazy-completions.zsh"
    script.write_text(chezmoi_render(source / LAZY_FILE, machine, source))
    check_shell(script, "zsh")
    recipes = subprocess.run(
        ["zsh", "-fc", 'source $1; print -rl -- "${(@kv)_lazy_recipe}"', "-", str(script)],
        text=True,
        capture_output=True,
        check=True,
    ).stdout.splitlines()
    want = [shlex.split(ln) for ln in lines(SYN, "lazy_completions", machine)]
    assert sorted(zip(recipes[::2], recipes[1::2], strict=True)) == sorted(map(tuple, want))


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_upgrade_upstream_task_renders_to_valid_bash(machine: str, source: Path, tmp_path: Path):
    script = tmp_path / "upgrade-upstream"
    rendered = chezmoi_render(source / UPGRADE_TASK, machine, source)
    script.write_text(rendered)
    check_shell(script)
    assert heredoc(rendered, "EOF") == lines(SYN, "upstream_updates", machine)


def run_upgrade_task(
    source: Path, machine: str, tmp_path: Path, installed: Mapping[str, str]
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Render this machine's upgrade-upstream task and run it with each `installed` tool
    (name -> stub body) present at $HOME/.local/bin/<name>, also on PATH, recording its argv
    to `<name>.log`. The fixture's upstream tools create and update themselves by that name."""
    home = tmp_path / "home"
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    for name, body in installed.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{recorder(tmp_path / f'{name}.log')}\n{body}\n")
        (bin_dir / name).chmod(0o755)
    script = tmp_path / "upgrade-upstream"
    script.write_text(chezmoi_render(source / UPGRADE_TASK, machine, source))
    proc = subprocess.run(
        [BASH, str(script)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(home)},
        text=True,
        capture_output=True,
        check=False,
    )
    return proc, tmp_path


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_a_failing_update_does_not_skip_the_rest(machine: str, source: Path, tmp_path: Path):
    """boot-<machine> sorts before bootshared, so its failure comes first; the shared tool is
    still updated, and the failure still reaches the caller."""
    proc, logs = run_upgrade_task(source, machine, tmp_path, {machine: "exit 1", "shared": ""})
    assert proc.returncode != 0, "a failed update must reach the exit status"
    assert (logs / f"{machine}.log").read_text().splitlines() == ["self-update"]
    assert (logs / "shared.log").read_text().splitlines() == ["self-update"], (
        "the update after a failing one was skipped"
    )


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_an_upstream_tool_not_installed_here_is_skipped(machine: str, source: Path, tmp_path: Path):
    """Supplying a missing tool is the install script's job; its absence is not a failure."""
    proc, logs = run_upgrade_task(source, machine, tmp_path, {"shared": ""})
    assert proc.returncode == 0, proc.stderr
    assert (logs / "shared.log").read_text().splitlines() == ["self-update"]
    assert not (logs / f"{machine}.log").exists()


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_refresh_completions_task_renders_to_valid_bash(machine: str, source: Path, tmp_path: Path):
    """The recipe heredoc is `read` line by line: one `<cmd> <recipe>` per line, no blank cmd."""
    script = tmp_path / "refresh-completions"
    rendered = chezmoi_render(source / REFRESH_TASK, machine, source)
    script.write_text(rendered)
    check_shell(script)
    assert heredoc(rendered, "RECIPES") == lines(SYN, "completions", machine)
    assert heredoc(rendered, "TOOLMAP") == lines(SYN, "mise_completions", machine)


def run_refresh_task(
    source: Path, machine: str, tmp_path: Path, args: list[str], env: Mapping[str, str]
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Render this machine's refresh-completions task and run it hermetically: a private
    cache dir and $HOME, and a PATH of system utilities only. No synthetic recipe command
    exists there, so every recipe the run selects reports `skip  _<cmd>`."""
    script = tmp_path / "refresh-completions"
    script.write_text(chezmoi_render(source / REFRESH_TASK, machine, source))
    lazy = tmp_path / ".config" / "zsh" / "lazy-completions.zsh"
    lazy.parent.mkdir(parents=True, exist_ok=True)
    lazy.write_text(chezmoi_render(source / LAZY_FILE, machine, source))
    proc = subprocess.run(
        [BASH, str(script), *args],
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(tmp_path),
            "ZDOTDIR": str(tmp_path),
            "XDG_CACHE_HOME": str(tmp_path / "cache"),
            **env,
        },
        text=True,
        capture_output=True,
        check=False,
    )
    return proc, tmp_path / "cache" / GENERATED


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_refresh_changed_ignores_tools_without_recipes(machine: str, source: Path, tmp_path: Path):
    """The postinstall hook's hot path: a session that installed only tools owning no
    recipe — any project-local `mise use` — writes nothing and exits 0 immediately."""
    proc, out = run_refresh_task(
        source,
        machine,
        tmp_path,
        ["--changed"],
        {"MISE_INSTALLED_TOOLS": '[{"name":"no-recipe-tool","version":"1.0.0"}]'},
    )
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")
    assert not out.exists()


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_refresh_changed_overlays_only_the_installed_tools_commands(
    machine: str, source: Path, tmp_path: Path
):
    """`--changed` processes the installed tools' commands and nothing else; files other
    tools own stay in place (removal is the no-arg rebuild's job)."""
    tool, *cmds = lines(SYN, "mise_completions", machine)[0].split()
    (tmp_path / "cache" / GENERATED).mkdir(parents=True)
    (tmp_path / "cache" / GENERATED / "_zzz").write_text("#compdef zzz\n")
    proc, out = run_refresh_task(
        source,
        machine,
        tmp_path,
        ["--changed"],
        {"MISE_INSTALLED_TOOLS": json.dumps([{"name": tool, "version": "1.0.0"}])},
    )
    assert proc.returncode == 0, proc.stderr
    processed = {ln.split()[1] for ln in proc.stdout.splitlines()}
    assert processed == {f"_{c}" for c in cmds}
    assert (out / "_zzz").exists()
    assert {p.name for p in out.iterdir()} <= {"_zzz", *(f"_{c}" for c in cmds)}


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_refresh_full_run_rebuilds_from_scratch(machine: str, source: Path, tmp_path: Path):
    """No args: a file whose tool left packages.toml (or never had a recipe) is gone
    afterwards — the only mode that removes."""
    (tmp_path / "cache" / GENERATED).mkdir(parents=True)
    (tmp_path / "cache" / GENERATED / "_zzz").write_text("#compdef zzz\n")
    proc, out = run_refresh_task(source, machine, tmp_path, [], {})
    assert proc.returncode == 0, proc.stderr
    assert not (out / "_zzz").exists()


def test_refresh_changed_outside_the_hook_fails_loudly(source: Path, tmp_path: Path):
    """`--changed` without the hook's $MISE_INSTALLED_TOOLS is a misuse, not a full run."""
    proc, out = run_refresh_task(source, MACHINES[0], tmp_path, ["--changed"], {})
    assert proc.returncode != 0
    assert "postinstall" in proc.stderr
    assert not out.exists()


@pytest.mark.parametrize("machine", ONE_MACHINE)
def test_onchange_refresh_script_keys_on_this_machines_recipes(
    machine: str, source: Path, tmp_path: Path
):
    """chezmoi re-runs it when its rendered content changes, so the recipe list is rendered
    into it verbatim."""
    script = tmp_path / "refresh-completions.sh"
    rendered = chezmoi_render(source / REFRESH_SCRIPT, machine, source)
    script.write_text(rendered)
    check_shell(script)
    assert heredoc(rendered, "RECIPES") == [
        *lines(SYN, "completions", machine),
        *lines(SYN, "lazy_completions", machine),
    ]


def run_onchange_refresh(
    source: Path, tmp_path: Path, mise: str | None, env: Mapping[str, str] = {}
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run the onchange refresh script with nothing on PATH but, when `mise` is a stub body
    (a `case "$1"` arm list), a `mise` that runs it after logging `<args>|$XDG_CACHE_HOME`.
    Returns the process and the logged calls."""
    log = tmp_path / "mise.log"
    stubs = {}
    if mise is not None:
        stubs["mise"] = (
            f'printf "%s|%s\\n" "$*" "${{XDG_CACHE_HOME-}}" >> "{log}"\ncase "$1" in\n{mise}\nesac'
        )
    stub = stub_bin(tmp_path, stubs)
    script = tmp_path / "refresh-completions.sh"
    script.write_text(chezmoi_render(source / REFRESH_SCRIPT, MACHINES[0], source))
    proc = subprocess.run(
        [BASH, str(script)],
        env={"PATH": str(stub), "HOME": str(tmp_path), **env},
        text=True,
        capture_output=True,
        check=False,
    )
    return proc, log.read_text().splitlines() if log.exists() else []


def test_onchange_refresh_without_mise_defers_without_failing_the_apply(
    source: Path, tmp_path: Path
):
    proc, _ = run_onchange_refresh(source, tmp_path, mise=None)
    assert proc.returncode == 0, proc.stderr


def test_onchange_refresh_defers_while_the_toolset_is_incomplete(source: Path, tmp_path: Path):
    """`mise ls --missing` listing anything means `mise install` has not run: its postinstall
    hook owns the first generation, so no `mise run` here."""
    proc, calls = run_onchange_refresh(source, tmp_path, mise='ls) echo "kit stable" ;;')
    assert proc.returncode == 0, proc.stderr
    assert calls == ["ls --missing|"]


@pytest.mark.parametrize(
    ("preset", "want"),
    [(None, f"$HOME/{CACHE_HOME}"), ("/elsewhere/cache", "/elsewhere/cache")],
    ids=["unset-derives-from-home", "set-is-kept"],
)
def test_onchange_refresh_runs_the_task_with_the_cache_dir(
    preset: str | None, want: str, source: Path, tmp_path: Path
):
    """An apply from a shell that never read ~/.zshenv still hands the task its cache dir."""
    env = {} if preset is None else {"XDG_CACHE_HOME": preset}
    proc, calls = run_onchange_refresh(source, tmp_path, mise="*) ;;", env=env)
    assert proc.returncode == 0, proc.stderr
    want = want.replace("$HOME", str(tmp_path))
    assert calls == [f"ls --missing|{preset or ''}", f"run refresh-completions|{want}"]


def test_onchange_refresh_survives_a_failing_task(source: Path, tmp_path: Path):
    """A failed recipe leaves one completion missing; it must not fail the apply."""
    proc, calls = run_onchange_refresh(source, tmp_path, mise="run) exit 3 ;;")
    assert proc.returncode == 0, proc.stderr
    assert calls[-1].startswith("run refresh-completions|")


@pytest.mark.parametrize("machine", PER_OS)
def test_audit_completions_task_renders_to_valid_zsh(machine: str, source: Path, tmp_path: Path):
    script = tmp_path / "audit-completions"
    rendered = chezmoi_render(source / AUDIT_TASK, machine, source)
    script.write_text(rendered)
    check_shell(script, "zsh")
    system = "brewfile" if _os(machine) == "darwin" else "dnf_list"
    assert heredoc(rendered, "PACKAGES") == lines(SYN, system, machine)
    assert heredoc(rendered, "UVTOOLS") == lines(SYN, "uv_tools", machine)
    assert heredoc(rendered, "RECIPES") == lines(SYN, "completions", machine)
