import sys
import os
import ctypes

# Add project root to sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import Qt, QRect, QTimer, QSettings
from PySide6.QtWidgets import QApplication, QSplashScreen
from PySide6.QtGui import QFont, QFontDatabase, QPainter, QPixmap, QColor

from core.logging_setup import setup_logging, install_excepthook, get_logger, log_file_path
from ui.themes import get_app_icon, color as theme_color
from ui.main_window import MainWindow

logger = get_logger(__name__)


class AnimatedSplashScreen(QSplashScreen):
    """Аккуратный экран загрузки в цветах активной темы с анимацией загрузки."""

    def __init__(self, app_icon, theme: str = "light"):
        self.app_icon = app_icon
        self.theme = theme
        self.w, self.h = 420, 230
        self.dots_count = 0

        # Базовая подложка
        pix = self._render_pixmap()
        super().__init__(pix, Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)

        # Таймер анимации многоточия
        self.timer = QTimer(self)
        self.timer.setInterval(280)
        self.timer.timeout.connect(self._on_tick)
        self.timer.start()

    def _on_tick(self):
        self.dots_count = (self.dots_count + 1) % 4
        self.setPixmap(self._render_pixmap())

    def finish(self, widget):
        if self.timer.isActive():
            self.timer.stop()
        super().finish(widget)

    def closeEvent(self, event):
        if self.timer.isActive():
            self.timer.stop()
        super().closeEvent(event)

    def _render_pixmap(self) -> QPixmap:
        w, h = self.w, self.h
        pix = QPixmap(w, h)
        pix.fill(Qt.transparent)

        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.TextAntialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)

        # Карточка в цветах выбранной темы
        p.setBrush(QColor(theme_color("dialog_bg", self.theme)))
        p.setPen(QColor(theme_color("border_accent", self.theme)))
        p.drawRoundedRect(QRect(1, 1, w - 2, h - 2), 6, 6)

        # Иконка приложения
        if self.app_icon and not self.app_icon.isNull():
            icon_pix = self.app_icon.pixmap(52, 52)
            p.drawPixmap((w - 52) // 2, 24, icon_pix)

        # Название
        p.setPen(QColor(theme_color("text_strong", self.theme)))
        p.setFont(QFont("Inter", 16, QFont.Bold))
        p.drawText(QRect(20, 86, w - 40, 28), Qt.AlignCenter, "Арбитрум")

        # Подзаголовок
        p.setPen(QColor(theme_color("text_muted", self.theme)))
        p.setFont(QFont("Inter", 10, QFont.Normal))
        p.drawText(QRect(20, 118, w - 40, 24), Qt.AlignCenter,
                   "Автоматизация работы арбитражного управляющего")

        # Анимированный статус загрузки
        dots = "." * self.dots_count if self.dots_count > 0 else ""
        p.setPen(QColor(theme_color("accent_text", self.theme)))
        p.setFont(QFont("Inter", 9, QFont.Normal))
        p.drawText(QRect(20, 160, w - 40, 22), Qt.AlignCenter,
                   f"Загрузка компонентов{dots}")

        p.end()
        return pix


def create_splash_screen(app_icon, theme: str = "light") -> QSplashScreen:
    return AnimatedSplashScreen(app_icon, theme=theme)


def load_application_fonts():
    """Загружает встроенные шрифты Inter, если они доступны."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    fonts_dir = os.path.join(base_dir, "assets", "fonts")
    if os.path.exists(fonts_dir):
        for font_file in os.listdir(fonts_dir):
            if font_file.lower().endswith((".ttf", ".otf")):
                QFontDatabase.addApplicationFont(os.path.join(fonts_dir, font_file))


def main():
    # Логирование настраиваем до всего остального: любая ошибка старта
    # должна попасть в файл, а не исчезнуть вместе с окном консоли.
    setup_logging()
    logger.info("Запуск приложения. Лог: %s", log_file_path())

    def _on_unhandled(message: str) -> None:
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(
            None, "Неожиданная ошибка",
            f"Произошла ошибка:\n{message}\n\nПодробности записаны в файл:\n{log_file_path()}"
        )

    install_excepthook(_on_unhandled)

    # Создаём именованный мьютекс для Inno Setup (AppMutex=ArbitrumSingleInstanceMutex),
    # чтобы установщик видел запущенное приложение перед обновлением.
    _app_mutex = None
    try:
        _app_mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "ArbitrumSingleInstanceMutex")
    except Exception:
        logger.debug("Не удалось создать мьютекс экземпляра", exc_info=True)

    # Set explicit Windows AppUserModelID so the taskbar displays the custom icon
    try:
        myappid = "arbitr.report.builder.1.0"
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
    except Exception:
        logger.debug("Не удалось задать AppUserModelID", exc_info=True)

    # Enable High DPI scaling
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("ArbitrReportBuilder")
    app.setApplicationDisplayName("Арбитрум")
    app.setOrganizationName("ArbitrTools")

    # Load custom fonts (Inter)
    load_application_fonts()
    default_font = QFont("Inter")
    default_font.setStyleHint(QFont.SansSerif)
    app.setFont(default_font)

    # Set application icon (inherited by all windows and taskbar)
    icon = get_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)

    # Show Splash Screen during components initialization (in user's theme)
    saved_theme = str(QSettings("ArbitrTools", "ArbitrReportBuilder").value("theme", "light") or "light")
    splash = create_splash_screen(icon, theme=saved_theme)
    splash.show()
    app.processEvents()

    # Закрываем заставку загрузчика PyInstaller, только если она вообще была
    # включена: без переменной _PYI_SPLASH_IPC импорт pyi_splash пишет в журнал
    # предупреждение с трейсбеком, которого пользователю видеть незачем.
    if os.environ.get("_PYI_SPLASH_IPC"):
        try:
            import pyi_splash  # type: ignore
            pyi_splash.close()
        except Exception:
            pass

    window = MainWindow()
    if not icon.isNull():
        window.setWindowIcon(icon)
    window.showMaximized()
    splash.finish(window)
    logger.info("Главное окно открыто")

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
