"""
Centralised logging setup for the GST Reconciliation application.
"""

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def setup_logger(name: str, log_file: str = None, level: str = "INFO") -> logging.Logger:
    """
    Return a named logger with console + rotating-file handlers.

    Args:
        name:     Logger name (usually __name__ or module name).
        log_file: Absolute path for the log file.  If None, console only.
        level:    Logging level string ("DEBUG", "INFO", "WARNING", "ERROR").
    """
    logger = logging.getLogger(name)

    if logger.handlers:
        return logger  # already configured

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)

    fmt = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    # Console handler
    ch = logging.StreamHandler(sys.stdout)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    # File handler (rotating)
    if log_file:
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(
            log_file,
            maxBytes=5 * 1024 * 1024,   # 5 MB
            backupCount=5,
            encoding="utf-8",
        )
        fh.setFormatter(fmt)
        logger.addHandler(fh)

    logger.propagate = False
    return logger


def get_logger(name: str) -> logging.Logger:
    """Return an already-configured logger or create a basic one."""
    import config
    return setup_logger(name, log_file=config.LOG_FILE, level=config.LOG_LEVEL)
