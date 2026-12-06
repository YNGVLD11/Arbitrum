import os
import datetime
import shiboken6
from PySide6.QtCore import Qt, QThread, Signal, QRectF
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QSplitter, QMessageBox, QApplication, QStackedWidget,
    QComboBox, QLabel, QFrame
)
from PySide6.QtGui import QPainter

from ui.themes import (
    apply_theme, get_app_icon, make_background_painter,
)
from ui.sidebar import Sidebar
from ui.file_list import FileListPanel
from ui.preview_panel import DocumentPreviewPanel
from ui.inquiry_panel import InquiryGeneratorPanel
from ui.kartoteka_panel import KartotekaPanel
from ui.settings_dialog import SettingsDialog, AppSettings
from ui.progress_dialog import BuildProgressDialog
from ui.success_dialog import BuildSuccessDialog
from core.converter import build_arbitr_report
from core.database import DatabaseManager
from core.paths import get_debtor_dir, build_doc_filename, unique_filepath
from core.logging_setup import get_logger

logger = get_logger(__name__)


class BuildWorker(QThread):
    """
    Background worker thread for PDF compilation and Word conversion.
    """
    progress = Signal(int, str)
    build_finished = Signal(dict)
    build_failed = Signal(str)

    def __init__(
        self,
        file_paths: list[str],
        output_path: str,
        layout_mode: str = "2up",
        output_format: str = "pdf",
        rotations: dict = None,
        new_sheet_for_landscape: bool = True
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
                new_sheet_for_landscape=self.new_sheet_for_landscape
            )
            self.build_finished.emit(res)
        except Exception as e:
            logger.exception("Сборка отчёта завершилась ошибкой")
            self.build_failed.emit(str(e))

    def _on_progress(self, percent: int, message: str):
        self.progress.emit(percent, message)

    def shutdown(self, wait_ms: int = 15000) -> None:
        """Просит поток остановиться и дожидается его завершения."""
        self._is_cancelled = True
        if shiboken6.isValid(self) and self.isRunning() and not self.wait(wait_ms):
            logger.warning("Поток сборки не завершился за %s мс", wait_ms)


