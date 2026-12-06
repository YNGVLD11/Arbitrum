"""Единая система оформления приложения.

Один QSS-файл (``assets/styles/app.qss``) + палитры тем.

Виджеты не задают цвета, отступы и скругления в коде: они получают
``objectName`` (или динамическое свойство), а нужные правила подставляет
единственный файл стилей. Тема меняет только цвета — геометрия общая.
"""

from __future__ import annotations

import math
import os
import random
import re
import sys
import tempfile
from typing import Dict

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication

from core.logging_setup import get_logger

logger = get_logger(__name__)

# --------------------------------------------------------------------------- #
# Идентификаторы тем
# --------------------------------------------------------------------------- #

THEME_LIGHT = "light"
THEME_FEMININE = "feminine"
THEME_CAPPUCCINO = "cappuccino"
THEME_LAVENDER = "lavender"
THEME_LIME = "lime"

THEME_IDS = (THEME_LIGHT, THEME_FEMININE, THEME_CAPPUCCINO, THEME_LAVENDER, THEME_LIME)

# --------------------------------------------------------------------------- #
# Палитры: только цвета. Ключи одинаковы для всех тем.
# --------------------------------------------------------------------------- #

_LIGHT = {
    "dialog_bg": "#F0F9FF",
    "surface": "#FFFFFF",
    "surface_2": "#F8FAFC",
    "surface_hover": "#F0F9FF",
    "surface_hover2": "#E2E8F0",
    "border": "#CBD5E1",
    "border_soft": "#E2E8F0",
    "border_accent": "#BAE6FD",
    "border_hover": "#94A3B8",
    "btn_bg": "#F0F7FF",
    "btn_bg_hover": "#F1F5F9",
    "btn_bg_pressed": "#E2E8F0",
    "btn_bg_disabled": "#F8FAFC",
    "btn_border": "#BFDBFE",
    "btn_border_hover": "#64748B",
    "text": "#0F172A",
    "text_strong": "#1E293B",
    "text_muted": "#64748B",
    "text_subtle": "#64748B",
    "text_disabled": "#94A3B8",
    "text_nav": "#334155",
    "text_on_accent": "#FFFFFF",
    "accent": "#2563EB",
    "accent_hover": "#1D4ED8",
    "accent_pressed": "#1E40AF",
    "accent_text": "#0369A1",
    "divider": "#94A3B8",
    "selection_bg": "#EFF6FF",
    "selection_hover": "#E0F2FE",
    "selection_text": "#1D4ED8",
    "sidebar_bg": "rgba(255, 255, 255, 0.92)",
    "glass_strong": "rgba(255, 255, 255, 0.95)",
    "tooltip_bg": "#1E293B",
    "tooltip_text": "#F8FAFC",
    "tooltip_border": "#475569",
    "scrollbar_track": "#F1F5F9",
    "scrollbar_handle": "#94A3B8",
    "scrollbar_handle_hover": "#64748B",
    "progress_track": "#E2E8F0",
    "danger_text": "#E11D48",
    "danger_bg": "#FFF1F2",
    "danger_bg_hover": "#FFE4E6",
    "danger_border": "#FECDD3",
    "danger_border_hover": "#FDA4AF",
    "dash": "#38BDF8",
    "success": "#16A34A",
    "success_bg": "#F0FDF4",
    "success_border": "#BBF7D0",
    "warning": "#B45309",
    "warning_bg": "#FFFBEB",
    "warning_border": "#FDE68A",
    # Дополнительные роли: используются отдельными правилами app.qss.
    "surface_soft": "#F8FAFC",
    "accent_ink": "#0369A1",
    "accent_outline": "#1D4ED8",
    "badge_bg": "#2563EB",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#1D4ED8",
}

