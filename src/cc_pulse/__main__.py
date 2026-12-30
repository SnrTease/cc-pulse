"""Entry point. Hook commands skip the CLI: they run often and must always exit 0."""

import sys


def main() -> int:
    argv = sys.argv[1:]
    if argv[:1] in (["guard"], ["hook-log"]):
        try:
            from .guard import run

            return run(argv)
        except BaseException:  # noqa: BLE001 - fail open, whatever happened
            return 0
    from .cli import main as cli

    return cli(argv)


if __name__ == "__main__":
    sys.exit(main())
