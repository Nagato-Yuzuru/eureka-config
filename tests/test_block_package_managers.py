"""Executable spec for dot_claude/hooks/executable_block-package-managers.sh, the PreToolUse
hook that refuses npm/npx (pnpm and deno replace them) and the Python installers — pip,
virtualenv, poetry, python -m pip/venv/ensurepip (uv replaces them) — in shell commands.

Runs every rule case against both wire protocols:
- default (Claude Code): stdin {tool_name, tool_input.command}; exit 2 + stderr denies,
  exit 0 + empty stdout/stderr allows
- --agy (Antigravity): stdin {toolCall:{name, args:{CommandLine}}}; exit 0 + stdout JSON
  {"decision":"deny","reason":...} denies, {"decision":"allow"} allows

Invariants:
- a blocked name in command position is blocked: at the start, after a separator or a
  subshell/substitution opener, behind the common wrappers (sudo, command, env, exec, time,
  nohup) and variable assignments, or spelled as a path
- the same words anywhere else pass: inside quotes, in comments, as parts of other words, and
  in the body of a heredoc whose delimiter is quoted; an unquoted heredoc's body, and every
  line after a terminator, are still checked
- python itself passes, whatever it runs, unless it runs an installer module
- matching needs nothing beyond bash and jq, so it cannot silently pass where GNU grep is
  missing; without jq the hook blocks rather than guess
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK = REPO_ROOT / "dot_claude" / "hooks" / "executable_block-package-managers.sh"
BASH = "/bin/bash"  # the oldest bash the hook must run under (3.2 on macOS)
PROTOCOLS = ("claude", "agy")


def run_raw(
    stdin: str, *, protocol: str = "claude", path: str | None = None
) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if path is not None:
        env["PATH"] = path
    argv = [BASH, str(HOOK), *(["--agy"] if protocol == "agy" else [])]
    return subprocess.run(argv, input=stdin, capture_output=True, text=True, env=env)


def run(
    command: str,
    *,
    protocol: str = "claude",
    tool: str | None = None,
    path: str | None = None,
) -> subprocess.CompletedProcess:
    if protocol == "agy":
        payload = {
            "toolCall": {
                "name": tool or "run_command",
                "args": {"CommandLine": command},
            }
        }
    else:
        payload = {"tool_name": tool or "Bash", "tool_input": {"command": command}}
    return run_raw(json.dumps(payload), protocol=protocol, path=path)


def assert_blocked(proc: subprocess.CompletedProcess, protocol: str, needle: str, ctx: str = ""):
    if protocol == "agy":
        assert proc.returncode == 0, (ctx, proc.stderr)
        out = json.loads(proc.stdout)
        assert out["decision"] == "deny", (ctx, out)
        assert needle in out["reason"], (ctx, out)
    else:
        assert proc.returncode == 2, (ctx, proc.stderr)
        assert needle in proc.stderr, (ctx, proc.stderr)


def assert_allowed(proc: subprocess.CompletedProcess, protocol: str, ctx: str = ""):
    if protocol == "agy":
        assert (proc.returncode, proc.stderr) == (0, ""), (ctx, proc.stderr)
        assert json.loads(proc.stdout) == {"decision": "allow"}, (ctx, proc.stdout)
    else:
        assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", ""), ctx


BLOCKED = [
    "npm install",
    "cd web && npm i",
    "make || npm test",
    "ls; npx tsc",
    "echo $(npm bin)",
    "echo `npm bin`",
    "sudo npm i -g x",
    "command npm i",
    "A=1 B=2 npx tsc",
    "env FOO=1 npm i",
    "/usr/local/bin/npm i",
    "ls\nnpm i",
    "npm",
]

ALLOWED = [
    "pnpm install",
    "deno run npm:prettier",
    "echo 'npm install'",
    'echo "run npx later"',
    "ls  # npm would be wrong here",
    "echo 'a; npm i'",  # a separator inside quotes starts no command
    "ls  # x; npm i",  # nor one inside a comment
    "npmx --version",
]


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("command", BLOCKED)
def test_npm_in_command_position_is_blocked(protocol: str, command: str):
    assert_blocked(
        run(command, protocol=protocol), protocol, "BLOCKED: Do not use npm or npx.", command
    )


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("command", ALLOWED)
def test_npm_outside_command_position_passes(protocol: str, command: str):
    assert_allowed(run(command, protocol=protocol), protocol, command)


HEREDOC_ALLOWED = [
    "git commit -F - <<'EOF'\nfix: stop calling `npx tsc`\n\nnpm i is gone too\nEOF",
    'cat > notes.md <<"END"\n- npx x\nEND',
    "cat <<\\EOF\npip install x\nEOF",
    "cat <<-'EOF'\n\tnpx x\n\tEOF",
    "cat <<'A' && cat <<'B'\nnpx\nA\nB",  # the second body is checked, and holds no command
]

HEREDOC_BLOCKED = [
    # Unquoted: the shell runs $(...) inside the body.
    "cat <<EOF\n$(npm i)\nEOF",
    # The command after the terminator is a command again.
    "cat <<'EOF'\ntext\nEOF\nnpx x",
    # A here-string is not a heredoc; the next line is a command.
    "cat <<<'x'\nnpx y",
    # A body line that only contains the delimiter does not end the heredoc early.
    "cat <<'EOF'\n EOF\nEOF\nnpm i",
]


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("command", HEREDOC_ALLOWED)
def test_quoted_heredoc_bodies_are_text(protocol: str, command: str):
    assert_allowed(run(command, protocol=protocol), protocol, command)


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("command", HEREDOC_BLOCKED)
def test_commands_around_and_inside_expanded_heredocs_are_checked(protocol: str, command: str):
    assert_blocked(
        run(command, protocol=protocol), protocol, "BLOCKED: Do not use npm or npx.", command
    )


@pytest.mark.parametrize(("protocol", "other_tool"), [("claude", "Read"), ("agy", "read_file")])
def test_other_tools_pass(protocol: str, other_tool: str):
    assert_allowed(run("npm i", protocol=protocol, tool=other_tool), protocol)


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_blocks_without_gnu_grep(tmp_path: Path, protocol: str):
    """Only bash builtins, jq, and sed on PATH: no grep of any flavor."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("jq", "sed", "cat"):
        found = shutil.which(tool)
        assert found, tool
        (bin_dir / tool).symlink_to(found)
    assert_blocked(
        run("npm install", protocol=protocol, path=str(bin_dir)),
        protocol,
        "BLOCKED: Do not use npm or npx.",
    )


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_missing_jq_blocks(tmp_path: Path, protocol: str):
    empty = tmp_path / "empty"
    empty.mkdir()
    assert_blocked(
        run("ls", protocol=protocol, path=str(empty)),
        protocol,
        "jq is unavailable",
    )


@pytest.mark.parametrize("stdin", ["", "not json", "[]"])
def test_agy_unparseable_input_denies(stdin: str):
    assert_blocked(run_raw(stdin, protocol="agy"), "agy", "could not parse its input")


PYTHON_BLOCKED = [
    "python3.12 -m venv .venv",
    "python3 -mpip install x",
    "python3 -I -m pip install x",
    "env FOO=1 python3 -m ensurepip",
    ".venv/bin/python -m pip install x",
    "cd app && python -m venv .venv",
    "pip install requests",
    "pip3 install x",
    "virtualenv .venv",
    "poetry add x",
]

PYTHON_ALLOWED = [
    "python script.py",
    "python3 -m json.tool data.json",
    "python3 -m pipx_like_module",
    "uv add requests",
    "pipx list",
]


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("command", PYTHON_BLOCKED)
def test_python_installers_in_command_position_are_blocked(protocol: str, command: str):
    assert_blocked(
        run(command, protocol=protocol),
        protocol,
        "BLOCKED: Python packages and environments go through uv",
        command,
    )


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("command", PYTHON_ALLOWED)
def test_python_itself_uv_and_names_outside_command_position_pass(protocol: str, command: str):
    assert_allowed(run(command, protocol=protocol), protocol, command)
