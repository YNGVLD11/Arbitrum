import html
import os
from PySide6.QtCore import Qt, Signal, QDate, QTimer
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QFrame,
    QFileDialog, QMessageBox, QScrollArea, QSplitter,
    QStackedWidget, QApplication, QCheckBox, QTextEdit, QMenu,
    QDialog, QFormLayout, QDateEdit, QLineEdit
)
from PySide6.QtGui import QIcon
from core.database import DatabaseManager
from core.court_parser import parse_court_decision
from core.deadlines import calculate_deadlines
from core.debtor_exporter import export_debtor_to_text, parse_debtor_from_text
from core.publications_generator import (
    generate_kommersant_doc, generate_efrsb_doc, generate_consent_doc
)
from core.converter import convert_word_to_pdf
from core.paths import (
    read_text_file as _read_text_file,
    get_debtor_dir,
    rename_debtor_dir_if_exists,
    build_doc_filename,
)
from ui.inquiry_success_dialog import InquirySuccessDialog
from ui.debtor_dialog import DebtorEditDialog
from ui.kad_dialog import KadDialog
from ui.themes import color, repolish
from ui.worker import run_with_progress
from core.logging_setup import get_logger

logger = get_logger(__name__)

FIRST_CONTACT_DOCS = [
    ("pass", "Паспорт (все заполненные страницы)", True),
    ("inn", "ИНН", True),
    ("snils", "СНИЛС", True),
    ("marriage_kids", "Свидетельство о браке, о рождении детей", True),
    ("deals", "Документы по сделкам (договоры о продаже)", True),
    ("creditors", "Сведения о кредиторах (кто, сколько должны)", True),
    ("bank_stmts", "Выписки по текущим счетам (2-3 справок будет достаточно)", True),
    ("gosuslugi", "Логин и пароль от госуслуг", True),
]