_FEMININE = {
    "dialog_bg": "#FFF0F3",
    "surface": "#FFFFFF",
    "surface_2": "#FFE5EC",
    "surface_hover": "#FFE5EC",
    "surface_hover2": "#FFCCD5",
    "border": "#FFB3C1",
    "border_soft": "#FFCCD5",
    "border_accent": "#FFCCD5",
    "border_hover": "#FF758F",
    "btn_bg": "#FFE5EC",
    "btn_bg_hover": "#FFCCD5",
    "btn_bg_pressed": "#FFB3C1",
    "btn_bg_disabled": "#FFF0F3",
    "btn_border": "#FFB3C1",
    "btn_border_hover": "#FF758F",
    "text": "#38272F",
    "text_strong": "#590D22",
    "text_muted": "#800F2F",
    "text_subtle": "#A4133C",
    "text_disabled": "#B5798B",
    "text_nav": "#800F2F",
    "text_on_accent": "#FFFFFF",
    "accent": "#FF4D6D",
    "accent_hover": "#FF758F",
    "accent_pressed": "#C9184A",
    "accent_text": "#A4133C",
    "divider": "#FFB3C1",
    "selection_bg": "#FFE5EC",
    "selection_hover": "#FFCCD5",
    "selection_text": "#A4133C",
    "sidebar_bg": "rgba(255, 255, 255, 0.92)",
    "glass_strong": "rgba(255, 255, 255, 0.95)",
    "tooltip_bg": "#38272F",
    "tooltip_text": "#FFF0F3",
    "tooltip_border": "#800F2F",
    "scrollbar_track": "#FFE5EC",
    "scrollbar_handle": "#FFB3C1",
    "scrollbar_handle_hover": "#FF758F",
    "progress_track": "#FFCCD5",
    "danger_text": "#C9184A",
    "danger_bg": "#FFF0F3",
    "danger_bg_hover": "#FFE5EC",
    "danger_border": "#FFB3C1",
    "danger_border_hover": "#FFCCD5",
    "dash": "#FF758F",
    "success": "#15803D",
    "success_bg": "#F0FDF4",
    "success_border": "#BBF7D0",
    "warning": "#A16207",
    "warning_bg": "#FFF7E5",
    "warning_border": "#FCE3A6",
    # Дополнительные роли: используются отдельными правилами app.qss.
    "surface_soft": "#FFE5EC",
    "accent_ink": "#A4133C",
    "accent_outline": "#FF758F",
    "badge_bg": "#FF4D6D",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#FF758F",
}

_CAPPUCCINO = {
    "dialog_bg": "#F2E9E1",
    "surface": "#FFFFFF",
    "surface_2": "#F7F1EB",
    "surface_hover": "#F4EDE4",
    "surface_hover2": "#EAE0D5",
    "border": "#D7C7B7",
    "border_soft": "#EAE0D5",
    "border_accent": "#D7C7B7",
    "border_hover": "#9C8573",
    "btn_bg": "#F4EDE4",
    "btn_bg_hover": "#EAE0D5",
    "btn_bg_pressed": "#D7C7B7",
    "btn_bg_disabled": "#F7F1EB",
    "btn_border": "#D7C7B7",
    "btn_border_hover": "#8C5E3C",
    "text": "#2D241E",
    "text_strong": "#2D241E",
    "text_muted": "#7A6453",
    "text_subtle": "#9C8573",
    "text_disabled": "#9C8573",
    "text_nav": "#7A6453",
    "text_on_accent": "#FFFFFF",
    "accent": "#8C5E3C",
    "accent_hover": "#6F4528",
    "accent_pressed": "#5A3722",
    "accent_text": "#6F4528",
    "divider": "#9C8573",
    "selection_bg": "#F4EDE4",
    "selection_hover": "#EAE0D5",
    "selection_text": "#6F4528",
    "sidebar_bg": "rgba(255, 255, 255, 0.92)",
    "glass_strong": "rgba(255, 255, 255, 0.95)",
    "tooltip_bg": "#2D241E",
    "tooltip_text": "#FBF8F5",
    "tooltip_border": "#7A6453",
    "scrollbar_track": "#EAE0D5",
    "scrollbar_handle": "#9C8573",
    "scrollbar_handle_hover": "#7A6453",
    "progress_track": "#D7C7B7",
    "danger_text": "#B3261E",
    "danger_bg": "#FBF1F0",
    "danger_bg_hover": "#F7E1DF",
    "danger_border": "#E8C4C0",
    "danger_border_hover": "#D19A94",
    "dash": "#C08A5E",
    "success": "#2E7D32",
    "success_bg": "#F2F7EE",
    "success_border": "#D6E3C8",
    "warning": "#8A5A16",
    "warning_bg": "#FAF3E6",
    "warning_border": "#E6D3AF",
    # Дополнительные роли: используются отдельными правилами app.qss.
    "surface_soft": "#F7F1EB",
    "accent_ink": "#6F4528",
    "accent_outline": "#6F4528",
    "badge_bg": "#8C5E3C",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#6F4528",
}

