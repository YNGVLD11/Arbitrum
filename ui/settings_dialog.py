import os
import re
import json
import shutil
import subprocess
import shiboken6
from PySide6.QtCore import Qt, QSettings, QStandardPaths, Signal, QTimer
from PySide6.QtGui import QPixmap, QPainter, QColor
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QLineEdit, QTextEdit, QFileDialog, QRadioButton, QButtonGroup,
    QGroupBox, QFrame, QStackedWidget, QListWidget,
    QScrollArea, QMessageBox, QWidget, QInputDialog
)
from ui.themes import (
    THEME_LIGHT, THEME_LIME, THEME_LAVENDER, THEME_SUNSET, THEME_DARK,
    get_app_icon, repolish
)
from ui.widgets.common import HintLineEdit
from core.bki_parser import load_creditors_db, save_creditors_db
from core.updater import (
    CURRENT_VERSION, CheckUpdateThread, DownloadUpdateThread, restart_and_replace
)
from core.database import DatabaseManager
from core.logging_setup import get_logger

logger = get_logger(__name__)


class _SignatureThumbLabel(QLabel):
    """Миниатюра факсимиле подписи в пунктирной рамке.

    При наведении мягко осветляется, при клике открывает изображение подписи.
    """
    clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("signatureThumb")
        self.setAlignment(Qt.AlignCenter)
        self.setFixedSize(164, 72)
        self._pixmap: QPixmap | None = None
        self._hovered = False
        self._has_signature = False
        self.setProperty("hasSignature", False)
        self.setText("Нет подписи")

    def set_signature_path(self, path: str | None) -> None:
        if path and os.path.exists(path):
            pix = QPixmap(path)
            if not pix.isNull():
                self._pixmap = pix
                self._has_signature = True
                self.setProperty("hasSignature", True)
                self.setText("")
                self.setCursor(Qt.PointingHandCursor)
                self.setToolTip("Нажмите, чтобы открыть изображение подписи")
                repolish(self)
                self.update()
                return
        self._pixmap = None
        self._has_signature = False
        self._hovered = False
        self.setProperty("hasSignature", False)
        self.setText("Нет подписи")
        self.setCursor(Qt.ArrowCursor)
        self.setToolTip("")
        repolish(self)
        self.update()

    def enterEvent(self, event):
        if self._has_signature:
            self._hovered = True
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._hovered:
            self._hovered = False
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self._has_signature:
            self.clicked.emit()
        super().mousePressEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._has_signature or self._pixmap is None:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        pad = 6
        avail_w = max(1, self.width() - pad * 2)
        avail_h = max(1, self.height() - pad * 2)
        scaled = self._pixmap.scaled(avail_w, avail_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        x = (self.width() - scaled.width()) // 2
        y = (self.height() - scaled.height()) // 2
        p.drawPixmap(x, y, scaled)
        if self._hovered:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(255, 255, 255, 95))
            p.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 5, 5)
        p.end()


def get_default_downloads_dir() -> str:
    path = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)
    if not path:
        path = os.path.join(os.path.expanduser("~"), "Downloads")
    return os.path.normpath(path)


def get_desktop_dir() -> str:
    path = QStandardPaths.writableLocation(QStandardPaths.DesktopLocation)
    if path and os.path.exists(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.expanduser("~"))


class AppSettings:
    """
    Manages persistent user preferences via QSettings.
    Унифицировано на ветку QSettings("ArbitrTools", "ArbitrReportBuilder")
    с мягкой миграцией ключей из старой ветки ("ArbitrReportBuilder", "Settings").
    """
    def __init__(self):
        self.settings = QSettings("ArbitrTools", "ArbitrReportBuilder")
        self._migrate_legacy_settings_if_needed()
        self._migrate_sro_fields()

    def _migrate_legacy_settings_if_needed(self):
        if self.settings.value("_migrated_from_legacy_v2", False, type=bool):
            return
        legacy = QSettings("ArbitrReportBuilder", "Settings")
        legacy_keys = legacy.allKeys()
        if legacy_keys:
            for key in legacy_keys:
                cur_val = self.settings.value(key, "")
                leg_val = legacy.value(key)
                if (not self.settings.contains(key) or str(cur_val or "").strip() == "") and leg_val not in (None, ""):
                    self.settings.setValue(key, leg_val)
        self.settings.setValue("_migrated_from_legacy_v2", True)
        self.settings.sync()

    @staticmethod
    def _parse_legacy_sro_requisites(raw_req: str) -> tuple[str, str, str]:
        """Разбирает историческую строку «ОГРН ..., ИНН ..., адрес» на 3 отдельных поля."""
        text = (raw_req or "").strip()
        if not text:
            return "", "", ""

        ogrn = ""
        inn = ""
        m_ogrn = re.search(r"ОГРН\s*[:№]?\s*(\d{13,15})", text, re.IGNORECASE)
        if m_ogrn:
            ogrn = m_ogrn.group(1)[:13]
            text = text[:m_ogrn.start()] + " " + text[m_ogrn.end():]

        m_inn = re.search(r"ИНН\s*[:№]?\s*(\d{10,12})", text, re.IGNORECASE)
        if m_inn:
            inn = m_inn.group(1)[:10]
            text = text[:m_inn.start()] + " " + text[m_inn.end():]

        addr = re.sub(r"^[\s,;.:-]+|[\s,;.:-]+$", "", text)
        addr = re.sub(r"\s*,\s*,+", ", ", addr)
        addr = re.sub(r"\s+", " ", addr).strip(" ,;:-")
        return ogrn, inn, addr

    def _migrate_sro_fields(self, *, legacy_settings: QSettings | None = None):
        """Однократно восстанавливает сведения о СРО после обновления со старых версий.

        1) Если отдельные поля ОГРН/ИНН/адрес СРО пусты, но в текущей ветке есть
           историческая строка ``manager_sro_requisites`` — разбирает и сохраняет их.
        2) Если какие-то поля СРО всё ещё пусты — добирает их из старой ветки
           ``("ArbitrReportBuilder", "Settings")`` (и при необходимости разбирает
           оттуда ``manager_sro_requisites``).
        """
        if self.settings.value("_migrated_sro_v21", False, type=bool):
            return

        changed = False
        sro_keys = (
            "manager_sro",
            "manager_sro_ogrn",
            "manager_sro_inn",
            "manager_sro_address",
            "manager_sro_requisites",
        )

        def _fill_from_requisites():
            nonlocal changed
            ogrn = str(self.settings.value("manager_sro_ogrn", "", type=str) or "").strip()
            inn = str(self.settings.value("manager_sro_inn", "", type=str) or "").strip()
            addr = str(self.settings.value("manager_sro_address", "", type=str) or "").strip()
            if ogrn and inn and addr:
                return
            legacy_req = str(self.settings.value("manager_sro_requisites", "", type=str) or "").strip()
            if not legacy_req:
                return
            p_ogrn, p_inn, p_addr = self._parse_legacy_sro_requisites(legacy_req)
            if not ogrn and p_ogrn:
                self.settings.setValue("manager_sro_ogrn", p_ogrn)
                changed = True
            if not inn and p_inn:
                self.settings.setValue("manager_sro_inn", p_inn)
                changed = True
            if not addr and p_addr:
                self.settings.setValue("manager_sro_address", p_addr)
                changed = True

        # 1. Сначала разбираем собственную строку manager_sro_requisites
        _fill_from_requisites()

        # 2. Если что-то осталось пустым — добираем из legacy-ветки
        missing_any = any(not str(self.settings.value(k, "", type=str) or "").strip() for k in sro_keys[:4])
        if missing_any:
            legacy = legacy_settings if legacy_settings is not None else QSettings("ArbitrReportBuilder", "Settings")
            for k in sro_keys:
                cur = str(self.settings.value(k, "", type=str) or "").strip()
                if not cur:
                    leg = str(legacy.value(k, "", type=str) or "").strip()
                    if leg:
                        self.settings.setValue(k, leg)
                        changed = True
            _fill_from_requisites()

        self.settings.setValue("_migrated_sro_v21", True)
        self.settings.sync()

    @property
    def output_dir(self) -> str:
        val = self.settings.value("output_dir", "")
        if not val or not os.path.exists(val):
            return get_default_downloads_dir()
        return os.path.normpath(val)

    @output_dir.setter
    def output_dir(self, val: str):
        self.settings.setValue("output_dir", val)

    def resolve_output_dir(self) -> str:
        """Каталог для сохранения документов, который точно существует.

        Возвращает ``""``, если создать каталог не удалось. Вызывающий код
        обязан показать ошибку – молча подменять папку на «Загрузки» нельзя,
        иначе пользователь ищет документ не там, куда его отправил.
        """
        configured = (self.settings.value("output_dir", "") or "").strip()
        target = os.path.normpath(configured) if configured else get_default_downloads_dir()
        try:
            os.makedirs(target, exist_ok=True)
            return target
        except OSError:
            logger.warning("Каталог сохранения недоступен: %s", target, exc_info=True)
            return ""

    @property
    def theme(self) -> str:
        return self.settings.value("theme", THEME_LIGHT)

    @theme.setter
    def theme(self, val: str):
        self.settings.setValue("theme", val)

    @property
    def layout_mode(self) -> str:
        """'2up' (default) or 'standard'"""
        return self.settings.value("layout_mode", "2up")

    @layout_mode.setter
    def layout_mode(self, val: str):
        self.settings.setValue("layout_mode", val)

    @property
    def output_format(self) -> str:
        """'pdf' (default) or 'docx'"""
        return self.settings.value("output_format", "pdf")

    @output_format.setter
    def output_format(self, val: str):
        self.settings.setValue("output_format", val)

    @property
    def new_sheet_for_landscape(self) -> bool:
        return self.settings.value("new_sheet_for_landscape", True, type=bool)

    @new_sheet_for_landscape.setter
    def new_sheet_for_landscape(self, val: bool):
        self.settings.setValue("new_sheet_for_landscape", val)

    @property
    def auto_open_file(self) -> bool:
        return self.settings.value("auto_open_file", False, type=bool)

    @auto_open_file.setter
    def auto_open_file(self, val: bool):
        self.settings.setValue("auto_open_file", val)

    # -------------------------------------------------------------------------
    # Реквизиты АУ по умолчанию
    # -------------------------------------------------------------------------
    @property
    def manager_fio(self) -> str:
        return str(self.settings.value("manager_fio", "", type=str) or "")

    @manager_fio.setter
    def manager_fio(self, val: str):
        self.settings.setValue("manager_fio", val)

    @property
    def manager_fio_gen(self) -> str:
        return str(self.settings.value("manager_fio_gen", "", type=str) or "")

    @manager_fio_gen.setter
    def manager_fio_gen(self, val: str):
        self.settings.setValue("manager_fio_gen", val)

    @property
    def manager_gender(self) -> str:
        """'male' или 'female'. Если ещё не задан явно — определяется по отчеству АУ."""
        saved = str(self.settings.value("manager_gender", "", type=str) or "").strip().lower()
        if saved in ("male", "female"):
            return saved
        parts = self.manager_fio.split()
        if len(parts) >= 3 and parts[2].lower().endswith(("вна", "чна", "шна", "ична", "инична")):
            return "female"
        return "male"

    @manager_gender.setter
    def manager_gender(self, val: str):
        norm = "female" if (val or "").strip().lower() == "female" else "male"
        self.settings.setValue("manager_gender", norm)

    @property
    def manager_phone(self) -> str:
        return str(self.settings.value("manager_phone", "", type=str) or "")

    @manager_phone.setter
    def manager_phone(self, val: str):
        self.settings.setValue("manager_phone", val)

    @property
    def manager_email(self) -> str:
        return str(self.settings.value("manager_email", "", type=str) or "")

    @manager_email.setter
    def manager_email(self, val: str):
        self.settings.setValue("manager_email", val)

    @property
    def manager_inn(self) -> str:
        return str(self.settings.value("manager_inn", "", type=str) or "")

    @manager_inn.setter
    def manager_inn(self, val: str):
        self.settings.setValue("manager_inn", val)

    @property
    def manager_snils(self) -> str:
        return str(self.settings.value("manager_snils", "", type=str) or "")

    @manager_snils.setter
    def manager_snils(self, val: str):
        self.settings.setValue("manager_snils", val)

    @property
    def manager_corr_address(self) -> str:
        return str(self.settings.value("manager_corr_address", "", type=str) or "")

    @manager_corr_address.setter
    def manager_corr_address(self, val: str):
        self.settings.setValue("manager_corr_address", val)

    @property
    def manager_sro(self) -> str:
        return str(self.settings.value("manager_sro", "", type=str) or "")

    @manager_sro.setter
    def manager_sro(self, val: str):
        self.settings.setValue("manager_sro", val)

    @property
    def manager_sro_ogrn(self) -> str:
        return str(self.settings.value("manager_sro_ogrn", "", type=str) or "")

    @manager_sro_ogrn.setter
    def manager_sro_ogrn(self, val: str):
        self.settings.setValue("manager_sro_ogrn", val)

    @property
    def manager_sro_inn(self) -> str:
        return str(self.settings.value("manager_sro_inn", "", type=str) or "")

    @manager_sro_inn.setter
    def manager_sro_inn(self, val: str):
        self.settings.setValue("manager_sro_inn", val)

    @property
    def manager_sro_address(self) -> str:
        return str(self.settings.value("manager_sro_address", "", type=str) or "")

    @manager_sro_address.setter
    def manager_sro_address(self, val: str):
        self.settings.setValue("manager_sro_address", val)

    @property
    def manager_sro_requisites(self) -> str:
        """Реквизиты СРО (ОГРН, ИНН, адрес) для публикаций.

        Обратная совместимость: если заполнено хотя бы одно из отдельных
        полей (``manager_sro_ogrn`` / ``manager_sro_inn`` /
        ``manager_sro_address``), строка собирается из них вида
        «ОГРН ..., ИНН ..., адрес» с пропуском пустых частей; иначе
        возвращается историческое значение ключа ``manager_sro_requisites``.
        """
        ogrn = self.manager_sro_ogrn.strip()
        inn = self.manager_sro_inn.strip()
        address = self.manager_sro_address.strip()
        if ogrn or inn or address:
            parts = []
            if ogrn:
                parts.append(f"ОГРН {ogrn}")
            if inn:
                parts.append(f"ИНН {inn}")
            if address:
                parts.append(address)
            return ", ".join(parts)
        return str(self.settings.value("manager_sro_requisites", "", type=str) or "")

    @manager_sro_requisites.setter
    def manager_sro_requisites(self, val: str):
        self.settings.setValue("manager_sro_requisites", val)

    @property
    def assistant_name(self) -> str:
        return str(self.settings.value("assistant_name", "", type=str) or "")

    @assistant_name.setter
    def assistant_name(self, val: str):
        self.settings.setValue("assistant_name", val)


