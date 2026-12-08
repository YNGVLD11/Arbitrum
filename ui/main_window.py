"""Главное окно приложения «Арбитрум» v2.0 (CRM-архитектура).

Сайдбар с 3 основными разделами + Настройки:
  0. «Рабочий стол» (DashboardPage)
  1. «Картотека дел» (KartotekaPage)
  2. «Сборка PDF / Почта РФ» (ReportBuilderPage)
"""

from __future__ import annotations

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QWidget,
)

from core.database import DatabaseManager
from core.logging_setup import get_logger
from ui.pages.dashboard_page import DashboardPage
from ui.pages.kartoteka_page import KartotekaPage
from ui.pages.report_builder_page import ReportBuilderPage
from ui.help_dialog import HelpDialog
from ui.settings_dialog import AppSettings, SettingsDialog
from ui.sidebar import Sidebar
from ui.themes import apply_theme, get_app_icon, make_background_painter

logger = get_logger(__name__)


class MainWindow(QMainWindow):
    """Главное окно «Арбитрум» v2.0."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Арбитрум")
        self.resize(1240, 780)
        self.setMinimumSize(980, 620)
        self.setWindowIcon(get_app_icon())

        self.app_settings = AppSettings()
        self.db_manager = DatabaseManager()
        self.current_theme = self.app_settings.theme
        self.bg_painter = make_background_painter(self.current_theme)

        self._init_ui()
        self._apply_theme(self.current_theme)

    def _init_ui(self):
        self.central_widget = QWidget(self)
        self.setCentralWidget(self.central_widget)

        root_layout = QHBoxLayout(self.central_widget)
        root_layout.setContentsMargins(20, 16, 20, 18)
        root_layout.setSpacing(16)

        # 1. Левый сайдбар
        self.sidebar = Sidebar(theme=self.current_theme, parent=self)
        self.sidebar.page_changed.connect(self._on_page_changed)
        self.sidebar.help_clicked.connect(self._open_help)
        self.sidebar.settings_clicked.connect(self._open_settings)
        root_layout.addWidget(self.sidebar)

        # 2. Стек страниц
        self.stack = QStackedWidget(self)
        root_layout.addWidget(self.stack, stretch=1)

        # Страница 0: Рабочий стол (стартовый экран)
        self.dashboard_page = DashboardPage(
            db_manager=self.db_manager,
            settings=self.app_settings,
            parent=self,
        )
        self.dashboard_page.open_debtor_requested.connect(self._open_debtor_in_kartoteka)
        self.dashboard_page.create_case_from_file.connect(self._create_case_from_court_file)
        self.dashboard_page.checklist_changed.connect(self._on_dashboard_checklist_changed)
        self.stack.addWidget(self.dashboard_page)

        # Страница 1: Картотека дел (CRM-досье)
        self.kartoteka_page = KartotekaPage(
            db_manager=self.db_manager,
            settings=self.app_settings,
            parent=self,
        )
        self.kartoteka_page.debtors_changed.connect(self._on_debtors_changed)
        self.kartoteka_page.send_files_to_builder.connect(self._on_send_files_to_builder)
        self.stack.addWidget(self.kartoteka_page)

        # Страница 2: Сборка PDF / Почта РФ
        self.report_page = ReportBuilderPage(
            db_manager=self.db_manager,
            settings=self.app_settings,
            theme=self.current_theme,
            parent=self,
        )
        self.report_page.report_built_for_debtor.connect(self._on_report_built_for_debtor)
        self.stack.addWidget(self.report_page)

        # Стартовый экран – «Рабочий стол»
        self.sidebar.set_current_page(0)
        self.stack.setCurrentIndex(0)

    def _on_page_changed(self, idx: int):
        # При уходе с Картотеки сохраняем несохранённые правки в форме
        if self.stack.currentIndex() == 1 and idx != 1:
            self.kartoteka_page.debtor_form.save_now()

        self.stack.setCurrentIndex(idx)
        if idx == 0:
            self.dashboard_page.refresh()
        elif idx == 2:
            # Подставляем текущего выбранного должника из Картотеки, если он выбран
            cur = self.kartoteka_page.get_current_debtor()
            if cur and self.report_page.debtor_combo.currentData() is None:
                self.report_page.select_debtor(cur["id"])

    def _open_debtor_in_kartoteka(self, debtor_id: int, tab_index: int):
        self.sidebar.set_current_page(1)
        self.stack.setCurrentIndex(1)
        self.kartoteka_page.open_debtor(debtor_id, tab_index=tab_index)

    def _create_case_from_court_file(self, file_path: str):
        self.sidebar.set_current_page(1)
        self.stack.setCurrentIndex(1)
        self.kartoteka_page.create_debtor_from_court_file(file_path)

    def _on_dashboard_checklist_changed(self):
        self.kartoteka_page.refresh_list()

    def _on_debtors_changed(self):
        self.dashboard_page.refresh()
        self.report_page.refresh_debtors()

    def _on_send_files_to_builder(self, debtor_id: int, files: list):
        self.sidebar.set_current_page(2)
        self.stack.setCurrentIndex(2)
        self.report_page.load_files_for_debtor(debtor_id, files)

    def _on_report_built_for_debtor(self, _debtor_id: int):
        self.kartoteka_page.refresh_list()
        self.dashboard_page.refresh()

    def closeEvent(self, event):
        try:
            self.kartoteka_page.debtor_form.save_now()
        except Exception:
            pass
        self.report_page.shutdown()
        super().closeEvent(event)

    def mousePressEvent(self, event):
        if self.stack.currentIndex() == 2:
            pos = event.position().toPoint()
            child = self.childAt(pos)
            fl = self.report_page.file_list_panel
            pv = self.report_page.preview_panel
            in_list = child is not None and fl.list_widget.isAncestorOf(child)
            in_preview = child is not None and (child is pv or pv.isAncestorOf(child))
            if not in_list and not in_preview:
                fl.clear_selection()
        super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        self.bg_painter.draw(painter, QRectF(self.rect()))
        painter.end()

    def _apply_theme(self, theme_name: str):
        self.current_theme = apply_theme(QApplication.instance(), theme_name)
        self.bg_painter = make_background_painter(self.current_theme)

        self.sidebar.set_theme(self.current_theme)
        self.dashboard_page.set_theme(self.current_theme)
        self.kartoteka_page.set_theme(self.current_theme)
        self.report_page.set_theme(self.current_theme)
        self.update()

    def _open_help(self):
        dlg = HelpDialog(theme=self.current_theme, parent=self)
        dlg.exec()
        if dlg.open_settings_requested:
            self._open_settings()

    def _open_settings(self):
        dlg = SettingsDialog(self, db_manager=self.db_manager)
        dlg.settings_saved.connect(self._on_settings_saved)
        dlg.backup_restored.connect(self._on_backup_restored)
        dlg.exec()

    def _on_backup_restored(self):
        self.kartoteka_page.refresh_list()
        self.dashboard_page.refresh()
        self.report_page.refresh_debtors()

    def _on_settings_saved(self):
        self.app_settings.settings.sync()
        new_theme = self.app_settings.theme
        if new_theme != self.current_theme:
            self._apply_theme(new_theme)
        self.kartoteka_page.refresh_settings()
        self.report_page.update_build_button_state()