_LAVENDER = {
    "dialog_bg": "#F5F3FF",
    "surface": "#FFFFFF",
    "surface_2": "#FAF8FF",
    "surface_hover": "#EDE9FE",
    "surface_hover2": "#DDD6FE",
    "border": "#DDD6FE",
    "border_soft": "#EDE9FE",
    "border_accent": "#DDD6FE",
    "border_hover": "#8B5CF6",
    "btn_bg": "#EDE9FE",
    "btn_bg_hover": "#DDD6FE",
    "btn_bg_pressed": "#C4B5FD",
    "btn_bg_disabled": "#FAF8FF",
    "btn_border": "#DDD6FE",
    "btn_border_hover": "#7C3AED",
    "text": "#1E1B4B",
    "text_strong": "#2E1065",
    "text_muted": "#4C1D95",
    "text_subtle": "#8B5CF6",
    "text_disabled": "#A78BFA",
    "text_nav": "#4C1D95",
    "text_on_accent": "#FFFFFF",
    "accent": "#7C3AED",
    "accent_hover": "#6D28D9",
    "accent_pressed": "#4C1D95",
    "accent_text": "#6D28D9",
    "divider": "#8B5CF6",
    "selection_bg": "#EDE9FE",
    "selection_hover": "#DDD6FE",
    "selection_text": "#6D28D9",
    "sidebar_bg": "rgba(255, 255, 255, 0.92)",
    "glass_strong": "rgba(255, 255, 255, 0.95)",
    "tooltip_bg": "#1E1B4B",
    "tooltip_text": "#FAF8FF",
    "tooltip_border": "#4C1D95",
    "scrollbar_track": "#EDE9FE",
    "scrollbar_handle": "#8B5CF6",
    "scrollbar_handle_hover": "#6D28D9",
    "progress_track": "#DDD6FE",
    "danger_text": "#BE123C",
    "danger_bg": "#FFF1F2",
    "danger_bg_hover": "#FFE4E6",
    "danger_border": "#FECDD3",
    "danger_border_hover": "#FDA4AF",
    "dash": "#8B5CF6",
    "success": "#15803D",
    "success_bg": "#F1FAF3",
    "success_border": "#C7F0D4",
    "warning": "#B45309",
    "warning_bg": "#FFFBEB",
    "warning_border": "#FDE68A",
    # Дополнительные роли: используются отдельными правилами app.qss.
    "surface_soft": "#FAF8FF",
    "accent_ink": "#6D28D9",
    "accent_outline": "#6D28D9",
    "badge_bg": "#7C3AED",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#6D28D9",
}

