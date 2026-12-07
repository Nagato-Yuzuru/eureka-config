"""dot_config/zsh/lazy-completions.zsh: its cache, and how it follows the binary a command
resolves to. Runs the real file in `zsh -f` against fake tools, with the three pieces of the
completion system it touches (`compdef`, `$_comps`, `compadd`) stood in for."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
from conftest import REPO_ROOT

TEMPLATE = REPO_ROOT / "dot_config" / "zsh" / "lazy-completions.zsh.tmpl"

# What a generator prints, in the two shapes found in the wild. Both guard their helper
# with "define unless defined", as clap's do.
REGISTERS = """#compdef tool
(( $+functions[_tool_words] )) || _tool_words() {{ compadd {words} }}
_tool() {{ _tool_words }}
if [ "$funcstack[1]" = "_tool" ]; then _tool "$@"; else compdef _tool tool; fi
"""
COMPLETES_AS_SOURCED = """#compdef tool
(( $+functions[_tool_words] )) || _tool_words() {{ compadd {words} }}
_tool() {{ _tool_words }}
_tool "$@"
"""
SHAPES = pytest.mark.parametrize("shape", [REGISTERS, COMPLETES_AS_SOURCED], ids=["compdef", "run"])

PRELUDE = """
typeset -gA _comps
compdef() { local fn=$1 c; shift; for c; do _comps[$c]=$fn; done }
compadd() { print -r -- "$*" }
_message() { print -ru2 -- "$@" }
tab() { local service=$1; $_comps[$1] }  # what pressing Tab after `$1 ` runs
"""


class Lab:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.cache = tmp / "cache"
        self.entries = self.cache / "zsh" / "lazy-completions"
        self.file = tmp / "lazy-completions.zsh"
        self.recipes({"tool": "tool completions"})

    def recipes(self, recipes: dict[str, str]) -> None:
        text, n = re.subn(
            r"^\{\{.*\}\}\n",
            "".join(f"{c} '{r}'\n" for c, r in recipes.items()),
            TEMPLATE.read_text(),
            flags=re.M,
        )
        assert n == 1, "the template renders its recipes in one place"
        self.file.write_text(text)

    def tool(self, version: str, script: str, name: str = "tool") -> Path:
        """An executable `<version>/<name>` that prints `script` and counts its runs."""
        bin_dir = self.tmp / version
        bin_dir.mkdir(exist_ok=True)
        exe = bin_dir / name
        exe.write_text(f"#!/bin/sh\necho run >>'{self.tmp}/runs'\ncat <<'EOF'\n{script}EOF\n")
        exe.chmod(0o755)
        return bin_dir

    def zsh(self, script: str, *path: Path, cache: Path | None = None) -> tuple[int, str, str]:
        return self._run(["-fc", script, "-", str(self.file)], path, cache)

    def command(self, verb: str, *path: Path) -> tuple[int, str, str]:
        """`zsh lazy-completions.zsh <verb>`, as the mise task and hook run it."""
        return self._run(["-f", str(self.file), verb], path, None)

    def _run(self, argv: list[str], path: tuple[Path, ...], cache: Path | None):
        proc = subprocess.run(
            ["zsh", *argv],
            env={
                "PATH": ":".join([*map(str, path), "/usr/bin:/bin"]),
                "XDG_CACHE_HOME": str(cache or self.cache),
                "HOME": str(self.tmp),
            },
            text=True,
            capture_output=True,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    def shell(self, script: str, *path: Path, cache: Path | None = None) -> tuple[int, str, str]:
        """An interactive shell's view: the file sourced after compinit."""
        return self.zsh(f"{PRELUDE}\nsource $1\n{script}", *path, cache=cache)

    def runs(self) -> int:
        runs = self.tmp / "runs"
        return len(runs.read_text().splitlines()) if runs.exists() else 0

    def kept(self) -> list[str]:
        return sorted(p.name for p in self.entries.glob("*/*") if p.suffix != ".zwc")


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


@SHAPES
def test_first_tab_generates_and_later_shells_reuse_it(lab: Lab, shape: str):
    v1 = lab.tool("v1", shape.format(words="one"))
    assert lab.shell("tab tool; tab tool", v1) == (0, "one\none\n", "")
    assert lab.shell("tab tool", v1) == (0, "one\n", "")
    assert lab.runs() == 1, "the generator runs once per binary, not once per shell"
    (entry,) = lab.kept()
    assert (lab.entries / "tool" / f"{entry}.zwc").exists(), "kept compiled"


