"""Allow `python -m hygienebot`."""

import sys

from hygienebot.cli import main

if __name__ == "__main__":
    sys.exit(main())
