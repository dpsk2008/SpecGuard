"""Module entry point for `python -m specguard`."""

import sys

from specguard.cli import main

if __name__ == "__main__":
    sys.exit(main())
