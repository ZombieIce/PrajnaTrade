"""Metadata-only registry CLI. Never imports or executes a Strategy Package."""

import argparse
import json

from .packages import scan_packages


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strategies-root", help="External private Strategy Workspace")
    args = parser.parse_args(argv)
    try:
        packages = scan_packages(args.strategies_root)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps([
        {"strategy_id": package.manifest.strategy_id, "code_identity": package.identity().to_json()}
        for package in packages
    ], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
