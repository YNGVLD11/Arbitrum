import qtawesome as qta
from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QIcon, QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from ui.themes import THEME_LIGHT, color as theme_color, repolish
from ui.widgets.sidebar_artwork import draw_sidebar_artwork, get_theme_brand_icon

# Геометрия навигации – единственное место, где она задаётся.
NAV_BUTTON_HEIGHT = 44
SETTINGS_BUTTON_HEIGHT = 40
SIDEBAR_WIDTH = 204


def _make_nav_icon(icon_name: str, color_hex: str) -> QIcon:
    """Возвращает векторную иконку qtawesome заданного цвета."""
    return qta.icon(icon_name, color=color_hex)


class NavButton(QPushButton):
    """Пункт навигации сайдбара. Активное состояние – через свойство ``active``."""

    def __init__(self, text: str, page_index: int, icon_name: str, parent=None):
        super().__init__(text, parent)
        self.page_index = page_index
        self.icon_name = icon_name
        self.setFixedHeight(NAV_BUTTON_HEIGHT)
        self.setIconSize(QSize(19, 19))
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("sidebarNavButton")
        self.setProperty("active", False)

    def set_active(self, active: bool, theme: str = THEME_LIGHT) -> None:
        self.setProperty("active", active)
        icon_hex = theme_color("text_on_accent" if active else "text_nav", theme)
        self.setIcon(_make_nav_icon(self.icon_name, icon_hex))
        repolish(self)


class Sidebar(QFrame):
    """Левая навигация v2.0: «Рабочий стол», «Картотека дел», «Сборка PDF / Почта РФ»."""

    page_changed = Signal(int)
    help_clicked = Signal()
    settings_clicked = Signal()

    _PAGES = (
        ("Рабочий стол", 0, "mdi6.view-dashboard-outline"),
        ("Картотека дел", 1, "mdi6.folder-account-outline"),
        ("Сборка PDF / Почта РФ", 2, "mdi6.file-document-multiple-outline"),
    )

    def __init__(self, theme: str = THEME_LIGHT, parent=None):
        super().__init__(parent)
        self.theme = theme
        self.current_page = 0
        self.setObjectName("sidebarFrame")
        self.setFixedWidth(SIDEBAR_WIDTH)
        self._nav_buttons: list[NavButton] = []

        self._init_ui()
        self._update_nav_selection()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 16, 10, 16)
        layout.setSpacing(8)

        # Заголовок с тематической иконкой
        brand_row = QHBoxLayout()
        brand_row.setSpacing(6)
        brand_row.addStretch()
        self.brand_icon_lbl = QLabel()
        self.brand_icon_lbl.setStyleSheet("background: transparent;")
        brand_row.addWidget(self.brand_icon_lbl)
        title_lbl = QLabel("Арбитрум")
        title_lbl.setObjectName("sidebarTitle")
        brand_row.addWidget(title_lbl)
        brand_row.addStretch()
        layout.addLayout(brand_row)

        divider = QFrame()
        divider.setObjectName("sidebarDivider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        layout.addSpacing(6)

        for text, page_index, icon_name in self._PAGES:
            btn = NavButton(text, page_index, icon_name, self)
            btn.clicked.connect(lambda _=False, idx=page_index: self._on_btn_clicked(idx))
            layout.addWidget(btn)
            self._nav_buttons.append(btn)

        layout.addStretch()

        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(6)

        self.btn_settings = QPushButton("Настройки", self)
        self.btn_settings.setObjectName("sidebarSettingsButton")
        self.btn_settings.setFixedHeight(SETTINGS_BUTTON_HEIGHT)
        self.btn_settings.setIconSize(QSize(18, 18))
        self.btn_settings.setCursor(Qt.PointingHandCursor)
        self.btn_settings.clicked.connect(self.settings_clicked.emit)
        bottom_row.addWidget(self.btn_settings, stretch=1)

        self.btn_help = QPushButton("", self)
        self.btn_help.setObjectName("sidebarSettingsButton")
        self.btn_help.setFixedSize(SETTINGS_BUTTON_HEIGHT, SETTINGS_BUTTON_HEIGHT)
        self.btn_help.setIconSize(QSize(19, 19))
        self.btn_help.setToolTip("Справка")
        self.btn_help.setCursor(Qt.PointingHandCursor)
        self.btn_help.setStyleSheet("text-align: center; padding: 0px;")
        self.btn_help.clicked.connect(self.help_clicked.emit)
        bottom_row.addWidget(self.btn_help)

        layout.addLayout(bottom_row)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        draw_sidebar_artwork(painter, QRectF(self.rect()), self.theme)
        painter.end()

    def set_current_page(self, page_index: int) -> None:
        self.current_page = page_index
        self._update_nav_selection()

    def _on_btn_clicked(self, page_index: int) -> None:
        if self.current_page != page_index:
            self.current_page = page_index
            self._update_nav_selection()
            self.page_changed.emit(page_index)

    def _update_nav_selection(self) -> None:
        for btn in self._nav_buttons:
            btn.set_active(self.current_page == btn.page_index, self.theme)
        self.btn_help.setIcon(
            _make_nav_icon("mdi6.help-circle-outline", theme_color("text_on_accent", self.theme))
        )
        self.btn_settings.setIcon(
            _make_nav_icon("mdi6.cog-outline", theme_color("text_on_accent", self.theme))
        )
        self.brand_icon_lbl.setPixmap(get_theme_brand_icon(self.theme).pixmap(20, 20))

    def set_theme(self, theme: str) -> None:
        self.theme = theme
        self._update_nav_selection()
        self.update()
