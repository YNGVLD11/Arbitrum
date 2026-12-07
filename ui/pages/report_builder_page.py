"""Экран 3: «Сборка PDF / Почта РФ» – объединение файлов, 2-up и валидация zakaznoe.pochta.ru."""

from __future__ import annotations

import datetime
import os
from typing import List, Optional

import shiboken6
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core.converter import build_arbitr_report
from core.database import DatabaseManager
from core.logging_setup import get_logger
from core.paths import build_doc_filename, get_debtor_dir, unique_filepath
from ui.file_list import FileListPanel
from ui.preview_panel import DocumentPreviewPanel
from ui.progress_dialog import BuildProgressDialog
from ui.success_dialog import BuildSuccessDialog

logger = get_logger(__name__)


class BuildWorker(QThread):
    """Фоновый поток сборки PDF / DOCX отчёта."""

    progress = Signal(int, str)
    build_finished = Signal(dict)
    build_failed = Signal(str)

    def __init__(
        self,
        file_paths: List[str],
        output_path: str,
        layout_mode: str = "2up",
        output_format: str = "pdf",
        rotations: dict | None = None,
        new_sheet_for_landscape: bool = True,
    ):
        super().__init__()
        self.file_paths = file_paths
        self.output_path = output_path
        self.layout_mode = layout_mode
        self.output_format = output_format
        self.rotations = rotations or {}
        self.new_sheet_for_landscape = new_sheet_for_landscape
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        try:
            res = build_arbitr_report(
                file_paths=self.file_paths,
                output_path=self.output_path,
                progress_callback=self._on_progress,
                is_cancelled=lambda: self._is_cancelled,
                layout_mode=self.layout_mode,
                output_format=self.output_format,
                rotations=self.rotations,
                new_sheet_for_landscape=self.new_sheet_for_landscape,
            )
            self.build_finished.emit(res)
        except Exception as e:
            logger.exception("Сборка отчёта завершилась ошибкой")
            self.build_failed.emit(str(e))

    def _on_progress(self, percent: int, message: str):
        self.progress.emit(percent, message)

    def shutdown(self, wait_ms: int = 15000) -> None:
        self._is_cancelled = True
        if shiboken6.isValid(self) and self.isRunning() and not self.wait(wait_ms):
            logger.warning("Поток сборки не завершился за %s мс", wait_ms)


