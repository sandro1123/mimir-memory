from __future__ import annotations

import re
from pathlib import Path


def test_runtime_modules_do_not_write_legacy_supersession_relations():
    package = Path(__file__).resolve().parents[1] / "mimir_v8"
    insert_relations = re.compile(r"INSERT\s+INTO\s+relations\s*\(", re.IGNORECASE)
    offenders = []
    for path in package.rglob("*.py"):
        if path.name == "migration.py":
            continue
        if insert_relations.search(path.read_text(encoding="utf-8")):
            offenders.append(str(path.relative_to(package.parent)))

    assert offenders == [], (
        "runtime code must record fact lineage only in fact_supersessions; "
        f"legacy relations INSERT found in: {offenders}"
    )