_LIME = {
    "dialog_bg": "#F4FBF0",
    "surface": "#FFFFFF",
    "surface_2": "#F9FDF6",
    "surface_hover": "#ECF7E4",
    "surface_hover2": "#DCF0CE",
    "border": "#D4EBC5",
    "border_soft": "#E6F4DC",
    "border_accent": "#D4EBC5",
    "border_hover": "#78BE20",
    "btn_bg": "#ECF7E4",
    "btn_bg_hover": "#DCF0CE",
    "btn_bg_pressed": "#C5E4AE",
    "btn_bg_disabled": "#F9FDF6",
    "btn_border": "#D4EBC5",
    "btn_border_hover": "#5E9C14",
    "text": "#12210D",          # почти чёрный с лёгким хвойным подтоном (как #1E1B4B в лавандовой)
    "text_strong": "#0D1A09",   # для активных пунктов и заголовков
    "text_muted": "#2D4A1E",    # для счётчиков ("0 файлов") и навигации (было #3F6226)
    "text_subtle": "#4B7532",   # для плейсхолдеров и мелких подписей (было #6B9E38 — главная причина бледности)
    "text_disabled": "#7DA365", # для неактивной кнопки "Собрать pdf-файл" (было #9DC27E)
    "text_nav": "#2D4A1E",      # пункты левого меню
    "text_on_accent": "#FFFFFF",
    "accent": "#65A30D",
    "accent_hover": "#4D7C0F",
    "accent_pressed": "#3F6212",
    "accent_text": "#3B660B",
    "divider": "#78BE20",
    "selection_bg": "#ECF7E4",
    "selection_hover": "#DCF0CE",
    "selection_text": "#4D7C0F",
    "sidebar_bg": "rgba(255, 255, 255, 0.92)",
    "glass_strong": "rgba(255, 255, 255, 0.95)",
    "tooltip_bg": "#182912",
    "tooltip_text": "#F9FDF6",
    "tooltip_border": "#3F6226",
    "scrollbar_track": "#ECF7E4",
    "scrollbar_handle": "#78BE20",
    "scrollbar_handle_hover": "#4D7C0F",
    "progress_track": "#D4EBC5",
    "danger_text": "#BE123C",
    "danger_bg": "#FFF1F2",
    "danger_bg_hover": "#FFE4E6",
    "danger_border": "#FECDD3",
    "danger_border_hover": "#FDA4AF",
    "dash": "#78BE20",
    "success": "#15803D",
    "success_bg": "#F1FAF3",
    "success_border": "#C7F0D4",
    "warning": "#B45309",
    "warning_bg": "#FFFBEB",
    "warning_border": "#FDE68A",
    # Дополнительные роли: используются отдельными правилами app.qss.
    "surface_soft": "#F9FDF6",
    "accent_ink": "#4D7C0F",
    "accent_outline": "#4D7C0F",
    "badge_bg": "#65A30D",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#4D7C0F",
}

PALETTES: Dict[str, Dict[str, str]] = {
    THEME_LIGHT: _LIGHT,
    THEME_FEMININE: _FEMININE,
    THEME_CAPPUCCINO: _CAPPUCCINO,
    THEME_LAVENDER: _LAVENDER,
    THEME_LIME: _LIME,
}

# --------------------------------------------------------------------------- #
# Метрики: общая геометрия для всех тем.
# Меняется здесь — меняется во всём приложении.
# --------------------------------------------------------------------------- #