@SHAPES
def test_a_tab_follows_the_binary_path_resolves_to(lab: Lab, shape: str):
    """One shell, as `cd` into a project with another pin and back moves PATH. The second
    version must replace the first's helpers, not inherit them."""
    v1 = lab.tool("v1", shape.format(words="one"))
    v2 = lab.tool("v2", shape.format(words="two"))
    script = f"tab tool; path=({v2} $path); tab tool; path=(${{path:#{v2}}}); tab tool"
    assert lab.shell(script, v1) == (0, "one\ntwo\none\n", "")
    assert lab.runs() == 2


def test_a_replaced_binary_gets_a_new_entry_and_the_old_one_is_swept(lab: Lab):
    v1 = lab.tool("v1", REGISTERS.format(words="old"))
    assert lab.shell("tab tool", v1)[1] == "old\n"
    lab.tool("v1", REGISTERS.format(words="new"))
    os.utime(v1 / "tool", (1, 1))
    assert lab.shell("tab tool", v1)[1] == "new\n"
    assert len(lab.kept()) == 1


def test_a_changed_recipe_gets_a_new_entry(lab: Lab):
    v1 = lab.tool("v1", REGISTERS.format(words="one"))
    lab.shell("tab tool", v1)
    lab.recipes({"tool": "tool completions --other"})
    lab.shell("tab tool", v1)
    assert lab.runs() == 2
    assert len(lab.kept()) == 2, "the entry of the old recipe names a live binary: it stays"


def test_output_that_is_not_a_completion_is_never_kept(lab: Lab):
    """A generator that exits 0 after printing a notice would otherwise be sourced on every
    Tab until the binary changes."""
    bad = lab.tool("bad", "A new release of tool is available!\n")
    code, out, err = lab.shell("tab tool", bad)
    assert (code, out) == (1, "")
    assert "no completion for tool" in err
    assert not list(lab.entries.rglob("*")) or lab.kept() == []


def test_a_failing_recipe_falls_back_to_another_versions_script(lab: Lab):
    v1 = lab.tool("v1", REGISTERS.format(words="one"))
    bad = lab.tool("bad", "usage: tool <command>\n")
    assert lab.shell(f"tab tool; path=({bad} $path); tab tool", v1) == (0, "one\none\n", "")
    assert len(lab.kept()) == 1


@SHAPES
def test_a_cache_that_cannot_be_written_still_completes(lab: Lab, shape: str):
    v1 = lab.tool("v1", shape.format(words="one"))
    ro = lab.tmp / "ro"
    ro.mkdir()
    ro.chmod(0o555)
    assert lab.shell("tab tool; tab tool", v1, cache=ro) == (0, "one\none\n", "")
    assert not list(ro.iterdir())


def test_a_shipped_completion_keeps_its_command(lab: Lab):
    v1 = lab.tool("v1", REGISTERS.format(words="one"))
    code, out, _ = lab.zsh(
        f"{PRELUDE}\n_comps[tool]=_shipped\nsource $1\nprint -r -- $_comps[tool]", v1
    )
    assert (code, out) == (0, "_shipped\n")


def test_warm_generates_for_what_is_installed_and_reports_what_fails(lab: Lab):
    lab.recipes({"tool": "tool completions", "bad": "bad completions", "absent": "absent x"})
    v1 = lab.tool("v1", REGISTERS.format(words="one"))
    bad = lab.tool("bad-bin", "not a completion\n", name="bad")
    code, out, err = lab.command("warm", v1, bad)
    assert (code, out, err) == (1, "", "FAIL  _bad: bad completions\n")
    assert [p.parent.name for p in lab.entries.glob("*/*") if p.suffix != ".zwc"] == ["tool"]
    runs = lab.runs()
    assert lab.shell("tab tool", v1) == (0, "one\n", "")
    assert lab.runs() == runs, "a warmed entry is what the first Tab uses"


def test_sweep_removes_exactly_the_entries_no_binary_stands_behind(lab: Lab):
    v1 = lab.tool("v1", REGISTERS.format(words="one"))
    lab.shell("tab tool", v1)
    (live,) = lab.kept()
    mtime, zsh_version, recipe, path = live.split("@", 3)
    stale = {
        "tool": [f"1@{zsh_version}@{recipe}@{path}", f"{mtime}@0.0@{recipe}@{path}"],
        "gone": [f"{mtime}@{zsh_version}@x@%nonexistent%gone"],
    }
    for cmd, names in stale.items():
        (lab.entries / cmd).mkdir(exist_ok=True)
        for name in names:
            (lab.entries / cmd / name).write_text("#compdef x\n")
            (lab.entries / cmd / f"{name}.zwc").write_text("")
    assert lab.command("sweep", v1) == (0, "", "")
    assert {p.name for p in lab.entries.rglob("*")} == {"tool", live, f"{live}.zwc"}
    assert lab.command("sweep", v1) == (0, "", ""), "nothing left to do"
