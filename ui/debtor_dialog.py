import os
import json
import re
from datetime import datetime
from functools import partial
from PySide6.QtCore import Qt, Signal, QThread, QEvent, QBuffer, QIODevice
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QApplication, QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QCheckBox, QRadioButton, QButtonGroup, QScrollArea,
    QFrame, QMessageBox, QCompleter, QFileDialog
)
from ui.inquiry_panel import HintLineEdit, CreditorRowWidget, _CompleterPopupFilter
from ui.themes import repolish
from core.court_parser import inflect_fio, to_nomn_fio


#: Расширения, которые принимает распознавание паспорта (перетаскивание/диалог).
_PASSPORT_FILE_FILTER = (
    "Изображения и PDF (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff *.pdf);;"
    "Все файлы (*.*)"
)
_PASSPORT_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".pdf",
)

#: Живые фоновые задачи OCR. Держим ссылку, иначе Python соберёт QThread,
#: пока он ещё работает, и приложение упадёт с «QThread: Destroyed while
#: thread is still running».
_PASSPORT_WORKERS: set = set()


class _PassportOcrWorker(QThread):
    """Фоновое распознавание паспорта: интерфейс не должен подвисать."""

    parsed = Signal(dict)
    failed = Signal(str)

    def __init__(self, source, parent=None):
        super().__init__(parent)
        self._source = source

    def run(self):  # noqa: D102 – Qt-хук
        try:
            from core.passport_parser import parse_passport_image

            data = parse_passport_image(self._source)
        except Exception as exc:  # noqa: BLE001 – пользователю нужен текст, не трейсбек
            self.failed.emit(str(exc))
        else:
            self.parsed.emit(data)


