"""Экран 1: «Рабочий стол» – ежедневный контроль сроков и заседаний КАД по всем активным делам."""

from __future__ import annotations

import os
from typing import Any, Dict, List

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from core.database import DatabaseManager
from ui.themes import repolish


class DashboardPage(QWidget):
    """Стартовый экран: горящие процессуальные сроки и ближайшие заседания КАД."""

    open_debtor_requested = Signal(int, int)   # (debtor_id, tab_index)
    create_case_from_file = Signal(str)        # file_path (PDF/DOCX)
    checklist_changed = Signal()

    def __init__(self, db_manager: DatabaseManager, settings, parent=None):
        super().__init__(parent)
        self.db_manager = db_manager
        self.settings = settings
        self.current_theme = getattr(settings, "theme", "light") or "light"
        self._active_filter = "week"  # "week" | "overdue" | "kad" | "all"
        self._filter_btns: Dict[str, QPushButton] = {}
        self.setAcceptDrops(True)

        self._init_ui()
        self.refresh()

    def set_theme(self, theme_name: str):
        self.current_theme = theme_name
        self._update_filter_styles()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if os.path.splitext(url.toLocalFile())[1].lower() in (".pdf", ".docx", ".doc"):
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event):
        for url in event.mimeData().urls():
            fp = url.toLocalFile()
            if os.path.splitext(fp)[1].lower() in (".pdf", ".docx", ".doc"):
                self.create_case_from_file.emit(fp)
                break

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # -----------------------------------------------------------------
        # Верхняя панель: заголовок, кнопка «+ Новое дело» и фильтры
        # -----------------------------------------------------------------
        top_card = QFrame()
        top_card.setObjectName("cardFrame")
        top_lay = QVBoxLayout(top_card)
        top_lay.setContentsMargins(16, 12, 16, 12)
        top_lay.setSpacing(10)

        row1 = QHBoxLayout()
        row1.setSpacing(12)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        lbl_title = QLabel("Рабочий стол")
        lbl_title.setObjectName("dialogTitle")
        self.lbl_summary = QLabel("Загрузка данных...")
        self.lbl_summary.setObjectName("hintLabel")
        title_col.addWidget(lbl_title)
        title_col.addWidget(self.lbl_summary)
        row1.addLayout(title_col, stretch=1)

        btn_new_case = QPushButton("+ Новое дело по судебному акту")
        btn_new_case.setObjectName("primaryButton")
        btn_new_case.setFixedHeight(36)
        btn_new_case.setCursor(Qt.PointingHandCursor)
        btn_new_case.setToolTip("Выберите PDF или Word с решением суда (или перетащите файл прямо в окно)")
        btn_new_case.clicked.connect(self._on_pick_court_file)
        row1.addWidget(btn_new_case)

        btn_refresh = QPushButton("Обновить")
        btn_refresh.setObjectName("secondaryButton")
        btn_refresh.setFixedHeight(36)
        btn_refresh.setCursor(Qt.PointingHandCursor)
        btn_refresh.clicked.connect(self.refresh)
        row1.addWidget(btn_refresh)
        top_lay.addLayout(row1)

        # Кнопки фильтров
        row_filters = QHBoxLayout()
        row_filters.setSpacing(8)
        filters = [
            ("week", "На эту неделю"),
            ("overdue", "Просроченные"),
            ("kad", "Ближайшие заседания (КАД)"),
            ("all", "Все активные дела"),
        ]
        for key, label in filters:
            btn = QPushButton(label)
            btn.setObjectName("secondaryButton")
            btn.setFixedHeight(30)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, k=key: self._set_filter(k))
            row_filters.addWidget(btn)
            self._filter_btns[key] = btn
        row_filters.addStretch()
        top_lay.addLayout(row_filters)

        root.addWidget(top_card)

        # -----------------------------------------------------------------
        # Основная область: 2 колонки (Сроки слева, Заседания КАД справа)
        # -----------------------------------------------------------------
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(14)
        self.splitter.setChildrenCollapsible(False)

        # Левая колонка: Горящие процессуальные сроки
        self.tasks_card = QFrame()
        self.tasks_card.setObjectName("cardFrame")
        t_lay = QVBoxLayout(self.tasks_card)
        t_lay.setContentsMargins(14, 12, 14, 12)
        t_lay.setSpacing(8)

        t_hdr = QHBoxLayout()
        lbl_t = QLabel("Горящие процессуальные сроки")
        lbl_t.setObjectName("cardTitle")
        self.lbl_tasks_cnt = QLabel("0 задач")
        self.lbl_tasks_cnt.setObjectName("countLabel")
        t_hdr.addWidget(lbl_t)
        t_hdr.addStretch()
        t_hdr.addWidget(self.lbl_tasks_cnt)
        t_lay.addLayout(t_hdr)

        t_scroll = QScrollArea()
        t_scroll.setWidgetResizable(True)
        t_scroll.setFrameShape(QFrame.NoFrame)
        t_scroll.setObjectName("transparentScroll")
        t_content = QWidget()
        t_content.setObjectName("transparentPane")
        self.tasks_list_lay = QVBoxLayout(t_content)
        self.tasks_list_lay.setContentsMargins(0, 0, 4, 0)
        self.tasks_list_lay.setSpacing(6)
        self.tasks_list_lay.addStretch(1)
        t_scroll.setWidget(t_content)
        t_lay.addWidget(t_scroll, stretch=1)
        self.splitter.addWidget(self.tasks_card)

        # Правая колонка: Судебные заседания (КАД)
        self.kad_card = QFrame()
        self.kad_card.setObjectName("cardFrame")
        k_lay = QVBoxLayout(self.kad_card)
        k_lay.setContentsMargins(14, 12, 14, 12)
        k_lay.setSpacing(8)

        k_hdr = QHBoxLayout()
        lbl_k = QLabel("Судебные заседания (КАД)")
        lbl_k.setObjectName("cardTitle")
        self.lbl_kad_cnt = QLabel("0 заседаний")
        self.lbl_kad_cnt.setObjectName("countLabel")
        k_hdr.addWidget(lbl_k)
        k_hdr.addStretch()
        k_hdr.addWidget(self.lbl_kad_cnt)
        k_lay.addLayout(k_hdr)

        k_scroll = QScrollArea()
        k_scroll.setWidgetResizable(True)
        k_scroll.setFrameShape(QFrame.NoFrame)
        k_scroll.setObjectName("transparentScroll")
        k_content = QWidget()
        k_content.setObjectName("transparentPane")
        self.kad_list_lay = QVBoxLayout(k_content)
        self.kad_list_lay.setContentsMargins(0, 0, 4, 0)
        self.kad_list_lay.setSpacing(6)
        self.kad_list_lay.addStretch(1)
        k_scroll.setWidget(k_content)
        k_lay.addWidget(k_scroll, stretch=1)
        self.splitter.addWidget(self.kad_card)

        self.splitter.setSizes([660, 440])
        root.addWidget(self.splitter, stretch=1)
        self._update_filter_styles()

    def _set_filter(self, key: str):
        self._active_filter = key
        self._update_filter_styles()
        self.refresh()

    def _update_filter_styles(self):
        for k, btn in self._filter_btns.items():
            btn.setProperty("active", k == self._active_filter)
            repolish(btn)

    def _on_pick_court_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите решение суда (PDF / Word)",
            "",
            "Документы (*.pdf *.docx *.doc)",
        )
        if path:
            self.create_case_from_file.emit(path)

    def refresh(self):
        data = self.db_manager.get_all_upcoming_deadlines()
        all_tasks: List[Dict[str, Any]] = data["tasks"]
        hearings: List[Dict[str, Any]] = data["hearings"]
        active_count = data["active_count"]

        pending_tasks = [t for t in all_tasks if not t["done"]]
        overdue_cnt = sum(1 for t in pending_tasks if t["days_left"] <= 0)
        week_cnt = sum(1 for t in pending_tasks if t["days_left"] <= 7)

        self.lbl_summary.setText(
            f"Активных дел: {active_count}   •   Просрочено / сегодня: {overdue_cnt}   •   "
            f"На ближайшие 7 дней: {week_cnt}   •   Заседаний в КАД: {len(hearings)}"
        )

        # Фильтрация задач
        if self._active_filter == "overdue":
            shown_tasks = [t for t in pending_tasks if t["days_left"] <= 0]
        elif self._active_filter == "week":
            shown_tasks = [t for t in pending_tasks if t["days_left"] <= 7]
        else:
            shown_tasks = pending_tasks

        self.tasks_card.setVisible(self._active_filter != "kad")
        self.kad_card.setVisible(True)

        self._render_tasks(shown_tasks)
        self._render_hearings(hearings)

    def _clear_layout(self, lay: QVBoxLayout):
        while lay.count() > 1:
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _render_tasks(self, tasks: List[Dict[str, Any]]):
        self._clear_layout(self.tasks_list_lay)
        self.lbl_tasks_cnt.setText(f"{len(tasks)} задач")

        if not tasks:
            lbl = QLabel(
                "Нет горящих задач по выбранному фильтру.\n"
                "Добавьте дело по судебному акту или выберите фильтр «Все активные дела»."
            )
            lbl.setObjectName("hintLabel")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setWordWrap(True)
            self.tasks_list_lay.insertWidget(0, lbl)
            return

        color_map = {"overdue": "#DC2626", "soon": "#D97706", "ok": "#16A34A"}

        for t in tasks:
            card = QFrame()
            card.setObjectName("creditorRowCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(10, 8, 10, 8)
            row.setSpacing(10)

            chk = QCheckBox()
            chk.setToolTip("Отметить этап как выполненный")
            chk.setChecked(t["done"])
            chk.toggled.connect(
                lambda checked, did=t["debtor_id"], ckey=t["checklist_key"]: self._on_task_checked(did, ckey, checked)
            )
            row.addWidget(chk)

            info_btn = QPushButton(
                f"{t['debtor_fio']}  ({t['case_number'] or 'без №'})\n"
                f"{t['title']} – до {t['date']}"
            )
            info_btn.setFlat(True)
            info_btn.setCursor(Qt.PointingHandCursor)
            info_btn.setStyleSheet("text-align: left; padding: 2px; border: none; background: transparent;")
            info_btn.clicked.connect(
                lambda _=False, did=t["debtor_id"], tab=t["target_tab"]: self.open_debtor_requested.emit(did, tab)
            )
            row.addWidget(info_btn, stretch=1)

            badge_lbl = QLabel(t["badge_text"])
            c_hex = color_map.get(t["state"], "#16A34A")
            badge_lbl.setStyleSheet(f"color: {c_hex}; font-weight: 600;")
            row.addWidget(badge_lbl)

            self.tasks_list_lay.insertWidget(self.tasks_list_lay.count() - 1, card)

    def _render_hearings(self, hearings: List[Dict[str, Any]]):
        self._clear_layout(self.kad_list_lay)
        self.lbl_kad_cnt.setText(f"{len(hearings)} заседаний")

        if not hearings:
            lbl = QLabel(
                "Нет запланированных заседаний в кэше КАД.\n"
                "Откройте дело в Картотеке → «3. Сроки и КАД» и нажмите «Обновить с КАД»."
            )
            lbl.setObjectName("hintLabel")
            lbl.setAlignment(Qt.AlignCenter)
            lbl.setWordWrap(True)
            self.kad_list_lay.insertWidget(0, lbl)
            return

        for h in hearings:
            card = QFrame()
            card.setObjectName("creditorRowCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(10, 8, 10, 8)
            row.setSpacing(8)

            btn = QPushButton(
                f"{h['debtor_fio']}  ({h['case_number'] or 'без №'})\n"
                f"Заседание: {h['hearing_text']}"
            )
            btn.setFlat(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet("text-align: left; padding: 2px; border: none; background: transparent;")
            btn.clicked.connect(
                lambda _=False, did=h["debtor_id"]: self.open_debtor_requested.emit(did, 2)
            )
            row.addWidget(btn, stretch=1)

            self.kad_list_lay.insertWidget(self.kad_list_lay.count() - 1, card)

    def _on_task_checked(self, debtor_id: int, checklist_key: str, checked: bool):
        self.db_manager.update_debtor_checklist(debtor_id, {checklist_key: checked})
        self.checklist_changed.emit()
        self.refresh()
