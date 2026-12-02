"""`uv run render [all|schema] [--root DIR]`: validate `.chezmoidata/*.toml`, compile
per-machine artifacts into `.chezmoidata.json`, and write JSON Schemas under `.schema/`
(`all`, the default), or only write `.schema/` (`schema`, works while data files are
broken). Exits 2 on invalid data."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from inventory.inventory import Inventory, InventoryError
from inventory.render import (
    RENDERED_FILE,
    SCHEMA_DIR,
    render_data,
    schemas,
    write_if_changed,
    write_tree,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
log = logging.getLogger("inventory")


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="render", description=__doc__)
    ap.add_argument("what", nargs="?", choices=("all", "schema"), default="all")
    ap.add_argument("--root", type=Path, default=REPO_ROOT, help="chezmoi source dir")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    data_dir = args.root / ".chezmoidata"
    # `schema` comes from the types alone, so it works while a data file is broken;
    # `all` writes nothing when the data does not parse.
    rendered: str | None = None
    if args.what != "schema":
        try:
            inv = Inventory.load(data_dir)
        except InventoryError as e:
            log.error("%s", e)
            return 2
        rendered = render_data(inv)
    schema_files = schemas()
    for rel in write_tree(schema_files, args.root / SCHEMA_DIR):
        log.info("%s %s/%s", "wrote" if rel in schema_files else "removed", SCHEMA_DIR, rel)
    if rendered is not None and write_if_changed(rendered, args.root / RENDERED_FILE):
        log.info("wrote %s", RENDERED_FILE)
    return 0


if __name__ == "__main__":
    sys.exit(main())
