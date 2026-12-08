"""Экран 2: «Картотека дел» – реестр должников слева + единое CRM-досье справа."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import qtawesome as qta
from PySide6.QtCore import QDate, Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.court_parser import parse_court_decision
from core.database import CHECKLIST_STEPS, DatabaseManager
from core.deadlines import calculate_deadlines, parse_date
from core.debtor_exporter import export_debtor_to_text, parse_debtor_from_text
from core.doc_builder import (
    GROUP_A_DOCS,
    GROUP_B_DOCS,
    GROUP_C_DOCS,
    STARTER_PACK_IDS,
    build_documents_batch,
)
from core.inquiry_generator import detect_region_info, get_regions_dict
from core.logging_setup import get_logger
from core.paths import get_debtor_dir, read_text_file, save_attached_file
from ui.themes import color as theme_color, repolish
from ui.widgets.debtor_form import DebtorFormWidget
from ui.widgets.kad_widget import EmbeddedKadWidget
from ui.worker import run_with_progress

logger = get_logger(__name__)

# Формат элемента: (key, короткая подпись чекбокса, текст в сообщении, включён по умолчанию)
FIRST_CONTACT_DOCS = [
    ("pass", "Паспорт (все страницы)", "Паспорт (все страницы)", True),
    ("inn", "ИНН", "ИНН", True),
    ("snils", "СНИЛС", "СНИЛС", True),
    (
        "marriage_kids",
        "Свидетельство о браке, о рождении детей (если есть)",
        "Свидетельство о браке, о рождении детей (если есть)",
        True,
    ),
    (
        "deals",
        "Документы по сделкам (договоры о продаже)",
        "Документы по сделкам (договоры о продаже)",
        True,
    ),
    (
        "creditors",
        "Сведения о кредиторах (кто, сколько должны)",
        "Сведения о кредиторах (кто, сколько должны)",
        True,
    ),
    (
        "bank_stmts",
        "Выписки по текущим счетам (2-3 справок)",
        "Выписки по текущим счетам (2-3 справок будет достаточно)",
        True,
    ),
    (
        "employment",
        "Сведения о трудовой деятельности (место работы, зарплата, 2-НДФЛ)",
        "Сведения о трудовой деятельности (наименование организации, в которой работаете, размер заработной платы, справки 2-ндфл за последние 3 года)",
        True,
    ),
    ("gosuslugi", "Логин и пароль от госуслуг", "Логин и пароль от госуслуг", True),
]


def build_first_contact_script(
    debtor_fio: str,
    assistant_name: str,
    manager_fio: str,
    manager_gender: str,
    checked_keys: List[str],
) -> str:
    """Формирует текст приветственного сообщения клиенту по выбранным чекбоксам."""
    parts = (debtor_fio or "").strip().split()
    greeting_name = f"{parts[1]} {parts[2]}" if len(parts) >= 3 else (parts[1] if len(parts) == 2 else (parts[0] if parts else ""))
    assistant = (assistant_name or "").strip()

    mgr_parts = (manager_fio or "").strip().split()
    mgr_first_name = mgr_parts[1] if len(mgr_parts) >= 2 else (mgr_parts[0] if mgr_parts else "")
    passed_verb = "передала" if (manager_gender or "").strip().lower() == "female" else "передал"

    hello = f"{greeting_name}, здравствуйте!" if greeting_name else "Здравствуйте!"
    first_line = f"{hello} Меня зовут {assistant}." if assistant else hello

    blocks: List[str] = [
        first_line,
        "Я буду писать заявление на ваше банкротство.",
    ]
    if mgr_first_name:
        blocks.append(f"Контакт {passed_verb} {mgr_first_name}.")

    checked_set = set(checked_keys)
    regular_docs = [
        msg_text
        for key, _cb_label, msg_text, _default in FIRST_CONTACT_DOCS
        if key != "gosuslugi" and key in checked_set
    ]
    if regular_docs:
        blocks.append("Для написания заявления отправьте пожалуйста фото или скан следующих документов:")
        blocks.append("\n".join(regular_docs))

    if "gosuslugi" in checked_set:
        blocks.append(
            "Логин и пароль от госуслуг\n"
            "Все остальные справки и документы будут скачиваться оттуда."
        )

    return "\n\n".join(blocks)


class _CourtDropBanner(QFrame):
    """Компактная зона Drag&Drop для быстрого создания дела из судебного акта."""

    file_dropped = Signal(str)
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("kartotekaDropArea")
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(52)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(8)
        self.icon_lbl = QLabel()
        self.icon_lbl.setStyleSheet("background: transparent;")
        self.set_icon_color("#2864E8")
        lbl = QLabel("Перетащите судебный акт (PDF/Word) или нажмите для создания дела")
        lbl.setObjectName("kartotekaDropAreaText")
        lbl.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        lbl.setWordWrap(True)
        lay.addWidget(self.icon_lbl)
        lay.addWidget(lbl, stretch=1)

    def set_icon_color(self, color_hex: str) -> None:
        pix = qta.icon("mdi6.file-upload-outline", color=color_hex).pixmap(22, 22)
        self.icon_lbl.setPixmap(pix)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                if os.path.splitext(url.toLocalFile())[1].lower() in (".pdf", ".docx", ".doc"):
                    event.acceptProposedAction()
                    self.setProperty("dragOver", True)
                    repolish(self)
                    return
        event.ignore()

    def dragLeaveEvent(self, event):
        self.setProperty("dragOver", False)
        repolish(self)

    def dropEvent(self, event):
        self.setProperty("dragOver", False)
        repolish(self)
        for url in event.mimeData().urls():
            fp = url.toLocalFile()
            if os.path.splitext(fp)[1].lower() in (".pdf", ".docx", ".doc"):
                self.file_dropped.emit(fp)
                break

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class KartotekaPage(QWidget):
    """Экран 2: Реестр должников (30%) + Единое CRM-досье должника (70%)."""

    debtors_changed = Signal()
    send_files_to_builder = Signal(int, list)  # (debtor_id, file_paths)

    def __init__(self, db_manager: DatabaseManager, settings, parent=None):
        super().__init__(parent)
        self.db_manager = db_manager
        self.settings = settings
        self.current_theme = getattr(settings, "theme", "light") or "light"

        self._all_debtors: List[Dict[str, Any]] = []
        self._filtered_debtors: List[Dict[str, Any]] = []
        self._selected_debtor: Optional[Dict[str, Any]] = None
        self._checklist_buttons: Dict[str, QCheckBox] = {}
        self._doc_checkboxes: Dict[str, QCheckBox] = {}
        self._group_doc_ids: Dict[str, List[str]] = {}
        self._group_master_checks: Dict[str, QCheckBox] = {}
        self._script_checks: Dict[str, QCheckBox] = {}
        self._script_mode: str = "first"

        self._init_ui()
        self.refresh_list()

    def set_theme(self, theme_name: str):
        self.current_theme = theme_name
        if hasattr(self, "drop_banner"):
            self.drop_banner.set_icon_color(theme_color("accent", theme_name))
        if self._selected_debtor:
            self._render_deadlines(self._selected_debtor)

    def refresh_settings(self):
        self.debtor_form.refresh_creditors_completer()
        self._populate_regions_combo()
        if self._selected_debtor:
            self._update_script_preview()

    # =========================================================================
    # Построение UI
    # =========================================================================

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(14)
        self.splitter.setChildrenCollapsible(False)

        # -----------------------------------------------------------------
        # ЛЕВАЯ ЧАСТЬ (30%): Реестр должников
        # -----------------------------------------------------------------
        left_card = QFrame()
        left_card.setObjectName("cardFrame")
        left_lay = QVBoxLayout(left_card)
        left_lay.setContentsMargins(12, 12, 12, 12)
        left_lay.setSpacing(8)

        hdr_l = QHBoxLayout()
        lbl_l = QLabel("Картотека дел")
        lbl_l.setObjectName("cardTitle")
        self.lbl_count = QLabel("0 дел")
        self.lbl_count.setObjectName("countLabel")
        hdr_l.addWidget(lbl_l)
        hdr_l.addStretch()
        hdr_l.addWidget(self.lbl_count)
        left_lay.addLayout(hdr_l)

        # Поиск + фильтр статуса
        self.edit_search = QLineEdit()
        self.edit_search.setObjectName("formLineEdit")
        self.edit_search.setFixedHeight(32)
        self.edit_search.setPlaceholderText("Поиск: ФИО, дело, ИНН, СНИЛС...")
        self.edit_search.setClearButtonEnabled(True)
        self.edit_search.textChanged.connect(self._apply_filter)
        left_lay.addWidget(self.edit_search)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.combo_status_filter = QComboBox()
        self.combo_status_filter.setFixedHeight(30)
        self.combo_status_filter.addItem("В работе", "active")
        self.combo_status_filter.addItem("Завершённые", "completed")
        self.combo_status_filter.addItem("Все дела", "all")
        self.combo_status_filter.currentIndexChanged.connect(self._apply_filter)
        filter_row.addWidget(self.combo_status_filter, stretch=1)

        btn_add = QPushButton("+ Добавить")
        btn_add.setObjectName("primaryButton")
        btn_add.setFixedHeight(30)
        btn_add.setCursor(Qt.PointingHandCursor)
        btn_add.clicked.connect(self._on_add_manual)
        filter_row.addWidget(btn_add)
        left_lay.addLayout(filter_row)

        # Зона Drag&Drop судебного акта
        self.drop_banner = _CourtDropBanner(self)
        self.drop_banner.file_dropped.connect(self.create_debtor_from_court_file)
        self.drop_banner.clicked.connect(self._on_pick_court_file)
        left_lay.addWidget(self.drop_banner)

        # Список должников
        self.debtors_list = QListWidget()
        self.debtors_list.setObjectName("debtorsListWidget")
        self.debtors_list.setSpacing(2)
        self.debtors_list.currentRowChanged.connect(self._on_debtor_row_changed)
        left_lay.addWidget(self.debtors_list, stretch=1)

        # Нижние кнопки Импорт / Экспорт
        imp_row = QHBoxLayout()
        imp_row.setSpacing(6)
        btn_imp = QPushButton("Импорт (.txt / .db / .zip)")
        btn_imp.setObjectName("secondaryButton")
        btn_imp.setFixedHeight(30)
        btn_imp.setCursor(Qt.PointingHandCursor)
        btn_imp.clicked.connect(self._on_import_file)
        imp_row.addWidget(btn_imp, stretch=1)

        btn_exp = QPushButton("Экспорт .txt")
        btn_exp.setObjectName("secondaryButton")
        btn_exp.setFixedHeight(30)
        btn_exp.setCursor(Qt.PointingHandCursor)
        btn_exp.clicked.connect(self._on_export_txt)
        imp_row.addWidget(btn_exp)
        left_lay.addLayout(imp_row)

        self.splitter.addWidget(left_card)

        # -----------------------------------------------------------------
        # ПРАВАЯ ЧАСТЬ (70%): Единое CRM-досье выбранного должника
        # -----------------------------------------------------------------
        self.right_stack = QStackedWidget()

        # Заглушка, когда должник не выбран
        empty_card = QFrame()
        empty_card.setObjectName("cardFrame")
        empty_lay = QVBoxLayout(empty_card)
        lbl_empty = QLabel(
            "Выберите дело в списке слева или перетащите судебный акт,\n"
            "чтобы открыть CRM-досье должника."
        )
        lbl_empty.setObjectName("hintLabel")
        lbl_empty.setAlignment(Qt.AlignCenter)
        empty_lay.addWidget(lbl_empty)
        self.right_stack.addWidget(empty_card)

        # Основное досье
        dossier_widget = QWidget()
        dossier_lay = QVBoxLayout(dossier_widget)
        dossier_lay.setContentsMargins(0, 0, 0, 0)
        dossier_lay.setSpacing(10)

        # Закреплённая шапка дела + чек-лист этапов
        header_card = QFrame()
        header_card.setObjectName("cardFrame")
        h_lay = QVBoxLayout(header_card)
        h_lay.setContentsMargins(14, 12, 14, 12)
        h_lay.setSpacing(8)

        top_info = QHBoxLayout()
        top_info.setSpacing(10)

        name_col = QVBoxLayout()
        name_col.setSpacing(2)
        self.lbl_dossier_fio = QLabel("–")
        self.lbl_dossier_fio.setObjectName("dialogTitle")
        self.lbl_dossier_meta = QLabel("")
        self.lbl_dossier_meta.setObjectName("hintLabel")
        self.lbl_dossier_meta.setWordWrap(True)
        name_col.addWidget(self.lbl_dossier_fio)
        name_col.addWidget(self.lbl_dossier_meta)
        top_info.addLayout(name_col, stretch=1)

        self.combo_case_status = QComboBox()
        self.combo_case_status.setFixedHeight(32)
        self.combo_case_status.addItem("В работе", "active")
        self.combo_case_status.addItem("Завершено", "completed")
        self.combo_case_status.currentIndexChanged.connect(self._on_case_status_changed)
        top_info.addWidget(self.combo_case_status)

        btn_open_folder = QPushButton("Открыть папку дела")
        btn_open_folder.setObjectName("secondaryButton")
        btn_open_folder.setFixedHeight(32)
        btn_open_folder.setCursor(Qt.PointingHandCursor)
        btn_open_folder.clicked.connect(self._on_open_debtor_folder)
        top_info.addWidget(btn_open_folder)

        btn_delete = QPushButton("Удалить")
        btn_delete.setObjectName("dangerButton")
        btn_delete.setFixedHeight(32)
        btn_delete.setCursor(Qt.PointingHandCursor)
        btn_delete.clicked.connect(self._on_delete_debtor)
        top_info.addWidget(btn_delete)
        h_lay.addLayout(top_info)

        # Интерактивный трекер этапов (чек-лист)
        tracker_row = QHBoxLayout()
        tracker_row.setSpacing(10)
        for key, label in CHECKLIST_STEPS:
            cb = QCheckBox(label)
            cb.setCursor(Qt.PointingHandCursor)
            cb.toggled.connect(lambda checked, k=key: self._on_checklist_toggled(k, checked))
            tracker_row.addWidget(cb)
            self._checklist_buttons[key] = cb
        tracker_row.addStretch()
        h_lay.addLayout(tracker_row)
        dossier_lay.addWidget(header_card)

        # 4 вкладки внутри CRM-досье
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_tab_requisites(), "1. Реквизиты и участники")
        self.tabs.addTab(self._build_tab_documents(), "2. Документы и запросы")
        self.tabs.addTab(self._build_tab_deadlines_kad(), "3. Сроки и КАД")
        self.tabs.addTab(self._build_tab_scripts(), "4. Скрипты для клиента")
        dossier_lay.addWidget(self.tabs, stretch=1)

        self.right_stack.addWidget(dossier_widget)
        self.splitter.addWidget(self.right_stack)
        self.splitter.setSizes([340, 820])

        root.addWidget(self.splitter, stretch=1)

    # =========================================================================
    # Вкладка 1: Реквизиты и участники
    # =========================================================================

    def _build_tab_requisites(self) -> QWidget:
        self.debtor_form = DebtorFormWidget(self.db_manager, self.settings, self)
        self.debtor_form.debtor_saved.connect(self._on_form_saved)
        return self.debtor_form

    # =========================================================================
    # Вкладка 2: Документы и запросы
    # =========================================================================

    def _build_tab_documents(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setContentsMargins(6, 10, 6, 6)
        root.setSpacing(10)

        # Верхняя панель: выбор региона + быстрые кнопки выделения
        top_bar = QFrame()
        top_bar.setObjectName("cardFrame")
        tb_lay = QHBoxLayout(top_bar)
        tb_lay.setContentsMargins(12, 8, 12, 8)
        tb_lay.setSpacing(8)

        lbl_reg = QLabel("Регион для запросов:")
        lbl_reg.setObjectName("fieldLabel")
        tb_lay.addWidget(lbl_reg)

        self.combo_region = QComboBox()
        self.combo_region.setFixedHeight(32)
        self.combo_region.setMinimumWidth(220)
        tb_lay.addWidget(self.combo_region, stretch=1)
        self._populate_regions_combo()

        btn_starter = QPushButton("Стартовый пакет")
        btn_starter.setObjectName("secondaryButton")
        btn_starter.setFixedHeight(32)
        btn_starter.setCursor(Qt.PointingHandCursor)
        btn_starter.clicked.connect(self._select_starter_pack)
        tb_lay.addWidget(btn_starter)
        root.addWidget(top_bar)

        # Скроллируемая область с 3 логическими группами
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setObjectName("transparentScroll")

        content = QWidget()
        content.setObjectName("transparentPane")
        c_lay = QVBoxLayout(content)
        c_lay.setContentsMargins(0, 0, 6, 8)
        c_lay.setSpacing(10)

        def _make_group_header(title: str, group_key: str, ids: List[str]) -> QHBoxLayout:
            self._group_doc_ids[group_key] = ids
            hdr = QHBoxLayout()
            lbl = QLabel(title)
            lbl.setObjectName("formSectionHeader")
            hdr.addWidget(lbl)
            hdr.addStretch()
            master_cb = QCheckBox("Выбрать все")
            master_cb.setCursor(Qt.PointingHandCursor)
            master_cb.toggled.connect(
                lambda checked, gk=group_key: self._on_group_master_toggled(gk, checked)
            )
            hdr.addWidget(master_cb)
            self._group_master_checks[group_key] = master_cb
            return hdr

        # Группа А – Публикации и суд
        grp_a = QFrame()
        grp_a.setObjectName("cardFrame")
        ga_lay = QVBoxLayout(grp_a)
        ga_lay.setContentsMargins(14, 10, 14, 10)
        ga_lay.setSpacing(8)
        ga_lay.addLayout(
            _make_group_header(
                "Группа А – Публикации и суд",
                "a",
                [item["id"] for item in GROUP_A_DOCS],
            )
        )

        row_a = QHBoxLayout()
        row_a.setSpacing(16)
        for item in GROUP_A_DOCS:
            cb = QCheckBox(item["name"])
            cb.setChecked(True)
            cb.toggled.connect(lambda _=False, gk="a": self._sync_group_master(gk))
            row_a.addWidget(cb)
            self._doc_checkboxes[item["id"]] = cb
        row_a.addStretch()
        ga_lay.addLayout(row_a)
        c_lay.addWidget(grp_a)

        # Группа Б – Запросы в госорганы
        grp_b = QFrame()
        grp_b.setObjectName("cardFrame")
        gb_lay = QVBoxLayout(grp_b)
        gb_lay.setContentsMargins(14, 10, 14, 10)
        gb_lay.setSpacing(8)
        gb_lay.addLayout(
            _make_group_header(
                f"Группа Б – Запросы в госорганы ({len(GROUP_B_DOCS)} шаблонов)",
                "b",
                [item["id"] for item in GROUP_B_DOCS],
            )
        )

        grid_b = QGridLayout()
        grid_b.setSpacing(6)
        for idx, item in enumerate(GROUP_B_DOCS):
            cb = QCheckBox(item["name"])
            cb.setChecked(True)
            cb.toggled.connect(lambda _=False, gk="b": self._sync_group_master(gk))
            grid_b.addWidget(cb, idx // 4, idx % 4)
            self._doc_checkboxes[item["id"]] = cb
        gb_lay.addLayout(grid_b)
        c_lay.addWidget(grp_b)

        # Группа В – Участникам дела
        grp_c = QFrame()
        grp_c.setObjectName("cardFrame")
        gc_lay = QVBoxLayout(grp_c)
        gc_lay.setContentsMargins(14, 10, 14, 10)
        gc_lay.setSpacing(8)
        gc_lay.addLayout(
            _make_group_header(
                "Группа В – Участникам дела (на основе реквизитов Вкладки 1)",
                "c",
                [item["id"] for item in GROUP_C_DOCS],
            )
        )

        row_c = QHBoxLayout()
        row_c.setSpacing(16)
        for item in GROUP_C_DOCS:
            cb = QCheckBox(item["name"])
            cb.setChecked(item["id"] in STARTER_PACK_IDS)
            cb.toggled.connect(lambda _=False, gk="c": self._sync_group_master(gk))
            row_c.addWidget(cb)
            self._doc_checkboxes[item["id"]] = cb
        row_c.addStretch()
        gc_lay.addLayout(row_c)
        c_lay.addWidget(grp_c)
        c_lay.addStretch()

        for gk in ("a", "b", "c"):
            self._sync_group_master(gk)

        scroll.setWidget(content)
        root.addWidget(scroll, stretch=1)

        # Кнопка генерации
        bottom = QHBoxLayout()
        bottom.addStretch()
        self.btn_generate_docs = QPushButton("Сформировать выбранные документы")
        self.btn_generate_docs.setObjectName("mainBuildButton")
        self.btn_generate_docs.setCursor(Qt.PointingHandCursor)
        self.btn_generate_docs.clicked.connect(self._on_generate_documents)
        bottom.addWidget(self.btn_generate_docs)
        bottom.addStretch()
        root.addLayout(bottom)

        return page

    def _populate_regions_combo(self):
        if not hasattr(self, "combo_region"):
            return
        cur = self.combo_region.currentData()
        self.combo_region.blockSignals(True)
        self.combo_region.clear()
        self.combo_region.addItem("Автоопределение по адресу должника", None)
        regions = get_regions_dict()
        for rid, rdata in sorted(regions.items(), key=lambda x: x[1].get("name", x[0]).lower()):
            self.combo_region.addItem(rdata.get("name", rid), rid)
        if cur is not None:
            idx = self.combo_region.findData(cur)
            if idx >= 0:
                self.combo_region.setCurrentIndex(idx)
        self.combo_region.blockSignals(False)

    def _select_starter_pack(self):
        for tid, cb in self._doc_checkboxes.items():
            cb.blockSignals(True)
            cb.setChecked(tid in STARTER_PACK_IDS)
            cb.blockSignals(False)
        for gk in self._group_doc_ids:
            self._sync_group_master(gk)

    def _on_group_master_toggled(self, group_key: str, checked: bool):
        for tid in self._group_doc_ids.get(group_key, []):
            cb = self._doc_checkboxes.get(tid)
            if cb is not None:
                cb.blockSignals(True)
                cb.setChecked(checked)
                cb.blockSignals(False)

    def _sync_group_master(self, group_key: str):
        master = self._group_master_checks.get(group_key)
        ids = self._group_doc_ids.get(group_key, [])
        if master is None or not ids:
            return
        all_checked = all(
            self._doc_checkboxes[tid].isChecked()
            for tid in ids
            if tid in self._doc_checkboxes
        )
        master.blockSignals(True)
        master.setChecked(all_checked)
        master.blockSignals(False)

    def _on_generate_documents(self):
        if not self._selected_debtor:
            return
        # Сохраняем последние правки формы перед генерацией
        self.debtor_form.save_now()
        fresh = self.db_manager.get_debtor_by_id(self._selected_debtor["id"]) or self._selected_debtor

        selected_ids = [tid for tid, cb in self._doc_checkboxes.items() if cb.isChecked()]
        if not selected_ids:
            QMessageBox.warning(self, "Ничего не выбрано", "Отметьте хотя бы один документ для формирования.")
            return

        out_dir = self.settings.resolve_output_dir()
        if not out_dir:
            QMessageBox.critical(self, "Ошибка папки", "Каталог сохранения недоступен. Проверьте путь в настройках.")
            return

        region_id = self.combo_region.currentData()
        result_holder: Dict[str, Any] = {}

        def _task(emit_progress, is_cancelled):
            return build_documents_batch(
                debtor_record=fresh,
                selected_ids=selected_ids,
                manager_settings=self.settings,
                output_base_dir=out_dir,
                region_id=region_id,
                progress_callback=emit_progress,
                is_cancelled=is_cancelled,
            )

        def _on_success(res):
            result_holder["res"] = res

        def _on_error(err_msg: str):
            result_holder["err"] = err_msg

        self._doc_worker = run_with_progress(
            self,
            "Формирование пакета документов...",
            _task,
            _on_success,
            _on_error,
        )

        if "err" in result_holder:
            QMessageBox.critical(
                self, "Ошибка генерации",
                f"Не удалось сформировать документы:\n{result_holder['err']}",
            )
            return

        res = result_holder.get("res")
        if not res:
            return

        # Автоматически проставляем галочки в трекере этапов
        completed = res.get("completed_checklist") or {}
        if completed:
            self.db_manager.update_debtor_checklist(fresh["id"], completed)
            self._sync_checklist_ui(fresh["id"])
            self._refresh_list_keep_selection()
            self.debtors_changed.emit()

        files = res.get("files") or []
        warnings = res.get("warnings") or []
        warn_txt = ("\n\nПредупреждения:\n• " + "\n• ".join(warnings)) if warnings else ""

        msg = QMessageBox(self)
        msg.setWindowTitle("Документы сформированы")
        msg.setIcon(QMessageBox.Information)
        msg.setText(f"Сформировано файлов: {len(files)}\nПапка дела: {res.get('output_dir', '')}{warn_txt}")
        btn_folder = msg.addButton("Открыть папку дела", QMessageBox.ActionRole)
        btn_builder = msg.addButton("Передать в Сборку PDF", QMessageBox.ActionRole)
        msg.addButton("Закрыть", QMessageBox.AcceptRole)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked == btn_folder and res.get("output_dir"):
            try:
                os.startfile(res["output_dir"])
            except OSError:
                pass
        elif clicked == btn_builder and files:
            self.send_files_to_builder.emit(fresh["id"], files)

    # =========================================================================
    # Вкладка 3: Сроки и КАД
    # =========================================================================

    def _build_tab_deadlines_kad(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(6, 10, 6, 6)
        lay.setSpacing(10)

        # Верхний блок: Контрольные сроки
        dl_card = QFrame()
        dl_card.setObjectName("cardFrame")
        dl_lay = QVBoxLayout(dl_card)
        dl_lay.setContentsMargins(14, 10, 14, 10)
        dl_lay.setSpacing(8)

        dl_hdr = QHBoxLayout()
        lbl_dl = QLabel("Контрольные процессуальные сроки")
        lbl_dl.setObjectName("formSectionHeader")
        dl_hdr.addWidget(lbl_dl)
        dl_hdr.addStretch()

        btn_edit_dates = QPushButton("Скорректировать даты")
        btn_edit_dates.setObjectName("secondaryButton")
        btn_edit_dates.setFixedHeight(28)
        btn_edit_dates.setCursor(Qt.PointingHandCursor)
        btn_edit_dates.clicked.connect(self._on_edit_custom_deadlines)
        dl_hdr.addWidget(btn_edit_dates)

        btn_go_docs = QPushButton("К генерации публикаций →")
        btn_go_docs.setObjectName("secondaryButton")
        btn_go_docs.setFixedHeight(28)
        btn_go_docs.setCursor(Qt.PointingHandCursor)
        btn_go_docs.clicked.connect(lambda: self.tabs.setCurrentIndex(1))
        dl_hdr.addWidget(btn_go_docs)
        dl_lay.addLayout(dl_hdr)

        self.deadlines_rows_lay = QVBoxLayout()
        self.deadlines_rows_lay.setSpacing(6)
        dl_lay.addLayout(self.deadlines_rows_lay)
        lay.addWidget(dl_card)

        # Нижний блок: Встроенный КАД
        kad_card = QFrame()
        kad_card.setObjectName("cardFrame")
        kad_lay = QVBoxLayout(kad_card)
        kad_lay.setContentsMargins(14, 10, 14, 10)
        self.kad_widget = EmbeddedKadWidget(self.db_manager, self.settings, self)
        self.kad_widget.kad_updated.connect(lambda _id: self.debtors_changed.emit())
        kad_lay.addWidget(self.kad_widget)
        lay.addWidget(kad_card, stretch=1)

        return page

    def _render_deadlines(self, debtor: Dict[str, Any]):
        while self.deadlines_rows_lay.count():
            item = self.deadlines_rows_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        raw = debtor.get("parsed_raw") or {}
        dec_date = raw.get("decision_date", "")
        dl = calculate_deadlines(dec_date, custom_dates=raw)
        if not dl:
            lbl = QLabel("Укажите «Дату решения суда» на вкладке «Реквизиты и участники» для расчёта сроков.")
            lbl.setObjectName("hintLabel")
            self.deadlines_rows_lay.addWidget(lbl)
            return

        checklist = self.db_manager.normalize_checklist(raw.get("checklist"))
        rows_spec = [
            ("efrsb", "efrsb"),
            ("kommersant", "kommersant"),
            ("inquiries_start", "inquiries"),
        ]
        for dl_key, chk_key in rows_spec:
            info = dl.get(dl_key)
            if not info:
                continue
            row = QWidget()
            r_lay = QHBoxLayout(row)
            r_lay.setContentsMargins(4, 2, 4, 2)
            r_lay.setSpacing(10)

            done = checklist.get(chk_key, False)
            prefix = "✓ " if done else "• "
            lbl_title = QLabel(f"<b>{prefix}{info['title']}</b> – до {info['date']}")
            r_lay.addWidget(lbl_title, stretch=1)

            badge = info.get("badge") or {}
            state = "ok" if done else badge.get("state", "ok")
            txt = "Выполнено" if done else badge.get("text", "")
            lbl_badge = QLabel(txt)
            color_map = {"overdue": "#DC2626", "soon": "#D97706", "ok": "#16A34A"}
            lbl_badge.setStyleSheet(f"color: {color_map.get(state, '#16A34A')}; font-weight: 600;")
            r_lay.addWidget(lbl_badge)
            self.deadlines_rows_lay.addWidget(row)

    def _on_edit_custom_deadlines(self):
        if not self._selected_debtor:
            return
        fresh = self.db_manager.get_debtor_by_id(self._selected_debtor["id"]) or self._selected_debtor
        raw = dict(fresh.get("parsed_raw") or {})
        dl = calculate_deadlines(raw.get("decision_date", ""), custom_dates=raw) or {}

        dlg = QDialog(self)
        dlg.setWindowTitle("Корректировка контрольных сроков")
        form = QFormLayout(dlg)

        def _make_date_edit(key: str, dl_key: str) -> QDateEdit:
            de = QDateEdit()
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd.MM.yyyy")
            cur_s = raw.get(key) or (dl.get(dl_key, {}).get("date") if dl else "")
            dt = parse_date(cur_s)
            if dt:
                de.setDate(QDate(dt.year, dt.month, dt.day))
            else:
                de.setDate(QDate.currentDate())
            return de

        de_efrsb = _make_date_edit("custom_efrsb_date", "efrsb")
        de_kom = _make_date_edit("custom_kommersant_date", "kommersant")
        de_inq = _make_date_edit("custom_inquiries_date", "inquiries_start")

        form.addRow("ЕФРСБ:", de_efrsb)
        form.addRow("Коммерсантъ:", de_kom)
        form.addRow("Запросы и уведомления:", de_inq)

        btns = QHBoxLayout()
        btn_ok = QPushButton("Сохранить")
        btn_ok.setObjectName("primaryButton")
        btn_cancel = QPushButton("Отмена")
        btn_ok.clicked.connect(dlg.accept)
        btn_cancel.clicked.connect(dlg.reject)
        btns.addStretch()
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        form.addRow(btns)

        if dlg.exec() == QDialog.Accepted:
            raw["custom_efrsb_date"] = de_efrsb.date().toString("dd.MM.yyyy")
            raw["custom_kommersant_date"] = de_kom.date().toString("dd.MM.yyyy")
            raw["custom_inquiries_date"] = de_inq.date().toString("dd.MM.yyyy")
            self.db_manager.save_debtor_full(raw, debtor_id=fresh["id"])
            updated = self.db_manager.get_debtor_by_id(fresh["id"])
            if updated:
                self._selected_debtor = updated
                self._render_deadlines(updated)
                self.debtors_changed.emit()

    # =========================================================================
    # Вкладка 4: Скрипты для клиента
    # =========================================================================

    def _build_tab_scripts(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(6, 10, 6, 6)
        lay.setSpacing(10)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        self.btn_script_first = QPushButton("Первый контакт / список документов")
        self.btn_script_first.setObjectName("secondaryButton")
        self.btn_script_first.setFixedHeight(32)
        self.btn_script_first.setCursor(Qt.PointingHandCursor)
        self.btn_script_first.clicked.connect(lambda: self._set_script_mode("first"))

        self.btn_script_court = QPushButton("После введения процедуры")
        self.btn_script_court.setObjectName("secondaryButton")
        self.btn_script_court.setFixedHeight(32)
        self.btn_script_court.setCursor(Qt.PointingHandCursor)
        self.btn_script_court.clicked.connect(lambda: self._set_script_mode("court"))

        mode_row.addWidget(self.btn_script_first)
        mode_row.addWidget(self.btn_script_court)
        mode_row.addStretch()
        lay.addLayout(mode_row)

        self.script_checks_frame = QFrame()
        self.script_checks_frame.setObjectName("cardFrame")
        sc_lay = QGridLayout(self.script_checks_frame)
        sc_lay.setContentsMargins(12, 10, 12, 10)
        sc_lay.setSpacing(6)
        for idx, (key, cb_label, _msg_text, default) in enumerate(FIRST_CONTACT_DOCS):
            cb = QCheckBox(cb_label)
            cb.setChecked(default)
            cb.toggled.connect(self._update_script_preview)
            sc_lay.addWidget(cb, idx // 2, idx % 2)
            self._script_checks[key] = cb
        lay.addWidget(self.script_checks_frame)

        self.script_preview = QTextEdit()
        self.script_preview.setReadOnly(False)
        lay.addWidget(self.script_preview, stretch=1)

        copy_row = QHBoxLayout()
        copy_row.addStretch()
        btn_copy = QPushButton("Копировать сообщение в буфер")
        btn_copy.setObjectName("primaryButton")
        btn_copy.setFixedHeight(34)
        btn_copy.setCursor(Qt.PointingHandCursor)
        btn_copy.clicked.connect(self._copy_script)
        copy_row.addWidget(btn_copy)
        lay.addLayout(copy_row)

        return page

    def _set_script_mode(self, mode: str):
        self._script_mode = mode
        self.script_checks_frame.setVisible(mode == "first")
        self._update_script_preview()

    def _update_script_preview(self):
        if not self._selected_debtor:
            self.script_preview.clear()
            return
        raw = self._selected_debtor.get("parsed_raw") or {}
        fio = (self._selected_debtor.get("full_name") or raw.get("debtor_fio") or "").strip()
        assistant = (getattr(self.settings, "assistant_name", "") or "").strip()
        mgr_fio = (getattr(self.settings, "manager_fio", "") or "").strip()
        mgr_gender = (getattr(self.settings, "manager_gender", "male") or "male").strip()
        case_no = (self._selected_debtor.get("case_number") or raw.get("case_number") or "").strip()
        dec_date = (raw.get("decision_date") or "").strip()

        if self._script_mode == "first":
            checked_keys = [key for key, cb in self._script_checks.items() if cb.isChecked()]
            text = build_first_contact_script(
                debtor_fio=fio,
                assistant_name=assistant,
                manager_fio=mgr_fio,
                manager_gender=mgr_gender,
                checked_keys=checked_keys,
            )
        else:
            parts = fio.split()
            greeting_name = f"{parts[1]} {parts[2]}" if len(parts) >= 3 else (parts[1] if len(parts) == 2 else fio)
            intro = f"Здравствуйте{', ' + greeting_name if greeting_name else ''}!"
            if assistant:
                intro += f" Меня зовут {assistant}, я помощник финансового управляющего {mgr_fio}."
            elif mgr_fio:
                intro += f" С вами связывается финансовый управляющий {mgr_fio}."
            text = (
                f"{intro}\n\n"
                f"По вашему делу № {case_no or '___'} (решение суда от {dec_date or '___'}) введена процедура "
                f"реализации имущества гражданина.\n\n"
                f"На время процедуры:\n"
                f"– банковские карты и счета будут заблокированы, прожиточный минимум выдаётся через финансового управляющего;\n"
                f"– все запросы в госорганы и публикации (ЕФРСБ, «Коммерсантъ») мы направим самостоятельно;\n"
                f"– если поступят письма или звонки от кредиторов/приставов – сообщайте нам.\n\n"
                f"На связи по всем вопросам!"
            )
        self.script_preview.setPlainText(text)

    def _copy_script(self):
        QApplication.clipboard().setText(self.script_preview.toPlainText())
        QMessageBox.information(self, "Скопировано", "Текст сообщения скопирован в буфер обмена.")

    # =========================================================================
    # Управление списком должников, выбором и чек-листом
    # =========================================================================

    def refresh_list(self, select_debtor_id: Optional[int] = None):
        prev_id = select_debtor_id if select_debtor_id is not None else (
            self._selected_debtor["id"] if self._selected_debtor else None
        )
        self._all_debtors = self.db_manager.get_debtors()
        self._apply_filter(select_debtor_id=prev_id)

    def _refresh_list_keep_selection(self):
        cur_id = self._selected_debtor["id"] if self._selected_debtor else None
        self.refresh_list(select_debtor_id=cur_id)

    def _apply_filter(self, _text: Any = None, select_debtor_id: Optional[int] = None):
        q = self.edit_search.text().strip().lower()
        status_filter = self.combo_status_filter.currentData() or "active"

        self._filtered_debtors = []
        for d in self._all_debtors:
            raw = d.get("parsed_raw") or {}
            st = raw.get("case_status", "active")
            if status_filter != "all" and st != status_filter:
                continue
            if q:
                hay = " ".join([
                    d.get("full_name") or "",
                    d.get("case_number") or "",
                    d.get("inn") or "",
                    d.get("snils") or "",
                    d.get("address") or "",
                ]).lower()
                if q not in hay:
                    continue
            self._filtered_debtors.append(d)

        self.lbl_count.setText(f"{len(self._filtered_debtors)} дел")

        self.debtors_list.blockSignals(True)
        self.debtors_list.clear()
        target_row = -1
        for idx, d in enumerate(self._filtered_debtors):
            raw = d.get("parsed_raw") or {}
            chk = self.db_manager.normalize_checklist(raw.get("checklist"))
            done_cnt = sum(1 for v in chk.values() if v)
            total_cnt = len(CHECKLIST_STEPS)
            fio = d.get("full_name") or "Без имени"
            case_no = d.get("case_number") or "Дело не указано"
            item = QListWidgetItem(f"{fio}\n{case_no}   •   {done_cnt}/{total_cnt} этапов")
            item.setData(Qt.UserRole, d["id"])
            self.debtors_list.addItem(item)
            if select_debtor_id is not None and d["id"] == select_debtor_id:
                target_row = idx
        self.debtors_list.blockSignals(False)

        if target_row >= 0:
            self.debtors_list.setCurrentRow(target_row)
            self._load_dossier(self._filtered_debtors[target_row])
        elif self._filtered_debtors:
            self.debtors_list.setCurrentRow(0)
            self._load_dossier(self._filtered_debtors[0])
        else:
            self._selected_debtor = None
            self.right_stack.setCurrentIndex(0)

    def open_debtor(self, debtor_id: int, tab_index: int = 0):
        """Открывает конкретное дело в картотеке и переключает на нужную вкладку (вызывается с Рабочего стола)."""
        # Если дело скрыто фильтром статуса, переключаем фильтр на «Все дела»
        target = self.db_manager.get_debtor_by_id(debtor_id)
        if not target:
            return
        raw = target.get("parsed_raw") or {}
        st = raw.get("case_status", "active")
        cur_filter = self.combo_status_filter.currentData()
        if cur_filter != "all" and cur_filter != st:
            self.combo_status_filter.blockSignals(True)
            self.combo_status_filter.setCurrentIndex(2)  # Все дела
            self.combo_status_filter.blockSignals(False)
        if self.edit_search.text():
            self.edit_search.blockSignals(True)
            self.edit_search.clear()
            self.edit_search.blockSignals(False)

        self.refresh_list(select_debtor_id=debtor_id)
        if 0 <= tab_index < self.tabs.count():
            self.tabs.setCurrentIndex(tab_index)

    def _on_debtor_row_changed(self, row: int):
        if 0 <= row < len(self._filtered_debtors):
            self.debtor_form.save_now()
            self._load_dossier(self._filtered_debtors[row])

    def _load_dossier(self, debtor: Dict[str, Any]):
        fresh = self.db_manager.get_debtor_by_id(debtor["id"]) or debtor
        self._selected_debtor = fresh
        self.right_stack.setCurrentIndex(1)

        self._update_dossier_header(fresh)
        self.debtor_form.load_debtor(fresh)
        self._render_deadlines(fresh)
        self.kad_widget.load_debtor(fresh)
        self._update_script_preview()

        # Автоподстановка региона на вкладке документов
        raw = fresh.get("parsed_raw") or {}
        reg = detect_region_info(fresh.get("address", ""), raw.get("court_name", ""))
        if reg and reg.get("id"):
            idx = self.combo_region.findData(reg["id"])
            if idx >= 0:
                self.combo_region.setCurrentIndex(idx)
        else:
            self.combo_region.setCurrentIndex(0)

    def _update_dossier_header(self, debtor: Dict[str, Any]):
        raw = debtor.get("parsed_raw") or {}
        fio = debtor.get("full_name") or raw.get("debtor_fio") or "Без имени"
        case_no = debtor.get("case_number") or raw.get("case_number") or "№ дела не указан"
        court = raw.get("court_name") or ""
        dec_date = raw.get("decision_date") or ""

        self.lbl_dossier_fio.setText(fio)
        meta_parts = [f"Дело: {case_no}"]
        if court:
            meta_parts.append(court)
        if dec_date:
            meta_parts.append(f"Решение от {dec_date}")
        self.lbl_dossier_meta.setText("   •   ".join(meta_parts))

        st = raw.get("case_status", "active")
        self.combo_case_status.blockSignals(True)
        idx = self.combo_case_status.findData(st)
        self.combo_case_status.setCurrentIndex(idx if idx >= 0 else 0)
        self.combo_case_status.blockSignals(False)

        self._sync_checklist_ui(debtor["id"])

    def _sync_checklist_ui(self, debtor_id: int):
        chk = self.db_manager.get_debtor_checklist(debtor_id)
        for key, cb in self._checklist_buttons.items():
            cb.blockSignals(True)
            cb.setChecked(bool(chk.get(key, False)))
            cb.blockSignals(False)

    def _on_checklist_toggled(self, key: str, checked: bool):
        if not self._selected_debtor:
            return
        self.db_manager.update_debtor_checklist(self._selected_debtor["id"], {key: checked})
        updated = self.db_manager.get_debtor_by_id(self._selected_debtor["id"])
        if updated:
            self._selected_debtor = updated
            self._render_deadlines(updated)
        self._refresh_list_keep_selection()
        self.debtors_changed.emit()

    def _on_case_status_changed(self):
        if not self._selected_debtor:
            return
        st = self.combo_case_status.currentData() or "active"
        self.db_manager.set_debtor_status(self._selected_debtor["id"], st)
        self._refresh_list_keep_selection()
        self.debtors_changed.emit()

    def _on_form_saved(self, debtor_id: int, updated: dict):
        self._selected_debtor = updated
        self._update_dossier_header(updated)
        self._render_deadlines(updated)
        self._update_script_preview()
        # Обновляем подпись строки в списке без перезагрузки формы
        for i, d in enumerate(self._filtered_debtors):
            if d["id"] == debtor_id:
                self._filtered_debtors[i] = updated
                raw = updated.get("parsed_raw") or {}
                chk = self.db_manager.normalize_checklist(raw.get("checklist"))
                done_cnt = sum(1 for v in chk.values() if v)
                it = self.debtors_list.item(i)
                if it:
                    fio = updated.get("full_name") or "Без имени"
                    case_no = updated.get("case_number") or "Дело не указано"
                    it.setText(f"{fio}\n{case_no}   •   {done_cnt}/{len(CHECKLIST_STEPS)} этапов")
                break
        self.debtors_changed.emit()

    def _on_open_debtor_folder(self):
        if not self._selected_debtor:
            return
        base_dir = self.settings.resolve_output_dir()
        if not base_dir:
            QMessageBox.warning(self, "Папка недоступна", "Проверьте путь сохранения в настройках.")
            return
        folder = get_debtor_dir(
            base_dir,
            self._selected_debtor.get("full_name", "Должник"),
            self._selected_debtor.get("case_number", ""),
            create=True,
        )
        try:
            os.startfile(folder)
        except OSError as exc:
            QMessageBox.warning(self, "Ошибка", f"Не удалось открыть папку:\n{exc}")

    # =========================================================================
    # Добавление, удаление, импорт и экспорт дел
    # =========================================================================

    def _on_add_manual(self):
        fio, ok = QInputDialog.getText(self, "Новое дело", "Введите ФИО должника:")
        if not ok or not fio.strip():
            return
        new_id = self.db_manager.save_debtor_full({"debtor_fio": fio.strip(), "case_status": "active"})
        self.refresh_list(select_debtor_id=new_id)
        self.tabs.setCurrentIndex(0)
        self.debtors_changed.emit()

    def _on_delete_debtor(self):
        if not self._selected_debtor:
            return
        fio = self._selected_debtor.get("full_name", "должника")
        res = QMessageBox.question(
            self,
            "Удалить дело",
            f"Удалить карточку должника «{fio}» из базы данных?\n(Файлы на диске не удаляются.)",
            QMessageBox.Yes | QMessageBox.No,
        )
        if res != QMessageBox.Yes:
            return
        self.db_manager.delete_debtor(self._selected_debtor["id"])
        self._selected_debtor = None
        self.refresh_list()
        self.debtors_changed.emit()

    def _on_pick_court_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите судебный акт (PDF / Word)",
            "",
            "Документы (*.pdf *.docx *.doc)",
        )
        if path:
            self.create_debtor_from_court_file(path)

    def create_debtor_from_court_file(self, file_path: str) -> Optional[int]:
        """Парсит судебный акт, создаёт/обновляет карточку и открывает её в досье."""
        holder: Dict[str, Any] = {}
        mgr_fio = (getattr(self.settings, "manager_fio", "") or "").strip() if self.settings else ""

        self._court_worker = run_with_progress(
            self,
            "Разбор судебного акта...",
            lambda _emit, _cancel: parse_court_decision(file_path, manager_fio=mgr_fio),
            lambda res: holder.__setitem__("parsed", res),
            lambda err: holder.__setitem__("err", err),
            show_cancel=False,
        )

        if "err" in holder:
            QMessageBox.warning(self, "Ошибка разбора", f"Не удалось прочитать файл:\n{holder['err']}")
            return None

        parsed = holder.get("parsed")

        if not parsed or not (parsed.get("debtor_fio") or parsed.get("case_number")):
            QMessageBox.warning(self, "Нет данных", "Не удалось извлечь ФИО должника или номер дела из файла.")
            return None

        parsed.setdefault("case_status", "active")
        fio = parsed.get("debtor_fio") or "Должник"
        case_no = parsed.get("case_number") or ""
        new_id = self.db_manager.add_debtor(
            full_name=fio,
            case_number=case_no,
            snils=parsed.get("debtor_snils", ""),
            inn=parsed.get("debtor_inn", ""),
            address=parsed.get("debtor_address", ""),
            raw_data=parsed,
        )
        base_dir = self.settings.resolve_output_dir() if self.settings else ""
        if base_dir:
            save_attached_file(base_dir, fio, case_no, file_path, default_name="Судебный акт.pdf")
        self.open_debtor(new_id, tab_index=0)
        self.debtors_changed.emit()
        return new_id

    def _on_import_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Импорт должников (.txt, .db, .sqlite, .zip)",
            "",
            "Поддерживаемые файлы (*.txt *.db *.sqlite *.sqlite3 *.zip)",
        )
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        try:
            if ext == ".txt":
                txt = read_text_file(path)
                data = parse_debtor_from_text(txt)
                if not data or not data.get("debtor_fio"):
                    QMessageBox.warning(self, "Ошибка импорта", "Не удалось распознать карточку должника в .txt.")
                    return
                new_id = self.db_manager.save_debtor_full(data)
                self.open_debtor(new_id, tab_index=0)
                self.debtors_changed.emit()
                QMessageBox.information(self, "Импорт завершён", f"Должник «{data['debtor_fio']}» добавлен.")
            else:
                stats = self.db_manager.import_from_archive_or_db(path)
                self.refresh_list()
                self.debtors_changed.emit()
                QMessageBox.information(
                    self,
                    "Импорт базы завершён",
                    f"Добавлено: {stats['added']}\nДополнено: {stats['updated']}\nБез изменений: {stats['skipped']}",
                )
        except Exception as exc:
            logger.exception("Ошибка импорта")
            QMessageBox.warning(self, "Ошибка импорта", f"Не удалось импортировать файл:\n{exc}")

    def _on_export_txt(self):
        if not self._selected_debtor:
            QMessageBox.information(self, "Экспорт", "Выберите должника для экспорта.")
            return
        self.debtor_form.save_now()
        fresh = self.db_manager.get_debtor_by_id(self._selected_debtor["id"]) or self._selected_debtor
        raw = fresh.get("parsed_raw") or fresh
        txt = export_debtor_to_text(raw)
        default_name = f"{fresh.get('full_name', 'Должник')}.txt"
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт карточки в .txt", default_name, "Текстовый файл (*.txt)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(txt)
            QMessageBox.information(self, "Экспорт завершён", f"Карточка сохранена:\n{path}")
        except OSError as exc:
            QMessageBox.warning(self, "Ошибка", f"Не удалось сохранить файл:\n{exc}")

    def get_current_debtor(self) -> Optional[Dict[str, Any]]:
        return self._selected_debtor