class KartotekaDropArea(QFrame):
    """
    Пунктирная область Drag & Drop для импорта судебных актов прямо в картотеку.
    """
    file_dropped = Signal(str)
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("kartotekaDropArea")
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(64)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        self.label = QLabel("Перетащите решение суда (PDF/Word) для добавления должника\nили нажмите для выбора файла", self)
        self.label.setObjectName("kartotekaDropAreaText")
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setWordWrap(True)
        layout.addWidget(self.label)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                ext = os.path.splitext(url.toLocalFile())[1].lower()
                if ext in [".pdf", ".docx", ".doc"]:
                    event.acceptProposedAction()
                    self.setProperty("dragOver", True)
                    self.style().unpolish(self)
                    self.style().polish(self)
                    return
        event.ignore()

    def dragLeaveEvent(self, event):
        self.setProperty("dragOver", False)
        self.style().unpolish(self)
        self.style().polish(self)

    def dropEvent(self, event):
        self.setProperty("dragOver", False)
        self.style().unpolish(self)
        self.style().polish(self)
        for url in event.mimeData().urls():
            fpath = url.toLocalFile()
            ext = os.path.splitext(fpath)[1].lower()
            if ext in [".pdf", ".docx", ".doc"]:
                self.file_dropped.emit(fpath)
                break

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class KartotekaPanel(QWidget):
    debtor_selected_for_inquiry = Signal(dict)
    debtors_changed = Signal()

    def __init__(self, db_manager: DatabaseManager, settings, parent=None):
        super().__init__(parent)
        self.db_manager = db_manager
        self.settings = settings
        self.current_debtors = []
        self.selected_debtor = None
        self.script_mode = "first"  # "first" или "court"

        self.current_theme = "light"
        if hasattr(self.settings, "theme"):
            self.current_theme = self.settings.theme or "light"

        self._init_ui()
        self.refresh_table()

    @staticmethod
    def _pluralize_records(count: int) -> str:
        c100 = abs(count) % 100
        c10 = c100 % 10
        if 11 <= c100 <= 19:
            return f"{count} записей"
        if c10 == 1:
            return f"{count} запись"
        if 2 <= c10 <= 4:
            return f"{count} записи"
        return f"{count} записей"

    def set_theme(self, theme_name: str):
        self.current_theme = theme_name
        self._update_tab_button_styles()
        if self.selected_debtor:
            self._render_debtor_deadlines(self.selected_debtor)

    def _update_tab_button_styles(self):
        idx = self.right_stack.currentIndex()
        for i, btn in enumerate((self.btn_tab_props, self.btn_tab_deadlines, self.btn_tab_script)):
            btn.setProperty("active", i == idx)
            repolish(btn)

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(12)

        # Верхняя панель управления: белая скругленная карточка
        top_card = QFrame()
        top_card.setObjectName("cardFrame")
        top_card_layout = QHBoxLayout(top_card)
        top_card_layout.setContentsMargins(14, 12, 14, 12)
        top_card_layout.setSpacing(14)

        # Слева: Блок "Перетащите решение суда..."
        self.drop_area = KartotekaDropArea(self)
        self.drop_area.file_dropped.connect(self._import_from_court_file)
        self.drop_area.clicked.connect(self._open_court_file_dialog)
        top_card_layout.addWidget(self.drop_area, stretch=3)

        # Справа: Кнопка "Импорт" и "Экспорт"
        exp_imp_layout = QHBoxLayout()
        exp_imp_layout.setSpacing(8)

        self.btn_import_txt = QPushButton("Импорт", self)
        self.btn_import_txt.setFixedHeight(44)
        self.btn_import_txt.setCursor(Qt.PointingHandCursor)
        self.btn_import_txt.setToolTip("Импорт должников из текстового файла (.txt) или базы данных / архива (.db, .sqlite, .zip) с автоматическим объединением")
        self.btn_import_txt.clicked.connect(self._import_from_text_file)
        exp_imp_layout.addWidget(self.btn_import_txt)

        self.btn_export_txt = QPushButton("Экспорт", self)
        self.btn_export_txt.setFixedHeight(44)
        self.btn_export_txt.setCursor(Qt.PointingHandCursor)
        self.btn_export_txt.setToolTip("Экспорт карточки выбранного должника в текстовый файл (.txt)")
        self.btn_export_txt.clicked.connect(self._on_export_clicked)
        exp_imp_layout.addWidget(self.btn_export_txt)

        top_card_layout.addLayout(exp_imp_layout, stretch=2)

        main_layout.addWidget(top_card)

        # Центральный сплиттер (как в модуле 1):
        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(16)
        self.splitter.setChildrenCollapsible(True)

        # Левая часть: Таблица
        table_frame = QFrame()
        table_frame.setObjectName("cardFrame")
        table_layout = QVBoxLayout(table_frame)
        table_layout.setContentsMargins(14, 12, 14, 12)
        table_layout.setSpacing(8)

        table_hdr = QHBoxLayout()
        lbl_tbl_title = QLabel("Список должников в базе")
        lbl_tbl_title.setObjectName("cardTitle")
        self.lbl_count = QLabel("0 записей")
        self.lbl_count.setObjectName("countLabel")
        table_hdr.addWidget(lbl_tbl_title)
        table_hdr.addStretch()
        table_hdr.addWidget(self.lbl_count)
        table_layout.addLayout(table_hdr)

        self.search_input = QLineEdit(self)
        self.search_input.setObjectName("formLineEdit")
        self.search_input.setPlaceholderText("Поиск по ФИО, номеру дела, ИНН или адресу...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(lambda _text: self._apply_search_filter())
        table_layout.addWidget(self.search_input)

        self.table = QTableWidget(0, 4, self)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        self.table.setObjectName("kartotekaTable")
        self.table.setHorizontalHeaderLabels(["ID", "ФИО должника", "Номер дела", "Адрес регистрации"])
        self.table.setColumnHidden(0, True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(1, 260)
        self.table.setColumnWidth(2, 140)
        self.table.setColumnWidth(3, 220)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setSelectionMode(QTableWidget.SingleSelection)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self.table.itemDoubleClicked.connect(self._on_table_double_clicked)
        table_layout.addWidget(self.table)

        tbl_actions = QHBoxLayout()
        tbl_actions.setSpacing(8)

        self.btn_add_manual = QPushButton("Добавить", self)
        self.btn_add_manual.setObjectName("primaryButton")
        self.btn_add_manual.setFixedHeight(34)
        self.btn_add_manual.setCursor(Qt.PointingHandCursor)
        self.btn_add_manual.clicked.connect(self._on_add_manual)
        tbl_actions.addWidget(self.btn_add_manual)

        self.btn_edit_selected = QPushButton("Редактировать")
        self.btn_edit_selected.setFixedHeight(34)
        self.btn_edit_selected.clicked.connect(self._edit_selected_debtor)
        self.btn_edit_selected.setEnabled(False)
        tbl_actions.addWidget(self.btn_edit_selected)

        self.btn_kad_case = QPushButton("Ход дела (КАД)")
        self.btn_kad_case.setFixedHeight(34)
        self.btn_kad_case.setCursor(Qt.PointingHandCursor)
        self.btn_kad_case.clicked.connect(self._open_kad_dialog)
        self.btn_kad_case.setEnabled(False)
        tbl_actions.addWidget(self.btn_kad_case)

        tbl_actions.addStretch()

        self.btn_delete_selected = QPushButton("Удалить")
        self.btn_delete_selected.setObjectName("dangerButton")
        self.btn_delete_selected.setFixedHeight(34)
        self.btn_delete_selected.clicked.connect(self._delete_selected_debtor)
        self.btn_delete_selected.setEnabled(False)
        tbl_actions.addWidget(self.btn_delete_selected)

        table_layout.addLayout(tbl_actions)

        self.splitter.addWidget(table_frame)

        # Правая часть: Подробная информация с переключателем вкладок (Реквизиты / Сроки / Скрипт)
        info_frame = QFrame()
        info_frame.setObjectName("cardFrame")
        info_layout = QVBoxLayout(info_frame)
        info_layout.setContentsMargins(14, 12, 14, 12)
        info_layout.setSpacing(8)

        # Tab buttons bar
        tabs_header = QHBoxLayout()
        tabs_header.setSpacing(6)

        self.btn_tab_props = QPushButton("Реквизиты")
        self.btn_tab_props.setObjectName("tabButton")
        self.btn_tab_props.setCursor(Qt.PointingHandCursor)
        self.btn_tab_props.setFixedHeight(30)
        self.btn_tab_props.clicked.connect(lambda: self._switch_right_tab(0))
        tabs_header.addWidget(self.btn_tab_props)

        self.btn_tab_deadlines = QPushButton("Сроки")
        self.btn_tab_deadlines.setObjectName("tabButton")
        self.btn_tab_deadlines.setCursor(Qt.PointingHandCursor)
        self.btn_tab_deadlines.setFixedHeight(30)
        self.btn_tab_deadlines.clicked.connect(lambda: self._switch_right_tab(1))
        tabs_header.addWidget(self.btn_tab_deadlines)

        self.btn_tab_script = QPushButton("Скрипт-сообщение")
        self.btn_tab_script.setObjectName("tabButton")
        self.btn_tab_script.setCursor(Qt.PointingHandCursor)
        self.btn_tab_script.setFixedHeight(30)
        self.btn_tab_script.clicked.connect(lambda: self._switch_right_tab(2))
        tabs_header.addWidget(self.btn_tab_script)

        tabs_header.addStretch()
        info_layout.addLayout(tabs_header)

        # Right stacked widget
        self.right_stack = QStackedWidget()

        # Tab 0: Реквизиты
        tab_props_widget = QWidget()
        v_props = QVBoxLayout(tab_props_widget)
        v_props.setContentsMargins(0, 4, 0, 4)
        v_props.setSpacing(8)

        info_scroll = QScrollArea()
        info_scroll.setWidgetResizable(True)
        info_scroll.setFrameShape(QFrame.NoFrame)
        info_scroll.setObjectName("infoScrollArea")

        self.info_content = QLabel("Выберите должника из списка слева\nдля просмотра информации")
        self.info_content.setObjectName("kartotekaInfoLabel")
        self.info_content.setTextFormat(Qt.PlainText)
        self.info_content.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.info_content.setWordWrap(True)
        self.info_content.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.info_content.setContentsMargins(12, 10, 12, 10)
        info_scroll.setWidget(self.info_content)
        v_props.addWidget(info_scroll, stretch=1)

        # Подвал первой вкладки: кнопка формирования заявления-согласия
        self.btn_gen_consent = QPushButton("Сформировать согласие")
        self.btn_gen_consent.setObjectName("primaryButton")
        self.btn_gen_consent.setFixedHeight(34)
        self.btn_gen_consent.setCursor(Qt.PointingHandCursor)
        self.btn_gen_consent.setEnabled(False)
        self.btn_gen_consent.clicked.connect(self._generate_consent_doc)
        v_props.addWidget(self.btn_gen_consent)

        self.right_stack.addWidget(tab_props_widget)

        # Tab 1: Сроки
        tab_deadlines_widget = QWidget()
        v_deadlines = QVBoxLayout(tab_deadlines_widget)
        v_deadlines.setContentsMargins(0, 4, 0, 4)
        v_deadlines.setSpacing(8)

        dl_scroll = QScrollArea()
        dl_scroll.setWidgetResizable(True)
        dl_scroll.setFrameShape(QFrame.NoFrame)

        self.deadlines_content = QLabel("Выберите должника для расчёта контрольных сроков.")
        self.deadlines_content.setTextFormat(Qt.RichText)
        self.deadlines_content.setWordWrap(True)
        self.deadlines_content.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.deadlines_content.setContentsMargins(12, 10, 12, 10)
        dl_scroll.setWidget(self.deadlines_content)
        v_deadlines.addWidget(dl_scroll, stretch=1)

        # Подвал второй вкладки: кнопки редактирования сроков и генерации публикаций
        dl_btn_row = QHBoxLayout()
        dl_btn_row.setSpacing(8)

        self.btn_edit_deadlines = QPushButton("Изменить сроки")
        self.btn_edit_deadlines.setFixedHeight(34)
        self.btn_edit_deadlines.setCursor(Qt.PointingHandCursor)
        self.btn_edit_deadlines.setEnabled(False)
        self.btn_edit_deadlines.clicked.connect(self._on_edit_deadlines)
        dl_btn_row.addWidget(self.btn_edit_deadlines)

        self.btn_gen_publications = QPushButton("Сформировать письма в ЕФРСБ и Коммерсантъ")
        self.btn_gen_publications.setObjectName("primaryButton")
        self.btn_gen_publications.setFixedHeight(34)
        self.btn_gen_publications.setCursor(Qt.PointingHandCursor)
        self.btn_gen_publications.setEnabled(False)
        self.btn_gen_publications.clicked.connect(self._generate_publications_docs)
        dl_btn_row.addWidget(self.btn_gen_publications, stretch=1)

        v_deadlines.addLayout(dl_btn_row)

        self.right_stack.addWidget(tab_deadlines_widget)

        # Tab 2: Скрипт-сообщение
        tab_script_widget = QWidget()
        v_script = QVBoxLayout(tab_script_widget)
        v_script.setContentsMargins(0, 4, 0, 0)
        v_script.setSpacing(8)

        self.cb_grid_layout = QVBoxLayout()
        self.cb_grid_layout.setSpacing(6)
        self.script_checkboxes = []
        v_script.addLayout(self.cb_grid_layout)
        self._rebuild_script_checkboxes()

        sep_script = QFrame()
        sep_script.setObjectName("hairline")
        v_script.addWidget(sep_script)

        self.script_container = QFrame()
        self.script_container.setObjectName("scriptContainer")
        sc_layout = QVBoxLayout(self.script_container)
        sc_layout.setContentsMargins(12, 10, 12, 10)
        sc_layout.setSpacing(6)

        # Текстовое поле занимает всю плашку
        self.script_text_edit = QTextEdit()
        self.script_text_edit.setObjectName("scriptTextEdit")
        sc_layout.addWidget(self.script_text_edit, stretch=1)

        # Кнопка копирования прижата к нижнему правому углу плашки
        sc_bottom = QHBoxLayout()
        sc_bottom.setContentsMargins(0, 0, 0, 0)
        sc_bottom.addStretch()

        self.btn_copy_script = QPushButton("Копировать текст", self.script_container)
        self.btn_copy_script.setObjectName("compactButton")
        self.btn_copy_script.setCursor(Qt.PointingHandCursor)
        self.btn_copy_script.setFixedHeight(28)

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        copy_icon_path = os.path.join(base_dir, "assets", "icons", "copy_icon.png").replace("\\", "/")
        self.copy_icon = QIcon(copy_icon_path)

        self.btn_copy_script.setIcon(self.copy_icon)
        self.btn_copy_script.clicked.connect(self._on_copy_script_clicked)
        sc_bottom.addWidget(self.btn_copy_script)
        sc_layout.addLayout(sc_bottom)

        v_script.addWidget(self.script_container, stretch=1)

        self.right_stack.addWidget(tab_script_widget)

        info_layout.addWidget(self.right_stack, stretch=1)

        self._switch_right_tab(0)

        self.splitter.addWidget(info_frame)
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, True)
        self.splitter.setSizes([720, 360])

        main_layout.addWidget(self.splitter, stretch=1)

    def refresh_table(self, select_debtor_id: int = None):
        """Перезагружает список должников из базы данных в таблицу с учётом фильтра поиска."""
        self.all_debtors = self.db_manager.get_debtors()
        self._apply_search_filter(select_debtor_id=select_debtor_id)

    def _apply_search_filter(self, select_debtor_id: int = None):
        all_rows = getattr(self, "all_debtors", [])
        query = self.search_input.text().strip().lower() if hasattr(self, "search_input") else ""
        if query:
            self.current_debtors = [
                d for d in all_rows
                if query in (d.get("full_name") or "").lower()
                or query in (d.get("case_number") or "").lower()
                or query in (d.get("address") or "").lower()
                or query in (d.get("inn") or "").lower()
                or query in (d.get("snils") or "").lower()
            ]
        else:
            self.current_debtors = list(all_rows)

        self.table.setRowCount(0)
        if query:
            self.lbl_count.setText(f"Найдено: {len(self.current_debtors)} из {len(all_rows)}")
        else:
            self.lbl_count.setText(self._pluralize_records(len(self.current_debtors)))

        target_row = -1
        for row_idx, d in enumerate(self.current_debtors):
            self.table.insertRow(row_idx)

            id_val = d["id"]
            id_item = QTableWidgetItem(str(id_val))
            id_item.setTextAlignment(Qt.AlignCenter)
            self.table.setItem(row_idx, 0, id_item)

            fio_item = QTableWidgetItem(d.get("full_name", ""))
            self.table.setItem(row_idx, 1, fio_item)

            case_item = QTableWidgetItem(d.get("case_number", ""))
            self.table.setItem(row_idx, 2, case_item)

            addr_item = QTableWidgetItem(d.get("address", ""))
            self.table.setItem(row_idx, 3, addr_item)

            if select_debtor_id is not None and id_val == select_debtor_id:
                target_row = row_idx

        if target_row >= 0:
            self.table.selectRow(target_row)
        else:
            self._on_table_selection_changed()

        # Всегда держим левый край таблицы на виду (колонка ФИО)
        self.table.horizontalScrollBar().setValue(0)
        self.debtors_changed.emit()

    def _switch_right_tab(self, index: int):
        self.right_stack.setCurrentIndex(index)
        self._update_tab_button_styles()

    def _on_table_selection_changed(self):
        selected_rows = self.table.selectionModel().selectedRows()
        if not selected_rows:
            self.selected_debtor = None
            self.info_content.setText("Выберите должника из списка слева\nдля просмотра информации")
            self.deadlines_content.setText("Выберите должника для расчёта контрольных сроков.")
            self.script_text_edit.clear()
            self.btn_edit_selected.setEnabled(False)
            self.btn_delete_selected.setEnabled(False)
            self.btn_kad_case.setEnabled(False)
            self.btn_gen_consent.setEnabled(False)
            self.btn_gen_publications.setEnabled(False)
            self.btn_edit_deadlines.setEnabled(False)
            self.btn_copy_script.setEnabled(False)
            for cb, _label in self.script_checkboxes:
                cb.setEnabled(False)
            return

        row = selected_rows[0].row()
        if 0 <= row < len(self.current_debtors):
            self.selected_debtor = self.current_debtors[row]
            self.btn_edit_selected.setEnabled(True)
            self.btn_delete_selected.setEnabled(True)
            self.btn_kad_case.setEnabled(True)
            self.btn_gen_consent.setEnabled(True)
            self.btn_gen_publications.setEnabled(True)
            self.btn_copy_script.setEnabled(True)
            for cb, _label in self.script_checkboxes:
                cb.setEnabled(True)
            self._render_debtor_info(self.selected_debtor)
            self._render_debtor_deadlines(self.selected_debtor)
            self._update_script_message_text()

    def _render_debtor_info(self, debtor: dict):
        text = export_debtor_to_text(debtor)
        self.info_content.setText(text)

    def _render_debtor_deadlines(self, debtor: dict):
        raw = debtor.get("parsed_raw") or {}
        dec_date_str = debtor.get("decision_date") or raw.get("decision_date") or ""
        c = self._deadline_colors()

        if not dec_date_str:
            self.btn_edit_deadlines.setEnabled(False)
            self.deadlines_content.setText(
                f"<div style='font-size: 13px; color: {c['muted']}; padding: 14px; "
                f"background: {c['surface']}; border: 1px solid {c['border']}; border-radius: 6px;'>"
                "<b>Дата решения суда не указана в карточке должника.</b><br><br>"
                "Для автоматического расчета дедлайнов (ЕФРСБ, Коммерсантъ, Запросы) "
                "нажмите <i>'Редактировать'</i> и укажите дату судебного акта."
                "</div>"
            )
            return

        dl = calculate_deadlines(dec_date_str, raw)
        if not dl:
            self.btn_edit_deadlines.setEnabled(False)
            self.deadlines_content.setText(
                f"<div style='font-size: 13px; color: {c['danger']}; padding: 14px; "
                f"background: {c['danger_bg']}; border-radius: 6px;'>"
                f"Не удалось распознать дату судебного акта: <b>{html.escape(str(dec_date_str))}</b>"
                "</div>"
            )
            return
        self.btn_edit_deadlines.setEnabled(True)

        efrsb = dl["efrsb"]
        kom = dl["kommersant"]
        inq = dl["inquiries_start"]

        def stage_block(stage: dict, last: bool) -> str:
            border = "" if last else f"border-bottom: 1px solid {c['border']};"
            pad = "padding-top: 14px;" if last else "padding: 14px 0;"
            badge = stage["badge"]
            state = badge.get("state", "ok")
            badge_bg = c.get(f"badge_{state}_bg", c["surface"])
            badge_fg = c.get(f"badge_{state}_fg", c["muted"])
            return f"""
        <div style='{pad} {border}'>
            <table style='width: 100%; border-collapse: collapse;'>
                <tr>
                    <td style='vertical-align: middle;'>
                        <div style='font-size: 13px; font-weight: 700; color: {c['text']};'>{html.escape(str(stage['title']))}</div>
                    </td>
                    <td style='text-align: right; vertical-align: middle;'>
                        <span style='background-color: {badge_bg}; color: {badge_fg}; padding: 3px 8px; border-radius: 12px; font-size: 11px; font-weight: 600;'>{html.escape(str(badge['text']))}</span>
                    </td>
                </tr>
            </table>
            <div style='margin-top: 5px; font-size: 12px; color: {c['nav']};'>
                Крайний срок: <b>{html.escape(str(stage['date']))}</b>
            </div>
        </div>
        """

        stages_html = "\n".join(
            [stage_block(efrsb, False), stage_block(kom, False), stage_block(inq, True)]
        )

        html_out = f"""
        <div style='font-family: Inter, Segoe UI, sans-serif; background-color: {c['surface']};
                    border: 1px solid {c['border']}; border-radius: 6px; padding: 16px 18px; color: {c['strong']};'>
            <div style='padding-bottom: 12px; border-bottom: 1px solid {c['border']}; font-size: 13px;'>
                <span style='color: {c['muted']};'>Дата решения суда:</span>
                <b style='color: {c['text']};'>{html.escape(str(dl['decision_date']))}</b>
            </div>

            {stages_html}
        </div>
        """
        self.deadlines_content.setText(html_out)

    def _deadline_colors(self) -> dict:
        """Цвета для rich-text блоков: берутся из палитры активной темы."""
        theme = self.current_theme
        return {
            "surface": color("surface", theme),
            "border": color("border_soft", theme),
            "text": color("text", theme),
            "strong": color("text_strong", theme),
            "muted": color("text_muted", theme),
            "nav": color("text_nav", theme),
            "danger": color("danger_text", theme),
            "danger_bg": color("danger_bg", theme),
            "badge_ok_bg": color("success_bg", theme),
            "badge_ok_fg": color("success", theme),
            "badge_soon_bg": color("warning_bg", theme),
            "badge_soon_fg": color("warning", theme),
            "badge_overdue_bg": color("danger_bg", theme),
            "badge_overdue_fg": color("danger_text", theme),
        }

    def _rebuild_script_checkboxes(self):
        # Очищаем текущие чекбоксы
        while self.cb_grid_layout.count():
            item = self.cb_grid_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        self.script_checkboxes = []
        for key, label_text, default_checked in FIRST_CONTACT_DOCS:
            cb = QCheckBox(label_text)
            cb.setChecked(default_checked)
            cb.stateChanged.connect(self._update_script_message_text)
            self.script_checkboxes.append((cb, label_text))
            self.cb_grid_layout.addWidget(cb)

    def _update_script_message_text(self):
        if not self.selected_debtor:
            self.script_text_edit.clear()
            return

        fio = self.selected_debtor.get("full_name", "").strip()
        parts = fio.split()
        if len(parts) >= 2:
            first_name = parts[1]
        elif parts:
            first_name = parts[0]
        else:
            first_name = "Уважаемый клиент"

        needed_docs = []
        has_gosuslugi = False
        for cb, label_text in self.script_checkboxes:
            if cb.isChecked():
                if "госуслуг" in label_text.lower():
                    has_gosuslugi = True
                else:
                    needed_docs.append(label_text)

        # Получаем имя помощника из настроек или нейтральный дефолт
        asst_name = getattr(self.settings, "assistant_name", "").strip()
        asst_greeting = f"Меня зовут {asst_name}." if asst_name else "Я являюсь помощником арбитражного управляющего."

        lines = [
            f"{first_name}, здравствуйте! {asst_greeting}\n",
            "Я буду писать заявление на ваше банкротство.\n",
        ]

        if needed_docs or has_gosuslugi:
            lines.append("Для написания заявления отправьте, пожалуйста, фото или скан следующих документов:\n")
            for doc in needed_docs:
                lines.append(f"{doc}")
            lines.append("")

            if has_gosuslugi:
                lines.append("Логин и пароль от госуслуг")
                lines.append("Все остальные справки и документы будут скачиваться оттуда")
        else:
            lines.append("Все основные документы по списку уже получены. Спасибо!")

        self.script_text_edit.setPlainText("\n".join(lines))

    def _on_copy_script_clicked(self):
        text = self.script_text_edit.toPlainText().strip()
        if not text:
            return
        clipboard = QApplication.clipboard()
        clipboard.setText(text)
        self.btn_copy_script.setText("✓ Скопировано!")
        QTimer.singleShot(1500, lambda: self.btn_copy_script.setText("Копировать текст"))

    def _generate_consent_doc(self):
        if not self.selected_debtor:
            return

        base_out = self.settings.resolve_output_dir()
        if not base_out:
            QMessageBox.critical(
                self, "Каталог недоступен",
                "Не удалось определить папку для сохранения. Проверьте путь в настройках."
            )
            return

        debtor_fio = self.selected_debtor.get("full_name", "").strip() or "Должник"
        case_number = (self.selected_debtor.get("case_number") or "").strip()

        target_dir = get_debtor_dir(base_out, debtor_fio, case_number, create=True)
        from core.paths import build_consent_filename
        filename = build_consent_filename(
            manager_fio_gen=getattr(self.settings, "manager_fio_gen", "") or "",
            debtor_fio=debtor_fio,
            ext=".docx",
            manager_fio_fallback=getattr(self.settings, "manager_fio", "") or "",
        )
        out_path = os.path.join(target_dir, filename)
        pdf_path = os.path.splitext(out_path)[0] + ".pdf"

        debtor_snapshot = dict(self.selected_debtor)
        settings_ref = self.settings

        def task(emit_progress, _is_cancelled):
            emit_progress(30, "Создание документа согласия АУ...")
            generate_consent_doc(debtor_snapshot, settings_ref, out_path)
            emit_progress(65, "Конвертация в PDF...")
            try:
                convert_word_to_pdf(out_path, pdf_path)
            except Exception:
                logger.warning("Не удалось конвертировать согласие в PDF: %s", out_path, exc_info=True)
            emit_progress(100, "Готово!")
            return 2 if os.path.exists(pdf_path) else 1

        def on_success(count):
            dlg = InquirySuccessDialog(
                output_dir=target_dir,
                inquiries_count=int(count or 1),
                parent=self,
                title_text="Согласие АУ успешно сформировано!",
                subtitle_text="Заявление-согласие подготовлено и сохранено",
            )
            dlg.setWindowTitle("Согласие сформировано – Арбитрум")
            dlg.exec()

        def on_error(msg):
            QMessageBox.critical(self, "Ошибка формирования", f"Не удалось создать заявление-согласие:\n{msg}")

        self._doc_worker = run_with_progress(
            self, "Формирование согласия АУ...", task, on_success, on_error, show_cancel=False
        )

    def _generate_publications_docs(self):
        if not self.selected_debtor:
            return

        base_out = self.settings.resolve_output_dir()
        if not base_out:
            QMessageBox.critical(
                self, "Каталог недоступен",
                "Не удалось определить папку для сохранения. Проверьте путь в настройках."
            )
            return

        debtor_fio = self.selected_debtor.get("full_name", "").strip() or "Должник"
        case_number = (self.selected_debtor.get("case_number") or "").strip()
        target_dir = get_debtor_dir(base_out, debtor_fio, case_number, subfolder="Публикации", create=True)

        kom_path = os.path.join(target_dir, build_doc_filename("Публикация – Коммерсантъ", debtor_fio, ".docx"))
        kom_pdf_path = os.path.splitext(kom_path)[0] + ".pdf"
        efrsb_path = os.path.join(target_dir, build_doc_filename("Публикация – ЕФРСБ", debtor_fio, ".docx"))

        debtor_snapshot = dict(self.selected_debtor)
        settings_ref = self.settings

        def task(emit_progress, _is_cancelled):
            emit_progress(25, "Формирование заявки в «Коммерсантъ»...")
            generate_kommersant_doc(debtor_snapshot, settings_ref, kom_path)
            emit_progress(50, "Формирование сообщения для ЕФРСБ...")
            generate_efrsb_doc(debtor_snapshot, settings_ref, efrsb_path)
            emit_progress(75, "Конвертация заявки в PDF...")
            try:
                convert_word_to_pdf(kom_path, kom_pdf_path)
            except Exception:
                logger.warning("Не удалось конвертировать заявку в PDF: %s", kom_path, exc_info=True)
            emit_progress(100, "Готово!")
            return 3 if os.path.exists(kom_pdf_path) else 2

        def on_success(count):
            dlg = InquirySuccessDialog(
                output_dir=target_dir,
                inquiries_count=int(count or 2),
                parent=self,
                title_text="Письма в ЕФРСБ и Коммерсантъ сформированы!",
                subtitle_text="Документы для публикаций подготовлены и сохранены",
            )
            dlg.setWindowTitle("Письма сформированы – Арбитрум")
            dlg.exec()

        def on_error(msg):
            QMessageBox.critical(self, "Ошибка формирования", f"Не удалось создать документы:\n{msg}")

        self._doc_worker = run_with_progress(
            self, "Формирование писем в ЕФРСБ и Коммерсантъ...", task, on_success, on_error, show_cancel=False
        )

    def _on_edit_deadlines(self):
        if not self.selected_debtor:
            return
        raw = self.selected_debtor.get("parsed_raw") or {}
        dec_date_str = self.selected_debtor.get("decision_date") or raw.get("decision_date") or ""
        dl = calculate_deadlines(dec_date_str, raw)
        if not dl:
            return

        dlg = QDialog(self)
        dlg.setWindowTitle("Редактирование сроков")
        dlg.setWindowIcon(self.windowIcon())
        dlg.setMinimumWidth(360)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        form = QFormLayout()
        form.setSpacing(10)

        def make_date_edit(date_str: str) -> QDateEdit:
            de = QDateEdit()
            de.setCalendarPopup(True)
            de.setDisplayFormat("dd.MM.yyyy")
            qd = QDate.fromString(date_str, "dd.MM.yyyy")
            de.setDate(qd if qd.isValid() else QDate.currentDate())
            return de

        de_efrsb = make_date_edit(dl["efrsb"]["date"])
        de_kom = make_date_edit(dl["kommersant"]["date"])
        de_inq = make_date_edit(dl["inquiries_start"]["date"])

        form.addRow("Публикация в ЕФРСБ:", de_efrsb)
        form.addRow("Заявка в «Коммерсантъ»:", de_kom)
        form.addRow("Отправка запросов:", de_inq)
        layout.addLayout(form)

        btn_row = QHBoxLayout()
        btn_reset = QPushButton("Сбросить к расчётным")
        btn_save = QPushButton("Сохранить")
        btn_save.setObjectName("primaryButton")
        btn_cancel = QPushButton("Отмена")
        btn_row.addWidget(btn_reset)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

        def on_reset():
            base_dl = calculate_deadlines(dec_date_str, {})
            if base_dl:
                de_efrsb.setDate(QDate.fromString(base_dl["efrsb"]["date"], "dd.MM.yyyy"))
                de_kom.setDate(QDate.fromString(base_dl["kommersant"]["date"], "dd.MM.yyyy"))
                de_inq.setDate(QDate.fromString(base_dl["inquiries_start"]["date"], "dd.MM.yyyy"))

        btn_reset.clicked.connect(on_reset)
        btn_cancel.clicked.connect(dlg.reject)
        btn_save.clicked.connect(dlg.accept)

        if dlg.exec() == QDialog.Accepted:
            debtor_id = self.selected_debtor["id"]
            combined = dict(self.selected_debtor)
            combined.update(raw)
            combined["custom_efrsb_date"] = de_efrsb.date().toString("dd.MM.yyyy")
            combined["custom_kommersant_date"] = de_kom.date().toString("dd.MM.yyyy")
            combined["custom_inquiries_date"] = de_inq.date().toString("dd.MM.yyyy")
            self.db_manager.save_debtor_full(combined, debtor_id=debtor_id)
            self.refresh_table(select_debtor_id=debtor_id)

    def _on_table_double_clicked(self, item):
        self._edit_selected_debtor()

    def _on_add_manual(self):
        dlg = DebtorEditDialog(debtor_data={}, debtor_id=None, parent=self)
        dlg.debtor_saved.connect(self._save_new_debtor)
        dlg.exec()

    def _save_new_debtor(self, data: dict):
        new_id = self.db_manager.save_debtor_full(data, debtor_id=None)
        self.refresh_table(select_debtor_id=new_id)

    def _edit_selected_debtor(self):
        if not self.selected_debtor:
            return
        debtor_id = self.selected_debtor["id"]
        old_name = (self.selected_debtor.get("full_name") or "").strip()
        old_case = (self.selected_debtor.get("case_number") or "").strip()
        raw = self.selected_debtor.get("parsed_raw") or {}
        combined = dict(self.selected_debtor)
        combined.update(raw)

        dlg = DebtorEditDialog(debtor_data=combined, debtor_id=debtor_id, parent=self)
        dlg.debtor_saved.connect(
            lambda d: self._save_edited_debtor(d, debtor_id, old_name=old_name, old_case=old_case)
        )
        dlg.exec()

    def _save_edited_debtor(self, data: dict, debtor_id: int, old_name: str = "", old_case: str = ""):
        self.db_manager.save_debtor_full(data, debtor_id=debtor_id)
        new_name = (data.get("debtor_fio") or data.get("full_name") or "").strip()
        new_case = (data.get("case_number") or "").strip()
        base_out = self.settings.resolve_output_dir()
        if base_out and old_name:
            renamed, info = rename_debtor_dir_if_exists(base_out, old_name, old_case, new_name, new_case)
            if not renamed and info:
                QMessageBox.warning(
                    self,
                    "Не удалось переименовать папку",
                    "Карточка сохранена, но папку должника на диске не удалось переименовать "
                    f"(возможно, в ней открыт файл в Word или другой программе):\n{info}",
                )
        self.refresh_table(select_debtor_id=debtor_id)

    def _delete_selected_debtor(self):
        if not self.selected_debtor:
            return
        debtor_id = self.selected_debtor["id"]
        name = self.selected_debtor.get("full_name", "должника")
        
        box = QMessageBox(self)
        box.setWindowTitle("Удаление должника")
        box.setIcon(QMessageBox.Question)
        box.setText(
            f"Вы уверены, что хотите удалить карточку:\n{name}?\n\n"
            "Папка с документами должника на диске останется нетронутой."
        )
        btn_yes = box.addButton("Да", QMessageBox.YesRole)
        btn_no = box.addButton("Нет", QMessageBox.NoRole)
        box.setDefaultButton(btn_no)
        box.exec()

        if box.clickedButton() == btn_yes:
            self.db_manager.delete_debtor(debtor_id)
            self.refresh_table()

    def _open_court_file_dialog(self):
        fpath, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите судебный акт для картотеки",
            "",
            "Судебные акты (*.pdf *.docx *.doc);;Все файлы (*.*)"
        )
        if fpath:
            self._import_from_court_file(fpath)

    def _import_from_court_file(self, fpath: str):
        manager_fio = getattr(self.settings, "manager_fio", "") or ""

        def task(emit_progress, is_cancelled):
            emit_progress(20, f"Разбор документа: {os.path.basename(fpath)}...")
            return parse_court_decision(fpath, manager_fio=manager_fio)

        def on_success(parsed):
            if not parsed or not (parsed.get("debtor_fio") or parsed.get("full_name")):
                QMessageBox.warning(
                    self, "Данные не распознаны",
                    "Из документа не удалось извлечь ФИО должника.\n"
                    "Возможно, это скан без текстового слоя – заполните карточку вручную."
                )
                return
            dlg = DebtorEditDialog(debtor_data=parsed, debtor_id=None, parent=self)
            dlg.debtor_saved.connect(self._save_new_debtor)
            dlg.exec()

        def on_error(message: str):
            QMessageBox.warning(
                self, "Ошибка разбора файла",
                f"Не удалось автоматически извлечь данные:\n{message}"
            )

        self._parse_worker = run_with_progress(
            self, "Разбор судебного акта...", task, on_success, on_error, show_cancel=False
        )

    def _on_export_clicked(self):
        if not self.selected_debtor:
            QMessageBox.information(self, "Экспорт", "Выберите должника в таблице для экспорта данных.")
            return

        debtor_fio = self.selected_debtor.get("full_name", "").strip() or "Должник"
        default_name = build_doc_filename("Карточка должника", debtor_fio, ".txt")
        fpath, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить данные должника",
            default_name,
            "Текстовые файлы (*.txt);;Все файлы (*.*)"
        )
        if not fpath:
            return

        try:
            text = export_debtor_to_text(self.selected_debtor)
            with open(fpath, "w", encoding="utf-8") as f:
                f.write(text)
            QMessageBox.information(
                self, "Экспорт завершён",
                f"Карточка должника сохранена в файл:\n{fpath}"
            )
        except OSError as e:
            logger.exception("Не удалось экспортировать карточку в файл")
            QMessageBox.critical(self, "Ошибка экспорта", f"Не удалось сохранить файл:\n{e}")

    def _import_from_text_file(self):
        fpath, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите файл для импорта в картотеку",
            "",
            "Все поддерживаемые форматы (*.txt *.db *.sqlite *.zip);;Текстовые файлы (*.txt);;Базы данных и архивы (*.db *.sqlite *.zip);;Все файлы (*.*)"
        )
        if not fpath:
            return

        ext = os.path.splitext(fpath)[1].lower()

        # Если это файл базы данных SQLite или zip-архив с базой
        if ext in [".db", ".sqlite", ".zip"]:
            try:
                res = self.db_manager.import_from_archive_or_db(fpath)
                self.refresh_table()
                msg = (
                    f"Импорт и объединение данных завершены успешно!\n\n"
                    f"• Добавлено новых должников: {res['added']}\n"
                    f"• Дополнено существующих карточек: {res['updated']}\n"
                    f"• Пропущено полных дубликатов: {res['skipped']}\n"
                    f"• Всего обработано из файла: {res['total_source']}"
                )
                QMessageBox.information(self, "Импорт базы данных", msg)
            except Exception as e:
                QMessageBox.critical(self, "Ошибка импорта", f"Не удалось импортировать файл базы данных:\n{e}")
            return

        # Иначе текстовый файл
        try:
            content = _read_text_file(fpath)

            records = parse_debtor_from_text(content)
            if not records:
                QMessageBox.warning(self, "Импорт", "В файле не найдено корректных сведений о должниках.")
                return

            if len(records) == 1:
                dlg = DebtorEditDialog(debtor_data=records[0], debtor_id=None, parent=self)
                dlg.debtor_saved.connect(self._save_new_debtor)
                dlg.exec()
            else:
                added_count = 0
                for r in records:
                    self.db_manager.save_debtor_full(r, debtor_id=None)
                    added_count += 1
                self.refresh_table()
                QMessageBox.information(self, "Импорт", f"Успешно импортировано: {self._pluralize_records(added_count)}.")
        except Exception as e:
            QMessageBox.critical(self, "Ошибка импорта", f"Не удалось прочитать файл:\n{e}")

    def _make_menu_icon(self, kind: str) -> QIcon:
        from PySide6.QtGui import QPixmap, QPainter, QPen, QColor
        pm = QPixmap(16, 16)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(QPen(QColor(color("text", self.current_theme)), 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        if kind == "kad":
            p.drawEllipse(2, 2, 9, 9)
            p.drawLine(10, 10, 14, 14)
        elif kind == "edit":
            p.drawLine(3, 13, 12, 4)
            p.drawLine(10, 3, 13, 6)
            p.drawLine(3, 13, 6, 13)
        elif kind == "export":
            p.drawRect(3, 2, 10, 12)
            p.drawLine(8, 5, 8, 11)
            p.drawLine(6, 9, 8, 11)
            p.drawLine(10, 9, 8, 11)
        elif kind == "inquiries":
            p.drawRect(2, 4, 12, 9)
            p.drawLine(2, 4, 8, 9)
            p.drawLine(14, 4, 8, 9)
        elif kind == "folder":
            p.drawRect(2, 5, 12, 8)
            p.drawLine(2, 5, 4, 3)
            p.drawLine(4, 3, 7, 3)
            p.drawLine(7, 3, 8, 5)
        elif kind == "delete":
            p.drawLine(4, 4, 12, 12)
            p.drawLine(12, 4, 4, 12)
        p.end()
        return QIcon(pm)

    def _open_debtor_folder(self):
        if not self.selected_debtor:
            return
        base_out = self.settings.resolve_output_dir()
        if not base_out:
            QMessageBox.critical(
                self, "Каталог недоступен",
                "Не удалось определить папку для сохранения. Проверьте путь в настройках."
            )
            return
        debtor_fio = (self.selected_debtor.get("full_name") or "").strip() or "Должник"
        case_number = (self.selected_debtor.get("case_number") or "").strip()
        try:
            target_dir = get_debtor_dir(base_out, debtor_fio, case_number, create=True)
            os.startfile(target_dir)
        except OSError as exc:
            QMessageBox.warning(self, "Не удалось открыть папку", f"Ошибка доступа к папке:\n{exc}")

    def _show_table_context_menu(self, pos):
        item = self.table.itemAt(pos)
        if not item:
            return
        self.table.selectRow(item.row())
        if not self.selected_debtor:
            return

        menu = QMenu(self)
        act_folder = menu.addAction(self._make_menu_icon("folder"), "Открыть папку должника")
        act_inquiries = menu.addAction(self._make_menu_icon("inquiries"), "Сформировать запросы")
        act_kad = menu.addAction(self._make_menu_icon("kad"), "Ход дела (КАД)")
        act_edit = menu.addAction(self._make_menu_icon("edit"), "Редактировать")
        act_export = menu.addAction(self._make_menu_icon("export"), "Экспорт в .txt")
        menu.addSeparator()
        act_delete = menu.addAction(self._make_menu_icon("delete"), "Удалить")

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen == act_folder:
            self._open_debtor_folder()
        elif chosen == act_inquiries:
            self.debtor_selected_for_inquiry.emit(self.selected_debtor)
        elif chosen == act_kad:
            self._open_kad_dialog()
        elif chosen == act_edit:
            self._edit_selected_debtor()
        elif chosen == act_export:
            self._on_export_clicked()
        elif chosen == act_delete:
            self._delete_selected_debtor()

    def _open_kad_dialog(self):
        if not self.selected_debtor:
            return
        debtor_id = self.selected_debtor.get("id")
        full_name = self.selected_debtor.get("full_name", "")
        case_number = self.selected_debtor.get("case_number", "")
        if not case_number:
            QMessageBox.warning(
                self,
                "Ход дела (КАД)",
                "У выбранного должника не указан номер дела.",
            )
            return
        accent = color("accent", self.current_theme)
        dlg = KadDialog(self.db_manager, debtor_id, full_name, case_number, self, accent_color=accent)
        dlg.exec()
