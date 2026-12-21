"""Seed the catalogue: `uv run --project backend python scripts/seed_data.py [--data-dir DIR]`."""

import argparse
import json
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.db import session_scope  # noqa: E402
from app.seed import DEFAULT_DATA_DIR, distributions, seed  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    with session_scope() as session:
        report = seed(session, args.data_dir)
    with session_scope() as session:
        dist = distributions(session)

    print(f"restaurants={report.restaurants} dishes={report.dishes} dish_allergens={report.dish_allergens}")
    print(f"suspicious descriptions ({len(report.suspicious_restaurants)}): {', '.join(report.suspicious_restaurants)}")
    for w in report.warnings:
        print(f"WARNING: {w}")
    print(json.dumps(dist, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