METRICS: Dict[str, str] = {
    "font_family": '"Inter", "Segoe UI", Arial, sans-serif',
    # размеры шрифтов
    "fs_xs": "10px",
    "fs_sm": "12px",
    "fs_base": "13px",
    "fs_lg": "15px",
    "fs_xl": "16px",
    "fs_icon_lg": "22px",
    "fs_icon_xl": "32px",
    # скругления
    "radius": "6px",
    "radius_sm": "4px",
    "radius_line": "2px",
    "radius_scrollbar": "4px",
    "radius_progress": "4px",
    # рамки
    "border_w": "1px",
    "dash_w": "1.5px",
    "dash_w_hover": "2px",
    # отступы-примитивы
    "space_1": "4px",
    "space_2": "2px",
    "space_4": "4px",
    "space_10": "10px",
    # кнопки
    "pad_btn": "6px 16px",
    "pad_btn_primary": "6px 20px",
    "pad_btn_large": "10px 42px",
    "pad_btn_compact": "6px 14px",
    "pad_btn_nav": "6px 14px",
    "pad_nav": "8px 10px",
    "btn_min_h": "24px",
    "btn_min_h_large": "28px",
    "btn_nav_size": "34px",
    # поля ввода
    "pad_input": "6px 10px",
    "pad_input_compact": "5px 8px",
    "input_min_h": "24px",
    "input_min_h_compact": "20px",
    "agency_edit_h": "84px",
    # прочее
    "pad_tooltip": "5px 9px",
    "pad_checkbox": "3px 0px",
    "pad_list_item": "6px 10px",
    "pad_menu_item": "6px 14px",
    "pad_table_item": "6px 8px",
    "pad_combo": "6px 12px",
    "pad_placeholder": "32px 20px",
    "pad_banner": "8px 12px",
    "pad_empty_state": "32px",
    "combo_min_h": "28px",
    "combo_dropdown_w": "28px",
    "indicator_size": "20px",
    "icon_sm": "12px",
    "badge_radius": "13px",
    "pad_ext_badge": "3px 6px",
    "scrollbar_thickness": "8px",
    "scrollbar_min": "24px",
    "splitter_margin": "6px 7px",
    "groupbox_margin_top": "36px",
    "groupbox_pad_top": "10px",
    "groupbox_pad_bottom": "4px",
    "list_item_margin": "2px 0px",
}

# --------------------------------------------------------------------------- #
# Загрузка QSS
# --------------------------------------------------------------------------- #

_TOKEN_RE = re.compile(r"@([a-z0-9_]+)")
_QSS_CACHE: Dict[str, str] = {}


def _project_root() -> str:
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _qss_path() -> str:
    return os.path.join(_project_root(), "assets", "styles", "app.qss")


def _writable_dir(*parts: str) -> str:
    """Каталог для генерируемых ресурсов (иконки индикаторов).

    Всегда в пользовательском профиле: писать в каталог программы нельзя —
    после установки в Program Files он только для чтения.
    """
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        root = os.path.join(base, "Arbitrum", "cache")
    else:
        root = os.path.join(_project_root(), "data", "cache")
    target = os.path.join(root, *parts)
    try:
        os.makedirs(target, exist_ok=True)
        return target
    except OSError:
        fallback = os.path.join(tempfile.gettempdir(), "arbitrum_cache", *parts)
        os.makedirs(fallback, exist_ok=True)
        return fallback


def palette(theme: str = THEME_LIGHT) -> Dict[str, str]:
    """Возвращает палитру темы (с подстановкой светлой по умолчанию)."""
    return PALETTES.get(theme, PALETTES[THEME_LIGHT])


def color(role: str, theme: str = THEME_LIGHT) -> str:
    """Цвет по семантической роли — для мест, где QSS неприменим (QPainter)."""
    return palette(theme).get(role, "#000000")


