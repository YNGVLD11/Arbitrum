from datetime import datetime
from functools import partial
from typing import Any, Dict, List, Set

import shiboken6

from PySide6.QtCore import Qt, QThread, Signal, QUrl, QSize
from PySide6.QtGui import QDesktopServices, QGuiApplication, QIcon, QPixmap, QPainter, QPen, QColor
from PySide6.QtWidgets import (
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QLineEdit,
    QScrollArea,
    QWidget,
    QFrame,
    QProgressBar,
    QStyle,
    QSizePolicy,
)

from core.database import DatabaseManager
from ui.settings_dialog import AppSettings
from core.kad_parser import fetch_kad_case
from core.logging_setup import get_logger
from ui.themes import get_app_icon, repolish

logger = get_logger(__name__)
from ui.motion_attach_dialog import MotionAttachDialog


def _make_refresh_icon(color_hex: str = "#FFFFFF") -> QIcon:
    """Рисует минималистичную иконку обновления (круговая стрелка)."""
    pm = QPixmap(20, 20)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color_hex), 2.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    p.setPen(pen)
    # Дуга ~290 градусов
    p.drawArc(3, 3, 14, 14, 45 * 16, 285 * 16)
    # Наконечник стрелки справа сверху
    p.drawLine(14, 3, 17, 6)
    p.drawLine(14, 7, 17, 6)
    p.end()
    return QIcon(pm)


class _KadFetchWorker(QThread):
    finished_signal = Signal(dict)

    def __init__(self, case_number: str, kad_url: str = "", parent=None, headless: bool = True):
        super().__init__(parent)
        self.case_number = case_number
        self.kad_url = kad_url
        self.headless = headless

    def run(self):
        try:
            result = fetch_kad_case(self.case_number, self.kad_url, headless=self.headless)
        except Exception as exc:  # поток не должен умирать молча: иначе окно висит в «Загрузке»
            logger.exception("Не удалось загрузить дело из КАД")
            result = {"error": f"Не удалось получить данные с kad.arbitr.ru: {exc}"}
        self.finished_signal.emit(result)


# Живые потоки загрузки КАД. Окно может закрыться раньше, чем Playwright
# вернёт результат, поэтому владелец потока — этот набор, а не диалог:
# иначе QThread уничтожался бы на ходу вместе с окном.
_ACTIVE_WORKERS = set()


