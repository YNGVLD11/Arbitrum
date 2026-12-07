"""Встроенная панель хронологии дела с kad.arbitr.ru (для вкладки «Сроки и КАД»)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List

import shiboken6
from PySide6.QtCore import QSize, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from core.logging_setup import get_logger
from ui.kad_dialog import _ACTIVE_WORKERS, _KadFetchWorker, _make_refresh_icon
from ui.motion_attach_dialog import MotionAttachDialog

logger = get_logger(__name__)


class EmbeddedKadWidget(QWidget):
    """Встроенная панель КАД (вместо модального KadDialog) для CRM-карточки должника."""

    kad_updated = Signal(int)  # debtor_id

    def __init__(self, db_manager: DatabaseManager, settings, parent=None):
        super().__init__(parent)
        self.db_manager = db_manager
        self.settings = settings
        self._debtor: Dict[str, Any] | None = None
        self._debtor_id: int | None = None
        self._case_number: str = ""
        self._kad_url: str = ""
        self._events: List[Dict[str, str]] = []
        self._worker: _KadFetchWorker | None = None

        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # Шапка КАД
        hdr = QHBoxLayout()
        hdr.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.lbl_title = QLabel("Хронология дела (kad.arbitr.ru)")
        self.lbl_title.setObjectName("formSectionHeader")
        title_col.addWidget(self.lbl_title)

        self.lbl_meta = QLabel("Данные ещё не загружались")
        self.lbl_meta.setObjectName("hintLabel")
        title_col.addWidget(self.lbl_meta)
        hdr.addLayout(title_col, stretch=1)

        self.btn_motion = QPushButton("Ходатайство о приобщении")
        self.btn_motion.setObjectName("secondaryButton")
        self.btn_motion.setFixedHeight(32)
        self.btn_motion.setCursor(Qt.PointingHandCursor)
        self.btn_motion.clicked.connect(self._open_motion_dialog)
        hdr.addWidget(self.btn_motion)

        self.btn_browser = QPushButton("Открыть на КАД")
        self.btn_browser.setObjectName("secondaryButton")
        self.btn_browser.setFixedHeight(32)
        self.btn_browser.setCursor(Qt.PointingHandCursor)
        self.btn_browser.clicked.connect(self._open_in_browser)
        hdr.addWidget(self.btn_browser)

        self.btn_refresh = QPushButton("Обновить с КАД")
        self.btn_refresh.setObjectName("primaryButton")
        self.btn_refresh.setFixedHeight(32)
        self.btn_refresh.setIcon(_make_refresh_icon("#FFFFFF"))
        self.btn_refresh.setIconSize(QSize(15, 15))
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.clicked.connect(lambda: self.start_fetch(headless=True))
        hdr.addWidget(self.btn_refresh)
        root.addLayout(hdr)

        # Плашка ближайшего заседания
        self.btn_hearing = QPushButton("")
        self.btn_hearing.setObjectName("hearingBanner")
        self.btn_hearing.setCursor(Qt.PointingHandCursor)
        self.btn_hearing.setToolTip("Нажмите, чтобы скопировать дату заседания")
        self.btn_hearing.clicked.connect(self._copy_hearing)
        self.btn_hearing.setVisible(False)
        root.addWidget(self.btn_hearing)

        # Индикатор загрузки
        self.loading_box = QWidget()
        l_lay = QHBoxLayout(self.loading_box)
        l_lay.setContentsMargins(0, 0, 0, 0)
        l_lay.setSpacing(8)
        self.lbl_loading = QLabel("Загрузка данных с kad.arbitr.ru...")
        self.lbl_loading.setObjectName("hintLabel")
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(6)
        self.progress.setTextVisible(False)
        l_lay.addWidget(self.lbl_loading)
        l_lay.addWidget(self.progress, stretch=1)
        self.loading_box.setVisible(False)
        root.addWidget(self.loading_box)

        # Ошибка + кнопка показа браузера (капча)
        self.error_row = QWidget()
        e_lay = QHBoxLayout(self.error_row)
        e_lay.setContentsMargins(0, 0, 0, 0)
        e_lay.setSpacing(8)
        self.lbl_error = QLabel("")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setObjectName("errorBanner")
        e_lay.addWidget(self.lbl_error, stretch=1)
        self.btn_visible_browser = QPushButton("Показать браузер")
        self.btn_visible_browser.setObjectName("secondaryButton")
        self.btn_visible_browser.setCursor(Qt.PointingHandCursor)
        self.btn_visible_browser.clicked.connect(lambda: self.start_fetch(headless=False))
        e_lay.addWidget(self.btn_visible_browser)
        self.error_row.setVisible(False)
        root.addWidget(self.error_row)

        # Фильтр событий
        self.search_input = QLineEdit()
        self.search_input.setFixedHeight(32)
        self.search_input.setPlaceholderText("Поиск по событиям КАД (дата, документ, банк, ФИО)...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._render_events)
        root.addWidget(self.search_input)

        # Лента событий
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setObjectName("transparentScroll")

        self.cards_container = QWidget()
        self.cards_container.setObjectName("transparentPane")
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 0, 4, 0)
        self.cards_layout.setSpacing(6)
        self.cards_layout.addStretch(1)
        self.scroll.setWidget(self.cards_container)
        root.addWidget(self.scroll, stretch=1)

    def load_debtor(self, debtor: Dict[str, Any] | None):
        self._debtor = debtor
        self.error_row.setVisible(False)
        self.loading_box.setVisible(False)
        self.btn_refresh.setEnabled(bool(debtor))
        self.btn_motion.setEnabled(bool(debtor))

        if not debtor:
            self._debtor_id = None
            self._case_number = ""
            self._kad_url = ""
            self._events = []
            self.lbl_meta.setText("Выберите должника")
            self.btn_hearing.setVisible(False)
            self._render_events()
            return

        self._debtor_id = debtor["id"]
        self._case_number = (debtor.get("case_number") or "").strip()
        cache = self.db_manager.get_kad_cache(self._debtor_id)
        self._kad_url = cache.get("kad_url", "")
        self._events = cache.get("events", [])
        last_check = cache.get("kad_last_check", "")
        self.lbl_meta.setText(f"Последняя проверка: {last_check}" if last_check else "Данные ещё не загружались")

        next_h = cache.get("kad_next_hearing", "")
        if next_h:
            self.btn_hearing.setText(f"Ближайшее заседание: {next_h}   (нажмите, чтобы скопировать)")
            self.btn_hearing.setVisible(True)
        else:
            self.btn_hearing.setVisible(False)

        self.btn_browser.setEnabled(bool(self._kad_url or self._case_number))
        self._render_events()

    def start_fetch(self, headless: bool = True):
        if not self._debtor_id:
            return
        if not self._case_number:
            self.lbl_error.setText("Укажите номер дела в карточке должника, чтобы загрузить данные с КАД.")
            self.btn_visible_browser.setVisible(False)
            self.error_row.setVisible(True)
            return

        self.error_row.setVisible(False)
        self.loading_box.setVisible(True)
        self.btn_refresh.setEnabled(False)

        target_id = self._debtor_id
        worker = _KadFetchWorker(self._case_number, self._kad_url, headless=headless)
        self._worker = worker
        _ACTIVE_WORKERS.add(worker)

        def _on_done(res: dict):
            _ACTIVE_WORKERS.discard(worker)
            worker.deleteLater()
            if not shiboken6.isValid(self):
                return
            self._handle_fetch_result(target_id, res)

        worker.finished_signal.connect(_on_done)
        worker.start()

    def _handle_fetch_result(self, target_id: int, res: dict):
        self.loading_box.setVisible(False)
        self.btn_refresh.setEnabled(True)

        err = res.get("error")
        if err:
            self.lbl_error.setText(err)
            self.btn_visible_browser.setVisible(True)
            self.error_row.setVisible(True)
            return

        now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
        kad_url = res.get("kad_url") or self._kad_url
        next_hearing = res.get("next_hearing") or ""
        events = res.get("events") or []

        self.db_manager.save_kad_cache(target_id, kad_url, now_str, next_hearing, events)
        self.kad_updated.emit(target_id)

        if self._debtor_id == target_id:
            self._kad_url = kad_url
            self._events = events
            self.lbl_meta.setText(f"Последняя проверка: {now_str}")
            if next_hearing:
                self.btn_hearing.setText(f"Ближайшее заседание: {next_hearing}   (нажмите, чтобы скопировать)")
                self.btn_hearing.setVisible(True)
            else:
                self.btn_hearing.setVisible(False)
            self.btn_browser.setEnabled(bool(self._kad_url or self._case_number))
            self._render_events()

    def _render_events(self):
        while self.cards_layout.count() > 1:
            item = self.cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        q = self.search_input.text().strip().lower()
        shown = 0
        for ev in self._events:
            date_s = ev.get("date", "")
            doc_type = ev.get("doc_type", "")
            title = ev.get("title", "")
            subject = ev.get("subject", "")
            pdf_url = ev.get("pdf_url", "")
            hay = f"{date_s} {doc_type} {title} {subject}".lower()
            if q and q not in hay:
                continue

            card = QFrame()
            card.setObjectName("cardFrame")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(10, 8, 10, 8)
            c_lay.setSpacing(4)

            top_row = QHBoxLayout()
            lbl_dt = QLabel(f"<b>{date_s}</b>  {doc_type}")
            lbl_dt.setWordWrap(True)
            top_row.addWidget(lbl_dt, stretch=1)

            if pdf_url:
                btn_pdf = QPushButton("PDF")
                btn_pdf.setObjectName("secondaryButton")
                btn_pdf.setFixedHeight(24)
                btn_pdf.setCursor(Qt.PointingHandCursor)
                btn_pdf.clicked.connect(lambda _=False, u=pdf_url: QDesktopServices.openUrl(QUrl(u)))
                top_row.addWidget(btn_pdf)
            c_lay.addLayout(top_row)

            if title:
                lbl_t = QLabel(title)
                lbl_t.setWordWrap(True)
                c_lay.addWidget(lbl_t)
            if subject:
                lbl_s = QLabel(subject)
                lbl_s.setObjectName("hintLabel")
                lbl_s.setWordWrap(True)
                c_lay.addWidget(lbl_s)

            self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)
            shown += 1

        if shown == 0:
            empty = QLabel(
                "Событий не найдено. Нажмите «Обновить с КАД», чтобы загрузить хронологию дела."
                if not self._events
                else "По вашему запросу ничего не найдено."
            )
            empty.setObjectName("hintLabel")
            empty.setAlignment(Qt.AlignCenter)
            empty.setWordWrap(True)
            self.cards_layout.insertWidget(0, empty)

    def _open_in_browser(self):
        url = self._kad_url or "https://kad.arbitr.ru/"
        QDesktopServices.openUrl(QUrl(url))

    def _copy_hearing(self):
        txt = self.btn_hearing.text().split("(")[0].replace("Ближайшее заседание:", "").strip()
        if txt:
            QGuiApplication.clipboard().setText(txt)

    def _open_motion_dialog(self):
        if not self._debtor:
            return
        dlg = MotionAttachDialog(self._debtor, self.settings, parent=self)
        dlg.exec()