def _ensure_indicator_icons() -> str:
    """Рисует иконки радио/чекбоксов для всех тем и возвращает каталог.

    Идемпотентно: если файлы уже есть — ничего не делает.
    """
    icons_dir = _writable_dir("icons")
    needed = ["radio_unchecked.png", "checkbox_unchecked.png", "arrow_down_dark.png"]
    for theme_id in THEME_IDS:
        needed.append(f"radio_checked_{theme_id}.png")
        needed.append(f"checkbox_checked_{theme_id}.png")
    if all(os.path.exists(os.path.join(icons_dir, name)) for name in needed):
        return icons_dir
    if QApplication.instance() is None:
        # QPixmap требует QGuiApplication. Вызывающий код получит путь, а
        # генерация произойдёт при первом apply_theme() — кэш QSS до этого
        # не фиксируется (см. build_qss).
        return icons_dir

    surface = palette(THEME_LIGHT)["surface"]
    idle = palette(THEME_LIGHT)["text_subtle"]

    def draw(filename: str, *, shape: str, color_hex: str, checked: bool) -> None:
        """Одна иконка индикатора: круглая (radio) или квадратная (checkbox)."""
        pm = QPixmap(20, 20)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        if shape == "radio":
            p.setPen(QPen(QColor(color_hex), 2))
            p.setBrush(QBrush(QColor(surface)))
            p.drawEllipse(2, 2, 16, 16)
            if checked:
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(color_hex)))
                p.drawEllipse(5, 5, 10, 10)
        else:
            p.setPen(QPen(QColor(color_hex), 1 if checked else 2))
            p.setBrush(QBrush(QColor(color_hex) if checked else QColor(surface)))
            p.drawRoundedRect(2, 2, 16, 16, 4, 4)
            if checked:
                pen = QPen(QColor(surface), 2)
                pen.setCapStyle(Qt.RoundCap)
                pen.setJoinStyle(Qt.RoundJoin)
                p.setPen(pen)
                path = QPainterPath()
                path.moveTo(5.5, 10)
                path.lineTo(8.5, 13.5)
                path.lineTo(14.5, 6.5)
                p.drawPath(path)
        p.end()
        pm.save(os.path.join(icons_dir, filename))

    draw("radio_unchecked.png", shape="radio", color_hex=idle, checked=False)
    draw("checkbox_unchecked.png", shape="checkbox", color_hex=idle, checked=False)
    for theme_id in THEME_IDS:
        accent_hex = palette(theme_id)["accent"]
        draw(f"radio_checked_{theme_id}.png", shape="radio", color_hex=accent_hex, checked=True)
        draw(f"checkbox_checked_{theme_id}.png", shape="checkbox", color_hex=accent_hex, checked=True)

    # Стрелка выпадающего списка.
    pm = QPixmap(16, 16)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(palette(THEME_LIGHT)["text_muted"]), 2)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    p.setPen(pen)
    path = QPainterPath()
    path.moveTo(4, 6)
    path.lineTo(8, 10)
    path.lineTo(12, 6)
    p.drawPath(path)
    p.end()
    pm.save(os.path.join(icons_dir, "arrow_down_dark.png"))
    return icons_dir


def build_qss(theme: str = THEME_LIGHT) -> str:
    """Собирает итоговый QSS: подставляет цвета темы, метрики и путь к иконкам."""
    theme = theme if theme in PALETTES else THEME_LIGHT
    icons_dir = _ensure_indicator_icons()
    icons_ready = bool(os.listdir(icons_dir)) if os.path.isdir(icons_dir) else False
    if theme in _QSS_CACHE and icons_ready:
        return _QSS_CACHE[theme]

    with open(_qss_path(), "r", encoding="utf-8") as fh:
        template = fh.read()

    values: Dict[str, str] = {}
    values.update(METRICS)
    values.update(palette(theme))
    values["theme"] = theme
    values["icons_dir"] = icons_dir.replace("\\", "/")

    missing = set()

    def replace(match: re.Match) -> str:
        key = match.group(1)
        if key in values:
            return values[key]
        missing.add(key)
        return match.group(0)

    result = _TOKEN_RE.sub(replace, template)
    if missing:
        # Незаполненный токен — ошибка разработчика, а не повод молча рисовать
        # чёрный прямоугольник. Падаем громко, но не ломаем запуск приложения.
        raise KeyError(f"Неизвестные токены в app.qss: {sorted(missing)}")

    if icons_ready:
        _QSS_CACHE[theme] = result
    return result


_current_theme = THEME_LIGHT


