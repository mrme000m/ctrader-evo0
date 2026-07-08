"""Allow ``python -m ctrader_openapi.server`` as an alternative to ``ctrader-server``."""

from __future__ import annotations

from ctrader_openapi.server.cli import main

if __name__ == "__main__":
    main()
