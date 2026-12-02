from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QLabel, QPushButton, QVBoxLayout

from ui.themes import repolish

# Геометрия навигации — единственное место, где она задаётся.
NAV_BUTTON_HEIGHT = 44
SETTINGS_BUTTON_HEIGHT = 40
SIDEBAR_WIDTH = 170


class NavButton(QPushButton):
    """Пункт навигации сайдбара. Активное состояние — через свойство ``active``."""

    def __init__(self, text: str, page_index: int, parent=None):
        super().__init__(text, parent)
        self.page_index = page_index
        self.setFixedHeight(NAV_BUTTON_HEIGHT)
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("sidebarNavButton")
        self.setProperty("active", False)

    def set_active(self, active: bool) -> None:
        self.setProperty("active", active)
        repolish(self)


class Sidebar(QFrame):
    """Левая навигация: «Сборка отчёта АУ», «Генератор запросов», «Картотека»."""

    page_changed = Signal(int)
    settings_clicked = Signal()

    _PAGES = (
        ("Сборка отчёта АУ", 0),
        ("Генератор запросов", 1),
        ("Картотека", 2),
    )

    def __init__(self, theme: str = "light", parent=None):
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
        layout.setContentsMargins(8, 16, 8, 16)
        layout.setSpacing(8)

        title_lbl = QLabel("Арбитрум")
        title_lbl.setObjectName("sidebarTitle")
        title_lbl.setAlignment(Qt.AlignCenter)
        layout.addWidget(title_lbl)

        divider = QFrame()
        divider.setObjectName("sidebarDivider")
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        layout.addSpacing(6)

        for text, page_index in self._PAGES:
            btn = NavButton(text, page_index, self)
            btn.clicked.connect(lambda _=False, idx=page_index: self._on_btn_clicked(idx))
            layout.addWidget(btn)
            self._nav_buttons.append(btn)

        layout.addStretch()

        self.btn_settings = QPushButton("Настройки", self)
        self.btn_settings.setObjectName("sidebarSettingsButton")
        self.btn_settings.setFixedHeight(SETTINGS_BUTTON_HEIGHT)
        self.btn_settings.setCursor(Qt.PointingHandCursor)
        self.btn_settings.clicked.connect(self.settings_clicked.emit)
        layout.addWidget(self.btn_settings)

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
            btn.set_active(self.current_page == btn.page_index)

    def set_theme(self, theme: str) -> None:
        # Цвета приходят из общего QSS — достаточно переприменить стиль.
        self.theme = theme
        self._update_nav_selection()
