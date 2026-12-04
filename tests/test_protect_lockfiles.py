"""Executable spec for dot_claude/hooks/executable_protect-lockfiles.sh, the PreToolUse hook
that keeps direct file-write tools off lockfiles: each is owned by the tool that generates it.

Runs every rule case against both wire protocols:
- default (Claude Code): Write/Edit with tool_input.file_path; hookSpecificOutput deny JSON
- --agy (Antigravity): write_file/edit_file/write_to_file/replace_file_content/
  multi_replace_file_content with toolCall.args.Path or TargetFile;
  {"decision":"deny","reason":...} or {"decision":"allow"}

Invariants:
- write/edit on a lockfile, matched by exact basename at any depth, is denied and the reason
  names the command that regenerates it
- other files pass, including names that only contain a lockfile's name
- other tools pass: the package managers themselves write lockfiles through shell execution
- without jq, or on unparseable input, the hook denies
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK = REPO_ROOT / "dot_claude" / "hooks" / "executable_protect-lockfiles.sh"
BASH = "/bin/bash"  # the oldest bash the hook must run under (3.2 on macOS)
PROTOCOLS = ("claude", "agy")


def run(
    payload: object, *, protocol: str = "claude", path: str | None = None
) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if path is not None:
        env["PATH"] = path
    stdin = payload if isinstance(payload, str) else json.dumps(payload)
    argv = [BASH, str(HOOK), *(["--agy"] if protocol == "agy" else [])]
    return subprocess.run(argv, input=stdin, capture_output=True, text=True, env=env)


def edit(
    file_path: str,
    *,
    protocol: str = "claude",
    tool: str | None = None,
    arg_key: str = "Path",
) -> dict[str, object]:
    if protocol == "agy":
        return {"toolCall": {"name": tool or "edit_file", "args": {arg_key: file_path}}}
    return {"tool_name": tool or "Edit", "tool_input": {"file_path": file_path}}


def deny_reason(proc: subprocess.CompletedProcess, protocol: str = "claude") -> str | None:
    assert proc.returncode == 0, proc.stderr
    if protocol == "agy":
        out = json.loads(proc.stdout)
        if out == {"decision": "allow"}:
            return None
        assert out["decision"] == "deny", out
        return out["reason"]
    if not proc.stdout.strip():
        return None
    out = json.loads(proc.stdout)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny"
    return out["permissionDecisionReason"]


LOCKFILES = {
    "uv.lock": "uv lock",
    "pnpm-lock.yaml": "pnpm install",
    "deno.lock": "deno install",
    "Cargo.lock": "cargo update",
    "go.sum": "go mod tidy",
    "mise.lock": "mise lock",
}


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize(
    ("name", "command", "idx"),
    [(n, c, i) for i, (n, c) in enumerate(LOCKFILES.items())],
)
def test_lockfiles_are_denied_with_their_regenerating_command(
    protocol: str, name: str, command: str, idx: int
):
    if protocol == "agy":
        tool, arg_key = [
            ("write_file", "Path"),
            ("edit_file", "Path"),
            ("write_to_file", "TargetFile"),
            ("replace_file_content", "TargetFile"),
            ("multi_replace_file_content", "TargetFile"),
        ][idx % 5]
    else:
        tool, arg_key = (("Write", "Edit")[idx % 2], "file_path")

    for file_path in (f"/work/proj/{name}", f"/work/proj/crates/sub/{name}", name):
        reason = deny_reason(
            run(edit(file_path, protocol=protocol, tool=tool, arg_key=arg_key), protocol=protocol),
            protocol,
        )
        assert reason is not None, (protocol, file_path)
        assert command in reason


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize(
    "file_path",
    [
        "/work/proj/pyproject.toml",
        "/work/proj/uv.lock.bak",
        "/work/proj/my-uv.lock",
        "/work/proj/uv.lock/notes.md",
        "",
    ],
)
def test_other_files_pass(protocol: str, file_path: str):
    assert deny_reason(run(edit(file_path, protocol=protocol), protocol=protocol), protocol) is None


@pytest.mark.parametrize(("protocol", "other_tool"), [("claude", "Bash"), ("agy", "run_command")])
def test_other_tools_pass(protocol: str, other_tool: str):
    payload = edit("/work/proj/uv.lock", protocol=protocol, tool=other_tool)
    assert deny_reason(run(payload, protocol=protocol), protocol) is None


@pytest.mark.parametrize("protocol", PROTOCOLS)
@pytest.mark.parametrize("stdin", ["", "not json", "[]"])
def test_unparseable_input_denies(protocol: str, stdin: str):
    assert deny_reason(run(stdin, protocol=protocol), protocol) is not None


@pytest.mark.parametrize("protocol", PROTOCOLS)
def test_missing_jq_denies(tmp_path: Path, protocol: str):
    empty = tmp_path / "empty"
    empty.mkdir()
    proc = run(edit("/work/proj/README.md", protocol=protocol), protocol=protocol, path=str(empty))
    if protocol == "agy":
        reason = deny_reason(proc, protocol)
        assert reason is not None and "jq is unavailable" in reason
    else:
        assert proc.returncode == 2
        assert "jq is unavailable" in proc.stderr
