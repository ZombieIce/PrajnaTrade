"""Run or resume Discovery using the same operator and isolation as the data CLI."""

from prajna_core.data import cli


def main(argv: list[str] | None = None) -> int:
    return cli.main(argv, discovery_only=True)


if __name__ == "__main__":
    raise SystemExit(main())