class ReportBuilderPage(QWidget):
    """Экран 3: Сборка PDF / DOCX отчёта АУ и проверка для Почты РФ."""

    report_built_for_debtor = Signal(int)  # debtor_id

    def __init__(self, db_manager: DatabaseManager, settings, theme: str = "light", parent=None):
        super().__init__(parent)
        self.db_manager = db_manager
        self.app_settings = settings
        self.current_theme = theme
        self.worker: Optional[BuildWorker] = None
        self.progress_dlg: Optional[BuildProgressDialog] = None
        self._building_debtor_id: Optional[int] = None

        self._init_ui()
        self.refresh_debtors()
        self.update_build_button_state()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)

        # Верхняя панель: выбор должника + быстрая загрузка файлов из папки должника
        debtor_bar = QFrame()
        debtor_bar.setObjectName("cardFrame")
        db_lay = QHBoxLayout(debtor_bar)
        db_lay.setContentsMargins(14, 8, 14, 8)
        db_lay.setSpacing(10)

        lbl_debtor = QLabel("Должник:")
        lbl_debtor.setObjectName("fieldLabel")
        db_lay.addWidget(lbl_debtor)

        self.debtor_combo = QComboBox()
        self.debtor_combo.setMinimumWidth(300)
        self.debtor_combo.setFixedHeight(34)
        db_lay.addWidget(self.debtor_combo, stretch=1)

        self.btn_add_from_debtor_dir = QPushButton("Добавить файлы из папки должника")
        self.btn_add_from_debtor_dir.setObjectName("secondaryButton")
        self.btn_add_from_debtor_dir.setFixedHeight(34)
        self.btn_add_from_debtor_dir.setCursor(Qt.PointingHandCursor)
        self.btn_add_from_debtor_dir.clicked.connect(self._on_add_from_debtor_folder)
        db_lay.addWidget(self.btn_add_from_debtor_dir)

        layout.addWidget(debtor_bar)

        # Сплиттер: Список файлов слева + Предпросмотр справа
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(16)
        self.splitter.setChildrenCollapsible(False)

        self.file_list_panel = FileListPanel(theme=self.current_theme, parent=self)
        self.file_list_panel.file_selected.connect(self._on_file_selected)
        self.file_list_panel.file_rotation_changed.connect(self._on_file_rotation_changed)
        self.file_list_panel.file_list_changed.connect(self.update_build_button_state)
        self.splitter.addWidget(self.file_list_panel)

        self.preview_panel = DocumentPreviewPanel(self)
        self.splitter.addWidget(self.preview_panel)

        self.splitter.setSizes([720, 360])
        layout.addWidget(self.splitter, stretch=1)

        # Нижняя кнопка сборки
        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 4, 0, 0)
        bottom.addStretch()

        self.build_btn = QPushButton("Собрать pdf-файл")
        self.build_btn.setObjectName("mainBuildButton")
        self.build_btn.clicked.connect(self._start_build)
        bottom.addWidget(self.build_btn)
        bottom.addStretch()
        layout.addLayout(bottom)

    def set_theme(self, theme_name: str):
        self.current_theme = theme_name
        self.file_list_panel.set_theme(theme_name)
        self.preview_panel.set_theme(theme_name)

    def refresh_debtors(self, select_debtor_id: Optional[int] = None):
        cur_data = self.debtor_combo.currentData()
        prev_id = select_debtor_id if select_debtor_id is not None else (
            cur_data.get("id") if isinstance(cur_data, dict) else None
        )

        self.debtor_combo.blockSignals(True)
        self.debtor_combo.clear()
        self.debtor_combo.addItem("Без привязки к должнику (общая папка)", None)

        restore_idx = 0
        for debtor in self.db_manager.get_debtors():
            fio = (debtor.get("full_name") or "").strip()
            case_no = (debtor.get("case_number") or "").strip()
            label = f"{fio} ({case_no})" if case_no else fio
            self.debtor_combo.addItem(label, debtor)
            if prev_id is not None and debtor.get("id") == prev_id:
                restore_idx = self.debtor_combo.count() - 1

        self.debtor_combo.setCurrentIndex(restore_idx)
        self.debtor_combo.blockSignals(False)

    def select_debtor(self, debtor_id: int):
        self.refresh_debtors(select_debtor_id=debtor_id)

    def load_files_for_debtor(self, debtor_id: int, file_paths: List[str]):
        """Выбирает должника и добавляет переданные файлы в список сборки."""
        self.refresh_debtors(select_debtor_id=debtor_id)
        if file_paths:
            self.file_list_panel.add_files(file_paths)

    def _on_add_from_debtor_folder(self):
        base_dir = self.app_settings.resolve_output_dir()
        start_dir = base_dir or ""
        selected = self.debtor_combo.currentData()
        if isinstance(selected, dict) and base_dir:
            start_dir = get_debtor_dir(
                base_dir,
                selected.get("full_name", "Должник"),
                selected.get("case_number", ""),
                create=True,
            )

        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Выберите документы из папки должника",
            start_dir,
            "Документы (*.pdf *.docx *.doc)",
        )
        if files:
            self.file_list_panel.add_files(files)

    def _on_file_selected(self, file_path: str):
        rot = self.file_list_panel.get_rotation(file_path)
        self.preview_panel.set_document(file_path, rotation=rot)

    def _on_file_rotation_changed(self, file_path: str, rotation: int):
        if self.preview_panel.current_file_path == file_path:
            self.preview_panel.set_rotation(rotation)

    def update_build_button_state(self):
        paths = self.file_list_panel.get_file_paths()
        count = len(paths)
        self.build_btn.setEnabled(count > 0)
        fmt = self.app_settings.output_format.lower()
        self.build_btn.setText("Собрать docx-файл" if fmt == "docx" else "Собрать pdf-файл")
        if count == 0:
            self.preview_panel.clear_preview()
        elif self.file_list_panel.list_widget.currentRow() < 0:
            self.file_list_panel.list_widget.setCurrentRow(0)

    def _worker_running(self) -> bool:
        return self.worker is not None and shiboken6.isValid(self.worker) and self.worker.isRunning()

    def _on_worker_finished(self, worker) -> None:
        if self.worker is worker:
            self.worker = None

    def shutdown(self):
        if self.worker is not None:
            if shiboken6.isValid(self.worker):
                self.worker.shutdown()
            self.worker = None
        self.preview_panel.shutdown()

    def _start_build(self):
        if self._worker_running():
            QMessageBox.information(self, "Сборка уже идёт", "Дождитесь завершения текущей сборки.")
            return

        paths = self.file_list_panel.get_file_paths()
        if not paths:
            QMessageBox.warning(self, "Внимание", "Добавьте хотя бы один файл для сборки отчёта.")
            return

        out_dir = self.app_settings.resolve_output_dir()
        if not out_dir:
            QMessageBox.critical(self, "Ошибка папки", "Каталог сохранения недоступен. Проверьте путь в настройках.")
            return

        fmt = self.app_settings.output_format.lower()
        ext = ".docx" if fmt == "docx" else ".pdf"
        today_str = datetime.datetime.now().strftime("%d.%m.%Y")

        target_dir = out_dir
        selected_debtor = self.debtor_combo.currentData()
        self._building_debtor_id = None
        if isinstance(selected_debtor, dict):
            self._building_debtor_id = selected_debtor.get("id")
            debtor_fio = (selected_debtor.get("full_name") or "").strip()
            target_dir = get_debtor_dir(
                out_dir,
                debtor_fio,
                selected_debtor.get("case_number", ""),
                subfolder="Отчёты",
                create=True,
            )
            out_filename = build_doc_filename("Отчёт АУ", debtor_fio, ext, date_str=today_str)
        else:
            out_filename = build_doc_filename("Отчёт АУ", "", ext, date_str=today_str)
        out_path = unique_filepath(target_dir, out_filename)

        rotations = self.file_list_panel.get_file_rotations()
        heading = "Формирование единого DOCX-документа" if fmt == "docx" else "Формирование единого PDF-документа"
        self.progress_dlg = BuildProgressDialog(self, heading=heading)
        self.worker = BuildWorker(
            file_paths=paths,
            output_path=out_path,
            layout_mode=self.app_settings.layout_mode,
            output_format=fmt,
            rotations=rotations,
            new_sheet_for_landscape=self.app_settings.new_sheet_for_landscape,
        )

        worker = self.worker
        self.progress_dlg.cancel_requested.connect(worker.cancel)
        worker.progress.connect(self.progress_dlg.set_progress)
        worker.build_finished.connect(self._on_build_finished)
        worker.build_failed.connect(self._on_build_failed)
        worker.finished.connect(lambda w=worker: self._on_worker_finished(w))
        worker.finished.connect(worker.deleteLater)

        self.build_btn.setEnabled(False)
        self.worker.start()
        self.progress_dlg.exec()

    def _on_build_finished(self, result_meta: dict):
        if self.progress_dlg is not None and self.progress_dlg.isVisible():
            self.progress_dlg.accept()
        self.update_build_button_state()

        # Автоматическая отметка «Финальный отчёт» в трекере должника
        if self._building_debtor_id is not None:
            self.db_manager.update_debtor_checklist(self._building_debtor_id, {"report_built": True})
            self.report_built_for_debtor.emit(self._building_debtor_id)

        out_p = result_meta.get("output_path", "")
        if out_p and os.path.exists(out_p):
            self.preview_panel.set_document(out_p, rotation=0)

        success_dlg = BuildSuccessDialog(result_meta, self)
        success_dlg.exec()

        if self.app_settings.auto_open_file and out_p and os.path.exists(out_p):
            try:
                os.startfile(out_p)
            except OSError:
                logger.warning("Не удалось открыть файл результата: %s", out_p)

    def _on_build_failed(self, err_msg: str):
        if self.progress_dlg is not None and self.progress_dlg.isVisible():
            self.progress_dlg.reject()
        self.update_build_button_state()
        QMessageBox.critical(
            self,
            "Ошибка при сборке отчёта",
            f"Произошла ошибка при формировании документа:\n\n{err_msg}",
        )