class KadDialog(QDialog):
    """Модальное окно просмотра хода дела на kad.arbitr.ru."""

    def __init__(self, db: DatabaseManager, debtor_id: int, debtor_name: str, case_number: str, parent=None, accent_color: str = "#7C3AED"):
        super().__init__(parent)
        self.db = db
        self.debtor_id = debtor_id
        self.debtor_name = debtor_name
        self.case_number = (case_number or "").strip()
        self._accent_color = accent_color or "#7C3AED"

        self.setWindowTitle(f"Ход дела (КАД) — {self.case_number or self.debtor_name}")
        self.setWindowIcon(get_app_icon())
        self._apply_initial_geometry()

        self._cache = self.db.get_kad_cache(self.debtor_id)
        self._kad_url: str = self._cache.get("kad_url", "")
        self._events: List[Dict[str, str]] = self._cache.get("events", [])
        self._previous_keys: Set[str] = {self._event_key(e) for e in self._events}
        self._new_keys: Set[str] = set()
        self._worker: _KadFetchWorker | None = None
        self._selected_event: Dict[str, str] | None = None
        self._selected_card: "_KadEventCard | None" = None

        self._init_ui()
        self._render_events()

    @staticmethod
    def _event_key(ev: Dict[str, str]) -> str:
        return f"{ev.get('date', '')}|{ev.get('doc_type', '')}|{ev.get('title', '')[:80]}"

    def _apply_initial_geometry(self):
        width, height = 1200, 720
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            width = min(width, max(780, avail.width() - 40))
            height = min(height, max(520, avail.height() - 40))
        self.setMinimumSize(780, 520)
        self.resize(width, height)

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # Шапка
        header_row = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(2)

        self.lbl_title = QLabel(f"Дело № {self.case_number or 'не указан'} — {self.debtor_name}")
        self.lbl_title.setObjectName("dialogTitle")
        title_box.addWidget(self.lbl_title)

        self.lbl_meta = QLabel(self._format_meta_text())
        self.lbl_meta.setObjectName("hintLabel")
        title_box.addWidget(self.lbl_meta)

        header_row.addLayout(title_box, 1)

        self.btn_browser = QPushButton("Открыть в браузере")
        self.btn_browser.setObjectName("secondaryButton")
        self.btn_browser.setFixedHeight(34)
        self.btn_browser.setCursor(Qt.PointingHandCursor)
        self.btn_browser.clicked.connect(self._open_in_browser)
        header_row.addWidget(self.btn_browser)

        self.btn_refresh = QPushButton("")
        self.btn_refresh.setObjectName("primaryButton")
        self.btn_refresh.setToolTip("Обновить данные из КАД")
        self.btn_refresh.setFixedSize(36, 34)
        self.btn_refresh.setIcon(_make_refresh_icon("#FFFFFF"))
        self.btn_refresh.setIconSize(QSize(18, 18))
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        # clicked передаёт checked — вызываем без аргументов, иначе False
        # попадёт в параметр headless и браузер станет видимым.
        self.btn_refresh.clicked.connect(lambda: self.start_fetch())
        header_row.addWidget(self.btn_refresh)

        root.addLayout(header_row)

        # Плашка ближайшего заседания (кликабельна для копирования)
        self.btn_hearing = QPushButton("")
        self.btn_hearing.setCursor(Qt.PointingHandCursor)
        self.btn_hearing.setToolTip("Нажмите, чтобы скопировать дату заседания")
        self.btn_hearing.setObjectName("hearingBanner")
        self.btn_hearing.clicked.connect(self._copy_hearing)
        self._update_hearing_banner(self._cache.get("next_hearing", ""))
        root.addWidget(self.btn_hearing)

        # Индикатор загрузки
        self.loading_box = QWidget()
        loading_layout = QHBoxLayout(self.loading_box)
        loading_layout.setContentsMargins(0, 0, 0, 0)
        loading_layout.setSpacing(10)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setFixedHeight(6)
        self.progress.setTextVisible(False)
        self.lbl_loading = QLabel("Загрузка данных с kad.arbitr.ru...")
        self.lbl_loading.setObjectName("hintLabel")

        loading_layout.addWidget(self.lbl_loading)
        loading_layout.addWidget(self.progress, 1)
        self.loading_box.setVisible(False)
        root.addWidget(self.loading_box)

        # Сообщение об ошибке (если возникнет)
        self.error_row = QWidget()
        error_layout = QHBoxLayout(self.error_row)
        error_layout.setContentsMargins(0, 0, 0, 0)
        error_layout.setSpacing(8)

        self.lbl_error = QLabel("")
        self.lbl_error.setWordWrap(True)
        self.lbl_error.setObjectName("errorBanner")
        error_layout.addWidget(self.lbl_error, 1)

        # Загрузка идёт в невидимом браузере; если сайт требует проверку,
        # окно можно показать явно.
        self.btn_visible_browser = QPushButton("Показать браузер")
        self.btn_visible_browser.setObjectName("secondaryButton")
        self.btn_visible_browser.setCursor(Qt.PointingHandCursor)
        self.btn_visible_browser.setToolTip(
            "Открыть окно браузера — нужно, если КАД просит пройти проверку (капчу)"
        )
        self.btn_visible_browser.clicked.connect(lambda: self.start_fetch(headless=False))
        self.btn_visible_browser.setVisible(False)
        error_layout.addWidget(self.btn_visible_browser, 0, Qt.AlignTop)

        self.error_row.setVisible(False)
        root.addWidget(self.error_row)

        # Строка поиска
        self.search_input = QLineEdit()
        self.search_input.setFixedHeight(36)
        self.search_input.setPlaceholderText("Поиск по фамилии, документу, банку или дате...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._render_events)
        root.addWidget(self.search_input)
        root.addSpacing(8)

        # Список прямоугольных карточек хронологии (прозрачная подложка в цвет фона модалки)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setObjectName("transparentScroll")

        self.cards_container = QWidget()
        self.cards_container.setObjectName("transparentPane")
        self.cards_layout = QVBoxLayout(self.cards_container)
        self.cards_layout.setContentsMargins(0, 0, 4, 0)
        self.cards_layout.setSpacing(8)
        self.cards_layout.addStretch(1)

        self.scroll.setWidget(self.cards_container)
        root.addWidget(self.scroll, 1)

        # Подвал
        footer = QHBoxLayout()
        self.lbl_count = QLabel("")
        self.lbl_count.setObjectName("hintLabel")
        footer.addWidget(self.lbl_count)
        footer.addStretch(1)

        self.btn_motion = QPushButton("Ходатайство о приобщении")
        self.btn_motion.setObjectName("primaryButton")
        self.btn_motion.setCursor(Qt.PointingHandCursor)
        self.btn_motion.clicked.connect(self._open_motion_dialog)
        footer.addWidget(self.btn_motion)
        root.addLayout(footer)

    def _format_meta_text(self) -> str:
        last_check = self._cache.get("kad_last_check", "")
        if last_check:
            return f"Последняя проверка: {last_check}"
        return "Данные ещё не загружались"

    def _update_hearing_banner(self, text: str):
        if text:
            self.btn_hearing.setText(f"Ближайшее заседание: {text}   (нажмите, чтобы скопировать)")
            self.btn_hearing.setVisible(True)
        else:
            self.btn_hearing.setVisible(False)

    def _copy_hearing(self):
        text = self._cache.get("next_hearing", "")
        if text:
            QGuiApplication.clipboard().setText(text)
            self.btn_hearing.setText(f"Скопировано: {text}")

    def _open_in_browser(self):
        url = self._kad_url or "https://kad.arbitr.ru/"
        QDesktopServices.openUrl(QUrl(url))

    def _on_card_selected(self, ev: Dict[str, str], card: "_KadEventCard"):
        if self._selected_card is not None and self._selected_card is not card:
            try:
                self._selected_card.set_selected(False)
            except RuntimeError:
                pass
        self._selected_card = card
        self._selected_event = ev
        card.set_selected(True)

    def _open_motion_dialog(self):
        def_date = ""
        if self._selected_event:
            def_date = self._selected_event.get("date", "")
        elif self._events:
            for ev in self._events:
                if "определен" in (ev.get("doc_type", "") + " " + ev.get("title", "")).lower():
                    def_date = ev.get("date", "")
                    break
            if not def_date:
                def_date = self._events[0].get("date", "")

        debtor_data = None
        if hasattr(self.db, "get_debtor_by_id"):
            debtor_data = self.db.get_debtor_by_id(self.debtor_id)
        if not debtor_data:
            debtor_data = {
                "id": self.debtor_id,
                "full_name": self.debtor_name,
                "case_number": self.case_number,
            }
        settings = AppSettings()
        dlg = MotionAttachDialog(debtor_data=debtor_data, settings=settings, def_date=def_date, parent=self)
        dlg.exec()

    def start_fetch(self, headless: bool = True):
        if self._worker_running():
            return
        self.error_row.setVisible(False)
        self.loading_box.setVisible(True)
        self.btn_refresh.setEnabled(False)

        # Без родителя: окно может закрыться, пока поток ещё работает.
        worker = _KadFetchWorker(self.case_number, self._kad_url, headless=headless)
        self._worker = worker
        _ACTIVE_WORKERS.add(worker)
        worker.finished_signal.connect(self._on_fetch_finished)
        # Снятие ссылки — до deleteLater, иначе обращение к уже удалённому
        # объекту падало с «Internal C++ object already deleted».
        worker.finished.connect(partial(_ACTIVE_WORKERS.discard, worker))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _worker_running(self) -> bool:
        """Есть ли живой работающий поток загрузки."""
        worker = self._worker
        if worker is None:
            return False
        if not shiboken6.isValid(worker):
            # Поток уже завершился и был удалён — ссылку пора забыть.
            self._worker = None
            return False
        return worker.isRunning()

    def closeEvent(self, event):
        self._stop_worker()
        super().closeEvent(event)

    def done(self, result):
        self._stop_worker()
        super().done(result)

    def _stop_worker(self):
        worker = self._worker
        if worker is None:
            return

        still_running = False
        if shiboken6.isValid(worker):
            still_running = worker.isRunning()
            if still_running:
                worker.requestInterruption()
                if worker.wait(5000):
                    still_running = False
                else:
                    logger.warning(
                        "Поток загрузки КАД не завершился за 5 секунд — окно "
                        "закроется, поток доработает и удалится сам"
                    )

        try:
            worker.finished_signal.disconnect(self._on_fetch_finished)
        except (RuntimeError, TypeError):
            pass

        self._worker = None
        if still_running:
            # Поток доработает сам: он не привязан к окну и удалится по finished.
            return
        _ACTIVE_WORKERS.discard(worker)
        if shiboken6.isValid(worker):
            worker.deleteLater()

    def _on_fetch_finished(self, result: Dict[str, Any]):
        self.loading_box.setVisible(False)
        self.btn_refresh.setEnabled(True)

        if result.get("error"):
            self.lbl_error.setText(result["error"])
            self.error_row.setVisible(True)
            self.btn_visible_browser.setVisible(True)
            if result.get("kad_url"):
                self._kad_url = result["kad_url"]
            return

        self.error_row.setVisible(False)
        self.btn_visible_browser.setVisible(False)

        self._kad_url = result.get("kad_url", self._kad_url)
        next_hearing = result.get("next_hearing", "")
        new_events: List[Dict[str, str]] = result.get("events", [])

        if self._previous_keys:
            self._new_keys = {
                self._event_key(e) for e in new_events if self._event_key(e) not in self._previous_keys
            }
        else:
            self._new_keys = set()

        self._events = new_events
        now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
        self._cache = {
            "kad_url": self._kad_url,
            "kad_last_check": now_str,
            "next_hearing": next_hearing,
            "events": self._events,
        }
        self.db.save_kad_cache(self.debtor_id, self._kad_url, now_str, next_hearing, self._events)

        self.lbl_meta.setText(self._format_meta_text())
        self._update_hearing_banner(next_hearing)
        self._render_events()

    def _active_filter(self) -> str:
        # Панель фильтров была удалена, а обращение к её кнопкам осталось и
        # падало с AttributeError. Возвращаем «все», если кнопок нет.
        buttons = getattr(self, "_filter_buttons", None) or {}
        for key, btn in buttons.items():
            if btn.isChecked():
                return key
        return "all"

    def _render_events(self):
        # Очищаем старые карточки (кроме последнего stretch)
        while self.cards_layout.count() > 1:
            item = self.cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        query = self.search_input.text().strip().lower()

        filtered: List[Dict[str, str]] = []
        for ev in self._events:
            if query:
                haystack = " ".join(
                    [
                        ev.get("date", ""),
                        ev.get("doc_type", ""),
                        ev.get("author", ""),
                        ev.get("title", ""),
                        ev.get("reply_to", ""),
                    ]
                ).lower()
                if query not in haystack:
                    continue

            filtered.append(ev)

        if not filtered:
            msg = (
                "Данные ещё не загружены. Нажмите кнопку обновления в правом верхнем углу."
                if not self._events
                else "Событий по выбранному запросу не найдено."
            )
            empty = QLabel(msg)
            empty.setAlignment(Qt.AlignCenter)
            empty.setObjectName("emptyState")
            self.cards_layout.insertWidget(0, empty)
        else:
            for idx, ev in enumerate(filtered):
                is_new = self._event_key(ev) in self._new_keys
                card = self._build_event_card(ev, is_new)
                self.cards_layout.insertWidget(idx, card)

        self.lbl_count.setText(f"Показано событий: {len(filtered)} из {len(self._events)}")

    def _build_event_card(self, ev: Dict[str, str], is_new: bool) -> QFrame:
        card = _KadEventCard(ev, is_new, self._accent_color, self)
        card.selected.connect(self._on_card_selected)
        return card


class _KadEventCard(QFrame):
    """Карточка события КАД.

    Высота подстраивается под текст, поэтому он не обрезается ни сверху,
    ни снизу; кнопка «+» для раскрытия больше не нужна.
    """

    MIN_HEIGHT = 68
    selected = Signal(object, object)

    # Внутри карточки шрифт мельче общего: длинные формулировки КАД
    # (тип документа + суть + «в ответ на») должны помещаться целиком.
    _CARD_QSS = (
        "QLabel#cardTitle { font-size: 13px; }"
        "QLabel#fieldLabel { font-size: 12px; }"
        "QLabel#valueLabel { font-size: 12px; }"
        "QLabel#captionLabel { font-size: 10px; }"
        "QLabel#kadBadge { font-size: 10px; }"
        "QLabel#hintLabel { font-size: 11px; }"
    )

    def set_selected(self, is_selected: bool):
        self.setProperty("selected", is_selected)
        repolish(self)

    def mousePressEvent(self, event):
        self.selected.emit(self._ev, self)
        super().mousePressEvent(event)

    def __init__(self, ev: Dict[str, str], is_new: bool, accent_color: str = "#7C3AED", parent=None):
        super().__init__(parent)
        self._ev = ev
        self._is_new = is_new
        self._accent_color = accent_color

        self.setObjectName("kadEventCard")
        self.setProperty("new", bool(is_new))
        self.setStyleSheet(self._CARD_QSS)
        self.set_selected(False)
        self.setMinimumHeight(self.MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)

        row = QHBoxLayout(self)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(12)

        # 1. Левая колонка: дата + тип
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(2)
        lbl_date = QLabel(ev.get("date", "") or "—")
        lbl_date.setObjectName("cardTitle")
        lbl_type = QLabel(ev.get("doc_type", ""))
        lbl_type.setWordWrap(True)
        lbl_type.setObjectName("captionLabel")
        left.addWidget(lbl_date)
        left.addWidget(lbl_type)
        if is_new:
            badge = QLabel("НОВОЕ")
            badge.setObjectName("kadBadge")
            left.addWidget(badge)
        left_wrap = QWidget()
        left_wrap.setObjectName("transparentPane")
        left_wrap.setLayout(left)
        left_wrap.setFixedWidth(140)
        left.addStretch(1)
        row.addWidget(left_wrap)

        # 2. Центральная колонка: автор + суть
        center = QVBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(2)
        if ev.get("author"):
            lbl_author = QLabel(ev["author"])
            lbl_author.setWordWrap(True)
            lbl_author.setObjectName("fieldLabel")
            center.addWidget(lbl_author)

        lbl_title = QLabel(ev.get("title", ""))
        lbl_title.setWordWrap(True)
        lbl_title.setObjectName("valueLabel")
        lbl_title.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        center.addWidget(lbl_title, 1)
        row.addLayout(center, 3)

        # 3. Правая колонка: в ответ на / от кого (фамилия)
        right_text = ev.get("reply_to", "")
        lbl_reply = QLabel(right_text)
        lbl_reply.setWordWrap(True)
        lbl_reply.setObjectName("hintLabel")
        lbl_reply.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        lbl_reply.setMinimumWidth(150)
        lbl_reply.setMaximumWidth(340)
        row.addWidget(lbl_reply, 2)

        # 4. Акцентная кнопка «Открыть PDF» — ширина по тексту, а не 128 px:
        # иначе подпись обрезалась до «Открыть PD».
        pdf_url = ev.get("pdf_url", "")
        if pdf_url:
            btn_pdf = QPushButton("Открыть PDF")
            btn_pdf.setIcon(self.style().standardIcon(QStyle.SP_FileIcon))
            btn_pdf.setIconSize(QSize(15, 15))
            btn_pdf.setCursor(Qt.PointingHandCursor)
            btn_pdf.setObjectName("primaryButton")
            btn_pdf.ensurePolished()
            needed = (
                btn_pdf.fontMetrics().horizontalAdvance("Открыть PDF")
                + btn_pdf.iconSize().width()
                + 52  # отступы QSS (padding 6px 20px) + промежуток до иконки
            )
            btn_pdf.setMinimumWidth(needed)
            btn_pdf.setMinimumHeight(32)
            btn_pdf.clicked.connect(lambda _=False, u=pdf_url: QDesktopServices.openUrl(QUrl(u)))
            row.addWidget(btn_pdf, 0, Qt.AlignVCenter)

        self._left_wrap = left_wrap
        self._lbl_title = lbl_title
        self._lbl_reply = lbl_reply
