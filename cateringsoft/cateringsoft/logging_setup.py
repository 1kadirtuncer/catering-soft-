"""Hata yakalama ve otomatik günlükleme."""
from __future__ import annotations

import logging
import sys
import threading
import traceback
import uuid
from logging.handlers import RotatingFileHandler

from .config import Settings

_configured = False


def setup_logging(settings: Settings, console: bool = True) -> None:
    global _configured
    if _configured:
        return
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-8s %(name)s [%(threadName)s] %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(settings.logs_dir / "app.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    eh = RotatingFileHandler(settings.logs_dir / "errors.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    eh.setLevel(logging.ERROR)
    eh.setFormatter(fmt)
    root.addHandler(fh)
    root.addHandler(eh)
    if console and sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
    _configured = True


def new_error_id() -> str:
    return uuid.uuid4().hex[:8]


def install_excepthooks() -> None:
    """Yakalanmamış tüm hatalar (ana thread + thread'ler) errors.log'a düşer."""
    log = logging.getLogger("cateringsoft.crash")

    def hook(exc_type, exc, tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        log.error("Yakalanmamış hata [%s]\n%s", new_error_id(), "".join(traceback.format_exception(exc_type, exc, tb)))

    def thread_hook(args):
        hook(args.exc_type, args.exc_value, args.exc_traceback)

    sys.excepthook = hook
    threading.excepthook = thread_hook
