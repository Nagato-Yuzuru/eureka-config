"""`chezmoi init --apply` of the whole source into an empty home, without the scripts that
install packages and the externals that clone repositories: every template renders for this OS,
every modify_ script runs, and a second apply would change nothing."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from conftest import chezmoi_source


def test_every_dotfile_applies_to_an_empty_home_and_converges(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    # XDG variables would point back into the home of whoever runs the suite, and CI's
    # UV_LOCKED demands a lockfile of the uv scripts that chezmoi runs.
    env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_") and k != "UV_LOCKED"}
    env["HOME"] = str(home)

    def chezmoi(*args: str) -> str:
        proc = subprocess.run(
            [
                "chezmoi", *args, "--exclude=scripts,externals", "--no-tty",
                "--source", str(chezmoi_source()), "--destination", str(home),
            ],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        )  # fmt: skip
        assert proc.returncode == 0, proc.stderr
        return proc.stdout

    chezmoi("init", "--apply")
    assert (home / ".zshrc").is_file()
    assert chezmoi("status") == ""