class SettingsDialog(QDialog):
    """
    Модальное окно настроек со структурированным боковым меню (сайдбаром):
    1. Основные / Сборка отчёта
    2. Реквизиты АУ
    3. Регионы и ведомства
    """
    settings_saved = Signal()
    backup_restored = Signal()

    def __init__(self, parent=None, db_manager: DatabaseManager = None):
        super().__init__(parent)
        self.setWindowTitle("Настройки – Арбитрум")
        self.setWindowIcon(get_app_icon())
        self.setWindowModality(Qt.ApplicationModal)
        self.resize(920, 640)
        self.setMinimumSize(840, 560)

        self.setWindowFlags(Qt.Dialog | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
        self.app_settings = AppSettings()
        self.db_manager = db_manager or DatabaseManager()
        from core.database import get_regions_json_path
        self.regions_file_path = get_regions_json_path()
        self.regions_data = {}
        # Ссылки на фоновые потоки: QThread нельзя уничтожать работающим,
        # иначе Qt аварийно завершает процесс.
        self._threads: list = []
        # Пользователь открывал вкладку «Реквизиты АУ»? Влияет на то,
        # будет ли проверка обязательных полей запускаться при сохранении.
        self._manager_tab_visited = False
        self._pending_sig_path = None
        self._pending_sig_clear = False
        self._load_regions_from_file()
        self.creditors_data: list = [dict(c) for c in load_creditors_db()]
        self._filtered_creditor_indices: list = []
        self._current_creditor_idx: int | None = None

        self._init_ui()
        self._load_values()

    def _load_regions_from_file(self):
        if os.path.exists(self.regions_file_path):
            try:
                with open(self.regions_file_path, "r", encoding="utf-8") as f:
                    self.regions_data = json.load(f)
            except Exception:
                logger.warning("Не удалось прочитать %s", self.regions_file_path, exc_info=True)
                self.regions_data = {}

    def _save_regions_to_file(self):
        try:
            with open(self.regions_file_path, "w", encoding="utf-8") as f:
                json.dump(self.regions_data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            QMessageBox.warning(self, "Ошибка сохранения", f"Не удалось сохранить regions.json:\n{e}")

    def _init_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # Main horizontal area: Left Sidebar + Right Stacked Pages
        content_layout = QHBoxLayout()
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        # -------------------------------------------------------------
        # 1. Left Sidebar
        # -------------------------------------------------------------
        self.sidebar_frame = QFrame(self)
        self.sidebar_frame.setObjectName("settingsSidebar")
        self.sidebar_frame.setFixedWidth(200)

        sidebar_layout = QVBoxLayout(self.sidebar_frame)
        sidebar_layout.setContentsMargins(12, 16, 12, 16)
        sidebar_layout.setSpacing(6)

        title_lbl = QLabel("Настройки")
        title_lbl.setObjectName("headerTitle")
        sidebar_layout.addWidget(title_lbl)

        self.nav_btns = []
        tab_names = [
            ("Основные / Отчёт", 0),
            ("Реквизиты АУ", 1),
            ("Регионы и ведомства", 2),
            ("Справочник кредиторов", 3),
            ("Резервные копии", 4),
            ("Обновления", 5),
        ]
        for name, idx in tab_names:
            btn = QPushButton(name, self.sidebar_frame)
            btn.setObjectName("settingsNavButton")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda checked=False, i=idx: self._switch_tab(i))
            sidebar_layout.addWidget(btn)
            self.nav_btns.append(btn)

        sidebar_layout.addStretch()
        content_layout.addWidget(self.sidebar_frame)

        # -------------------------------------------------------------
        # 2. Right Stacked Pages
        # -------------------------------------------------------------
        self.pages_stack = QStackedWidget(self)
        self.pages_stack.setObjectName("settingsStack")

        # Page 0: General & Report
        self.pages_stack.addWidget(self._create_general_page())

        # Page 1: Manager Requisites
        self.pages_stack.addWidget(self._create_manager_page())

        # Page 2: Regions & Agencies
        self.pages_stack.addWidget(self._create_regions_page())

        # Page 3: Creditors Directory
        self.pages_stack.addWidget(self._create_creditors_page())

        # Page 4: Backup & Restore
        self.pages_stack.addWidget(self._create_backup_page())

        # Page 5: Updates
        self.pages_stack.addWidget(self._create_updates_page())

        content_layout.addWidget(self.pages_stack, stretch=1)
        root_layout.addLayout(content_layout, stretch=1)

        # -------------------------------------------------------------
        # 3. Bottom Button Bar (Сохранить / Отмена)
        # -------------------------------------------------------------
        bottom_bar = QFrame(self)
        bottom_bar.setObjectName("dialogBottomBar")
        bottom_layout = QHBoxLayout(bottom_bar)
        bottom_layout.setContentsMargins(18, 10, 18, 10)
        bottom_layout.setSpacing(10)

        bottom_layout.addStretch()

        cancel_btn = QPushButton("Отмена", bottom_bar)
        cancel_btn.setObjectName("secondaryButton")
        cancel_btn.setFixedHeight(34)
        cancel_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        bottom_layout.addWidget(cancel_btn)

        save_btn = QPushButton("Сохранить", bottom_bar)
        save_btn.setObjectName("primaryButton")
        save_btn.setFixedHeight(34)
        save_btn.setCursor(Qt.PointingHandCursor)
        save_btn.clicked.connect(self._save_values)
        bottom_layout.addWidget(save_btn)

        root_layout.addWidget(bottom_bar)

        self._switch_tab(0)

    def _switch_tab(self, index: int):
        self.pages_stack.setCurrentIndex(index)
        if index == 1:
            self._manager_tab_visited = True
        for i, btn in enumerate(self.nav_btns):
            btn.setProperty("active", i == index)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def showEvent(self, event):
        super().showEvent(event)

    # =========================================================================
    # Page 0: Основные / Сборка отчёта
    # =========================================================================
    def _create_general_page(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setObjectName("transparentScroll")

        page = QWidget()
        page.setObjectName("transparentPane")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        # Output Dir
        dir_group = QGroupBox("Общая папка для сохранения документов")
        dir_layout = QVBoxLayout(dir_group)
        dir_layout.setContentsMargins(14, 12, 14, 12)
        dir_layout.setSpacing(8)

        dir_input_layout = QHBoxLayout()
        dir_input_layout.setSpacing(8)
        self.dir_edit = QLineEdit()
        self.dir_edit.setFixedHeight(34)
        dir_input_layout.addWidget(self.dir_edit, stretch=1)

        self.browse_btn = QPushButton("Обзор...")
        self.browse_btn.setObjectName("secondaryButton")
        self.browse_btn.setFixedHeight(34)
        self.browse_btn.setCursor(Qt.PointingHandCursor)
        self.browse_btn.clicked.connect(self._browse_dir)
        dir_input_layout.addWidget(self.browse_btn)
        dir_layout.addLayout(dir_input_layout)
        layout.addWidget(dir_group)

        # Output Format
        fmt_group = QGroupBox("Формат выходного файла")
        fmt_layout = QHBoxLayout(fmt_group)
        fmt_layout.setContentsMargins(14, 10, 14, 10)
        fmt_layout.setSpacing(20)

        self.fmt_btn_group = QButtonGroup(self)
        self.pdf_radio = QRadioButton("Формат PDF")
        self.docx_radio = QRadioButton("Формат Word")
        self.fmt_btn_group.addButton(self.pdf_radio, 1)
        self.fmt_btn_group.addButton(self.docx_radio, 2)
        fmt_layout.addWidget(self.pdf_radio)
        fmt_layout.addWidget(self.docx_radio)
        fmt_layout.addStretch()
        self.pdf_radio.toggled.connect(self._on_format_changed)
        layout.addWidget(fmt_group)

        # Layout Mode
        self.mode_group = QGroupBox("Режим компоновки страниц")
        mode_layout = QVBoxLayout(self.mode_group)
        mode_layout.setContentsMargins(14, 10, 14, 10)
        mode_layout.setSpacing(6)

        self.mode_btn_group = QButtonGroup(self)
        self.standard_radio = QRadioButton("По одной странице на лист")
        self.twoup_radio = QRadioButton("По две страницы на листе A4")
        self.mode_btn_group.addButton(self.standard_radio, 1)
        self.mode_btn_group.addButton(self.twoup_radio, 2)
        mode_layout.addWidget(self.standard_radio)
        mode_layout.addWidget(self.twoup_radio)
        layout.addWidget(self.mode_group)

        # Themes (5 тем: Небо, Природа, Лаванда, Закат, Ночь + цветные миниатюры)
        theme_group = QGroupBox("Тема оформления")
        theme_lay = QVBoxLayout(theme_group)
        theme_lay.setContentsMargins(14, 10, 14, 10)
        theme_lay.setSpacing(10)

        self.theme_btn_group = QButtonGroup(self)
        self.light_radio = QRadioButton("Небо")
        self.lime_radio = QRadioButton("Природа")
        self.lavender_radio = QRadioButton("Лаванда")
        self.sunset_radio = QRadioButton("Закат")
        self.dark_radio = QRadioButton("Ночь")
        self.theme_btn_group.addButton(self.light_radio, 1)
        self.theme_btn_group.addButton(self.lime_radio, 2)
        self.theme_btn_group.addButton(self.lavender_radio, 3)
        self.theme_btn_group.addButton(self.sunset_radio, 4)
        self.theme_btn_group.addButton(self.dark_radio, 5)

        swatches_spec = [
            (self.light_radio, ("#EAF2FC", "#FFFFFF", "#2864E8")),
            (self.lime_radio, ("#EAF1E8", "#FFFFFF", "#27875C")),
            (self.lavender_radio, ("#F3EFFE", "#FFFFFF", "#7C3AED")),
            (self.sunset_radio, ("#F8EFE6", "#E8C9A9", "#C2654A")),
            (self.dark_radio, ("#111525", "#1D2338", "#7655E8")),
        ]
        for radio, colors in swatches_spec:
            row = QHBoxLayout()
            row.setSpacing(10)
            row.addWidget(radio)
            row.addStretch()
            for hex_c in colors:
                dot = QLabel()
                dot.setFixedSize(16, 16)
                dot.setStyleSheet(
                    f"background-color: {hex_c}; border: 1px solid #94A3B8; border-radius: 4px;"
                )
                row.addWidget(dot)
            theme_lay.addLayout(row)

        layout.addWidget(theme_group)

        layout.addStretch()
        scroll.setWidget(page)
        return scroll

    # =========================================================================
    # Page 1: Реквизиты АУ по умолчанию
    # =========================================================================
    def _make_field(self, label_text: str, placeholder: str = "", mask: str = ""):
        """Создаёт пару «подпись + HintLineEdit».

        Возвращает кортеж ``(контейнер, поле)``. Для полей с маской
        используется HintLineEdit: он ставит курсор в начало пустого поля
        по клику/фокусу и снимает маску, когда пустое поле теряет фокус.
        """
        container = QWidget()
        v = QVBoxLayout(container)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        lbl = QLabel(label_text)
        lbl.setObjectName("hintLabel")
        edit = HintLineEdit(placeholder)
        if mask:
            edit.setInputMask(mask)
        v.addWidget(lbl)
        v.addWidget(edit)
        return container, edit

    def _required_manager_fields(self):
        """Обязательные поля вкладки «Реквизиты АУ».

        Возвращает список кортежей ``(поле, человекочитаемое название,
        требуемое количество цифр)``, где 0 означает «проверять цифры не
        нужно» (обычное текстовое поле).
        """
        return [
            (self.edit_mgr_fio, "ФИО управляющего", 0),
            (self.edit_mgr_fio_gen, "ФИО в родительном падеже", 0),
            (self.edit_mgr_phone, "Телефон", 11),
            (self.edit_mgr_email, "Электронная почта", 0),
            (self.edit_mgr_inn, "ИНН управляющего", 12),
            (self.edit_mgr_snils, "СНИЛС", 11),
            (self.edit_mgr_addr, "Почтовый адрес для корреспонденции", 0),
            (self.edit_mgr_sro, "Наименование СРО", 0),
            (self.edit_mgr_sro_ogrn, "ОГРН СРО", 13),
            (self.edit_mgr_sro_inn, "ИНН СРО", 10),
            (self.edit_mgr_sro_addr, "Адрес СРО", 0),
        ]

    def _on_mgr_fio_finished(self):
        """Автоподстановка ФИО в родительном падеже и пола при вводе ФИО АУ."""
        fio = self.edit_mgr_fio.text().strip()
        if not fio:
            return
        if not self.edit_mgr_fio_gen.text().strip():
            try:
                from core.court_parser import inflect_fio
                self.edit_mgr_fio_gen.setText(inflect_fio(fio, "gent") or fio)
            except Exception:
                self.edit_mgr_fio_gen.setText(fio)
        if not getattr(self, "_mgr_gender_manual", False):
            parts = fio.split()
            is_fem = len(parts) >= 3 and parts[2].lower().endswith(("вна", "чна", "шна", "ична", "инична"))
            if is_fem:
                self.rb_mgr_female.setChecked(True)
            else:
                self.rb_mgr_male.setChecked(True)

    def _create_manager_page(self) -> QWidget:
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(0, 0, 0, 0)
        page_layout.setSpacing(0)

        # Скролл, чтобы 4 карточки комфортно помещались на любом экране
        scroll = QScrollArea()
        scroll.setObjectName("formScrollArea")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        self._manager_scroll = scroll

        content = QWidget()
        content.setObjectName("transparentPane")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        # -------------------------------------------------------------
        # Группа 1: Реквизиты арбитражного управляющего
        # -------------------------------------------------------------
        mgr_group = QGroupBox("Реквизиты арбитражного управляющего")
        form_layout = QVBoxLayout(mgr_group)
        form_layout.setContentsMargins(14, 12, 14, 12)
        form_layout.setSpacing(8)

        # Ряд 1: ФИО и ФИО в родительном падеже (симметрично 1:1)
        row1 = QHBoxLayout()
        row1.setSpacing(10)
        box_fio, self.edit_mgr_fio = self._make_field(
            "ФИО управляющего *", "Иванов Иван Иванович")
        self.edit_mgr_fio.editingFinished.connect(self._on_mgr_fio_finished)
        row1.addWidget(box_fio, stretch=1)

        box_fio_gen, self.edit_mgr_fio_gen = self._make_field(
            "ФИО в родительном падеже *", "Иванова Ивана Ивановича")
        row1.addWidget(box_fio_gen, stretch=1)
        form_layout.addLayout(row1)

        # Ряд 2: Телефон, Почта, ИНН, СНИЛС (симметрично 1:1:1:1)
        row2 = QHBoxLayout()
        row2.setSpacing(10)
        box_phone, self.edit_mgr_phone = self._make_field(
            "Телефон *", "+7 (999) 999-99-99", "+7 (999) 999-99-99;_")
        row2.addWidget(box_phone, stretch=1)

        box_email, self.edit_mgr_email = self._make_field(
            "Электронная почта *", "example@mail.ru")
        row2.addWidget(box_email, stretch=1)

        box_inn, self.edit_mgr_inn = self._make_field(
            "ИНН *", "12 цифр", "999999999999;_")
        row2.addWidget(box_inn, stretch=1)

        box_snils, self.edit_mgr_snils = self._make_field(
            "СНИЛС *", "123-456-789 00", "999-999-999 99;_")
        row2.addWidget(box_snils, stretch=1)
        form_layout.addLayout(row2)

        # Ряд 3: Адрес
        box_addr, self.edit_mgr_addr = self._make_field(
            "Почтовый адрес для корреспонденции *", "Индекс, город, улица, дом, офис")
        form_layout.addWidget(box_addr)

        # Ряд 4: Пол управляющего (для «передал / передала» в скрипте и «являющийся / являющаяся» в согласии)
        gender_row = QHBoxLayout()
        gender_row.setSpacing(14)
        lbl_gender = QLabel("Пол управляющего:")
        lbl_gender.setObjectName("hintLabel")
        gender_row.addWidget(lbl_gender)

        self.mgr_gender_group = QButtonGroup(self)
        self.rb_mgr_male = QRadioButton("Мужской")
        self.rb_mgr_female = QRadioButton("Женский")
        self.mgr_gender_group.addButton(self.rb_mgr_male)
        self.mgr_gender_group.addButton(self.rb_mgr_female)
        self._mgr_gender_manual = False
        self.rb_mgr_male.clicked.connect(lambda: setattr(self, "_mgr_gender_manual", True))
        self.rb_mgr_female.clicked.connect(lambda: setattr(self, "_mgr_gender_manual", True))
        gender_row.addWidget(self.rb_mgr_male)
        gender_row.addWidget(self.rb_mgr_female)

        lbl_gender_hint = QLabel("(используется в согласии АУ и скрипте-сообщении клиенту)")
        lbl_gender_hint.setObjectName("hintLabel")
        gender_row.addWidget(lbl_gender_hint)
        gender_row.addStretch()
        form_layout.addLayout(gender_row)

        layout.addWidget(mgr_group)

        # -------------------------------------------------------------
        # Группа 2: Сведения о СРО (4 обязательных)
        # -------------------------------------------------------------
        sro_group = QGroupBox("Сведения о СРО")
        sro_layout = QVBoxLayout(sro_group)
        sro_layout.setContentsMargins(14, 12, 14, 12)
        sro_layout.setSpacing(8)

        box_sro, self.edit_mgr_sro = self._make_field(
            "Наименование СРО *", "Ассоциация арбитражных управляющих «...»")
        sro_layout.addWidget(box_sro)

        row_sro = QHBoxLayout()
        box_sro_ogrn, self.edit_mgr_sro_ogrn = self._make_field(
            "ОГРН СРО *", "13 цифр", "9999999999999;_")
        row_sro.addWidget(box_sro_ogrn, stretch=1)

        box_sro_inn, self.edit_mgr_sro_inn = self._make_field(
            "ИНН СРО *", "10 цифр", "9999999999;_")
        row_sro.addWidget(box_sro_inn, stretch=1)
        sro_layout.addLayout(row_sro)

        box_sro_addr, self.edit_mgr_sro_addr = self._make_field(
            "Адрес СРО *", "Индекс, город, улица, дом, офис")
        sro_layout.addWidget(box_sro_addr)

        layout.addWidget(sro_group)

        # -------------------------------------------------------------
        # Группа 3: Помощник / секретарь (необязательно)
        # -------------------------------------------------------------
        asst_group = QGroupBox("Помощник / секретарь")
        asst_layout = QVBoxLayout(asst_group)
        asst_layout.setContentsMargins(14, 12, 14, 12)
        asst_layout.setSpacing(8)

        box_asst, self.edit_assistant_name = self._make_field(
            "Имя помощника / секретаря", "Имя помощника (необязательно)")
        asst_layout.addWidget(box_asst)

        layout.addWidget(asst_group)

        # -------------------------------------------------------------
        # Группа 4: Факсимиле подписи (необязательно)
        # -------------------------------------------------------------
        sig_group = QGroupBox("Факсимиле подписи (для автоматической вставки в документы)")
        sig_root_layout = QHBoxLayout(sig_group)
        sig_root_layout.setContentsMargins(14, 12, 14, 12)
        sig_root_layout.setSpacing(14)

        sig_left = QVBoxLayout()
        sig_left.setContentsMargins(0, 0, 0, 0)
        sig_left.setSpacing(8)

        self.lbl_sig_status = QLabel("Подпись не загружена")
        self.lbl_sig_status.setObjectName("statusLabel")
        self.lbl_sig_status.setWordWrap(True)
        sig_left.addWidget(self.lbl_sig_status)

        sig_btn_layout = QHBoxLayout()
        sig_btn_layout.setSpacing(8)

        self.btn_load_sig = QPushButton("Загрузить...")
        self.btn_load_sig.setObjectName("secondaryButton")
        self.btn_load_sig.setFixedHeight(34)
        self.btn_load_sig.setCursor(Qt.PointingHandCursor)
        self.btn_load_sig.clicked.connect(self._on_load_signature)
        sig_btn_layout.addWidget(self.btn_load_sig)

        self.btn_open_sig = QPushButton("Открыть...")
        self.btn_open_sig.setObjectName("secondaryButton")
        self.btn_open_sig.setFixedHeight(34)
        self.btn_open_sig.setCursor(Qt.PointingHandCursor)
        self.btn_open_sig.setToolTip("Показать файл подписи в Проводнике")
        self.btn_open_sig.clicked.connect(self._on_open_signature_in_explorer)
        sig_btn_layout.addWidget(self.btn_open_sig)

        self.btn_clear_sig = QPushButton("Удалить подпись")
        self.btn_clear_sig.setObjectName("secondaryButton")
        self.btn_clear_sig.setFixedHeight(34)
        self.btn_clear_sig.setCursor(Qt.PointingHandCursor)
        self.btn_clear_sig.clicked.connect(self._on_clear_signature)
        sig_btn_layout.addWidget(self.btn_clear_sig)
        sig_btn_layout.addStretch()

        sig_left.addLayout(sig_btn_layout)
        sig_root_layout.addLayout(sig_left, stretch=1)

        self.sig_thumb = _SignatureThumbLabel(sig_group)
        self.sig_thumb.clicked.connect(self._on_open_signature_image)
        sig_root_layout.addWidget(self.sig_thumb, 0, Qt.AlignVCenter)

        layout.addWidget(sig_group)

        self._refresh_signature_status()

        layout.addStretch()

        # Подсветка «invalid» снимается, как только пользователь правит поле
        for edit, _label, _digits in self._required_manager_fields():
            edit.textChanged.connect(lambda _text, w=edit: self._clear_invalid_mark(w))

        scroll.setWidget(content)
        page_layout.addWidget(scroll)
        return page

    # =========================================================================
    # Page 2: Регионы и ведомства
    # =========================================================================
    def _create_regions_page(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)

        # Левая колонка: Список регионов + кнопка добавления
        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(8)

        lbl_reg = QLabel("Регионы в справочнике")
        lbl_reg.setObjectName("formSectionHeader")
        left_col.addWidget(lbl_reg)

        self.regions_list = QListWidget()
        self.regions_list.setObjectName("regionsListWidget")
        self.regions_list.setFixedWidth(240)
        self.regions_list.currentRowChanged.connect(self._on_region_selected)
        left_col.addWidget(self.regions_list, stretch=1)

        btn_add_reg = QPushButton("Добавить регион")
        btn_add_reg.setObjectName("secondaryButton")
        btn_add_reg.setFixedHeight(34)
        btn_add_reg.setCursor(Qt.PointingHandCursor)
        btn_add_reg.clicked.connect(self._on_add_region)
        left_col.addWidget(btn_add_reg)

        layout.addLayout(left_col)

        # Правая колонка: Детали выбранного региона (Скроллируемая форма)
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.NoFrame)

        self.region_detail_widget = QWidget()
        self.region_form_layout = QVBoxLayout(self.region_detail_widget)
        # Отступ сверху 20px гарантирует свободное пространство над полями названия региона
        self.region_form_layout.setContentsMargins(8, 20, 16, 16)
        self.region_form_layout.setSpacing(14)

        # Название и склонение
        row_names = QHBoxLayout()
        row_names.setSpacing(12)

        v_reg_name = QVBoxLayout()
        v_reg_name.setSpacing(4)
        lbl_rname = QLabel("Название региона:")
        lbl_rname.setObjectName("fieldLabel")
        self.edit_reg_name = QLineEdit()
        self.edit_reg_name.setFixedHeight(34)
        v_reg_name.addWidget(lbl_rname)
        v_reg_name.addWidget(self.edit_reg_name)
        row_names.addLayout(v_reg_name, stretch=3)

        v_reg_adj = QVBoxLayout()
        v_reg_adj.setSpacing(4)
        lbl_radj = QLabel("В родительном падеже (кого? чего?):")
        lbl_radj.setObjectName("fieldLabel")
        self.edit_reg_adj = QLineEdit()
        self.edit_reg_adj.setFixedHeight(34)
        v_reg_adj.addWidget(lbl_radj)
        v_reg_adj.addWidget(self.edit_reg_adj)
        row_names.addLayout(v_reg_adj, stretch=2)
        self.region_form_layout.addLayout(row_names)

        # Ключевые слова
        v_kw = QVBoxLayout()
        v_kw.setSpacing(4)
        lbl_kw = QLabel("Ключевые слова для автоопределения (через запятую):")
        lbl_kw.setObjectName("fieldLabel")
        self.edit_reg_keywords = QLineEdit()
        self.edit_reg_keywords.setFixedHeight(34)
        v_kw.addWidget(lbl_kw)
        v_kw.addWidget(self.edit_reg_keywords)
        self.region_form_layout.addLayout(v_kw)

        # Города для подсказок
        v_cities = QVBoxLayout()
        v_cities.setSpacing(4)
        lbl_cit = QLabel("Города региона для подсказок (через запятую):")
        lbl_cit.setObjectName("fieldLabel")
        self.edit_reg_cities = QLineEdit()
        self.edit_reg_cities.setFixedHeight(34)
        v_cities.addWidget(lbl_cit)
        v_cities.addWidget(self.edit_reg_cities)
        self.region_form_layout.addLayout(v_cities)

        # Адреса ведомств региона
        lbl_ag = QLabel("Адреса ведомств региона (для запросов)")
        lbl_ag.setObjectName("formSectionHeader")
        self.region_form_layout.addWidget(lbl_ag)

        self.agency_fields = {}
        agency_labels = [
            ("sfr", "СФР (Социальный фонд):"),
            ("gibdd", "ГИБДД:"),
            ("zags", "Управление ЗАГС:"),
            ("ifns", "ИФНС (Налоговая):"),
            ("fssp", "ФССП (Судебные приставы):"),
            ("admin", "Администрация города / мэрия:"),
            ("bti", "БТИ / Центр кадастровой оценки:"),
            ("gims", "ГИМС МЧС:"),
            ("gostekhnadzor", "Гостехнадзор:"),
            ("rosgvardiya", "Росгвардия:"),
            ("rosreestr", "Росреестр:"),
            ("rosimushchestvo", "Росимущество:"),
            ("uvm", "УВМ (Управление по вопросам миграции):"),
        ]

        for code, label_text in agency_labels:
            v_ag = QVBoxLayout()
            v_ag.setSpacing(4)
            lbl = QLabel(label_text)
            lbl.setObjectName("fieldLabel")
            edit = QTextEdit()
            edit.setObjectName("agencyTextEdit")
            edit.setLineWrapMode(QTextEdit.WidgetWidth)
            edit.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            edit.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            v_ag.addWidget(lbl)
            v_ag.addWidget(edit)
            self.region_form_layout.addLayout(v_ag)
            self.agency_fields[code] = edit

        right_scroll.setWidget(self.region_detail_widget)
        layout.addWidget(right_scroll, stretch=1)

        self._populate_regions_list()
        return page

    def _populate_regions_list(self):
        self.regions_list.blockSignals(True)
        self.regions_list.clear()
        # Сортировка регионов в алфавитном порядке по отображаемому названию
        sorted_items = sorted(self.regions_data.items(), key=lambda x: x[1].get("name", x[0]).lower())
        self.region_keys = [k for k, _ in sorted_items]
        for k in self.region_keys:
            reg = self.regions_data[k]
            name = reg.get("name", k)
            self.regions_list.addItem(name)
        self.regions_list.blockSignals(False)
        if self.region_keys:
            self.regions_list.setCurrentRow(0)
            self._display_region(self.region_keys[0])

    def _on_region_selected(self, row: int):
        if 0 <= row < len(self.region_keys):
            self._save_current_displayed_region()
            reg_key = self.region_keys[row]
            self._display_region(reg_key)

    def _display_region(self, reg_key: str):
        reg = self.regions_data.get(reg_key, {})
        self.current_selected_reg_key = reg_key

        self.edit_reg_name.setText(reg.get("name", ""))
        self.edit_reg_adj.setText(reg.get("region_adj", ""))
        self.edit_reg_keywords.setText(", ".join(reg.get("keywords", [])))

        cities_names = [c.get("name", "") for c in reg.get("cities", []) if c.get("name")]
        self.edit_reg_cities.setText(", ".join(cities_names))

        agencies = reg.get("agencies", {})
        for code, edit in self.agency_fields.items():
            edit.setPlainText(agencies.get(code, ""))

    def _save_current_displayed_region(self):
        if not hasattr(self, "current_selected_reg_key") or not self.current_selected_reg_key:
            return
        reg_key = self.current_selected_reg_key
        if reg_key not in self.regions_data:
            self.regions_data[reg_key] = {}

        reg = self.regions_data[reg_key]
        reg["name"] = self.edit_reg_name.text().strip()
        reg["region_adj"] = self.edit_reg_adj.text().strip()

        kws = [k.strip() for k in self.edit_reg_keywords.text().split(",") if k.strip()]
        reg["keywords"] = kws

        cities_list = []
        raw_cities = [c.strip() for c in self.edit_reg_cities.text().split(",") if c.strip()]
        for cname in raw_cities:
            prefix = f"{reg['name']}, г. {cname}, "
            cities_list.append({"name": cname, "prefix": prefix})
        reg["cities"] = cities_list

        agencies = {}
        for code, edit in self.agency_fields.items():
            val = edit.toPlainText().strip()
            if val:
                agencies[code] = val
        reg["agencies"] = agencies

    def _on_add_region(self):
        name, ok = QInputDialog.getText(self, "Новый регион", "Введите название нового региона (например: Омская область):")
        if not ok or not name.strip():
            return
        self._save_current_displayed_region()
        name_clean = name.strip()
        # Generate unique ascii key
        idx = len(self.regions_data) + 1
        key = f"region_{idx}"
        while key in self.regions_data:
            idx += 1
            key = f"region_{idx}"
        self.regions_data[key] = {
            "name": name_clean,
            "region_adj": name_clean,
            "keywords": [name_clean.lower()],
            "cities": [{"name": name_clean, "prefix": f"{name_clean}, "}],
            "agencies": {}
        }
        self._populate_regions_list()
        # Select the newly added region (list is sorted alphabetically)
        if key in self.region_keys:
            self.regions_list.setCurrentRow(self.region_keys.index(key))

    # =========================================================================
    # Page 3: Справочник кредиторов (creditors_db.json)
    # =========================================================================
    def _create_creditors_page(self) -> QWidget:
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)

        # Левая колонка: поиск, список кредиторов, кнопки Добавить/Удалить
        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(8)

        lbl_cred = QLabel("Справочник кредиторов")
        lbl_cred.setObjectName("formSectionHeader")
        left_col.addWidget(lbl_cred)

        self.edit_cred_search = QLineEdit()
        self.edit_cred_search.setPlaceholderText("Поиск банка / МФО / ИНН...")
        self.edit_cred_search.setFixedHeight(32)
        self.edit_cred_search.textChanged.connect(self._populate_creditors_list)
        left_col.addWidget(self.edit_cred_search)

        self.creditors_list = QListWidget()
        self.creditors_list.setObjectName("regionsListWidget")
        self.creditors_list.setFixedWidth(260)
        self.creditors_list.currentRowChanged.connect(self._on_creditor_selected)
        left_col.addWidget(self.creditors_list, stretch=1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_add_cred = QPushButton("Добавить")
        btn_add_cred.setObjectName("secondaryButton")
        btn_add_cred.setFixedHeight(34)
        btn_add_cred.setCursor(Qt.PointingHandCursor)
        btn_add_cred.clicked.connect(self._on_add_creditor)
        btn_row.addWidget(btn_add_cred, stretch=1)

        btn_del_cred = QPushButton("Удалить")
        btn_del_cred.setObjectName("secondaryButton")
        btn_del_cred.setFixedHeight(34)
        btn_del_cred.setCursor(Qt.PointingHandCursor)
        btn_del_cred.clicked.connect(self._on_delete_creditor)
        btn_row.addWidget(btn_del_cred)
        left_col.addLayout(btn_row)

        layout.addLayout(left_col)

        # Правая колонка: реквизиты выбранного кредитора
        right_col = QVBoxLayout()
        right_col.setContentsMargins(8, 20, 16, 16)
        right_col.setSpacing(12)

        def _add_field(label_text: str, widget: QWidget):
            box = QVBoxLayout()
            box.setSpacing(4)
            lbl = QLabel(label_text)
            lbl.setObjectName("fieldLabel")
            box.addWidget(lbl)
            box.addWidget(widget)
            right_col.addLayout(box)

        self.edit_cred_name = QLineEdit()
        self.edit_cred_name.setFixedHeight(34)
        self.edit_cred_name.setPlaceholderText("Например: ПАО Сбербанк")
        _add_field("Полное наименование кредитора:", self.edit_cred_name)

        self.edit_cred_aliases = QLineEdit()
        self.edit_cred_aliases.setFixedHeight(34)
        self.edit_cred_aliases.setPlaceholderText("Через запятую: Сбербанк, Сбер")
        _add_field("Короткие названия / алиасы (для поиска и парсера БКИ):", self.edit_cred_aliases)

        row_ids = QHBoxLayout()
        row_ids.setSpacing(12)

        v_inn = QVBoxLayout()
        v_inn.setSpacing(4)
        lbl_inn = QLabel("ИНН:")
        lbl_inn.setObjectName("fieldLabel")
        self.edit_cred_inn = QLineEdit()
        self.edit_cred_inn.setFixedHeight(34)
        self.edit_cred_inn.setPlaceholderText("10 или 12 цифр")
        v_inn.addWidget(lbl_inn)
        v_inn.addWidget(self.edit_cred_inn)
        row_ids.addLayout(v_inn, stretch=1)

        v_ogrn = QVBoxLayout()
        v_ogrn.setSpacing(4)
        lbl_ogrn = QLabel("ОГРН:")
        lbl_ogrn.setObjectName("fieldLabel")
        self.edit_cred_ogrn = QLineEdit()
        self.edit_cred_ogrn.setFixedHeight(34)
        self.edit_cred_ogrn.setPlaceholderText("13 цифр")
        v_ogrn.addWidget(lbl_ogrn)
        v_ogrn.addWidget(self.edit_cred_ogrn)
        row_ids.addLayout(v_ogrn, stretch=1)
        right_col.addLayout(row_ids)

        self.edit_cred_addr = QTextEdit()
        self.edit_cred_addr.setObjectName("agencyTextEdit")
        self.edit_cred_addr.setFixedHeight(88)
        self.edit_cred_addr.setPlaceholderText("Почтовый / юридический адрес для направления уведомлений и запросов")
        _add_field("Почтовый / юридический адрес:", self.edit_cred_addr)

        hint_lbl = QLabel(
            "Справочник используется для автодополнения кредиторов в карточке должника "
            "и для автоматического подтягивания адресов при импорте кредитных отчётов (НБКИ / ОКБ)."
        )
        hint_lbl.setObjectName("hintLabel")
        hint_lbl.setWordWrap(True)
        right_col.addWidget(hint_lbl)
        right_col.addStretch()

        layout.addLayout(right_col, stretch=1)

        self._populate_creditors_list()
        return page

    def _populate_creditors_list(self, _filter_text: str = ""):
        self._save_current_displayed_creditor()
        query = (self.edit_cred_search.text() if hasattr(self, "edit_cred_search") else "").strip().lower()
        self.creditors_list.blockSignals(True)
        self.creditors_list.clear()
        self._filtered_creditor_indices = []

        for idx, item in enumerate(self.creditors_data):
            name = item.get("name", "")
            inn = item.get("inn", "")
            aliases = " ".join(item.get("aliases") or [])
            haystack = f"{name} {inn} {aliases}".lower()
            if query and query not in haystack:
                continue
            self._filtered_creditor_indices.append(idx)
            self.creditors_list.addItem(name or "(Без названия)")

        self.creditors_list.blockSignals(False)
        if self._filtered_creditor_indices:
            self.creditors_list.setCurrentRow(0)
            self._display_creditor(self._filtered_creditor_indices[0])
        else:
            self._current_creditor_idx = None
            self.edit_cred_name.clear()
            self.edit_cred_aliases.clear()
            self.edit_cred_inn.clear()
            self.edit_cred_ogrn.clear()
            self.edit_cred_addr.clear()

    def _on_creditor_selected(self, row: int):
        if 0 <= row < len(self._filtered_creditor_indices):
            self._save_current_displayed_creditor()
            self._display_creditor(self._filtered_creditor_indices[row])

    def _display_creditor(self, idx: int):
        if idx < 0 or idx >= len(self.creditors_data):
            return
        self._current_creditor_idx = idx
        item = self.creditors_data[idx]
        self.edit_cred_name.setText(item.get("name", ""))
        self.edit_cred_aliases.setText(", ".join(item.get("aliases") or []))
        self.edit_cred_inn.setText(item.get("inn", ""))
        self.edit_cred_ogrn.setText(item.get("ogrn", ""))
        self.edit_cred_addr.setPlainText(item.get("address", ""))

    def _save_current_displayed_creditor(self):
        idx = getattr(self, "_current_creditor_idx", None)
        if idx is None or idx < 0 or idx >= len(self.creditors_data):
            return
        name = self.edit_cred_name.text().strip()
        aliases = [a.strip() for a in self.edit_cred_aliases.text().split(",") if a.strip()]
        self.creditors_data[idx] = {
            "name": name,
            "aliases": aliases,
            "inn": self.edit_cred_inn.text().strip(),
            "ogrn": self.edit_cred_ogrn.text().strip(),
            "address": self.edit_cred_addr.toPlainText().strip(),
        }
        # Обновляем подпись в списке, если строка видна
        if idx in self._filtered_creditor_indices:
            row = self._filtered_creditor_indices.index(idx)
            it = self.creditors_list.item(row)
            if it:
                it.setText(name or "(Без названия)")

    def _on_add_creditor(self):
        name, ok = QInputDialog.getText(
            self, "Новый кредитор", "Введите наименование банка, МФО или организации:"
        )
        if not ok or not name.strip():
            return
        self._save_current_displayed_creditor()
        self.creditors_data.append({
            "name": name.strip(),
            "aliases": [],
            "inn": "",
            "ogrn": "",
            "address": "",
        })
        new_idx = len(self.creditors_data) - 1
        self.edit_cred_search.clear()
        self._populate_creditors_list()
        if new_idx in self._filtered_creditor_indices:
            self.creditors_list.setCurrentRow(self._filtered_creditor_indices.index(new_idx))

    def _on_delete_creditor(self):
        idx = getattr(self, "_current_creditor_idx", None)
        if idx is None or idx < 0 or idx >= len(self.creditors_data):
            return
        name = self.creditors_data[idx].get("name", "кредитора")
        res = QMessageBox.question(
            self, "Удалить кредитора",
            f"Удалить «{name}» из справочника кредиторов?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if res != QMessageBox.Yes:
            return
        self.creditors_data.pop(idx)
        self._current_creditor_idx = None
        self._populate_creditors_list()

    def _on_format_changed(self):
        is_pdf = self.pdf_radio.isChecked()
        self.mode_group.setEnabled(is_pdf)
        if not is_pdf:
            self.standard_radio.setChecked(True)

    def _load_values(self):
        self.dir_edit.setText(self.app_settings.output_dir)

        if self.app_settings.output_format == "docx":
            self.docx_radio.setChecked(True)
        else:
            self.pdf_radio.setChecked(True)

        if self.app_settings.layout_mode == "standard":
            self.standard_radio.setChecked(True)
        else:
            self.twoup_radio.setChecked(True)

        t = self.app_settings.theme
        if t == THEME_LIME:
            self.lime_radio.setChecked(True)
        elif t == THEME_LAVENDER:
            self.lavender_radio.setChecked(True)
        elif t == THEME_SUNSET:
            self.sunset_radio.setChecked(True)
        elif t == THEME_DARK:
            self.dark_radio.setChecked(True)
        else:
            self.light_radio.setChecked(True)

        self._on_format_changed()

        # Manager
        mgr_fio = self.app_settings.manager_fio
        mgr_fio_gen = self.app_settings.manager_fio_gen
        if not mgr_fio_gen and mgr_fio.strip():
            try:
                from core.court_parser import inflect_fio
                mgr_fio_gen = inflect_fio(mgr_fio.strip(), "gent") or mgr_fio.strip()
            except Exception:
                mgr_fio_gen = mgr_fio.strip()
        self.edit_mgr_fio.setText(mgr_fio)
        self.edit_mgr_fio_gen.setText(mgr_fio_gen)
        if self.app_settings.manager_gender == "female":
            self.rb_mgr_female.setChecked(True)
        else:
            self.rb_mgr_male.setChecked(True)
        self._mgr_gender_manual = bool(
            str(self.app_settings.settings.value("manager_gender", "", type=str) or "").strip()
        )
        self.edit_mgr_phone.setText(self.app_settings.manager_phone)
        self.edit_mgr_email.setText(self.app_settings.manager_email)
        self.edit_mgr_inn.setText(self.app_settings.manager_inn)
        self.edit_mgr_snils.setText(self.app_settings.manager_snils)
        self.edit_mgr_addr.setText(self.app_settings.manager_corr_address)
        self.edit_mgr_sro.setText(self.app_settings.manager_sro)
        # HintLineEdit.setText сам применяет маску, если значение непустое
        self.edit_mgr_sro_ogrn.setText(self.app_settings.manager_sro_ogrn)
        self.edit_mgr_sro_inn.setText(self.app_settings.manager_sro_inn)
        self.edit_mgr_sro_addr.setText(self.app_settings.manager_sro_address)
        self.edit_assistant_name.setText(self.app_settings.assistant_name)
        self._refresh_signature_status()

    def _active_signature_path(self) -> str | None:
        from core.database import get_signature_path
        if self._pending_sig_path and os.path.exists(self._pending_sig_path):
            return self._pending_sig_path
        if not self._pending_sig_clear:
            sig_path = get_signature_path()
            if os.path.exists(sig_path):
                return sig_path
        return None

    def _refresh_signature_status(self):
        active_path = self._active_signature_path()
        if self._pending_sig_path and os.path.exists(self._pending_sig_path):
            self.lbl_sig_status.setText(
                f"Выбрана новая подпись ({os.path.basename(self._pending_sig_path)}) – нажмите «Сохранить»"
            )
            self.lbl_sig_status.setProperty("state", "ok")
            self.btn_open_sig.setEnabled(True)
            self.btn_clear_sig.setEnabled(True)
        elif active_path:
            self.lbl_sig_status.setText(f"Подпись загружена ({active_path})")
            self.lbl_sig_status.setProperty("state", "ok")
            self.btn_open_sig.setEnabled(True)
            self.btn_clear_sig.setEnabled(True)
        else:
            self.lbl_sig_status.setText("Подпись не загружена (в документах будет поле для ручной подписи)")
            self.lbl_sig_status.setProperty("state", "muted")
            self.btn_open_sig.setEnabled(False)
            self.btn_clear_sig.setEnabled(False)
        self.sig_thumb.set_signature_path(active_path)
        repolish(self.lbl_sig_status)

    def _on_open_signature_in_explorer(self):
        path = self._active_signature_path()
        if not path:
            return
        try:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка", f"Не удалось открыть Проводник:\n{exc}")

    def _on_open_signature_image(self):
        path = self._active_signature_path()
        if not path:
            return
        try:
            os.startfile(os.path.normpath(path))
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка", f"Не удалось открыть изображение:\n{exc}")

    def _on_load_signature(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите файл подписи (PNG с прозрачным фоном)",
            get_desktop_dir(),
            "Изображения (*.png *.jpg *.jpeg)"
        )
        if not path:
            return
        self._pending_sig_path = path
        self._pending_sig_clear = False
        self._refresh_signature_status()

    def _on_clear_signature(self):
        self._pending_sig_path = None
        self._pending_sig_clear = True
        self._refresh_signature_status()

    def _browse_dir(self):
        curr = self.dir_edit.text().strip()
        if not curr or not os.path.isdir(curr):
            curr = get_default_downloads_dir()
        curr = os.path.normpath(curr)

        d = QFileDialog.getExistingDirectory(
            self,
            "Выберите папку для сохранения",
            curr
        )
        if d:
            self.dir_edit.setText(os.path.normpath(d))

    # =========================================================================
    # Page 3: Резервное копирование и восстановление
    # =========================================================================
    def _create_backup_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)

        # 1. Информационная группа о текущей базе данных
        info_group = QGroupBox("Состояние базы данных")
        info_layout = QVBoxLayout(info_group)
        info_layout.setContentsMargins(16, 14, 16, 14)
        info_layout.setSpacing(8)

        self.lbl_db_path = QLabel()
        self.lbl_db_path.setWordWrap(True)
        self.lbl_db_path.setObjectName("valueLabel")

        self.lbl_db_stats = QLabel()
        self.lbl_db_stats.setObjectName("valueLabel")

        info_layout.addWidget(self.lbl_db_path)
        info_layout.addWidget(self.lbl_db_stats)

        # Кнопка открыть папку с базой
        btn_open_folder = QPushButton("Открыть папку с базой данных")
        btn_open_folder.setObjectName("secondaryButton")
        btn_open_folder.setFixedHeight(34)
        btn_open_folder.setCursor(Qt.PointingHandCursor)
        btn_open_folder.clicked.connect(self._on_open_db_folder)
        info_layout.addWidget(btn_open_folder)

        layout.addWidget(info_group)

        # 2. Управление резервными копиями
        backup_group = QGroupBox("Резервное копирование и перенос данных")
        b_layout = QVBoxLayout(backup_group)
        b_layout.setContentsMargins(16, 14, 16, 14)
        b_layout.setSpacing(12)

        desc_lbl = QLabel(
            "Резервная копия – это обычный ZIP-архив с базой данных для переноса на другой "
            "компьютер или восстановления. Архив не шифруется: внутри лежат персональные "
            "данные должников, поэтому передавайте его только по защищённому каналу."
        )
        desc_lbl.setWordWrap(True)
        desc_lbl.setObjectName("hintLabel")
        b_layout.addWidget(desc_lbl)

        buttons_layout = QHBoxLayout()
        buttons_layout.setSpacing(12)

        self.btn_create_backup = QPushButton("Создать резервную копию...")
        self.btn_create_backup.setObjectName("secondaryButton")
        self.btn_create_backup.setFixedHeight(34)
        self.btn_create_backup.setCursor(Qt.PointingHandCursor)
        self.btn_create_backup.clicked.connect(self._on_create_backup)
        buttons_layout.addWidget(self.btn_create_backup)

        self.btn_restore_backup = QPushButton("Восстановить из копии...")
        self.btn_restore_backup.setObjectName("secondaryButton")
        self.btn_restore_backup.setFixedHeight(34)
        self.btn_restore_backup.setCursor(Qt.PointingHandCursor)
        self.btn_restore_backup.clicked.connect(self._on_restore_backup)
        buttons_layout.addWidget(self.btn_restore_backup)

        buttons_layout.addStretch()
        b_layout.addLayout(buttons_layout)

        layout.addWidget(backup_group)
        layout.addStretch()

        self._refresh_db_stats()
        return page

    def _refresh_db_stats(self):
        stats = self.db_manager.get_stats()
        path = stats.get("db_path", "")
        size = stats.get("size_bytes", 0)
        cnt = stats.get("debtor_count", 0)

        size_kb = size / 1024.0
        size_str = f"{size_kb:.1f} КБ" if size_kb < 1024 else f"{(size_kb / 1024.0):.2f} МБ"

        self.lbl_db_path.setText(f"<b>Файл базы данных:</b><br>{path}")
        self.lbl_db_stats.setText(f"<b>Записей в картотеке:</b> {cnt} &nbsp;&nbsp;|&nbsp;&nbsp; <b>Размер файла:</b> {size_str}")

    def _on_open_db_folder(self):
        stats = self.db_manager.get_stats()
        db_dir = os.path.dirname(stats.get("db_path", ""))
        if os.path.isdir(db_dir):
            try:
                os.startfile(db_dir)
            except Exception as e:
                QMessageBox.warning(self, "Ошибка", f"Не удалось открыть папку:\n{e}")
        else:
            QMessageBox.information(self, "Папка отсутствует", "Папка базы данных ещё не создана.")

    def _on_create_backup(self):
        import datetime
        now_str = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M")
        default_filename = f"Резервная_копия_Арбитрум_{now_str}.zip"
        default_dir = os.path.join(get_desktop_dir(), default_filename)

        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить резервную копию",
            default_dir,
            "Архивы ZIP (*.zip)"
        )
        if not save_path:
            return

        try:
            self.db_manager.create_backup(save_path)
            QMessageBox.information(
                self,
                "Резервная копия создана",
                f"Резервная копия картотеки должников успешно сохранена в файл:\n\n{save_path}"
            )
        except Exception as e:
            QMessageBox.critical(
                self,
                "Ошибка создания копии",
                f"Не удалось создать резервную копию:\n{e}"
            )

    def _on_restore_backup(self):
        zip_path, _ = QFileDialog.getOpenFileName(
            self,
            "Выберите файл резервной копии",
            get_desktop_dir(),
            "Архивы ZIP (*.zip)"
        )
        if not zip_path:
            return

        box = QMessageBox(self)
        box.setWindowTitle("Подтверждение восстановления")
        box.setIcon(QMessageBox.Warning)
        box.setText(
            "Внимание! Восстановление из резервной копии заменит текущую картотеку должников "
            "данными из выбранного архива.\n\n"
            "Вы уверены, что хотите продолжить?"
        )
        btn_yes = box.addButton("Да, восстановить", QMessageBox.YesRole)
        btn_no = box.addButton("Отмена", QMessageBox.NoRole)
        box.setDefaultButton(btn_no)
        box.exec()

        if box.clickedButton() != btn_yes:
            return

        try:
            restored_count = self.db_manager.restore_backup(zip_path)
            self._refresh_db_stats()
            self.backup_restored.emit()
            QMessageBox.information(
                self,
                "Восстановление завершено",
                f"База данных успешно восстановлена!\n\nВосстановлено записей должников: {restored_count}"
            )
        except Exception as e:
            QMessageBox.critical(
                self,
                "Ошибка восстановления",
                f"Не удалось восстановить базу данных из архива:\n{e}"
            )

    # =========================================================================
    # Page 4: Обновления программы
    # =========================================================================
    def _create_updates_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)

        upd_group = QGroupBox("Обновление системы Арбитрум")
        g_layout = QVBoxLayout(upd_group)
        g_layout.setContentsMargins(16, 14, 16, 14)
        g_layout.setSpacing(10)
        g_layout.setAlignment(Qt.AlignTop)

        # Version info
        row_ver = QHBoxLayout()
        lbl_v_title = QLabel("Текущая версия:")
        lbl_v_title.setObjectName("metaLabel")
        self.lbl_current_ver = QLabel(f"<b>{CURRENT_VERSION}</b>")
        self.lbl_current_ver.setObjectName("valueLabel")
        row_ver.addWidget(lbl_v_title)
        row_ver.addWidget(self.lbl_current_ver)
        row_ver.addStretch()
        g_layout.addLayout(row_ver)

        # Status Label
        self.lbl_update_status = QLabel("Нажмите кнопку ниже для проверки наличия новой версии.")
        self.lbl_update_status.setWordWrap(True)
        self.lbl_update_status.setObjectName("statusLabel")
        g_layout.addWidget(self.lbl_update_status)

        # Check button
        btn_row = QHBoxLayout()
        self.btn_check_update = QPushButton("Проверить обновления", upd_group)
        self.btn_check_update.setObjectName("secondaryButton")
        self.btn_check_update.setCursor(Qt.PointingHandCursor)
        self.btn_check_update.setFixedHeight(34)
        self.btn_check_update.clicked.connect(self._start_check_update)
        btn_row.addWidget(self.btn_check_update)

        self.btn_apply_update = QPushButton("Обновить и перезапустить", upd_group)
        self.btn_apply_update.setObjectName("mainBuildButton")
        self.btn_apply_update.setCursor(Qt.PointingHandCursor)
        self.btn_apply_update.setFixedHeight(34)
        self.btn_apply_update.setVisible(False)
        self.btn_apply_update.clicked.connect(self._start_download_update)
        btn_row.addWidget(self.btn_apply_update)

        btn_row.addStretch()
        g_layout.addLayout(btn_row)

        # Release notes text
        self.notes_box = QTextEdit()
        self.notes_box.setReadOnly(True)
        self.notes_box.setPlaceholderText("Описание изменений нового релиза появится здесь...")
        self.notes_box.setFixedHeight(320)
        self.notes_box.setVisible(False)
        g_layout.addWidget(self.notes_box)

        layout.addWidget(upd_group, 0, Qt.AlignTop)
        layout.addStretch(1)

        self._update_download_url = ""
        self._update_sha256 = ""
        self._download_temp_file = ""
        return page

    def _set_status(self, text: str, state: str = "muted"):
        """Обновляет текст статуса обновлений и его цвет через динамическое свойство state."""
        self.lbl_update_status.setText(text)
        self.lbl_update_status.setProperty("state", state)
        repolish(self.lbl_update_status)

    # --- управление жизненным циклом фоновых потоков -----------------------
    def _keep_thread(self, thread) -> None:
        """Держит ссылку на поток, пока он работает."""
        if thread is None:
            return
        if thread not in self._threads:
            self._threads.append(thread)
        thread.finished.connect(lambda t=thread: self._forget_thread(t))

    def _forget_thread(self, thread) -> None:
        if thread in self._threads:
            self._threads.remove(thread)
        if shiboken6.isValid(thread):
            thread.deleteLater()

    def _stop_threads(self) -> None:
        for thread in list(self._threads):
            if not shiboken6.isValid(thread):
                if thread in self._threads:
                    self._threads.remove(thread)
                continue
            if thread.isRunning():
                thread.requestInterruption()
                if not thread.wait(5000):
                    logger.warning("Поток %s не завершился за 5 секунд", type(thread).__name__)

    def done(self, result):
        self._stop_threads()
        super().done(result)

    def closeEvent(self, event):
        self._stop_threads()
        super().closeEvent(event)

    def _start_check_update(self):
        self.btn_check_update.setEnabled(False)
        self.btn_check_update.setText("Проверка...")
        self._set_status("Связываемся с сервером обновлений...", "busy")
        self.btn_apply_update.setVisible(False)
        self.notes_box.setVisible(False)

        self.check_thread = CheckUpdateThread(self)
        self._keep_thread(self.check_thread)
        self.check_thread.check_finished.connect(self._on_check_update_finished)
        self.check_thread.check_failed.connect(self._on_check_update_failed)
        self.check_thread.start()

    def _on_check_update_finished(self, has_update: bool, new_ver: str, notes: str,
                                  download_url: str, sha256: str = ""):
        self.btn_check_update.setEnabled(True)
        self.btn_check_update.setText("Проверить обновления")

        if has_update:
            self._update_download_url = download_url
            self._update_sha256 = sha256
            self._set_status(f"Доступна новая версия: <b>{new_ver}</b>!", "ok")
            self.notes_box.setPlainText(notes)
            self.notes_box.setVisible(True)
            if download_url and sha256:
                self.btn_apply_update.setVisible(True)
                self.btn_apply_update.setText(f"Скачать и обновить до {new_ver}")
            elif download_url:
                self._set_status(
                    f"Доступна версия {new_ver}, но в релизе нет контрольной суммы "
                    "для проверки файла. Скачайте её вручную со страницы релиза.",
                    "warn",
                )
        else:
            self._set_status("У вас установлена самая последняя версия приложения.", "ok")

    def _on_check_update_failed(self, error_msg: str):
        self.btn_check_update.setEnabled(True)
        self.btn_check_update.setText("Проверить обновления")
        self._set_status(f"Не удалось проверить обновления: {error_msg}", "error")

    def _start_download_update(self):
        if not self._update_download_url:
            QMessageBox.warning(self, "Ошибка", "Ссылка для скачивания обновления не найдена.")
            return
        if not self._update_sha256:
            QMessageBox.warning(
                self, "Обновление не проверено",
                "В релизе отсутствует контрольная сумма SHA-256, поэтому установить "
                "обновление автоматически нельзя. Скачайте новую версию со страницы релиза."
            )
            return

        self.btn_apply_update.setEnabled(False)
        self.btn_check_update.setEnabled(False)
        self._set_status("Подготовка к скачиванию...", "busy")

        self.dl_thread = DownloadUpdateThread(self._update_download_url, self._update_sha256, self)
        self._keep_thread(self.dl_thread)
        self.dl_thread.progress.connect(self._on_download_progress)
        self.dl_thread.download_finished.connect(self._on_download_finished)
        self.dl_thread.download_failed.connect(self._on_download_failed)
        self.dl_thread.start()

    def _on_download_progress(self, percent: int, downloaded_mb: float, total_mb: float):
        if total_mb > 0:
            self._set_status(f"Загрузка обновления: <b>{downloaded_mb:.1f} МБ</b> из <b>{total_mb:.1f} МБ</b> ({percent}%)", "busy")
        else:
            self._set_status(f"Загрузка обновления: <b>{downloaded_mb:.1f} МБ</b>...", "busy")

    def _on_download_finished(self, temp_path: str):
        self._set_status("Обновление скачано! Перезапуск приложения...", "ok")
        try:
            restart_and_replace(temp_path)
        except RuntimeError as e:
            QMessageBox.information(
                self,
                "Обновление загружено",
                f"Файл обновления успешно сохранен:\n{temp_path}\n\n"
                "Так как программа запущена в режиме разработки (из исходного кода), "
                "автоматическая замена .exe пропущена."
            )
            self.btn_apply_update.setEnabled(True)
            self.btn_check_update.setEnabled(True)

    def _on_download_failed(self, err: str):
        self.btn_apply_update.setEnabled(True)
        self.btn_check_update.setEnabled(True)
        self._set_status(f"Ошибка загрузки обновления: {err}", "error")

    # --- валидация обязательных реквизитов АУ ------------------------------
    def _clear_invalid_mark(self, widget):
        """Снимает подсветку «invalid», когда пользователь исправляет поле."""
        if widget.property("invalid"):
            widget.setProperty("invalid", False)
            repolish(widget)

    def _any_manager_field_filled(self) -> bool:
        return any(edit.text().strip()
                   for edit, _label, _digits in self._required_manager_fields())

    def _validate_manager_fields(self):
        """Проверяет 10 обязательных полей реквизитов АУ.

        Для полей с маской дополнительно проверяется полное количество
        цифр (телефон – 11, ИНН ФУ – 12, СНИЛС – 11, ОГРН СРО – 13,
        ИНН СРО – 10). Возвращает ``(список названий, список полей)``;
        проблемные поля подсвечиваются свойством ``invalid``.
        """
        missing, invalid = [], []
        for edit, label, digits in self._required_manager_fields():
            self._clear_invalid_mark(edit)
            value = edit.text().strip()
            ok = bool(value)
            if ok and digits:
                only_digits = "".join(ch for ch in value if ch.isdigit())
                ok = len(only_digits) == digits
            if not ok:
                missing.append(label)
                invalid.append(edit)
                edit.setProperty("invalid", True)
                repolish(edit)
        return missing, invalid

    def _focus_invalid_field(self, widget):
        """Прокручивает вкладку «Реквизиты АУ» к проблемному полю и фокусирует его."""
        self._manager_scroll.ensureWidgetVisible(widget, 30, 30)
        widget.setFocus()

    def _save_values(self):
        # Автозаполняем родительный падеж ФИО перед валидацией, если ФИО АУ уже указано
        if self.edit_mgr_fio.text().strip() and not self.edit_mgr_fio_gen.text().strip():
            self._on_mgr_fio_finished()

        # Валидация обязательных реквизитов АУ запускается, только если пользователь
        # действительно начал заполнять поля управляющего (простой просмотр вкладки
        # не должен блокировать сохранение темы или папки).
        if self._any_manager_field_filled():
            missing, invalid = self._validate_manager_fields()
            if missing:
                self._switch_tab(1)
                first = invalid[0]
                # singleShot(0): прокрутка выполняется после отрисовки страницы
                QTimer.singleShot(0, lambda: self._focus_invalid_field(first))
                QMessageBox.warning(
                    self,
                    "Заполните обязательные поля",
                    "Не заполнены обязательные реквизиты арбитражного управляющего:\n\n• "
                    + "\n• ".join(missing)
                )
                return

        # 1. General & Report
        self.app_settings.output_dir = self.dir_edit.text().strip()
        if self.lime_radio.isChecked():
            theme = THEME_LIME
        elif self.lavender_radio.isChecked():
            theme = THEME_LAVENDER
        elif self.sunset_radio.isChecked():
            theme = THEME_SUNSET
        elif self.dark_radio.isChecked():
            theme = THEME_DARK
        else:
            theme = THEME_LIGHT
        self.app_settings.theme = theme
        self.app_settings.output_format = "docx" if self.docx_radio.isChecked() else "pdf"
        self.app_settings.layout_mode = "standard" if self.standard_radio.isChecked() else "2up"

        # 2. Manager requisites
        self.app_settings.manager_fio = self.edit_mgr_fio.text().strip()
        self.app_settings.manager_fio_gen = self.edit_mgr_fio_gen.text().strip()
        self.app_settings.manager_gender = "female" if self.rb_mgr_female.isChecked() else "male"
        self.app_settings.manager_phone = self.edit_mgr_phone.text().strip()
        self.app_settings.manager_email = self.edit_mgr_email.text().strip()
        self.app_settings.manager_inn = self.edit_mgr_inn.text().strip()
        self.app_settings.manager_snils = self.edit_mgr_snils.text().strip()
        self.app_settings.manager_corr_address = self.edit_mgr_addr.text().strip()
        self.app_settings.manager_sro = self.edit_mgr_sro.text().strip()
        self.app_settings.manager_sro_ogrn = self.edit_mgr_sro_ogrn.text().strip()
        self.app_settings.manager_sro_inn = self.edit_mgr_sro_inn.text().strip()
        self.app_settings.manager_sro_address = self.edit_mgr_sro_addr.text().strip()
        # Поддерживаем актуальной и сводную строку реквизитов СРО (обратная совместимость)
        self.app_settings.manager_sro_requisites = self.app_settings.manager_sro_requisites
        self.app_settings.assistant_name = self.edit_assistant_name.text().strip()
        # Явно сбрасываем настройки на диск / в реестр Windows
        self.app_settings.settings.sync()

        # 3. Apply pending signature changes only on Save
        from core.database import get_signature_path
        sig_target = get_signature_path()
        if self._pending_sig_path and os.path.exists(self._pending_sig_path):
            try:
                shutil.copy2(self._pending_sig_path, sig_target)
            except Exception as exc:
                QMessageBox.warning(self, "Ошибка сохранения подписи", f"Не удалось сохранить подпись:\n{exc}")
        elif self._pending_sig_clear and os.path.exists(sig_target):
            try:
                os.remove(sig_target)
            except Exception as exc:
                QMessageBox.warning(self, "Ошибка", f"Не удалось удалить файл подписи:\n{exc}")

        # 4. Save displayed region & file
        self._save_current_displayed_region()
        self._save_regions_to_file()

        # 5. Save creditors directory
        self._save_current_displayed_creditor()
        try:
            save_creditors_db(self.creditors_data)
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка сохранения", f"Не удалось сохранить справочник кредиторов:\n{exc}")

        self.settings_saved.emit()
        self.accept()
