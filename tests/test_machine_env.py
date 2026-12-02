"""Machine identity (.chezmoi.toml.tmpl), proxy routing, and sing-box deployment."""

from __future__ import annotations

import json
import os
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
from conftest import REPO_ROOT, chezmoi_source


def _override(os_: str, arch: str = "arm64", env: str = "native") -> str:
    machine = f"{os_}-{arch}" if env == "native" else f"{os_}-{arch}-{env}"
    data: dict[str, Any] = {
        "chezmoi": {"os": os_, "arch": arch},
        "machine": machine,
        "machineEnv": env,
    }
    return json.dumps(data)


def render_template(
    rel: str, os_: str, arch: str = "arm64", env: str = "native"
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "chezmoi", "execute-template",
            "--source", str(chezmoi_source()),
            "--config-format", "toml", "--config", os.devnull,
            "--override-data", _override(os_, arch, env),
            "--file", str(REPO_ROOT / rel),
        ],
        text=True,
        capture_output=True,
        check=False,
    )  # fmt: skip


def managed_files(tmp_path: Path, os_: str, arch: str = "arm64", env: str = "native") -> set[str]:
    proc = subprocess.run(
        [
            "chezmoi", "managed",
            "--source", str(chezmoi_source()),
            "--destination", str(tmp_path / "dest"),
            "--config-format", "toml", "--config", os.devnull,
            "--override-data", _override(os_, arch, env),
        ],
        text=True,
        capture_output=True,
        check=True,
    )  # fmt: skip
    return set(proc.stdout.splitlines())


# --- .chezmoi.toml.tmpl [data] ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("os_", "arch", "want_machine", "want_env"),
    [
        ("darwin", "arm64", "darwin-arm64", "native"),
        ("darwin", "amd64", "darwin-amd64", "native"),
        ("linux", "arm64", "linux-arm64", "native"),
        ("linux", "amd64", "linux-amd64", "native"),
    ],
)
def test_chezmoi_config_template_renders_valid_toml_and_machine_data(
    os_: str, arch: str, want_machine: str, want_env: str
):
    proc = subprocess.run(
        [
            "chezmoi", "execute-template",
            "--source", str(chezmoi_source()),
            "--config-format", "toml", "--config", os.devnull,
            "--override-data", json.dumps({"chezmoi": {"os": os_, "arch": arch}}),
            "--file", str(REPO_ROOT / ".chezmoi.toml.tmpl"),
        ],
        text=True,
        capture_output=True,
        check=True,
    )  # fmt: skip
    cfg = tomllib.loads(proc.stdout)
    assert cfg["data"] == {"machine": want_machine, "machineEnv": want_env}
    assert ".chezmoidata.json" in cfg["hooks"]["read-source-state"]["pre"]["args"][-1]


# --- agy proxy alias ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("os_", "env", "want_url"),
    [
        ("darwin", "native", "http://127.0.0.1:7890"),
        ("linux", "native", "http://127.0.0.1:7890"),
        ("linux", "orbstack", "http://host.orb.internal:7890"),
    ],
)
def test_agy_alias_uses_expected_sing_box_host(os_: str, env: str, want_url: str):
    proc = render_template("dot_config/zsh/alias.zsh.tmpl", os_, env=env)
    assert proc.returncode == 0, proc.stderr
    agy_lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("alias agy=")]
    assert len(agy_lines) == 1
    assert f'HTTP_PROXY="{want_url}"' in agy_lines[0]
    assert f'HTTPS_PROXY="{want_url}"' in agy_lines[0]
    assert ".orb.internal" in agy_lines[0]


# --- sing-box deployment per machine type -------------------------------------------------------


def test_chezmoiignore_deploys_sing_box_per_machine_type(tmp_path: Path):
    darwin = managed_files(tmp_path, "darwin")
    native_linux = managed_files(tmp_path, "linux", env="native")
    orb_linux = managed_files(tmp_path, "linux", env="orbstack")

    # macOS: launchd + op-inject example
    assert ".config/sing-box/10-base.json" in darwin
    assert ".config/sing-box/justfile" in darwin
    assert ".config/sing-box/90-local.json.tpl.example" in darwin
    assert "Library/LaunchAgents/local.sing-box.plist" in darwin
    assert ".config/sing-box/90-local.json.example" not in darwin
    assert ".config/systemd/user/sing-box.service" not in darwin

    # Native Linux: systemd user unit + plain 90-local.json example
    assert ".config/sing-box/10-base.json" in native_linux
    assert ".config/sing-box/justfile" in native_linux
    assert ".config/sing-box/90-local.json.example" in native_linux
    assert ".config/systemd/user/sing-box.service" in native_linux
    assert ".config/sing-box/90-local.json.tpl.example" not in native_linux
    assert "Library/LaunchAgents/local.sing-box.plist" not in native_linux

    # OrbStack Linux: uses macOS host's sing-box, deploys none locally
    assert not any(p.startswith(".config/sing-box") for p in orb_linux)
    assert ".config/systemd/user/sing-box.service" not in orb_linux
    assert "Library/LaunchAgents/local.sing-box.plist" not in orb_linux


def test_sing_box_justfile_matches_service_manager():
    darwin = render_template("dot_config/sing-box/justfile.tmpl", "darwin")
    assert darwin.returncode == 0, darwin.stderr
    assert "launchctl" in darwin.stdout
    assert "op inject" in darwin.stdout
    assert "systemctl" not in darwin.stdout

    linux = render_template("dot_config/sing-box/justfile.tmpl", "linux", env="native")
    assert linux.returncode == 0, linux.stderr
    assert "systemctl --user" in linux.stdout
    assert "90-local.json" in linux.stdout
    assert "launchctl" not in linux.stdout


def test_sing_box_systemd_unit_renders():
    proc = render_template("dot_config/systemd/user/sing-box.service.tmpl", "linux", env="native")
    assert proc.returncode == 0, proc.stderr
    assert 'mise -C "$HOME" which sing-box' in proc.stdout
    assert "10-base.json" in proc.stdout
    assert "90-local.json" in proc.stdout
