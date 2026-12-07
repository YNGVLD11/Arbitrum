"""Единая система оформления приложения.

Один QSS-файл (``assets/styles/app.qss``) + палитры тем.

Виджеты не задают цвета, отступы и скругления в коде: они получают
``objectName`` (или динамическое свойство), а нужные правила подставляет
единственный файл стилей. Тема меняет только цвета – геометрия общая.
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
# Идентификаторы тем (Небо, Природа, Лаванда, Закат, Ночь)
# --------------------------------------------------------------------------- #

THEME_LIGHT = "light"        # Небо
THEME_LIME = "lime"          # Природа
THEME_LAVENDER = "lavender"  # Лаванда
THEME_SUNSET = "sunset"      # Закат
THEME_DARK = "dark"          # Ночь

# Алиасы для совместимости со старыми ссылками
THEME_FEMININE = THEME_LIGHT
THEME_CAPPUCCINO = THEME_SUNSET

THEME_IDS = (THEME_LIGHT, THEME_LIME, THEME_LAVENDER, THEME_SUNSET, THEME_DARK)

# --------------------------------------------------------------------------- #
# Палитры: только цвета. Ключи одинаковы для всех тем.
# --------------------------------------------------------------------------- #

_LIGHT = {
    # Небо – светлая холодная голубая тема
    "dialog_bg": "#EAF2FC",
    "workspace": "#E5EFFB",
    "sidebar_bg": "#F7FAFF",
    "surface": "#FFFFFF",
    "surface_2": "#F8FAFD",
    "input_bg": "#F8FAFD",
    "surface_hover": "#E8F1FF",
    "surface_hover2": "#DCEAFF",
    "border": "#B8CCE6",
    "border_soft": "#DCE9F9",
    "border_accent": "#B8CCE6",
    "border_hover": "#8CA3C0",
    "btn_bg": "#DCE9FC",
    "btn_bg_hover": "#CBDEFA",
    "btn_bg_pressed": "#B7D0F5",
    "btn_bg_disabled": "#F8FAFD",
    "btn_border": "#A9C3E8",
    "btn_border_hover": "#2864E8",
    "text": "#17243A",
    "text_strong": "#17243A",
    "text_muted": "#65758C",
    "text_subtle": "#65758C",
    "text_disabled": "#9AA9BC",
    "text_nav": "#17243A",
    "text_on_accent": "#FFFFFF",
    "accent": "#2864E8",
    "accent_hover": "#1F55CC",
    "accent_pressed": "#1948B5",
    "accent_text": "#2864E8",
    "tab_active_bg": "#2864E8",
    "tab_inactive_bg": "#D5E4FA",
    "divider": "#C9D9EF",
    "selection_bg": "#E3EDFF",
    "selection_hover": "#DCEAFF",
    "selection_text": "#17243A",
    "glass_strong": "#FFFFFF",
    "tooltip_bg": "#17243A",
    "tooltip_text": "#F7FAFF",
    "tooltip_border": "#65758C",
    "scrollbar_track": "#E5EFFB",
    "scrollbar_handle": "#B5C7DF",
    "scrollbar_handle_hover": "#65758C",
    "progress_track": "#DCE9F9",
    "danger_text": "#D94C5C",
    "danger_bg": "#FDECEF",
    "danger_bg_hover": "#FAD8DE",
    "danger_border": "#F3B6C0",
    "danger_border_hover": "#D94C5C",
    "dash": "#2864E8",
    "success": "#16A34A",
    "success_bg": "#ECFDF3",
    "success_border": "#BBF7D0",
    "warning": "#B45309",
    "warning_bg": "#FFFBEB",
    "warning_border": "#FDE68A",
    "surface_soft": "#F8FAFD",
    "accent_ink": "#1F55CC",
    "accent_outline": "#2864E8",
    "badge_bg": "#2864E8",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#1F55CC",
}

_LIME = {
    # Природа – мягкая светлая зелёная тема (шалфей, мята, молочный)
    "dialog_bg": "#EAF1E8",
    "workspace": "#E5EEE5",
    "sidebar_bg": "#F5F8F2",
    "surface": "#FFFFFF",
    "surface_2": "#F8FAF6",
    "input_bg": "#F8FAF6",
    "surface_hover": "#E7F1E9",
    "surface_hover2": "#D9EADF",
    "border": "#B4D0BE",
    "border_soft": "#DCEBE0",
    "border_accent": "#B4D0BE",
    "border_hover": "#8AA896",
    "btn_bg": "#D9ECDF",
    "btn_bg_hover": "#C7E2D0",
    "btn_bg_pressed": "#B2D6BF",
    "btn_bg_disabled": "#F8FAF6",
    "btn_border": "#A4C9B1",
    "btn_border_hover": "#27875C",
    "text": "#1C3029",
    "text_strong": "#1C3029",
    "text_muted": "#718278",
    "text_subtle": "#718278",
    "text_disabled": "#A1B0A5",
    "text_nav": "#1C3029",
    "text_on_accent": "#FFFFFF",
    "accent": "#27875C",
    "accent_hover": "#20744E",
    "accent_pressed": "#195F40",
    "accent_text": "#27875C",
    "tab_active_bg": "#27875C",
    "tab_inactive_bg": "#D3E6D8",
    "divider": "#C9DED0",
    "selection_bg": "#E1EFE5",
    "selection_hover": "#D9EADF",
    "selection_text": "#1C3029",
    "glass_strong": "#FFFFFF",
    "tooltip_bg": "#1C3029",
    "tooltip_text": "#F5F8F2",
    "tooltip_border": "#718278",
    "scrollbar_track": "#E5EEE5",
    "scrollbar_handle": "#B1C9B9",
    "scrollbar_handle_hover": "#718278",
    "progress_track": "#DCEBE0",
    "danger_text": "#C94F55",
    "danger_bg": "#FCEEEF",
    "danger_bg_hover": "#F8DBDD",
    "danger_border": "#EBB8BC",
    "danger_border_hover": "#C94F55",
    "dash": "#27875C",
    "success": "#27875C",
    "success_bg": "#E9F6EF",
    "success_border": "#B6DFC8",
    "warning": "#B45309",
    "warning_bg": "#FFFBEB",
    "warning_border": "#FDE68A",
    "surface_soft": "#F8FAF6",
    "accent_ink": "#20744E",
    "accent_outline": "#27875C",
    "badge_bg": "#27875C",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#20744E",
}

_DARK = {
    # Ночь – тёмная сине-фиолетовая палитра
    "dialog_bg": "#111525",
    "workspace": "#151A2B",
    "sidebar_bg": "#191E32",
    "surface": "#1D2338",
    "surface_2": "#222840",
    "input_bg": "#222840",
    "surface_hover": "#292D49",
    "surface_hover2": "#353A5B",
    "border": "#3E4566",
    "border_soft": "#282F4A",
    "border_accent": "#3E4566",
    "border_hover": "#5A638F",
    "btn_bg": "#2D3354",
    "btn_bg_hover": "#3A4168",
    "btn_bg_pressed": "#47507E",
    "btn_bg_disabled": "#191E32",
    "btn_border": "#4B537D",
    "btn_border_hover": "#7655E8",
    "text": "#EDF0FA",
    "text_strong": "#EDF0FA",
    "text_muted": "#A0A7C0",
    "text_subtle": "#A0A7C0",
    "text_disabled": "#747C99",
    "text_nav": "#EDF0FA",
    "text_on_accent": "#FFFFFF",
    "accent": "#7655E8",
    "accent_hover": "#6847D5",
    "accent_pressed": "#5939BF",
    "accent_text": "#9E85F5",
    "tab_active_bg": "#7655E8",
    "tab_inactive_bg": "#252B43",
    "divider": "#343954",
    "selection_bg": "#2B2A4B",
    "selection_hover": "#353A5B",
    "selection_text": "#EDF0FA",
    "glass_strong": "#1D2338",
    "tooltip_bg": "#252B43",
    "tooltip_text": "#EDF0FA",
    "tooltip_border": "#4B5278",
    "scrollbar_track": "#151A2B",
    "scrollbar_handle": "#343954",
    "scrollbar_handle_hover": "#4B5278",
    "progress_track": "#252B43",
    "danger_text": "#E45C72",
    "danger_bg": "#321D29",
    "danger_bg_hover": "#422435",
    "danger_border": "#683346",
    "danger_border_hover": "#E45C72",
    "dash": "#7655E8",
    "success": "#34D399",
    "success_bg": "#152E28",
    "success_border": "#225445",
    "warning": "#FBBF24",
    "warning_bg": "#2E2514",
    "warning_border": "#59441D",
    "surface_soft": "#222840",
    "accent_ink": "#9E85F5",
    "accent_outline": "#7655E8",
    "badge_bg": "#7655E8",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#6847D5",
}

_LAVENDER = {
    # Лаванда – светлая сиренево-фиолетовая палитра
    "dialog_bg": "#F3EFFE",
    "workspace": "#ECE5FD",
    "sidebar_bg": "#F9F7FF",
    "surface": "#FFFFFF",
    "surface_2": "#F8F5FF",
    "input_bg": "#FAF8FF",
    "surface_hover": "#EAE2FE",
    "surface_hover2": "#DDD0FC",
    "border": "#C8B8F4",
    "border_soft": "#E2D9FB",
    "border_accent": "#C8B8F4",
    "border_hover": "#9D84E8",
    "btn_bg": "#E6DCFD",
    "btn_bg_hover": "#D6C6FC",
    "btn_bg_pressed": "#C2ADF9",
    "btn_bg_disabled": "#FAF8FF",
    "btn_border": "#BDA8F4",
    "btn_border_hover": "#7C3AED",
    "text": "#1E1B4B",
    "text_strong": "#1E1B4B",
    "text_muted": "#5E508A",
    "text_subtle": "#5E508A",
    "text_disabled": "#9D91C4",
    "text_nav": "#1E1B4B",
    "text_on_accent": "#FFFFFF",
    "accent": "#7C3AED",
    "accent_hover": "#6D28D9",
    "accent_pressed": "#5B21B6",
    "accent_text": "#6D28D9",
    "tab_active_bg": "#7C3AED",
    "tab_inactive_bg": "#DFD4FC",
    "divider": "#C8B8F4",
    "selection_bg": "#EAE2FE",
    "selection_hover": "#DDD0FC",
    "selection_text": "#1E1B4B",
    "glass_strong": "#FFFFFF",
    "tooltip_bg": "#1E1B4B",
    "tooltip_text": "#F9F7FF",
    "tooltip_border": "#5E508A",
    "scrollbar_track": "#ECE5FD",
    "scrollbar_handle": "#BCA8F0",
    "scrollbar_handle_hover": "#7C3AED",
    "progress_track": "#DFD4FC",
    "danger_text": "#D94C5C",
    "danger_bg": "#FDECEF",
    "danger_bg_hover": "#FAD8DE",
    "danger_border": "#F3B6C0",
    "danger_border_hover": "#D94C5C",
    "dash": "#7C3AED",
    "success": "#16A34A",
    "success_bg": "#ECFDF3",
    "success_border": "#BBF7D0",
    "warning": "#B45309",
    "warning_bg": "#FFFBEB",
    "warning_border": "#FDE68A",
    "surface_soft": "#FAF8FF",
    "accent_ink": "#6D28D9",
    "accent_outline": "#7C3AED",
    "badge_bg": "#7C3AED",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#6D28D9",
}

_SUNSET = {
    # Закат – тёплая уютная палитра: кремовый, песочный, персиковый, терракотовый
    "dialog_bg": "#F8EFE6",
    "workspace": "#F3E6D8",
    "sidebar_bg": "#FCF7F1",
    "surface": "#FFFFFF",
    "surface_2": "#FAF3EC",
    "input_bg": "#FBF7F2",
    "surface_hover": "#F4E4D6",
    "surface_hover2": "#EBD4C0",
    "border": "#DFC9B4",
    "border_soft": "#EFE2D5",
    "border_accent": "#DFC9B4",
    "border_hover": "#C29E80",
    "btn_bg": "#EFE0D0",
    "btn_bg_hover": "#E6CEB8",
    "btn_bg_pressed": "#DCBC9F",
    "btn_bg_disabled": "#FAF3EC",
    "btn_border": "#D8BFA7",
    "btn_border_hover": "#C2654A",
    "text": "#33211B",
    "text_strong": "#281914",
    "text_muted": "#7A5C50",
    "text_subtle": "#7A5C50",
    "text_disabled": "#A88E83",
    "text_nav": "#33211B",
    "text_on_accent": "#FFFFFF",
    "accent": "#C2654A",
    "accent_hover": "#AD5339",
    "accent_pressed": "#94432C",
    "accent_text": "#B2573D",
    "tab_active_bg": "#C2654A",
    "tab_inactive_bg": "#EAD8C7",
    "divider": "#DFC9B4",
    "selection_bg": "#F6E4D5",
    "selection_hover": "#EED4BF",
    "selection_text": "#33211B",
    "glass_strong": "#FFFFFF",
    "tooltip_bg": "#33211B",
    "tooltip_text": "#FCF7F1",
    "tooltip_border": "#7A5C50",
    "scrollbar_track": "#F3E6D8",
    "scrollbar_handle": "#D4B69C",
    "scrollbar_handle_hover": "#C2654A",
    "progress_track": "#EAD8C7",
    "danger_text": "#C93B4B",
    "danger_bg": "#FDECEE",
    "danger_bg_hover": "#FAD8DC",
    "danger_border": "#F2B8BF",
    "danger_border_hover": "#C93B4B",
    "dash": "#D99473",
    "success": "#27875C",
    "success_bg": "#E9F6EF",
    "success_border": "#B6DFC8",
    "warning": "#B45309",
    "warning_bg": "#FFFBEB",
    "warning_border": "#FDE68A",
    "surface_soft": "#FAF3EC",
    "accent_ink": "#AD5339",
    "accent_outline": "#C2654A",
    "badge_bg": "#C2654A",
    "badge_text": "#FFFFFF",
    "badge_bg_selected": "#AD5339",
}

PALETTES: Dict[str, Dict[str, str]] = {
    THEME_LIGHT: _LIGHT,
    THEME_LIME: _LIME,
    THEME_LAVENDER: _LAVENDER,
    THEME_SUNSET: _SUNSET,
    THEME_DARK: _DARK,
}

# --------------------------------------------------------------------------- #
# Метрики: общая геометрия для всех тем.
# Меняется здесь – меняется во всём приложении.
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

    Всегда в пользовательском профиле: писать в каталог программы нельзя –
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
    """Цвет по семантической роли – для мест, где QSS неприменим (QPainter)."""
    return palette(theme).get(role, "#000000")


def _ensure_indicator_icons() -> str:
    """Рисует иконки радио/чекбоксов/стрелок для всех тем и возвращает каталог."""
    icons_dir = _writable_dir("icons")
    needed = []
    for theme_id in THEME_IDS:
        needed.extend([
            f"radio_unchecked_{theme_id}.png",
            f"checkbox_unchecked_{theme_id}.png",
            f"radio_checked_{theme_id}.png",
            f"checkbox_checked_{theme_id}.png",
            f"arrow_down_{theme_id}.png",
        ])
    if all(os.path.exists(os.path.join(icons_dir, name)) for name in needed):
        return icons_dir
    if QApplication.instance() is None:
        return icons_dir

    def draw(filename: str, *, shape: str, border_hex: str, fill_hex: str, check_hex: str, checked: bool) -> None:
        pm = QPixmap(20, 20)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        if shape == "radio":
            p.setPen(QPen(QColor(border_hex), 2))
            p.setBrush(QBrush(QColor(fill_hex)))
            p.drawEllipse(2, 2, 16, 16)
            if checked:
                p.setPen(Qt.NoPen)
                p.setBrush(QBrush(QColor(border_hex)))
                p.drawEllipse(5, 5, 10, 10)
        else:
            p.setPen(QPen(QColor(border_hex), 1.5 if checked else 2))
            p.setBrush(QBrush(QColor(border_hex) if checked else QColor(fill_hex)))
            p.drawRoundedRect(2, 2, 16, 16, 4, 4)
            if checked:
                pen = QPen(QColor(check_hex), 2)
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

    for theme_id in THEME_IDS:
        pal = palette(theme_id)
        accent_hex = pal["accent"]
        idle_border = pal["text_disabled"]
        idle_fill = pal["input_bg"]
        check_hex = pal["text_on_accent"]

        draw(f"radio_unchecked_{theme_id}.png", shape="radio", border_hex=idle_border, fill_hex=idle_fill, check_hex=check_hex, checked=False)
        draw(f"checkbox_unchecked_{theme_id}.png", shape="checkbox", border_hex=idle_border, fill_hex=idle_fill, check_hex=check_hex, checked=False)
        draw(f"radio_checked_{theme_id}.png", shape="radio", border_hex=accent_hex, fill_hex=idle_fill, check_hex=check_hex, checked=True)
        draw(f"checkbox_checked_{theme_id}.png", shape="checkbox", border_hex=accent_hex, fill_hex=idle_fill, check_hex=check_hex, checked=True)

        # Стрелка выпадающего списка
        pm = QPixmap(16, 16)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor(pal["text_muted"]), 2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(4, 6)
        path.lineTo(8, 10)
        path.lineTo(12, 6)
        p.drawPath(path)
        p.end()
        pm.save(os.path.join(icons_dir, f"arrow_down_{theme_id}.png"))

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
        # Незаполненный токен – ошибка разработчика, а не повод молча рисовать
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
    """Ровная одноцветная подложка без градиентов – минималистичные темы.

    Карточки белые, поэтому фон окна остаётся нейтральным (``dialog_bg``):
    никаких пятен и градиентов, только чистый цвет темы.
    """

    def __init__(self, color_hex: str):
        self._color = QColor(color_hex)

    def draw(self, painter: QPainter, rect: QRectF) -> None:
        painter.fillRect(rect, self._color)


# Все три темы (Небо, Природа, Ночь) используют ровный фон dialog_bg.
def make_background_painter(theme: str):
    """Возвращает painter фона для темы."""
    return SolidBackgroundPainter(palette(theme)["dialog_bg"])
