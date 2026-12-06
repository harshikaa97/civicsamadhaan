"""Logging configuration.

One function, called once per process from ``create_app``. Keeping it here (and
out of ``main.py``) means the log format is the same in uvicorn, in scripts and
in tests, and there is one place to change when production needs JSON lines.
"""

from __future__ import annotations

import logging
import sys

from app.core.config import Settings

LOG_FORMAT = "%(asctime)s %(levelname)-8s [%(name)s] %(message)s"
DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"

# uvicorn configures these with its own handlers; we only align their levels so
# a LOG_LEVEL=DEBUG app also gets DEBUG access logs, instead of a mix.
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")


def configure_logging(settings: Settings) -> None:
    """Configure root logging from settings.

    ``force=True`` replaces any handlers installed by a previous call, so the
    function is idempotent: tests and repeated ``create_app`` calls cannot end
    up with duplicate log lines.

    Long term, production wants JSON logs (one object per line) so a collector
    can index fields. That is a formatter swap on this handler, not a rewrite.
    """
    level = logging.getLevelNamesMapping()[settings.log_level]

    logging.basicConfig(
        level=level,
        format=LOG_FORMAT,
        datefmt=DATE_FORMAT,
        stream=sys.stdout,
        force=True,
    )

    for name in _UVICORN_LOGGERS:
        logging.getLogger(name).setLevel(level)