class DebtorEditDialog(QDialog):
    """
    Модальное окно добавления или редактирования полной карточки должника.
    Содержит все поля реквизитов дела, суда, должника, работодателя, кредиторов и супруга.
    """
    debtor_saved = Signal(dict)

    #: Надпись на кнопке распознавания паспорта (меняется на время работы).
    _PASSPORT_BUTTON_TEXT = "Заполнить паспорт по фото / скриншоту"

    def __init__(self, debtor_data: dict = None, debtor_id: int = None, parent=None):
        super().__init__(parent)
        self.debtor_id = debtor_id
        self.initial_data = debtor_data or {}
        self.creditor_rows: list[CreditorRowWidget] = []
        self._invalid_watchers: set[QWidget] = set()
        self._passport_worker = None

        title = "Редактирование карточки должника" if debtor_id else "Добавление должника в картотеку"
        self.setWindowTitle(title)
        self.resize(780, 680)
        self.setMinimumSize(650, 500)

        # Перетаскивание фото паспорта прямо в окно и Ctrl+V со скриншотом.
        self.setAcceptDrops(True)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

        self._init_ui()
        if self.initial_data:
            self.load_data(self.initial_data)

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(18, 16, 18, 16)
        main_layout.setSpacing(12)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setObjectName("formScrollArea")

        form_widget = QWidget()
        form_layout = QVBoxLayout(form_widget)
        form_layout.setContentsMargins(12, 8, 12, 8)
        form_layout.setSpacing(8)

        # Section 1: Суд и дело
        form_layout.addWidget(self._make_section_header("Дело и суд"))
        row_court = QHBoxLayout()
        self.edit_case_no = self._make_input("Номер дела *", "Номер арбитражного дела (например, А45-36757/2026)")
        self.edit_dec_date = self._make_input("Дата решения суда *", "Дата судебного акта / решения (ДД.ММ.ГГГГ)")
        self.edit_dec_date.setInputMask("99.99.9999;_")
        row_court.addWidget(self.edit_case_no, stretch=3)
        row_court.addWidget(self.edit_dec_date, stretch=2)
        form_layout.addLayout(row_court)

        self.edit_court_name = self._make_input("Наименование арбитражного суда *", "Наименование арбитражного суда")
        form_layout.addWidget(self.edit_court_name)

        self.edit_petition_date = self._make_input("Дата принятия заявления", "Дата принятия заявления к производству (ДД.ММ.ГГГГ)")
        self.edit_petition_date.setInputMask("99.99.9999;_")
        form_layout.addWidget(self.edit_petition_date)

        # Section 2: Должник
        form_layout.addSpacing(4)
        form_layout.addWidget(self._make_section_header("Данные должника"))

        row_debtor_fio = QHBoxLayout()
        self.edit_debtor_fio = self._make_input("ФИО должника *", "Фамилия Имя Отчество должника")
        self.edit_debtor_fio.textChanged.connect(self._on_debtor_name_changed)
        self.edit_debtor_fio_gen = self._make_input("ФИО должника в родительном падеже *", "ФИО в родительном падеже (кого?)")
        row_debtor_fio.addWidget(self.edit_debtor_fio)
        row_debtor_fio.addWidget(self.edit_debtor_fio_gen)
        form_layout.addLayout(row_debtor_fio)

        row_debtor_b = QHBoxLayout()
        self.edit_debtor_birth = self._make_input("Дата рождения *", "Дата рождения должника (ДД.ММ.ГГГГ)")
        self.edit_debtor_birth.setInputMask("99.99.9999;_")
        self.edit_debtor_place = self._make_input("Место рождения *", "Место рождения должника")
        row_debtor_b.addWidget(self.edit_debtor_birth)
        row_debtor_b.addWidget(self.edit_debtor_place)
        form_layout.addLayout(row_debtor_b)

        row_debtor_ids = QHBoxLayout()
        self.edit_debtor_snils = self._make_input("СНИЛС *", "СНИЛС должника (000-000-000 00)")
        self.edit_debtor_snils.setInputMask("999-999-999 99;_")
        self.edit_debtor_inn = self._make_input("ИНН *", "ИНН должника (12 цифр)")
        self.edit_debtor_inn.setInputMask("999999999999;_")
        row_debtor_ids.addWidget(self.edit_debtor_snils)
        row_debtor_ids.addWidget(self.edit_debtor_inn)
        form_layout.addLayout(row_debtor_ids)

        self.edit_debtor_addr = self._make_input("Адрес регистрации по месту жительства *", "Адрес регистрации должника")
        form_layout.addWidget(self.edit_debtor_addr)

        # Section: Паспортные данные (с распознаванием по фото)
        form_layout.addSpacing(16)
        pass_hdr = QHBoxLayout()
        pass_hdr.setSpacing(8)
        pass_hdr.addWidget(self._make_section_header("Паспортные данные"), alignment=Qt.AlignVCenter)

        self.btn_passport_ocr = QPushButton(self._PASSPORT_BUTTON_TEXT, self)
        self.btn_passport_ocr.setObjectName("compactButton")
        self.btn_passport_ocr.setCursor(Qt.PointingHandCursor)
        self.btn_passport_ocr.setToolTip(
            "Распознать паспорт: выбрать файл, перетащить фото в окно "
            "или вставить скриншот по Ctrl+V"
        )
        self.btn_passport_ocr.clicked.connect(self._choose_passport_file)
        pass_hdr.addWidget(self.btn_passport_ocr, alignment=Qt.AlignVCenter)

        self.lbl_passport_status = QLabel("", self)
        self.lbl_passport_status.setObjectName("statusLabel")
        self.lbl_passport_status.setProperty("state", "info")
        self.lbl_passport_status.setWordWrap(True)
        pass_hdr.addWidget(self.lbl_passport_status, stretch=1, alignment=Qt.AlignVCenter)
        form_layout.addLayout(pass_hdr)


        row_pass1 = QHBoxLayout()
        self.edit_pass_series = self._make_input("Паспорт серия", "Серия паспорта должника (4 цифры)")
        self.edit_pass_series.setInputMask("9999;_")
        self.edit_pass_num = self._make_input("Паспорт номер", "Номер паспорта должника (6 цифр)")
        self.edit_pass_num.setInputMask("999999;_")
        self.edit_pass_date = self._make_input("Дата выдачи", "Дата выдачи паспорта должника (ДД.ММ.ГГГГ)")
        self.edit_pass_date.setInputMask("99.99.9999;_")
        self.edit_pass_code = self._make_input("Код подразделения", "Код подразделения органа (000-000)")
        self.edit_pass_code.setInputMask("999-999;_")
        row_pass1.addWidget(self.edit_pass_series)
        row_pass1.addWidget(self.edit_pass_num)
        row_pass1.addWidget(self.edit_pass_date)
        row_pass1.addWidget(self.edit_pass_code)
        form_layout.addLayout(row_pass1)

        self.edit_pass_issued_by = self._make_input("Кем выдан паспорт", "Кем выдан паспорт должника")
        form_layout.addWidget(self.edit_pass_issued_by)

        # Section: Место работы должника
        form_layout.addSpacing(4)
        emp_hdr = QHBoxLayout()
        emp_hdr.addWidget(self._make_section_header("Место работы должника"))
        self.cb_employed = QCheckBox("Должник трудоустроен", self)
        self.cb_employed.setChecked(False)
        self.cb_employed.toggled.connect(self._on_employed_toggled)
        emp_hdr.addSpacing(10)
        emp_hdr.addWidget(self.cb_employed)
        emp_hdr.addStretch()
        form_layout.addLayout(emp_hdr)

        self.employer_container = QWidget()
        emp_cont_layout = QVBoxLayout(self.employer_container)
        emp_cont_layout.setContentsMargins(0, 2, 0, 0)
        emp_cont_layout.setSpacing(6)

        row_emp = QHBoxLayout()
        self.edit_emp_name = self._make_input("Наименование работодателя *", "Наименование работодателя (ООО, ПАО, ИП)")
        self.edit_emp_inn = self._make_input("ИНН работодателя", "ИНН работодателя")
        self.edit_emp_inn.setFixedWidth(130)
        row_emp.addWidget(self.edit_emp_name, stretch=3)
        row_emp.addWidget(self.edit_emp_inn, stretch=1)
        emp_cont_layout.addLayout(row_emp)

        self.edit_emp_addr = self._make_input("Адрес работодателя", "Адрес местонахождения работодателя")
        emp_cont_layout.addWidget(self.edit_emp_addr)
        form_layout.addWidget(self.employer_container)
        self.employer_container.setEnabled(False)

        # Section: Кредиторы
        form_layout.addSpacing(4)
        cred_hdr = QHBoxLayout()
        cred_hdr.addWidget(self._make_section_header("Кредиторы (банки, МФО, инспекции)"))
        cred_hdr.addStretch()
        self.btn_add_creditor = QPushButton("+ Добавить кредитора", self)
        self.btn_add_creditor.setObjectName("addCreditorBtn")
        self.btn_add_creditor.setCursor(Qt.PointingHandCursor)
        self.btn_add_creditor.clicked.connect(lambda: self._add_creditor_row())
        cred_hdr.addWidget(self.btn_add_creditor)
        form_layout.addLayout(cred_hdr)

        self.creditors_layout = QVBoxLayout()
        self.creditors_layout.setContentsMargins(0, 0, 0, 0)
        self.creditors_layout.setSpacing(4)
        form_layout.addLayout(self.creditors_layout)

        # Section: Семейное положение
        form_layout.addSpacing(4)
        form_layout.addWidget(self._make_section_header("Семейное положение"))
        sp_status_layout = QHBoxLayout()
        sp_status_layout.setSpacing(14)
        self.rb_not_married = QRadioButton("Не состоит в браке")
        self.rb_married = QRadioButton("В браке")
        self.rb_divorced = QRadioButton("В разводе менее 3 лет")
        self.rb_not_married.setChecked(True)

        self.spouse_group = QButtonGroup(self)
        self.spouse_group.addButton(self.rb_not_married, 0)
        self.spouse_group.addButton(self.rb_married, 1)
        self.spouse_group.addButton(self.rb_divorced, 2)
        self.spouse_group.idClicked.connect(self._on_spouse_status_changed)

        sp_status_layout.addWidget(self.rb_not_married)
        sp_status_layout.addWidget(self.rb_married)
        sp_status_layout.addWidget(self.rb_divorced)
        sp_status_layout.addStretch()
        form_layout.addLayout(sp_status_layout)

        self.spouse_container = QWidget()
        spouse_cont_layout = QVBoxLayout(self.spouse_container)
        spouse_cont_layout.setContentsMargins(0, 4, 0, 0)
        spouse_cont_layout.setSpacing(6)

        row_sp_fio = QHBoxLayout()
        self.edit_spouse_fio = self._make_input("ФИО супруга *", "ФИО супруга")
        self.edit_spouse_fio.textChanged.connect(self._on_spouse_name_changed)
        self.edit_spouse_fio_instr = self._make_input("ФИО супруга в творительном падеже *", "ФИО супруга в творительном падеже")
        row_sp_fio.addWidget(self.edit_spouse_fio)
        row_sp_fio.addWidget(self.edit_spouse_fio_instr)
        spouse_cont_layout.addLayout(row_sp_fio)

        row_sp_b = QHBoxLayout()
        self.edit_spouse_birth = self._make_input("Дата рождения супруга", "Дата рождения супруга")
        self.edit_spouse_birth.setInputMask("99.99.9999;_")
        self.edit_spouse_place = self._make_input("Место рождения супруга", "Место рождения супруга")
        self.edit_marriage_date = self._make_input("Дата заключения или расторжения брака", "Дата регистрации брака")
        self.edit_marriage_date.setInputMask("99.99.9999;_")
        row_sp_b.addWidget(self.edit_spouse_birth)
        row_sp_b.addWidget(self.edit_spouse_place)
        row_sp_b.addWidget(self.edit_marriage_date)
        spouse_cont_layout.addLayout(row_sp_b)

        row_sp_ids = QHBoxLayout()
        self.edit_spouse_snils = self._make_input("СНИЛС супруга", "СНИЛС супруга")
        self.edit_spouse_snils.setInputMask("999-999-999 99;_")
        self.edit_spouse_inn = self._make_input("ИНН супруга", "ИНН супруга")
        self.edit_spouse_inn.setInputMask("999999999999;_")
        row_sp_ids.addWidget(self.edit_spouse_snils)
        row_sp_ids.addWidget(self.edit_spouse_inn)
        spouse_cont_layout.addLayout(row_sp_ids)

        self.edit_spouse_addr = self._make_input("Адрес регистрации супруга", "Адрес регистрации супруга")
        spouse_cont_layout.addWidget(self.edit_spouse_addr)
        form_layout.addWidget(self.spouse_container)
        self.spouse_container.setEnabled(False)

        self.scroll.setWidget(form_widget)
        main_layout.addWidget(self.scroll, stretch=1)

        # Bottom Buttons: Сохранить и Отмена
        btn_bar = QHBoxLayout()
        btn_bar.addStretch()

        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.clicked.connect(self.reject)
        btn_bar.addWidget(self.btn_cancel)

        self.btn_save = QPushButton("Сохранить в картотеку")
        self.btn_save.setObjectName("primaryButton")
        self.btn_save.clicked.connect(self._save_and_accept)
        btn_bar.addWidget(self.btn_save)

        main_layout.addLayout(btn_bar)

    def _make_section_header(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("formSectionHeader")
        return lbl

    def _make_input(self, placeholder: str, tooltip: str = "") -> HintLineEdit:
        line_edit = HintLineEdit(placeholder, tooltip or placeholder, self)
        if "адрес" in placeholder.lower():
            self._setup_address_completer(line_edit)
        return line_edit

    def _setup_address_completer(self, line_edit: QLineEdit):
        """Sets up address auto-completion with region and city prefixes from regions.json."""
        if not hasattr(self, "_cached_address_prefixes"):
            prefixes = []
            from core.database import get_regions_json_path
            json_path = get_regions_json_path()
            if os.path.exists(json_path):
                try:
                    with open(json_path, "r", encoding="utf-8") as f:
                        regions_data = json.load(f)
                    for reg_id, reg in regions_data.items():
                        for city in reg.get("cities", []):
                            pref = city.get("prefix", "").strip()
                            if pref and pref not in prefixes:
                                prefixes.append(pref)
                except Exception:
                    pass
            self._cached_address_prefixes = prefixes

        if self._cached_address_prefixes:
            completer = QCompleter(self._cached_address_prefixes, line_edit)
            completer.setCaseSensitivity(Qt.CaseInsensitive)
            completer.setFilterMode(Qt.MatchContains)
            completer.setMaxVisibleItems(8)
            popup = completer.popup()
            if popup:
                popup.setObjectName("completerPopup")
                popup_filter = _CompleterPopupFilter(line_edit, popup)
                popup.installEventFilter(popup_filter)
            line_edit.setCompleter(completer)

    def _on_debtor_name_changed(self, text: str):
        nomn = to_nomn_fio(text.strip())
        gent = inflect_fio(nomn, 'gent')
        cur = self.edit_debtor_fio_gen.text().strip()
        last_auto = getattr(self, "_last_auto_debtor_gen", "")
        if not cur or cur == last_auto:
            self.edit_debtor_fio_gen.setText(gent)
            self._last_auto_debtor_gen = gent

    def _on_spouse_name_changed(self, text: str):
        nomn = to_nomn_fio(text.strip())
        instr = inflect_fio(nomn, 'ablt')
        cur = self.edit_spouse_fio_instr.text().strip()
        last_auto = getattr(self, "_last_auto_spouse_instr", "")
        if not cur or cur == last_auto:
            self.edit_spouse_fio_instr.setText(instr)
            self._last_auto_spouse_instr = instr

    def _on_spouse_status_changed(self, btn_id: int):
        self.spouse_container.setEnabled(btn_id in (1, 2))
        if btn_id == 0:
            # «Не состоит в браке»: поля супруга больше не обязательны
            self._clear_invalid(self.edit_spouse_fio)
            self._clear_invalid(self.edit_spouse_fio_instr)

    def _on_employed_toggled(self, checked: bool):
        self.employer_container.setEnabled(checked)
        if not checked:
            # Должник не трудоустроен: работодатель больше не обязателен
            self._clear_invalid(self.edit_emp_name)

    def _add_creditor_row(self, name: str = "", address: str = "", inn: str = ""):
        if isinstance(name, bool):
            name = ""
        row = CreditorRowWidget(name=name, address=address, inn=inn, parent=self)
        row.deleted.connect(self._remove_creditor_row)
        self.creditor_rows.append(row)
        self.creditors_layout.addWidget(row)
        row.show()

    def _remove_creditor_row(self, row_widget: CreditorRowWidget):
        if row_widget in self.creditor_rows:
            self.creditor_rows.remove(row_widget)
            self.creditors_layout.removeWidget(row_widget)
            row_widget.deleteLater()

    def load_data(self, data: dict):
        def _s(key: str, fallback_key: str = "") -> str:
            val = data.get(key)
            if not val and fallback_key:
                val = data.get(fallback_key)
            return "" if val is None else str(val)

        self.edit_case_no.setText(_s("case_number"))
        self.edit_dec_date.setText(_s("decision_date"))
        self.edit_petition_date.setText(_s("petition_date"))
        self.edit_court_name.setText(_s("court_name"))

        debtor_fio = _s("debtor_fio", "full_name")
        self.edit_debtor_fio.setText(debtor_fio)
        debtor_fio_gen = _s("debtor_fio_gen")
        if debtor_fio_gen or not debtor_fio:
            self.edit_debtor_fio_gen.setText(debtor_fio_gen)
        self.edit_debtor_birth.setText(_s("debtor_birth_date"))
        self.edit_debtor_place.setText(_s("debtor_birth_place"))
        self.edit_debtor_addr.setText(_s("debtor_address", "address"))
        self.edit_debtor_snils.setText(_s("debtor_snils", "snils"))
        self.edit_debtor_inn.setText(_s("debtor_inn", "inn"))

        # Passport
        pass_s = _s("debtor_passport_series")
        pass_n = _s("debtor_passport_number")
        pass_raw = _s("passport_data")
        if not pass_s and not pass_n and pass_raw:
            parts = pass_raw.split(None, 1)
            if len(parts) == 2:
                pass_s, pass_n = parts[0], parts[1]
            else:
                pass_n = pass_raw
        self.edit_pass_series.setText(pass_s)
        self.edit_pass_num.setText(pass_n)
        self.edit_pass_issued_by.setText(_s("debtor_passport_issued_by"))
        self.edit_pass_date.setText(_s("debtor_passport_date"))
        self.edit_pass_code.setText(_s("debtor_passport_code"))

        # Employer
        emp_on = bool(data.get("employer_employed", False) or data.get("employer_name"))
        self.cb_employed.setChecked(emp_on)
        self.edit_emp_name.setText(_s("employer_name"))
        self.edit_emp_addr.setText(_s("employer_address"))
        self.edit_emp_inn.setText(_s("employer_inn"))

        # Creditors
        for r in list(self.creditor_rows):
            self._remove_creditor_row(r)
        for c in data.get("creditors") or []:
            self._add_creditor_row(
                name=str(c.get("name") or ""),
                address=str(c.get("address") or ""),
                inn=str(c.get("inn") or ""),
            )

        # Spouse
        sp_st = data.get("spouse_status") or "not_married"
        if sp_st == "married":
            self.rb_married.setChecked(True)
            self._on_spouse_status_changed(1)
        elif sp_st == "divorced":
            self.rb_divorced.setChecked(True)
            self._on_spouse_status_changed(2)
        else:
            self.rb_not_married.setChecked(True)
            self._on_spouse_status_changed(0)

        spouse_fio = _s("spouse_fio")
        self.edit_spouse_fio.setText(spouse_fio)
        spouse_fio_instr = _s("spouse_fio_instr")
        if spouse_fio_instr or not spouse_fio:
            self.edit_spouse_fio_instr.setText(spouse_fio_instr)
        self.edit_spouse_birth.setText(_s("spouse_birth_date"))
        self.edit_spouse_place.setText(_s("spouse_birth_place"))
        self.edit_spouse_addr.setText(_s("spouse_address"))
        self.edit_spouse_snils.setText(_s("spouse_snils"))
        self.edit_spouse_inn.setText(_s("spouse_inn"))
        self.edit_marriage_date.setText(_s("marriage_date"))

    def get_data_dict(self) -> dict:
        spouse_st = "not_married"
        if self.rb_married.isChecked():
            spouse_st = "married"
        elif self.rb_divorced.isChecked():
            spouse_st = "divorced"

        creditors_data = [
            row.get_data() for row in self.creditor_rows
            if row.get_data()["name"] or row.get_data()["address"]
        ]

        fio = self.edit_debtor_fio.text().strip()
        fio_gen = self.edit_debtor_fio_gen.text().strip() or fio

        return {
            "court_name": self.edit_court_name.text().strip(),
            "case_number": self.edit_case_no.text().strip(),
            "decision_date": self.edit_dec_date.text().strip(),
            "petition_date": self.edit_petition_date.text().strip(),
            "debtor_fio": fio,
            "full_name": fio,
            "debtor_fio_gen": fio_gen,
            "debtor_birth_date": self.edit_debtor_birth.text().strip(),
            "debtor_birth_place": self.edit_debtor_place.text().strip(),
            "debtor_address": self.edit_debtor_addr.text().strip(),
            "address": self.edit_debtor_addr.text().strip(),
            "debtor_snils": self.edit_debtor_snils.text().strip(),
            "snils": self.edit_debtor_snils.text().strip(),
            "debtor_inn": self.edit_debtor_inn.text().strip(),
            "inn": self.edit_debtor_inn.text().strip(),
            "debtor_passport_series": self.edit_pass_series.text().strip(),
            "debtor_passport_number": self.edit_pass_num.text().strip(),
            "debtor_passport_issued_by": self.edit_pass_issued_by.text().strip(),
            "debtor_passport_date": self.edit_pass_date.text().strip(),
            "debtor_passport_code": self.edit_pass_code.text().strip(),
            "employer_employed": self.cb_employed.isChecked(),
            "employer_name": self.edit_emp_name.text().strip() if self.cb_employed.isChecked() else "",
            "employer_address": self.edit_emp_addr.text().strip() if self.cb_employed.isChecked() else "",
            "employer_inn": self.edit_emp_inn.text().strip() if self.cb_employed.isChecked() else "",
            "creditors": creditors_data,
            "spouse_status": spouse_st,
            "spouse_fio": self.edit_spouse_fio.text().strip(),
            "spouse_fio_instr": self.edit_spouse_fio_instr.text().strip(),
            "spouse_birth_date": self.edit_spouse_birth.text().strip(),
            "spouse_birth_place": self.edit_spouse_place.text().strip(),
            "spouse_address": self.edit_spouse_addr.text().strip() or self.edit_debtor_addr.text().strip(),
            "spouse_snils": self.edit_spouse_snils.text().strip(),
            "spouse_inn": self.edit_spouse_inn.text().strip(),
            "marriage_date": self.edit_marriage_date.text().strip(),
        }

    # --------------------------------------------------------------- #
    # Распознавание паспорта по фото / скриншоту
    # --------------------------------------------------------------- #

    def _set_passport_status(self, text: str, state: str = "info"):
        """Статус рядом с кнопкой распознавания: info / busy / ok / warn / error."""
        self.lbl_passport_status.setText(text)
        self.lbl_passport_status.setProperty("state", state)
        repolish(self.lbl_passport_status)

    def _choose_passport_file(self):
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "Фото или скан паспорта",
            "",
            _PASSPORT_FILE_FILTER,
        )
        if path:
            self._start_passport_ocr(path)

    def _start_passport_ocr(self, source):
        """Запускает распознавание в фоне и блокирует кнопку до результата."""
        if self._passport_worker is not None:
            return

        worker = _PassportOcrWorker(source)
        worker.parsed.connect(self._apply_passport_data)
        worker.failed.connect(self._on_passport_failed)
        worker.finished.connect(self._on_passport_worker_finished)
        # Очищаем глобальный реестр и удаляем поток напрямую по сигналу worker.finished,
        # даже если диалог закрыли до завершения распознавания.
        worker.finished.connect(partial(_PASSPORT_WORKERS.discard, worker))
        worker.finished.connect(worker.deleteLater)
        _PASSPORT_WORKERS.add(worker)
        self._passport_worker = worker

        self.btn_passport_ocr.setEnabled(False)
        self.btn_passport_ocr.setText("Распознавание...")
        self._set_passport_status("Распознавание паспорта…", "busy")
        worker.start()

    def _on_passport_worker_finished(self):
        """Возвращает кнопку в исходное состояние после OCR."""
        worker = self.sender()
        if self._passport_worker is worker:
            self._passport_worker = None
            self.btn_passport_ocr.setEnabled(True)
            self.btn_passport_ocr.setText(self._PASSPORT_BUTTON_TEXT)

    def _apply_passport_data(self, data: dict):
        """Подставляет распознанные значения в поля карточки.

        Паспортные реквизиты заполняются всегда, когда распознаны. ФИО, дата
        и место рождения – только если поля пустые: их могло уже заполнить
        распознавание судебного акта, и затирать его нельзя.
        """
        data = data or {}

        passport_fields = (
            ("passport_series", self.edit_pass_series, "серия"),
            ("passport_number", self.edit_pass_num, "номер"),
            ("passport_date", self.edit_pass_date, "дата выдачи"),
            ("passport_code", self.edit_pass_code, "код подразделения"),
            ("passport_issued_by", self.edit_pass_issued_by, "кем выдан"),
        )
        filled = []
        for key, widget, label in passport_fields:
            value = str(data.get(key) or "").strip()
            if value:
                widget.setText(value)
                filled.append(label)

        extra_fields = (
            ("debtor_fio", self.edit_debtor_fio, "ФИО"),
            ("debtor_birth_date", self.edit_debtor_birth, "дата рождения"),
            ("debtor_birth_place", self.edit_debtor_place, "место рождения"),
        )
        added = []
        for key, widget, label in extra_fields:
            value = str(data.get(key) or "").strip()
            if value and not widget.text().strip():
                widget.setText(value)
                added.append(label)

        if filled:
            message = "Распознано: " + ", ".join(filled)
            if added:
                message += "; подставлено: " + ", ".join(added)
            self._set_passport_status(message + ".", "ok")
        elif added:
            self._set_passport_status(
                "Распознано и подставлено: " + ", ".join(added) + ".", "ok"
            )
        else:
            self._set_passport_status(
                "Текст на фото не распознан – попробуйте снимок крупнее и без бликов.",
                "warn",
            )

    def _on_passport_failed(self, message: str):
        self._set_passport_status(f"Не удалось распознать: {message}", "error")

    # --------------------------------------------------------------- #
    # Ctrl+V: скриншот паспорта из буфера обмена
    # --------------------------------------------------------------- #

    def eventFilter(self, obj, event):
        """Перехватывает Ctrl+V, пока открыт этот диалог.

        Перехват на уровне приложения, а не диалога: фокус обычно стоит в
        поле ввода, и QLineEdit «съедает» Ctrl+V раньше, чем его увидит окно.
        """
        if (
            event.type() == QEvent.KeyPress
            and self.isVisible()
            and self.isActiveWindow()
            and event.matches(QKeySequence.Paste)
            and self._paste_passport_from_clipboard()
        ):
            return True
        return super().eventFilter(obj, event)

    def _paste_passport_from_clipboard(self) -> bool:
        """Распознаёт картинку из буфера. ``False`` – обычная вставка текста."""
        if self._passport_worker is not None:
            return False

        clipboard = QApplication.clipboard()
        image = clipboard.image() if clipboard is not None else None
        if image is None or image.isNull():
            return False

        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        image.save(buffer, "PNG")
        payload = bytes(buffer.data())
        buffer.close()

        self._start_passport_ocr(payload)
        return True

    # --------------------------------------------------------------- #
    # Drag & Drop фото паспорта
    # --------------------------------------------------------------- #

    @staticmethod
    def _passport_path_from_mime(mime) -> str:
        if mime is None or not mime.hasUrls():
            return ""
        for url in mime.urls():
            if not url.isLocalFile():
                continue
            path = url.toLocalFile()
            if os.path.splitext(path)[1].lower() in _PASSPORT_EXTENSIONS:
                return path
        return ""

    def dragEnterEvent(self, event):
        if self._passport_path_from_mime(event.mimeData()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event):
        path = self._passport_path_from_mime(event.mimeData())
        if path:
            event.acceptProposedAction()
            self._start_passport_ocr(path)
        else:
            super().dropEvent(event)

    def done(self, result: int):
        """Снимаем глобальный фильтр событий при любом закрытии диалога."""
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        super().done(result)

    # --------------------------------------------------------------- #
    # Валидация обязательных полей
    # --------------------------------------------------------------- #

    def _required_fields(self) -> list:
        """Обязательные поля карточки: [(виджет, название, ожидаемое число цифр)].

        ``None`` вместо числа цифр означает, что достаточно непустой строки.
        Условно обязательные поля (работодатель, супруг) попадают в список
        только когда их раздел активен.
        """
        fields = [
            (self.edit_case_no, "Номер дела", None),
            (self.edit_dec_date, "Дата решения суда", 8),
            (self.edit_court_name, "Наименование арбитражного суда", None),
            (self.edit_debtor_fio, "ФИО должника", None),
            (self.edit_debtor_fio_gen, "ФИО должника в родительном падеже", None),
            (self.edit_debtor_birth, "Дата рождения", 8),
            (self.edit_debtor_place, "Место рождения", None),
            (self.edit_debtor_snils, "СНИЛС", 11),
            (self.edit_debtor_inn, "ИНН", 12),
            (self.edit_debtor_addr, "Адрес регистрации по месту жительства", None),
        ]
        if self.cb_employed.isChecked():
            fields.append((self.edit_emp_name, "Наименование работодателя", None))
        if self.rb_married.isChecked() or self.rb_divorced.isChecked():
            fields.append((self.edit_spouse_fio, "ФИО супруга", None))
            fields.append((self.edit_spouse_fio_instr, "ФИО супруга в творительном падеже", None))
        return fields

    def _mark_invalid(self, widget):
        """Подсвечивает поле как незаполненное и подключает сторож ввода.

        Сторож однократно (без дублирования сигналов) подключается к
        ``textChanged`` и снимает подсветку, как только пользователь
        начинает редактировать поле.
        """
        widget.setProperty("invalid", True)
        repolish(widget)
        if widget not in self._invalid_watchers:
            self._invalid_watchers.add(widget)
            widget.textChanged.connect(lambda *_: self._clear_invalid(widget))

    def _clear_invalid(self, widget):
        """Снимает подсветку ошибки с поля."""
        if widget.property("invalid"):
            widget.setProperty("invalid", False)
            repolish(widget)

    def _validate_required_fields(self) -> bool:
        """Проверяет карточку должника.

        Для сохранения черновика (например, до вынесения решения суда) достаточно
        заполнить «ФИО должника». Если же заполнены поля с форматом (даты, СНИЛС,
        ИНН), проверяется их корректность и полнота.
        """
        problems = []
        first_bad = None

        fio = self.edit_debtor_fio.text().strip()
        if not fio:
            problems.append("«ФИО должника» – обязательное поле")
            self._mark_invalid(self.edit_debtor_fio)
            first_bad = self.edit_debtor_fio

        optional_formatted = [
            (self.edit_dec_date, "Дата решения суда", 8, True),
            (self.edit_petition_date, "Дата принятия заявления", 8, True),
            (self.edit_debtor_birth, "Дата рождения", 8, True),
            (self.edit_debtor_snils, "СНИЛС", 11, False),
            (self.edit_debtor_inn, "ИНН", 12, False),
        ]
        for widget, title, digits_expected, is_date in optional_formatted:
            text = widget.text().strip()
            if not text:
                continue
            digits_entered = len(re.sub(r"\D", "", text))
            if digits_entered != digits_expected:
                problems.append(
                    f"«{title}» – заполнено не полностью: "
                    f"{digits_entered} из {digits_expected} цифр"
                )
            elif is_date:
                try:
                    datetime.strptime(text, "%d.%m.%Y")
                except ValueError:
                    problems.append(f"«{title}» – некорректная календарная дата ({text})")
                else:
                    continue
            else:
                continue
            self._mark_invalid(widget)
            if first_bad is None:
                first_bad = widget

        if first_bad is None:
            return True

        self.scroll.ensureWidgetVisible(first_bad)
        first_bad.setFocus()
        QMessageBox.warning(
            self,
            "Проверьте заполнение полей",
            "Невозможно сохранить карточку. Исправьте ошибки:\n\n"
            + "\n".join(f"• {item}" for item in problems),
        )
        return False

    def _save_and_accept(self):
        if not self._validate_required_fields():
            return  # есть незаполненные поля – диалог не закрываем
        data = self.get_data_dict()
        self.debtor_saved.emit(data)
        self.accept()