class MainWindow(QMainWindow):
    """
    Main Application Window with Sidebar and 2 Modules:
    1. Сборка отчёта АУ
    2. Генератор запросов
    """
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Арбитрум")
        self.resize(1180, 750)
        self.setMinimumSize(960, 600)
        self.setWindowIcon(get_app_icon())

        self.app_settings = AppSettings()
        self.db_manager = DatabaseManager()
        self.current_theme = self.app_settings.theme
        self.bg_painter = make_background_painter(self.current_theme)
        self.worker = None
        self.progress_dlg = None

        self._init_ui()
        self._apply_theme(self.current_theme)

    def _init_ui(self):
        self.central_widget = QWidget(self)
        self.setCentralWidget(self.central_widget)

        root_layout = QHBoxLayout(self.central_widget)
        root_layout.setContentsMargins(22, 18, 22, 20)
        root_layout.setSpacing(16)

        # 1. Left Sidebar
        self.sidebar = Sidebar(theme=self.current_theme, parent=self)
        self.sidebar.page_changed.connect(self._on_page_changed)
        self.sidebar.settings_clicked.connect(self._open_settings)
        root_layout.addWidget(self.sidebar)

        # 2. Main Stacked Pages
        self.stack = QStackedWidget(self)
        root_layout.addWidget(self.stack, stretch=1)

        # -------------------------------------------------------------
        # PAGE 0: Сборка отчёта АУ (Report Builder View)
        # -------------------------------------------------------------
        self.report_page = QWidget()
        report_layout = QVBoxLayout(self.report_page)
        report_layout.setContentsMargins(0, 0, 0, 0)
        report_layout.setSpacing(12)

        # Выбор должника для сохранения отчёта в его личную папку
        debtor_bar = QFrame()
        debtor_bar.setObjectName("cardFrame")
        debtor_bar_layout = QHBoxLayout(debtor_bar)
        debtor_bar_layout.setContentsMargins(14, 8, 14, 8)
        debtor_bar_layout.setSpacing(10)

        lbl_rep_debtor = QLabel("Должник:")
        lbl_rep_debtor.setObjectName("fieldLabel")
        debtor_bar_layout.addWidget(lbl_rep_debtor)

        self.report_debtor_combo = QComboBox()
        self.report_debtor_combo.setMinimumWidth(320)
        self.report_debtor_combo.setFixedHeight(34)
        debtor_bar_layout.addWidget(self.report_debtor_combo, stretch=1)
        report_layout.addWidget(debtor_bar)

        # Central Splitter (List 2/3 on Left, Preview 1/3 on Right)
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(16)
        self.splitter.setChildrenCollapsible(False)

        # Left: File List Panel
        self.file_list_panel = FileListPanel(theme=self.current_theme, parent=self)
        self.file_list_panel.file_selected.connect(self._on_file_selected)
        self.file_list_panel.file_rotation_changed.connect(self._on_file_rotation_changed)
        self.file_list_panel.file_list_changed.connect(self._update_build_button_state)
        self.splitter.addWidget(self.file_list_panel)

        # Right: Document Preview Panel
        self.preview_panel = DocumentPreviewPanel(self)
        self.splitter.addWidget(self.preview_panel)

        self.splitter.setSizes([720, 360])
        report_layout.addWidget(self.splitter, stretch=1)

        # Bottom Action Bar
        bottom_layout = QHBoxLayout()
        bottom_layout.setContentsMargins(0, 4, 0, 0)
        bottom_layout.addStretch()

        self.build_btn = QPushButton("Собрать pdf-файл")
        self.build_btn.setObjectName("mainBuildButton")
        self.build_btn.clicked.connect(self._start_build)
        bottom_layout.addWidget(self.build_btn)

        bottom_layout.addStretch()
        report_layout.addLayout(bottom_layout)

        self.stack.addWidget(self.report_page)

        # -------------------------------------------------------------
        # PAGE 1: Генератор запросов (Inquiry Generator View)
        # -------------------------------------------------------------
        self.inquiry_panel = InquiryGeneratorPanel(settings=self.app_settings, db_manager=self.db_manager, parent=self)
        self.stack.addWidget(self.inquiry_panel)

        # -------------------------------------------------------------
        # PAGE 2: Картотека (Debtor Repository View)
        # -------------------------------------------------------------
        self.kartoteka_panel = KartotekaPanel(db_manager=self.db_manager, settings=self.app_settings, parent=self)
        self.kartoteka_panel.debtors_changed.connect(self.inquiry_panel.refresh_debtors_list)
        self.kartoteka_panel.debtors_changed.connect(self._refresh_report_debtors)
        self.kartoteka_panel.debtor_selected_for_inquiry.connect(self._on_debtor_selected_for_inquiry)
        self.stack.addWidget(self.kartoteka_panel)

        self._refresh_report_debtors()
        self._update_build_button_state()

    def _refresh_report_debtors(self):
        if not hasattr(self, "report_debtor_combo"):
            return
        cur_data = self.report_debtor_combo.currentData()
        prev_id = cur_data.get("id") if isinstance(cur_data, dict) else None

        self.report_debtor_combo.blockSignals(True)
        self.report_debtor_combo.clear()
        self.report_debtor_combo.addItem("Без привязки к должнику (общая папка)", None)

        restore_idx = 0
        for debtor in self.db_manager.get_debtors():
            fio = (debtor.get("full_name") or "").strip()
            case_no = (debtor.get("case_number") or "").strip()
            label = f"{fio} ({case_no})" if case_no else fio
            self.report_debtor_combo.addItem(label, debtor)
            if prev_id is not None and debtor.get("id") == prev_id:
                restore_idx = self.report_debtor_combo.count() - 1

        self.report_debtor_combo.setCurrentIndex(restore_idx)
        self.report_debtor_combo.blockSignals(False)

    def _on_page_changed(self, idx: int):
        self.stack.setCurrentIndex(idx)

    def _worker_running(self) -> bool:
        return self.worker is not None and shiboken6.isValid(self.worker) and self.worker.isRunning()

    def _on_worker_finished(self, worker) -> None:
        if self.worker is worker:
            self.worker = None

    def closeEvent(self, event):
        if self.worker is not None:
            if shiboken6.isValid(self.worker):
                self.worker.shutdown()
            self.worker = None
        if hasattr(self, "preview_panel"):
            self.preview_panel.shutdown()
        super().closeEvent(event)

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        child = self.childAt(pos)
        if hasattr(self, "file_list_panel"):
            in_list = child is not None and self.file_list_panel.list_widget.isAncestorOf(child)
            in_preview = (
                hasattr(self, "preview_panel")
                and child is not None
                and (child is self.preview_panel or self.preview_panel.isAncestorOf(child))
            )
            if not in_list and not in_preview:
                self.file_list_panel.clear_selection()
        super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        self.bg_painter.draw(painter, QRectF(self.rect()))
        painter.end()

    def _apply_theme(self, theme_name: str):
        self.current_theme = apply_theme(QApplication.instance(), theme_name)
        self.bg_painter = make_background_painter(self.current_theme)

        self.sidebar.set_theme(self.current_theme)
        self.file_list_panel.set_theme(self.current_theme)
        if hasattr(self, "preview_panel"):
            self.preview_panel.set_theme(self.current_theme)
        if hasattr(self, "inquiry_panel"):
            self.inquiry_panel.set_theme(self.current_theme)
        if hasattr(self, "kartoteka_panel"):
            self.kartoteka_panel.set_theme(self.current_theme)
        self.update()

    def _on_debtor_selected_for_inquiry(self, debtor_dict: dict):
        self.sidebar.set_current_page(1)
        self.stack.setCurrentIndex(1)
        self.inquiry_panel.load_debtor(debtor_dict)

    def _open_settings(self):
        dlg = SettingsDialog(self, db_manager=self.db_manager)
        dlg.settings_saved.connect(self._on_settings_saved)
        dlg.backup_restored.connect(self._on_backup_restored)
        dlg.exec()

    def _on_backup_restored(self):
        if hasattr(self, "kartoteka_panel"):
            self.kartoteka_panel.refresh_table()
        self._refresh_report_debtors()

    def _on_settings_saved(self):
        new_theme = self.app_settings.theme
        if new_theme != self.current_theme:
            self._apply_theme(new_theme)
        if hasattr(self, "inquiry_panel"):
            self.inquiry_panel.refresh_defaults()
        self._update_build_button_state()

    def _on_file_selected(self, file_path: str):
        rot = self.file_list_panel.get_rotation(file_path)
        self.preview_panel.set_document(file_path, rotation=rot)

    def _on_file_rotation_changed(self, file_path: str, rotation: int):
        if self.preview_panel.current_file_path == file_path:
            self.preview_panel.set_rotation(rotation)

    def _update_build_button_state(self):
        paths = self.file_list_panel.get_file_paths()
        count = len(paths)
        self.build_btn.setEnabled(count > 0)
        fmt = self.app_settings.output_format.lower()
        btn_txt = "Собрать docx-файл" if fmt == "docx" else "Собрать pdf-файл"
        self.build_btn.setText(btn_txt)
        if count == 0:
            self.preview_panel.clear_preview()
        elif self.file_list_panel.list_widget.currentRow() < 0:
            self.file_list_panel.list_widget.setCurrentRow(0)

    def _start_build(self):
        if self._worker_running():
            QMessageBox.information(self, "Сборка уже идёт",
                                    "Дождитесь завершения текущей сборки.")
            return

        paths = self.file_list_panel.get_file_paths()
        if not paths:
            QMessageBox.warning(self, "Внимание", "Добавьте хотя бы один файл для сборки отчета.")
            return

        out_dir = self.app_settings.resolve_output_dir()
        if not out_dir:
            QMessageBox.critical(
                self, "Ошибка папки",
                "Каталог сохранения недоступен. Проверьте путь в настройках."
            )
            return

        fmt = self.app_settings.output_format.lower()
        ext = ".docx" if fmt == "docx" else ".pdf"
        today_str = datetime.datetime.now().strftime("%d.%m.%Y")

        target_dir = out_dir
        selected_debtor = self.report_debtor_combo.currentData() if hasattr(self, "report_debtor_combo") else None
        if isinstance(selected_debtor, dict):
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
            new_sheet_for_landscape=self.app_settings.new_sheet_for_landscape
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

    def _restore_build_button(self):
        self._update_build_button_state()

    def _on_build_finished(self, result_meta: dict):
        if self.progress_dlg is not None and self.progress_dlg.isVisible():
            self.progress_dlg.accept()
        self._restore_build_button()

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
                QMessageBox.information(
                    self, "Файл готов",
                    f"Не удалось открыть файл автоматически.\nОткройте его вручную:\n{out_p}"
                )

    def _on_build_failed(self, err_msg: str):
        if self.progress_dlg is not None and self.progress_dlg.isVisible():
            self.progress_dlg.reject()
        self._restore_build_button()

        QMessageBox.critical(
            self,
            "Ошибка при сборке отчета",
            f"Произошла ошибка при формировании документа:\n\n{err_msg}"
        )
