"""Выполнение длительных операций вне GUI-потока.

Раньше генерация пачки писем, разбор судебного акта и конвертация через
Word COM выполнялись прямо в обработчике клика. Пока они работают, окно
не перерисовывается, Windows помечает приложение как «Не отвечает», а
пользователь жмёт кнопки повторно.

Здесь один поток-обёртка и модальный прогресс-диалог к нему.
"""

from __future__ import annotations

from typing import Callable, Optional

import shiboken6
from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QWidget

from core.logging_setup import get_logger
from ui.progress_dialog import BuildProgressDialog

logger = get_logger(__name__)


class FunctionWorker(QThread):
    """Выполняет переданную функцию в отдельном потоке."""

    progress = Signal(int, str)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, fn: Callable, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        try:
            result = self._fn(self.progress.emit, lambda: self._cancelled)
            self.succeeded.emit(result)
        except Exception as exc:  # noqa: BLE001 - любая ошибка должна дойти до UI
            logger.exception("Фоновая операция завершилась ошибкой")
            self.failed.emit(str(exc))


def run_with_progress(
    parent: QWidget,
    title: str,
    fn: Callable,
    on_success: Callable[[object], None],
    on_error: Optional[Callable[[str], None]] = None,
    show_cancel: bool = True,
) -> Optional[FunctionWorker]:
    """Запускает ``fn`` в фоне, показывая модальный прогресс.

    ``fn`` вызывается как ``fn(emit_progress, is_cancelled)``.
    Возвращает worker (нужен вызывающему коду, чтобы держать ссылку).
    """
    dialog = BuildProgressDialog(parent, heading=title)
    dialog.setWindowTitle(title)
    if not show_cancel:
        dialog.cancel_btn.setEnabled(False)

    worker = FunctionWorker(fn, parent)

    def _finish_success(result) -> None:
        if dialog.isVisible():
            dialog.accept()
        on_success(result)

    def _finish_error(message: str) -> None:
        if dialog.isVisible():
            dialog.reject()
        if on_error is not None:
            on_error(message)

    dialog.cancel_requested.connect(worker.cancel)
    worker.progress.connect(dialog.set_progress)
    worker.succeeded.connect(_finish_success)
    worker.failed.connect(_finish_error)
    worker.finished.connect(worker.deleteLater)

    worker.start()
    dialog.exec()
    dialog.deleteLater()
    return worker


def shutdown_worker(worker: Optional[FunctionWorker], wait_ms: int = 15000) -> None:
    """Аккуратно дождаться завершения воркера перед закрытием окна."""
    if worker is not None and shiboken6.isValid(worker) and worker.isRunning():
        worker.cancel()
        if not worker.wait(wait_ms):
            logger.warning("Фоновый поток не завершился за %s мс", wait_ms)
