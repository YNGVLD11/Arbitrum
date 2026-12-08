"""Единый виджет формы реквизитов должника и участников дела (Вкладка 1 CRM-досье).

Заменяет дублирующиеся формы из ``debtor_dialog.py`` и ``inquiry_panel.py``.
Поддерживает:
  * Автосохранение изменений в SQLite (с дебаунсом 500 мс) + переименование
    папки должника при смене ФИО/номера дела.
  * Перезаполнение из судебного акта (PDF/DOCX).
  * Распознавание паспорта (Фото / PDF / вставка из буфера Ctrl+V).
  * Автосклонение ФИО должника и супруга в родительный и творительный падежи.
  * Динамический список кредиторов с автодополнением из ``creditors_db.json``
    (``QCompleter``) и автоподстановкой ИНН / ОГРН / адреса.
  * Импорт кредиторов из PDF-отчётов БКИ (НБКИ / ОКБ) без дублей.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QBuffer, QIODevice, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QCompleter,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.bki_parser import find_creditor_in_db, load_creditors_db, parse_bki_pdf
from core.court_parser import inflect_fio, parse_court_decision
from core.database import DatabaseManager
from core.logging_setup import get_logger
from core.marriage_parser import parse_marriage_cert_image
from core.passport_parser import parse_passport_image
from core.paths import rename_debtor_dir_if_exists, save_attached_file
from ui.widgets.common import CompleterPopupFilter, HintLineEdit
from ui.worker import run_with_progress

logger = get_logger(__name__)


class CreditorRowWidget(QFrame):
    """Строка одного кредитора с автодополнением по справочнику creditors_db.json."""

    changed = Signal()
    deleted = Signal(object)

    def __init__(
        self,
        name: str = "",
        inn: str = "",
        ogrn: str = "",
        address: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("creditorRowCard")
        self._building = True

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(6)

        row1 = QHBoxLayout()
        row1.setSpacing(6)

        self.edit_name = HintLineEdit("Наименование кредитора (банк, МФО, ФНС...)", "Начните вводить название для автодополнения")
        self.edit_name.setFixedHeight(32)
        self.edit_name.setText(name)
        self._setup_completer()
        row1.addWidget(self.edit_name, stretch=4)

        self.edit_inn = HintLineEdit("ИНН", "ИНН кредитора")
        self.edit_inn.setFixedHeight(32)
        self.edit_inn.setFixedWidth(120)
        self.edit_inn.setText(inn)
        row1.addWidget(self.edit_inn)

        self.edit_ogrn = HintLineEdit("ОГРН", "ОГРН кредитора")
        self.edit_ogrn.setFixedHeight(32)
        self.edit_ogrn.setFixedWidth(135)
        self.edit_ogrn.setText(ogrn)
        row1.addWidget(self.edit_ogrn)

        self.btn_del = QPushButton("✕")
        self.btn_del.setObjectName("dangerIconButton")
        self.btn_del.setToolTip("Удалить кредитора")
        self.btn_del.setFixedSize(32, 32)
        self.btn_del.setCursor(Qt.PointingHandCursor)
        self.btn_del.clicked.connect(lambda: self.deleted.emit(self))
        row1.addWidget(self.btn_del)
        root.addLayout(row1)

        self.edit_addr = HintLineEdit("Юридический / почтовый адрес кредитора", "Почтовый адрес для уведомлений и запросов")
        self.edit_addr.setFixedHeight(30)
        self.edit_addr.setText(address)
        root.addWidget(self.edit_addr)

        for w in (self.edit_name, self.edit_inn, self.edit_ogrn, self.edit_addr):
            w.textChanged.connect(self._on_field_changed)

        self._building = False

    def _setup_completer(self):
        db = load_creditors_db()
        suggestions: List[str] = []
        seen = set()
        for item in db:
            n = (item.get("name") or "").strip()
            if n and n.lower() not in seen:
                seen.add(n.lower())
                suggestions.append(n)
            for al in item.get("aliases") or []:
                al_s = (al or "").strip()
                if al_s and al_s.lower() not in seen:
                    seen.add(al_s.lower())
                    suggestions.append(al_s)

        comp = QCompleter(suggestions, self.edit_name)
        comp.setCaseSensitivity(Qt.CaseInsensitive)
        comp.setFilterMode(Qt.MatchContains)
        comp.activated.connect(self._on_completer_selected)
        self.edit_name.setCompleter(comp)
        popup = comp.popup()
        popup.setObjectName("completerPopup")
        popup.setAttribute(Qt.WA_StyledBackground, True)
        self._comp_filter = CompleterPopupFilter(self.edit_name, self)
        popup.installEventFilter(self._comp_filter)

    def _on_completer_selected(self, text: str):
        matched = find_creditor_in_db(name=text)
        if not matched:
            return
        self._building = True
        try:
            self.edit_name.setText(matched.get("name") or text)
            if matched.get("inn"):
                self.edit_inn.setText(matched["inn"])
            if matched.get("ogrn"):
                self.edit_ogrn.setText(matched["ogrn"])
            if matched.get("address"):
                self.edit_addr.setText(matched["address"])
        finally:
            self._building = False
        self.changed.emit()

    def _on_field_changed(self):
        if not self._building:
            self.changed.emit()

    def refresh_completer(self):
        self._setup_completer()

    def get_data(self) -> Dict[str, str]:
        return {
            "name": self.edit_name.text().strip(),
            "inn": self.edit_inn.text().strip(),
            "ogrn": self.edit_ogrn.text().strip(),
            "address": self.edit_addr.text().strip(),
        }


class DebtorFormWidget(QWidget):
    """Единая форма реквизитов должника с автосохранением в SQLite."""

    debtor_saved = Signal(int, dict)  # (debtor_id, updated_debtor_record)

    def __init__(self, db_manager: DatabaseManager, settings, parent=None):
        super().__init__(parent)
        self.db_manager = db_manager
        self.settings = settings
        self._debtor_id: Optional[int] = None
        self._raw_extra: Dict[str, Any] = {}
        self._old_fio: str = ""
        self._old_case: str = ""
        self._loading = False
        self._creditor_rows: List[CreditorRowWidget] = []

        self._autosave_timer = QTimer(self)
        self._autosave_timer.setSingleShot(True)
        self._autosave_timer.setInterval(550)
        self._autosave_timer.timeout.connect(self.save_now)

        self._init_ui()

        # Горячая клавиша Ctrl+V для вставки изображения паспорта, если фокус не в текстовом поле
        self._paste_sc = QShortcut(QKeySequence.Paste, self)
        self._paste_sc.setContext(Qt.WidgetWithChildrenShortcut)
        self._paste_sc.activated.connect(self._on_shortcut_paste)

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)

        # Полоска статуса автосохранения
        status_bar = QHBoxLayout()
        status_bar.setContentsMargins(4, 0, 4, 0)
        self.lbl_save_status = QLabel("Изменения сохраняются автоматически")
        self.lbl_save_status.setObjectName("hintLabel")
        status_bar.addWidget(self.lbl_save_status)
        status_bar.addStretch()

        self.btn_save_now = QPushButton("Сохранить сейчас")
        self.btn_save_now.setObjectName("secondaryButton")
        self.btn_save_now.setFixedHeight(28)
        self.btn_save_now.setCursor(Qt.PointingHandCursor)
        self.btn_save_now.clicked.connect(self.save_now)
        status_bar.addWidget(self.btn_save_now)
        outer.addLayout(status_bar)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setObjectName("transparentScroll")

        container = QWidget()
        container.setObjectName("transparentPane")
        form_layout = QVBoxLayout(container)
        form_layout.setContentsMargins(4, 4, 10, 16)
        form_layout.setSpacing(14)

        # -----------------------------------------------------------------
        # Блок 1: Дело и суд
        # -----------------------------------------------------------------
        sec_case, case_lay = self._make_section("Дело и суд")
        btn_refill_court = QPushButton("Перезаполнить из судебного акта")
        btn_refill_court.setObjectName("secondaryButton")
        btn_refill_court.setFixedHeight(30)
        btn_refill_court.setCursor(Qt.PointingHandCursor)
        btn_refill_court.clicked.connect(self._on_refill_from_court)
        case_lay.itemAt(0).layout().addWidget(btn_refill_court)

        grid_case = QGridLayout()
        grid_case.setSpacing(8)
        self.edit_case_number = HintLineEdit("Номер дела (например, А45-12345/2026)", "Номер арбитражного дела")
        self.edit_court_name = HintLineEdit("Наименование арбитражного суда", "Полное наименование суда")
        self.edit_decision_date = HintLineEdit("Дата решения (ДД.ММ.ГГГГ)", "Дата введения процедуры")
        self.edit_decision_date.setInputMask("99.99.9999")
        self.edit_petition_date = HintLineEdit("Дата принятия заявления (ДД.ММ.ГГГГ)", "Дата принятия заявления судом")
        self.edit_petition_date.setInputMask("99.99.9999")

        grid_case.addWidget(self._labeled("Номер дела:", self.edit_case_number), 0, 0)
        grid_case.addWidget(self._labeled("Суд:", self.edit_court_name), 0, 1, 1, 2)
        grid_case.addWidget(self._labeled("Дата решения суда:", self.edit_decision_date), 1, 0)
        grid_case.addWidget(self._labeled("Дата принятия заявления:", self.edit_petition_date), 1, 1)
        case_lay.addLayout(grid_case)
        form_layout.addWidget(sec_case)

        # -----------------------------------------------------------------
        # Блок 2: Должник и паспорт
        # -----------------------------------------------------------------
        sec_debtor, deb_lay = self._make_section("Должник и паспортные данные")
        btn_scan_pass = QPushButton("Распознать паспорт (Фото / PDF / Ctrl+V)")
        btn_scan_pass.setObjectName("secondaryButton")
        btn_scan_pass.setFixedHeight(30)
        btn_scan_pass.setCursor(Qt.PointingHandCursor)
        btn_scan_pass.clicked.connect(self._on_recognize_passport)
        deb_lay.itemAt(0).layout().addWidget(btn_scan_pass)

        grid_deb = QGridLayout()
        grid_deb.setSpacing(8)
        self.edit_fio = HintLineEdit("Фамилия Имя Отчество", "ФИО должника (именительный падеж)")
        self.edit_fio_gen = HintLineEdit("ФИО в родительном падеже (кого?)", "Автосклоняется при вводе ФИО")
        self.edit_fio_instr = HintLineEdit("ФИО в творительном падеже (кем?)", "Автосклоняется при вводе ФИО")
        self.edit_birth_date = HintLineEdit("ДД.ММ.ГГГГ", "Дата рождения")
        self.edit_birth_date.setInputMask("99.99.9999")
        self.edit_birth_place = HintLineEdit("Место рождения (как в паспорте)", "Место рождения")
        self.edit_inn = HintLineEdit("12 цифр", "ИНН должника")
        self.edit_inn.setInputMask("999999999999")
        self.edit_snils = HintLineEdit("000-000-000 00", "СНИЛС должника")
        self.edit_snils.setInputMask("999-999-999 99")
        self.edit_address = HintLineEdit("Адрес регистрации по месту жительства", "Полный адрес с индексом")

        grid_deb.addWidget(self._labeled("ФИО должника:", self.edit_fio), 0, 0, 1, 2)
        grid_deb.addWidget(self._labeled("Дата рождения:", self.edit_birth_date), 0, 2)
        grid_deb.addWidget(self._labeled("ФИО (родительный):", self.edit_fio_gen), 1, 0)
        grid_deb.addWidget(self._labeled("ФИО (творительный):", self.edit_fio_instr), 1, 1)
        grid_deb.addWidget(self._labeled("ИНН:", self.edit_inn), 1, 2)
        grid_deb.addWidget(self._labeled("Место рождения:", self.edit_birth_place), 2, 0, 1, 2)
        grid_deb.addWidget(self._labeled("СНИЛС:", self.edit_snils), 2, 2)
        grid_deb.addWidget(self._labeled("Адрес регистрации:", self.edit_address), 3, 0, 1, 3)

        # Паспорт
        self.edit_pass_series = HintLineEdit("0000", "Серия паспорта")
        self.edit_pass_series.setInputMask("9999")
        self.edit_pass_number = HintLineEdit("000000", "Номер паспорта")
        self.edit_pass_number.setInputMask("999999")
        self.edit_pass_date = HintLineEdit("ДД.ММ.ГГГГ", "Дата выдачи паспорта")
        self.edit_pass_date.setInputMask("99.99.9999")
        self.edit_pass_code = HintLineEdit("000-000", "Код подразделения")
        self.edit_pass_code.setInputMask("999-999")
        self.edit_pass_issued_by = HintLineEdit("Кем выдан паспорт", "Наименование органа выдачи")

        pass_row = QHBoxLayout()
        pass_row.setSpacing(8)
        pass_row.addWidget(self._labeled("Серия:", self.edit_pass_series), stretch=1)
        pass_row.addWidget(self._labeled("Номер:", self.edit_pass_number), stretch=2)
        pass_row.addWidget(self._labeled("Дата выдачи:", self.edit_pass_date), stretch=2)
        pass_row.addWidget(self._labeled("Код подразд.:", self.edit_pass_code), stretch=2)
        grid_deb.addLayout(pass_row, 4, 0, 1, 3)
        grid_deb.addWidget(self._labeled("Кем выдан паспорт:", self.edit_pass_issued_by), 5, 0, 1, 3)

        deb_lay.addLayout(grid_deb)
        form_layout.addWidget(sec_debtor)

        # Автосклонение при редактировании ФИО
        self.edit_fio.editingFinished.connect(self._auto_inflect_debtor)

        # -----------------------------------------------------------------
        # Блок 3: Место работы
        # -----------------------------------------------------------------
        sec_emp, emp_lay = self._make_section("Место работы")
        self.chk_employed = QCheckBox("Должник официально трудоустроен")
        self.chk_employed.toggled.connect(self._toggle_employer_fields)
        emp_lay.addWidget(self.chk_employed)

        self.emp_fields_box = QWidget()
        grid_emp = QGridLayout(self.emp_fields_box)
        grid_emp.setContentsMargins(0, 4, 0, 0)
        grid_emp.setSpacing(8)
        self.edit_emp_name = HintLineEdit("Наименование работодателя", "ООО / АО / ИП")
        self.edit_emp_inn = HintLineEdit("ИНН работодателя", "ИНН")
        self.edit_emp_addr = HintLineEdit("Адрес работодателя", "Юридический / почтовый адрес")
        grid_emp.addWidget(self._labeled("Организация:", self.edit_emp_name), 0, 0, 1, 2)
        grid_emp.addWidget(self._labeled("ИНН:", self.edit_emp_inn), 0, 2)
        grid_emp.addWidget(self._labeled("Адрес:", self.edit_emp_addr), 1, 0, 1, 3)
        emp_lay.addWidget(self.emp_fields_box)
        self.emp_fields_box.setVisible(False)
        form_layout.addWidget(sec_emp)

        # -----------------------------------------------------------------
        # Блок 4: Семейное положение и супруг
        # -----------------------------------------------------------------
        sec_sp, sp_lay = self._make_section("Семейное положение и супруг")
        btn_scan_marriage = QPushButton("Распознать св-во о браке (Фото / PDF)")
        btn_scan_marriage.setObjectName("secondaryButton")
        btn_scan_marriage.setFixedHeight(30)
        btn_scan_marriage.setCursor(Qt.PointingHandCursor)
        btn_scan_marriage.clicked.connect(self._on_recognize_marriage_cert)
        sp_lay.itemAt(0).layout().addWidget(btn_scan_marriage)

        sp_status_row = QHBoxLayout()
        sp_status_row.setSpacing(14)
        self.sp_group = QButtonGroup(self)
        self.rb_not_married = QRadioButton("Не в браке")
        self.rb_married = QRadioButton("В браке")
        self.rb_divorced = QRadioButton("Развод (< 3 лет)")
        self.rb_not_married.setChecked(True)
        for rb in (self.rb_not_married, self.rb_married, self.rb_divorced):
            self.sp_group.addButton(rb)
            sp_status_row.addWidget(rb)
            rb.toggled.connect(self._toggle_spouse_fields)
        sp_status_row.addStretch()
        sp_lay.addLayout(sp_status_row)

        self.spouse_fields_box = QWidget()
        grid_sp = QGridLayout(self.spouse_fields_box)
        grid_sp.setContentsMargins(0, 4, 0, 0)
        grid_sp.setSpacing(8)
        self.edit_sp_fio = HintLineEdit("ФИО супруга / бывшего супруга")
        self.edit_sp_fio_gen = HintLineEdit("ФИО супруга (родительный)")
        self.edit_sp_fio_instr = HintLineEdit("ФИО супруга (творительный)")
        self.edit_sp_birth_date = HintLineEdit("ДД.ММ.ГГГГ")
        self.edit_sp_birth_date.setInputMask("99.99.9999")
        self.edit_sp_marriage_date = HintLineEdit("ДД.ММ.ГГГГ")
        self.edit_sp_marriage_date.setInputMask("99.99.9999")
        self.edit_sp_inn = HintLineEdit("ИНН супруга")
        self.edit_sp_snils = HintLineEdit("СНИЛС супруга (необязательно)")
        self.edit_sp_snils.setInputMask("999-999-999 99")
        self.edit_sp_address = HintLineEdit("Адрес супруга (если пусто – совпадает с должником)")

        grid_sp.addWidget(self._labeled("ФИО супруга:", self.edit_sp_fio), 0, 0, 1, 2)
        grid_sp.addWidget(self._labeled("Дата рождения:", self.edit_sp_birth_date), 0, 2)
        grid_sp.addWidget(self._labeled("ФИО (родительный):", self.edit_sp_fio_gen), 1, 0)
        grid_sp.addWidget(self._labeled("ФИО (творительный):", self.edit_sp_fio_instr), 1, 1)
        grid_sp.addWidget(self._labeled("Дата брака / развода:", self.edit_sp_marriage_date), 1, 2)
        grid_sp.addWidget(self._labeled("ИНН:", self.edit_sp_inn), 2, 0)
        grid_sp.addWidget(self._labeled("СНИЛС (необязательно):", self.edit_sp_snils), 2, 1)
        grid_sp.addWidget(self._labeled("Адрес:", self.edit_sp_address), 3, 0, 1, 3)

        sp_lay.addWidget(self.spouse_fields_box)
        self.spouse_fields_box.setVisible(False)
        self.edit_sp_fio.editingFinished.connect(self._auto_inflect_spouse)
        form_layout.addWidget(sec_sp)

        # -----------------------------------------------------------------
        # Блок 5: Кредиторы (с автодополнением и импортом из НБКИ/ОКБ)
        # -----------------------------------------------------------------
        sec_cred, cred_lay = self._make_section("Кредиторы")
        hdr_lay = cred_lay.itemAt(0).layout()

        btn_bki = QPushButton("Загрузить кредитный отчёт (НБКИ / ОКБ)")
        btn_bki.setObjectName("secondaryButton")
        btn_bki.setFixedHeight(30)
        btn_bki.setCursor(Qt.PointingHandCursor)
        btn_bki.clicked.connect(self._on_import_bki)
        hdr_lay.addWidget(btn_bki)

        btn_add_cred = QPushButton("+ Добавить кредитора")
        btn_add_cred.setObjectName("primaryButton")
        btn_add_cred.setFixedHeight(30)
        btn_add_cred.setCursor(Qt.PointingHandCursor)
        btn_add_cred.clicked.connect(lambda: self._add_creditor_row(trigger_save=True))
        hdr_lay.addWidget(btn_add_cred)

        self.creditors_container = QVBoxLayout()
        self.creditors_container.setSpacing(6)
        cred_lay.addLayout(self.creditors_container)

        self.lbl_no_creditors = QLabel("Кредиторы пока не добавлены. Нажмите «+ Добавить кредитора» или загрузите PDF-отчёт НБКИ/ОКБ.")
        self.lbl_no_creditors.setObjectName("hintLabel")
        self.lbl_no_creditors.setWordWrap(True)
        cred_lay.addWidget(self.lbl_no_creditors)

        form_layout.addWidget(sec_cred)
        form_layout.addStretch()

        scroll.setWidget(container)
        outer.addWidget(scroll, stretch=1)

        # Подключаем автосохранение ко всем полям
        for w in self._all_line_edits():
            w.textChanged.connect(self._schedule_autosave)
        self.chk_employed.toggled.connect(self._schedule_autosave)
        for rb in (self.rb_not_married, self.rb_married, self.rb_divorced):
            rb.toggled.connect(self._schedule_autosave)

    @staticmethod
    def _make_section(title: str):
        frame = QFrame()
        frame.setObjectName("cardFrame")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        hdr.setSpacing(8)
        lbl = QLabel(title)
        lbl.setObjectName("formSectionHeader")
        hdr.addWidget(lbl)
        hdr.addStretch()
        lay.addLayout(hdr)
        return frame, lay

    @staticmethod
    def _labeled(label_text: str, widget: QWidget) -> QWidget:
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        lbl = QLabel(label_text)
        lbl.setObjectName("fieldLabel")
        widget.setFixedHeight(32)
        lay.addWidget(lbl)
        lay.addWidget(widget)
        return box

    def _all_line_edits(self) -> List[QLineEdit]:
        return [
            self.edit_case_number, self.edit_court_name,
            self.edit_decision_date, self.edit_petition_date,
            self.edit_fio, self.edit_fio_gen, self.edit_fio_instr,
            self.edit_birth_date, self.edit_birth_place,
            self.edit_inn, self.edit_snils, self.edit_address,
            self.edit_pass_series, self.edit_pass_number,
            self.edit_pass_date, self.edit_pass_code, self.edit_pass_issued_by,
            self.edit_emp_name, self.edit_emp_inn, self.edit_emp_addr,
            self.edit_sp_fio, self.edit_sp_fio_gen, self.edit_sp_fio_instr,
            self.edit_sp_birth_date, self.edit_sp_marriage_date,
            self.edit_sp_inn, self.edit_sp_snils, self.edit_sp_address,
        ]

    def _toggle_employer_fields(self, checked: bool):
        self.emp_fields_box.setVisible(checked)

    def _toggle_spouse_fields(self):
        self.spouse_fields_box.setVisible(not self.rb_not_married.isChecked())

    def _auto_inflect_debtor(self):
        fio = self.edit_fio.text().strip()
        if not fio:
            return
        if not self.edit_fio_gen.text().strip():
            self.edit_fio_gen.setText(inflect_fio(fio, "gent") or fio)
        if not self.edit_fio_instr.text().strip():
            self.edit_fio_instr.setText(inflect_fio(fio, "ablt") or fio)

    def _auto_inflect_spouse(self):
        fio = self.edit_sp_fio.text().strip()
        if not fio:
            return
        if not self.edit_sp_fio_gen.text().strip():
            self.edit_sp_fio_gen.setText(inflect_fio(fio, "gent") or fio)
        if not self.edit_sp_fio_instr.text().strip():
            self.edit_sp_fio_instr.setText(inflect_fio(fio, "ablt") or fio)

    # -----------------------------------------------------------------
    # Загрузка и сбор данных
    # -----------------------------------------------------------------

    def load_debtor(self, debtor: Optional[Dict[str, Any]]):
        """Заполняет форму данными из записи БД."""
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()

        self._loading = True
        try:
            self._clear_creditors()
            if not debtor:
                self._debtor_id = None
                self._raw_extra = {}
                for w in self._all_line_edits():
                    w.setText("")
                self.chk_employed.setChecked(False)
                self.rb_not_married.setChecked(True)
                self.lbl_save_status.setText("Выберите должника в списке слева")
                return

            self._debtor_id = debtor.get("id")
            raw = dict(debtor.get("parsed_raw") or {})
            self._raw_extra = raw

            fio = debtor.get("full_name") or raw.get("debtor_fio") or ""
            case_no = debtor.get("case_number") or raw.get("case_number") or ""
            self._old_fio = fio
            self._old_case = case_no

            self.edit_case_number.setText(case_no)
            self.edit_court_name.setText(raw.get("court_name", ""))
            self.edit_decision_date.setText(raw.get("decision_date", ""))
            self.edit_petition_date.setText(raw.get("petition_date", ""))

            self.edit_fio.setText(fio)
            self.edit_fio_gen.setText(raw.get("debtor_fio_gen", ""))
            self.edit_fio_instr.setText(raw.get("debtor_fio_instr", ""))
            self.edit_birth_date.setText(raw.get("debtor_birth_date", ""))
            self.edit_birth_place.setText(raw.get("debtor_birth_place", ""))
            self.edit_inn.setText(debtor.get("inn") or raw.get("debtor_inn") or "")
            self.edit_snils.setText(debtor.get("snils") or raw.get("debtor_snils") or "")
            self.edit_address.setText(debtor.get("address") or raw.get("debtor_address") or "")

            self.edit_pass_series.setText(raw.get("debtor_passport_series", ""))
            self.edit_pass_number.setText(raw.get("debtor_passport_number", ""))
            self.edit_pass_date.setText(raw.get("debtor_passport_date", ""))
            self.edit_pass_code.setText(raw.get("debtor_passport_code", ""))
            self.edit_pass_issued_by.setText(raw.get("debtor_passport_issued_by", ""))

            emp_name = raw.get("employer_name", "")
            emp_inn = raw.get("employer_inn", "")
            emp_addr = raw.get("employer_address", "")
            is_emp = bool(raw.get("is_employed", False) or emp_name or emp_inn or emp_addr)
            self.chk_employed.setChecked(is_emp)
            self.edit_emp_name.setText(emp_name)
            self.edit_emp_inn.setText(emp_inn)
            self.edit_emp_addr.setText(emp_addr)

            sp_status = raw.get("spouse_status", "not_married")
            if sp_status == "married":
                self.rb_married.setChecked(True)
            elif sp_status == "divorced":
                self.rb_divorced.setChecked(True)
            else:
                self.rb_not_married.setChecked(True)
            self.edit_sp_fio.setText(raw.get("spouse_fio", ""))
            self.edit_sp_fio_gen.setText(raw.get("spouse_fio_gen", ""))
            self.edit_sp_fio_instr.setText(raw.get("spouse_fio_instr", ""))
            self.edit_sp_birth_date.setText(raw.get("spouse_birth_date", ""))
            self.edit_sp_marriage_date.setText(raw.get("marriage_date", ""))
            self.edit_sp_inn.setText(raw.get("spouse_inn", ""))
            self.edit_sp_snils.setText(raw.get("spouse_snils", ""))
            self.edit_sp_address.setText(raw.get("spouse_address", ""))

            for c in raw.get("creditors") or []:
                if isinstance(c, dict):
                    self._add_creditor_row(
                        name=c.get("name", ""),
                        inn=c.get("inn", ""),
                        ogrn=c.get("ogrn", ""),
                        address=c.get("address", ""),
                        trigger_save=False,
                    )

            self.lbl_save_status.setText("Все изменения сохранены")
        finally:
            self._loading = False

    def collect_data(self) -> Dict[str, Any]:
        """Собирает словарь raw_data для сохранения в БД, сохраняя служебные ключи (checklist, custom_*)."""
        data = dict(self._raw_extra)

        # Актуализируем чек-лист из БД, чтобы не затереть клики по шапке
        if self._debtor_id is not None:
            fresh = self.db_manager.get_debtor_by_id(self._debtor_id)
            if fresh and isinstance(fresh.get("parsed_raw"), dict):
                for keep_k in ("checklist", "case_status", "custom_efrsb_date", "custom_kommersant_date", "custom_inquiries_date"):
                    if keep_k in fresh["parsed_raw"]:
                        data[keep_k] = fresh["parsed_raw"][keep_k]

        sp_status = "not_married"
        if self.rb_married.isChecked():
            sp_status = "married"
        elif self.rb_divorced.isChecked():
            sp_status = "divorced"

        creditors = []
        for row in self._creditor_rows:
            c = row.get_data()
            if c["name"] or c["address"] or c["inn"] or c["ogrn"]:
                creditors.append(c)

        data.update({
            "case_number": self.edit_case_number.text().strip(),
            "court_name": self.edit_court_name.text().strip(),
            "decision_date": self.edit_decision_date.text().strip(),
            "petition_date": self.edit_petition_date.text().strip(),
            "debtor_fio": self.edit_fio.text().strip(),
            "debtor_fio_gen": self.edit_fio_gen.text().strip(),
            "debtor_fio_instr": self.edit_fio_instr.text().strip(),
            "debtor_birth_date": self.edit_birth_date.text().strip(),
            "debtor_birth_place": self.edit_birth_place.text().strip(),
            "debtor_inn": self.edit_inn.text().strip(),
            "debtor_snils": self.edit_snils.text().strip(),
            "debtor_address": self.edit_address.text().strip(),
            "debtor_passport_series": self.edit_pass_series.text().strip(),
            "debtor_passport_number": self.edit_pass_number.text().strip(),
            "debtor_passport_date": self.edit_pass_date.text().strip(),
            "debtor_passport_code": self.edit_pass_code.text().strip(),
            "debtor_passport_issued_by": self.edit_pass_issued_by.text().strip(),
            "is_employed": self.chk_employed.isChecked(),
            "employer_name": self.edit_emp_name.text().strip() if self.chk_employed.isChecked() else "",
            "employer_inn": self.edit_emp_inn.text().strip() if self.chk_employed.isChecked() else "",
            "employer_address": self.edit_emp_addr.text().strip() if self.chk_employed.isChecked() else "",
            "spouse_status": sp_status,
            "spouse_fio": self.edit_sp_fio.text().strip(),
            "spouse_fio_gen": self.edit_sp_fio_gen.text().strip(),
            "spouse_fio_instr": self.edit_sp_fio_instr.text().strip(),
            "spouse_birth_date": self.edit_sp_birth_date.text().strip(),
            "marriage_date": self.edit_sp_marriage_date.text().strip(),
            "spouse_inn": self.edit_sp_inn.text().strip(),
            "spouse_snils": self.edit_sp_snils.text().strip(),
            "spouse_address": self.edit_sp_address.text().strip(),
            "creditors": creditors,
        })
        return data

    def _schedule_autosave(self):
        if self._loading or self._debtor_id is None:
            return
        self.lbl_save_status.setText("Есть несохранённые изменения...")
        self._autosave_timer.start()

    def save_now(self):
        if self._loading or self._debtor_id is None:
            return
        if self._autosave_timer.isActive():
            self._autosave_timer.stop()

        data = self.collect_data()
        new_fio = data.get("debtor_fio", "")
        new_case = data.get("case_number", "")
        if not new_fio:
            self.lbl_save_status.setText("Укажите ФИО должника для сохранения")
            return

        # Переименование папки дела, если сменилось ФИО или номер дела
        if self._old_fio and (self._old_fio != new_fio or self._old_case != new_case):
            base_dir = self.settings.output_dir if self.settings else ""
            if base_dir:
                rename_debtor_dir_if_exists(base_dir, self._old_fio, self._old_case, new_fio, new_case)

        self.db_manager.save_debtor_full(data, debtor_id=self._debtor_id)
        self._old_fio = new_fio
        self._old_case = new_case
        self._raw_extra = data
        self.lbl_save_status.setText("Сохранено")
        updated = self.db_manager.get_debtor_by_id(self._debtor_id)
        if updated:
            self.debtor_saved.emit(self._debtor_id, updated)

    def _save_attachment(self, source, default_name: str) -> None:
        """Копирует прикреплённый файл (или байты из буфера) в подпапку «Прикрепленные файлы»."""
        base_dir = self.settings.resolve_output_dir() if self.settings else ""
        fio = self.edit_fio.text().strip()
        case_no = self.edit_case_number.text().strip()
        if base_dir and fio:
            save_attached_file(base_dir, fio, case_no, source, default_name=default_name)

    # -----------------------------------------------------------------
    # Кредиторы и БКИ
    # -----------------------------------------------------------------

    def _clear_creditors(self):
        for row in self._creditor_rows:
            self.creditors_container.removeWidget(row)
            row.deleteLater()
        self._creditor_rows.clear()
        self.lbl_no_creditors.setVisible(True)

    def _add_creditor_row(
        self,
        name: str = "",
        inn: str = "",
        ogrn: str = "",
        address: str = "",
        trigger_save: bool = True,
    ):
        row = CreditorRowWidget(name=name, inn=inn, ogrn=ogrn, address=address, parent=self)
        row.changed.connect(self._schedule_autosave)
        row.deleted.connect(self._remove_creditor_row)
        self._creditor_rows.append(row)
        self.creditors_container.addWidget(row)
        self.lbl_no_creditors.setVisible(False)
        if trigger_save:
            self._schedule_autosave()

    def _remove_creditor_row(self, row: CreditorRowWidget):
        if row in self._creditor_rows:
            self._creditor_rows.remove(row)
        self.creditors_container.removeWidget(row)
        row.deleteLater()
        self.lbl_no_creditors.setVisible(len(self._creditor_rows) == 0)
        self._schedule_autosave()

    def refresh_creditors_completer(self):
        for row in self._creditor_rows:
            row.refresh_completer()

    def _on_import_bki(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите кредитный отчёт (НБКИ / ОКБ)",
            "",
            "PDF-документы (*.pdf)",
        )
        if not path:
            return

        holder: Dict[str, Any] = {}
        self._bki_worker = run_with_progress(
            self,
            "Разбор кредитного отчёта (НБКИ / ОКБ)...",
            lambda _emit, _cancel: parse_bki_pdf(path),
            lambda res: holder.__setitem__("found", res),
            lambda err: holder.__setitem__("err", err),
            show_cancel=False,
        )

        if "err" in holder:
            QMessageBox.warning(self, "Ошибка разбора отчёта", f"Не удалось прочитать отчёт БКИ:\n{holder['err']}")
            return

        found = holder.get("found")

        if not found:
            QMessageBox.information(
                self, "Кредиторы не найдены",
                "В выбранном PDF-файле не удалось обнаружить организации-кредиторов."
            )
            return

        # Дедупликация относительно уже добавленных строк
        existing_inns = set()
        existing_names = set()
        for r in self._creditor_rows:
            d = r.get_data()
            inn_c = re.sub(r"\D", "", d["inn"])
            if inn_c:
                existing_inns.add(inn_c)
            if d["name"]:
                existing_names.add(d["name"].lower())

        added = 0
        for item in found:
            inn_c = re.sub(r"\D", "", item.get("inn", ""))
            nm_low = (item.get("name") or "").strip().lower()
            if (inn_c and inn_c in existing_inns) or (nm_low and nm_low in existing_names):
                continue
            self._add_creditor_row(
                name=item.get("name", ""),
                inn=item.get("inn", ""),
                ogrn=item.get("ogrn", ""),
                address=item.get("address", ""),
                trigger_save=False,
            )
            if inn_c:
                existing_inns.add(inn_c)
            if nm_low:
                existing_names.add(nm_low)
            added += 1

        if added:
            self.save_now()
        self._save_attachment(path, "Кредитный отчет БКИ.pdf")
        QMessageBox.information(
            self,
            "Импорт из БКИ завершён",
            f"Найдено организаций в отчёте: {len(found)}\nДобавлено новых кредиторов: {added}",
        )

    # -----------------------------------------------------------------
    # Перезаполнение из судебного акта и распознавание паспорта
    # -----------------------------------------------------------------

    def _on_refill_from_court(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите судебный акт (PDF / DOCX)",
            "",
            "Документы (*.pdf *.docx *.doc)",
        )
        if not path:
            return
        holder: Dict[str, Any] = {}
        mgr_fio = (getattr(self.settings, "manager_fio", "") or "").strip() if self.settings else ""
        self._court_worker = run_with_progress(
            self,
            "Анализ судебного акта...",
            lambda _emit, _cancel: parse_court_decision(path, manager_fio=mgr_fio),
            lambda res: holder.__setitem__("parsed", res),
            lambda err: holder.__setitem__("err", err),
            show_cancel=False,
        )

        if "err" in holder:
            QMessageBox.warning(self, "Ошибка", f"Не удалось разобрать судебный акт:\n{holder['err']}")
            return

        parsed = holder.get("parsed")

        if not parsed:
            QMessageBox.warning(self, "Нет данных", "Не удалось извлечь реквизиты из документа.")
            return

        self._loading = True
        try:
            field_map = [
                ("case_number", self.edit_case_number),
                ("court_name", self.edit_court_name),
                ("decision_date", self.edit_decision_date),
                ("petition_date", self.edit_petition_date),
                ("debtor_fio", self.edit_fio),
                ("debtor_fio_gen", self.edit_fio_gen),
                ("debtor_fio_instr", self.edit_fio_instr),
                ("debtor_birth_date", self.edit_birth_date),
                ("debtor_birth_place", self.edit_birth_place),
                ("debtor_inn", self.edit_inn),
                ("debtor_snils", self.edit_snils),
                ("debtor_address", self.edit_address),
            ]
            for key, widget in field_map:
                val = (parsed.get(key) or "").strip()
                if val:
                    widget.setText(val)
        finally:
            self._loading = False

        self.save_now()
        self._save_attachment(path, "Судебный акт.pdf")
        QMessageBox.information(self, "Готово", "Реквизиты из судебного акта обновлены и сохранены.")

    def _on_shortcut_paste(self):
        # Если в буфере есть картинка – предлагаем распознать паспорт
        cb = QApplication.clipboard()
        img = cb.image()
        if not img.isNull():
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            img.save(buf, "PNG")
            self._run_passport_ocr(bytes(buf.data()))

    def _on_recognize_passport(self):
        # Сначала проверяем буфер обмена – если там изображение, спрашиваем
        cb = QApplication.clipboard()
        img = cb.image()
        if not img.isNull():
            reply = QMessageBox.question(
                self,
                "Изображение в буфере обмена",
                "В буфере обмена найдено изображение. Распознать паспорт из буфера?\n"
                "(Нажмите «Нет», чтобы выбрать файл с диска.)",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            )
            if reply == QMessageBox.Cancel:
                return
            if reply == QMessageBox.Yes:
                buf = QBuffer()
                buf.open(QIODevice.WriteOnly)
                img.save(buf, "PNG")
                self._run_passport_ocr(bytes(buf.data()))
                return

        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите фото или скан паспорта",
            "",
            "Изображения и PDF (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.pdf)",
        )
        if path:
            self._run_passport_ocr(path)

    def _run_passport_ocr(self, source):
        holder: Dict[str, Any] = {}
        self._ocr_worker = run_with_progress(
            self,
            "Распознавание паспорта (OCR)...",
            lambda _emit, _cancel: parse_passport_image(source),
            lambda res: holder.__setitem__("res", res),
            lambda err: holder.__setitem__("err", err),
            show_cancel=False,
        )

        if "err" in holder:
            QMessageBox.warning(self, "Ошибка OCR", f"Не удалось распознать паспорт:\n{holder['err']}")
            return

        res = holder.get("res") or {}

        filled = 0
        self._loading = True
        try:
            mapping = [
                ("passport_series", self.edit_pass_series, True),
                ("passport_number", self.edit_pass_number, True),
                ("passport_code", self.edit_pass_code, True),
                ("passport_date", self.edit_pass_date, True),
                ("passport_issued_by", self.edit_pass_issued_by, True),
                ("debtor_fio", self.edit_fio, False),
                ("debtor_birth_date", self.edit_birth_date, False),
                ("debtor_birth_place", self.edit_birth_place, False),
            ]
            for key, widget, overwrite in mapping:
                val = (res.get(key) or "").strip()
                if val and (overwrite or not widget.text().strip()):
                    widget.setText(val)
                    filled += 1
        finally:
            self._loading = False

        if filled:
            self._auto_inflect_debtor()
            self.save_now()
            self._save_attachment(source, "Паспорт (из буфера).png")
            QMessageBox.information(self, "Паспорт распознан", f"Заполнено полей: {filled}. Проверьте данные.")
        else:
            QMessageBox.warning(
                self, "Ничего не распознано",
                "Не удалось извлечь паспортные данные. Попробуйте более чёткое изображение."
            )

    def _on_recognize_marriage_cert(self):
        cb = QApplication.clipboard()
        img = cb.image()
        if not img.isNull():
            reply = QMessageBox.question(
                self,
                "Изображение в буфере обмена",
                "В буфере обмена найдено изображение. Распознать свидетельство о браке из буфера?\n"
                "(Нажмите «Нет», чтобы выбрать файл с диска.)",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            )
            if reply == QMessageBox.Cancel:
                return
            if reply == QMessageBox.Yes:
                buf = QBuffer()
                buf.open(QIODevice.WriteOnly)
                img.save(buf, "PNG")
                self._run_marriage_cert_ocr(bytes(buf.data()))
                return

        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите свидетельство о заключении / расторжении брака",
            "",
            "Изображения и PDF (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.pdf)",
        )
        if path:
            self._run_marriage_cert_ocr(path)

    def _run_marriage_cert_ocr(self, source):
        debtor_fio = self.edit_fio.text().strip()
        holder: Dict[str, Any] = {}
        self._marriage_worker = run_with_progress(
            self,
            "Распознавание свидетельства о браке (OCR)...",
            lambda _emit, _cancel: parse_marriage_cert_image(source, debtor_fio=debtor_fio),
            lambda res: holder.__setitem__("res", res),
            lambda err: holder.__setitem__("err", err),
            show_cancel=False,
        )

        if "err" in holder:
            QMessageBox.warning(
                self, "Ошибка OCR",
                f"Не удалось распознать свидетельство о браке:\n{holder['err']}"
            )
            return

        res = holder.get("res") or {}
        husband = res.get("_husband") or {}
        wife = res.get("_wife") or {}
        matched_role = res.get("_matched_debtor_role") or ""

        # Если ФИО должника ещё не заполнено или не совпало ни с кем, уточняем у пользователя
        if not matched_role and husband.get("fio") and wife.get("fio"):
            box = QMessageBox(self)
            box.setWindowTitle("Выбор супруга")
            box.setIcon(QMessageBox.Question)
            box.setText(
                "Не удалось автоматически сопоставить ФИО должника со свидетельством.\n"
                "Выберите, кого из супругов подставить в блок «СП и супруг»:"
            )
            btn_h = box.addButton(f"Муж: {husband['fio']}", QMessageBox.ActionRole)
            btn_w = box.addButton(f"Жена: {wife['fio']}", QMessageBox.ActionRole)
            btn_cancel = box.addButton("Отмена", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked == btn_cancel:
                return
            chosen = husband if clicked == btn_h else wife
            fio = (chosen.get("fio") or "").strip()
            res["spouse_fio"] = fio
            res["spouse_fio_gen"] = (inflect_fio(fio, "gent") or fio) if fio else ""
            res["spouse_fio_instr"] = (inflect_fio(fio, "ablt") or fio) if fio else ""
            res["spouse_birth_date"] = chosen.get("birth_date", "")
            res["spouse_birth_place"] = chosen.get("birth_place", "")

        filled = 0
        self._loading = True
        try:
            sp_status = res.get("spouse_status") or "married"
            if sp_status == "divorced":
                self.rb_divorced.setChecked(True)
            else:
                self.rb_married.setChecked(True)
            self._toggle_spouse_fields()

            mapping = [
                ("spouse_fio", self.edit_sp_fio),
                ("spouse_fio_gen", self.edit_sp_fio_gen),
                ("spouse_fio_instr", self.edit_sp_fio_instr),
                ("spouse_birth_date", self.edit_sp_birth_date),
                ("marriage_date", self.edit_sp_marriage_date),
            ]
            for key, widget in mapping:
                val = (res.get(key) or "").strip()
                if val:
                    widget.setText(val)
                    filled += 1

            sp_birth_place = (res.get("spouse_birth_place") or "").strip()
            if sp_birth_place:
                self._raw_extra["spouse_birth_place"] = sp_birth_place
        finally:
            self._loading = False

        if filled:
            self._auto_inflect_spouse()
            self.save_now()
            self._save_attachment(source, "Свидетельство о браке (из буфера).png")
            QMessageBox.information(
                self, "Свидетельство распознано",
                f"Заполнено полей супруга: {filled}. Проверьте данные."
            )
        else:
            QMessageBox.warning(
                self, "Ничего не распознано",
                "Не удалось извлечь данные из свидетельства. Попробуйте более чёткое изображение."
            )