def apply_theme(app: QApplication | None, theme: str = THEME_LIGHT) -> str:
    """Применяет тему ко всему приложению. Возвращает фактическое имя темы."""
    global _current_theme
    theme = theme if theme in PALETTES else THEME_LIGHT
    app = app or QApplication.instance()
    if app is None:
        _current_theme = theme
        return theme
    try:
        qss = build_qss(theme)
    except KeyError:
        # Битый QSS не должен оставлять пользователя без интерфейса:
        # оставляем предыдущий стиль и пишем ошибку в журнал.
        logger.exception("Не удалось собрать QSS для темы %s", theme)
        return _current_theme
    _current_theme = theme
    app.setStyleSheet(qss)
    return theme


def repolish(widget) -> None:
    """Переприменяет стиль к виджету после смены динамического свойства."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def get_app_icon() -> QIcon:
    """Иконка приложения (работает и из исходников, и из собранного бандла)."""
    base_dir = _project_root()
    ico_path = os.path.join(base_dir, "assets", "app_icon.ico")
    png_path = os.path.join(base_dir, "assets", "app_icon.png")
    icon = QIcon()
    if os.path.exists(ico_path):
        icon.addFile(ico_path)
    if os.path.exists(png_path):
        icon.addFile(png_path)
    return icon


# --------------------------------------------------------------------------- #
# Фоновые рисунки
# --------------------------------------------------------------------------- #

class BlobBackgroundPainter:
    """Градиент + мягкие размытые пятна. Используется тремя темами."""

    def __init__(self, stops, seed: int, count: int = 16,
                 rx_range=(90, 220), ry_range=(60, 140), opacity=(0.18, 0.32)):
        self.stops = stops
        rng = random.Random(seed)
        self.blobs = [
            {
                "x_rel": rng.uniform(0.05, 0.95),
                "y_rel": rng.uniform(0.05, 0.95),
                "rx": rng.uniform(*rx_range),
                "ry": rng.uniform(*ry_range),
                "opacity": rng.uniform(*opacity),
            }
            for _ in range(count)
        ]

    def draw(self, painter: QPainter, rect: QRectF) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        grad = QLinearGradient(0, 0, rect.width() * 0.4, rect.height())
        for pos, hex_color in self.stops:
            grad.setColorAt(pos, QColor(hex_color))
        painter.fillRect(rect, grad)

        w, h = rect.width(), rect.height()
        for b in self.blobs:
            cx, cy = b["x_rel"] * w, b["y_rel"] * h
            alpha = int(b["opacity"] * 255)
            radial = QRadialGradient(cx, cy, b["rx"])
            radial.setColorAt(0.0, QColor(255, 255, 255, alpha))
            radial.setColorAt(0.65, QColor(255, 255, 255, int(alpha * 0.4)))
            radial.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(radial))
            painter.drawEllipse(QPointF(cx, cy), b["rx"], b["ry"])
        painter.restore()


# Параметры фонов «градиент + пятна»: стопы, seed и необязательные правки.
_BLOB_BACKGROUNDS = {
    THEME_LIGHT: {
        "stops": [(0.0, "#DDF2FD"), (0.35, "#BAE6FD"), (0.70, "#A5D8F3"), (1.0, "#C9E7F8")],
        "seed": 123,
        "rx_range": (120, 280),
    },
    THEME_CAPPUCCINO: {
        "stops": [(0.0, "#F5EBE1"), (0.35, "#E8D8C8"), (0.70, "#DCC7B5"), (1.0, "#E4D3C2")],
        "seed": 101,
    },
    THEME_LAVENDER: {
        "stops": [(0.0, "#F3E8FF"), (0.35, "#E9D5FF"), (0.70, "#DDD6FE"), (1.0, "#E0E7FF")],
        "seed": 202,
    },
}


class FeminineBackgroundPainter:
    """Градиент с акварельными сердцами, цветами и боке."""

    _COLOR_PAIRS = (
        ("#FF8CAA", "#FFD2E6"),
        ("#FFA0C3", "#FFC8DC"),
        ("#FF78A0", "#FFB4D2"),
        ("#FFAFCC", "#FF8FAB"),
    )

    def __init__(self):
        rng = random.Random(42)
        self.elements = []
        for _ in range(22):
            inner, outer = rng.choice(self._COLOR_PAIRS)
            self.elements.append({
                "kind": rng.choice(["heart", "flower", "bokeh"]),
                "x_rel": rng.uniform(0.04, 0.96),
                "y_rel": rng.uniform(0.04, 0.96),
                "size": rng.uniform(80, 180),
                "opacity": rng.uniform(0.24, 0.40),
                "angle": rng.uniform(0, 360),
                "inner": QColor(inner),
                "outer": QColor(outer),
            })

    def draw(self, painter: QPainter, rect: QRectF) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        grad = QLinearGradient(0, 0, rect.width(), rect.height())
        for pos, hex_color in [(0.0, "#FFC3D4"), (0.35, "#FFAFC8"), (0.70, "#FFCDDE"), (1.0, "#FFB6CE")]:
            grad.setColorAt(pos, QColor(hex_color))
        painter.fillRect(rect, grad)

        w, h = rect.width(), rect.height()
        for el in self.elements:
            cx, cy = el["x_rel"] * w, el["y_rel"] * h
            size = el["size"]
            alpha = int(el["opacity"] * 255)

            radial = QRadialGradient(cx, cy, size / 1.3)
            c1 = QColor(el["inner"])
            c1.setAlpha(alpha)
            c2 = QColor(el["outer"])
            c2.setAlpha(int(alpha * 0.45))
            c3 = QColor(el["outer"])
            c3.setAlpha(0)
            radial.setColorAt(0.0, c1)
            radial.setColorAt(0.65, c2)
            radial.setColorAt(1.0, c3)

            painter.save()
            painter.translate(cx, cy)
            painter.rotate(el["angle"])
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(radial))

            path = QPainterPath()
            if el["kind"] == "heart":
                hs = size / 2.0
                path.moveTo(0, hs * 0.4)
                path.cubicTo(-hs, -hs * 0.4, -hs * 0.8, -hs * 0.9, 0, -hs * 0.3)
                path.cubicTo(hs * 0.8, -hs * 0.9, hs, -hs * 0.4, 0, hs * 0.4)
                painter.drawPath(path)
            elif el["kind"] == "flower":
                petals = 5
                r_petal = size / 2.2
                for p_idx in range(petals):
                    a = (p_idx * 2 * math.pi) / petals
                    path.addEllipse(
                        QPointF(math.cos(a) * (r_petal * 0.5), math.sin(a) * (r_petal * 0.5)),
                        r_petal * 0.55,
                        r_petal * 0.55,
                    )
                painter.drawPath(path)
            else:
                painter.drawEllipse(QPointF(0, 0), size / 2.0, size / 2.0)
            painter.restore()

        painter.restore()


class SolidBackgroundPainter:
    """Ровная одноцветная подложка без градиентов — минималистичные темы.

    Карточки белые, поэтому фон окна остаётся нейтральным (``dialog_bg``):
    никаких пятен и градиентов, только чистый цвет темы.
    """

    def __init__(self, color_hex: str):
        self._color = QColor(color_hex)

    def draw(self, painter: QPainter, rect: QRectF) -> None:
        painter.fillRect(rect, self._color)


# Темы с ровным фоном: роль палитры, цвет которой идёт в подложку окна.
_SOLID_BACKGROUNDS = {THEME_LIME: "dialog_bg"}


def make_background_painter(theme: str):
    """Возвращает painter фона для темы (светлая — по умолчанию)."""
    if theme == THEME_FEMININE:
        return FeminineBackgroundPainter()
    if theme in _SOLID_BACKGROUNDS:
        return SolidBackgroundPainter(palette(theme)[_SOLID_BACKGROUNDS[theme]])
    return BlobBackgroundPainter(**_BLOB_BACKGROUNDS.get(theme, _BLOB_BACKGROUNDS[THEME_LIGHT]))
