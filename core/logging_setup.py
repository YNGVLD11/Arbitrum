"""Единая настройка логирования приложения.

Пишет в ``%LOCALAPPDATA%\\Arbitrum\\logs\\app.log`` с ротацией. Вызывается
один раз при старте (``main.py``), дальше модули берут логгер через
:func:`get_logger`.

Зачем это нужно: приложение собирается с ``console=False``, поэтому
``sys.stderr`` недоступен и любая диагностика без файла теряется
безвозвратно. ``print`` в обработчике исключения к тому же сам падает
с ``AttributeError``, когда ``stdout is None``.
"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

LOG_FILE_NAME = "app.log"
MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3
LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"

_configured = False


def log_dir() -> str:
    """Каталог для логов: всегда в профиле пользователя."""
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        root = os.path.join(base, "Arbitrum", "logs")
    else:
        root = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "logs"
        )
    try:
        os.makedirs(root, exist_ok=True)
        return root
    except OSError:
        import tempfile

        fallback = os.path.join(tempfile.gettempdir(), "arbitrum_logs")
        os.makedirs(fallback, exist_ok=True)
        return fallback


def log_file_path() -> str:
    return os.path.join(log_dir(), LOG_FILE_NAME)


def setup_logging(level: int = logging.INFO) -> None:
    """Настраивает корневой логгер. Безопасно вызывать несколько раз."""
    global _configured
    if _configured:
        return

    root = logging.getLogger()
    root.setLevel(level)

    formatter = logging.Formatter(LOG_FORMAT)

    try:
        file_handler = RotatingFileHandler(
            log_file_path(), maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        # Не роняем приложение из-за того, что не удалось открыть лог.
        pass

    # В оконной сборке stdout/stderr отсутствуют – проверяем, а не полагаемся.
    if sys.stderr is not None:
        console = logging.StreamHandler(sys.stderr)
        console.setFormatter(formatter)
        root.addHandler(console)

    _configured = True


def install_excepthook(on_error=None) -> None:
    """Пишет необработанные исключения в лог и вызывает ``on_error``."""
    logger = logging.getLogger("arbitrum.unhandled")

    def _hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logger.critical("Необработанное исключение", exc_info=(exc_type, exc_value, exc_tb))
        if on_error is not None:
            try:
                on_error(f"{exc_type.__name__}: {exc_value}")
            except Exception:
                logger.exception("Обработчик ошибки сам упал")

    sys.excepthook = _hook


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
