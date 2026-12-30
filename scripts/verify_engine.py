"""Compare findings using a trusted upstream checkout and its own fixtures."""

import json
import subprocess
import sys
from pathlib import Path


def scan(engine: Path, fixtures: Path):
    sys.path.insert(0, str(engine / "src"))
    from cryptogrep.registry import default_registry
    from loguru import logger

    from cryptogrep import scanner

    logger.remove()
    if not Path(scanner.__file__).resolve().is_relative_to(engine):
        raise RuntimeError("Unexpected engine path")
    registry = default_registry()
    data = {}
    for p in sorted(fixtures.iterdir()):
        if p.is_dir() and not p.name.startswith("."):
            result = scanner.create_scanner([p.name]).scan([p])
            if result.unreadable:
                raise RuntimeError(f"Unreadable samples in {p.name}")
            data[p.name] = [h.to_dict(registry) for h in result.findings]
    print(json.dumps(data, sort_keys=True))


def compare(upstream):
    fixtures = upstream / "tests" / "fixtures"
    bundled = Path(__file__).resolve().parents[1] / "cryptogrep"

    def read(engine):
        output = subprocess.check_output(
            [sys.executable, __file__, "--scan", engine, fixtures]
        )
        return json.loads(output)

    before, after = read(upstream), read(bundled)
    for name, items in before.items():
        print(name, len(items), "identical" if items == after.get(name) else "changed")
    if not before or before != after:
        raise SystemExit("Unexpected change in findings")
    print("Total matching findings:", sum(len(v) for v in before.values()))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--scan":
        scan(Path(sys.argv[2]), Path(sys.argv[3]))
    elif len(sys.argv) == 2:
        compare(Path(sys.argv[1]).resolve())
    else:
        raise SystemExit("Usage: verify_engine.py TRUSTED_UPSTREAM_CHECKOUT")
