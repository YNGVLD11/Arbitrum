"""Фоновые иллюстрации сайдбара для каждой темы из assets/sidebar/*.png."""

from __future__ import annotations

import os
import sys
from typing import Dict

import qtawesome as qta
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPainterPath, QPixmap

from ui.themes import (
    THEME_DARK,
    THEME_LAVENDER,
    THEME_LIGHT,
    THEME_LIME,
    THEME_SUNSET,
    color as theme_color,
)

_THEME_FILES = {
    THEME_LIGHT: "sky.png",
    THEME_LIME: "nature.png",
    THEME_LAVENDER: "lavender.png",
    THEME_SUNSET: "sunset.png",
    THEME_DARK: "night.png",
}

_PIXMAP_CACHE: Dict[str, QPixmap] = {}


def _assets_sidebar_dir() -> str:
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    )
    return os.path.join(base, "assets", "sidebar")


def _get_theme_pixmap(theme: str) -> QPixmap | None:
    if theme in _PIXMAP_CACHE:
        pm = _PIXMAP_CACHE[theme]
        return None if pm.isNull() else pm

    filename = _THEME_FILES.get(theme)
    if not filename:
        return None

    path = os.path.join(_assets_sidebar_dir(), filename)
    pm = QPixmap(path) if os.path.isfile(path) else QPixmap()
    _PIXMAP_CACHE[theme] = pm
    return None if pm.isNull() else pm


def get_theme_brand_icon(theme: str) -> QIcon:
    """Тематическая иконка рядом с названием «Арбитрум» в сайдбаре."""
    icon_map = {
        THEME_LIGHT: "mdi6.weather-partly-cloudy",
        THEME_LIME: "mdi6.leaf",
        THEME_LAVENDER: "mdi6.flower-tulip-outline",
        THEME_SUNSET: "mdi6.weather-sunset",
        THEME_DARK: "mdi6.weather-night",
    }
    name = icon_map.get(theme, "mdi6.scale-balance")
    return qta.icon(name, color=theme_color("accent", theme))


def draw_sidebar_artwork(painter: QPainter, rect: QRectF, theme: str) -> None:
    """Рисует PNG-иллюстрацию темы в нижней части сайдбара с сохранением пропорций."""
    pm = _get_theme_pixmap(theme)
    if pm is None or pm.width() <= 0 or pm.height() <= 0:
        return

    w = rect.width()
    h = rect.height()
    if w < 60 or h < 120:
        return

    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

    # Обрезаем строго по внутреннему скруглённому контуру сайдбара
    clip = QPainterPath()
    clip.addRoundedRect(rect.adjusted(1.5, 1.5, -1.5, -1.5), 6.0, 6.0)
    painter.setClipPath(clip)

    # Масштабируем по ширине сайдбара с сохранением пропорций и выравниваем по нижнему краю
    target_w = w - 2.0
    target_h = target_w * (pm.height() / pm.width())
    target_rect = QRectF(1.0, h - target_h - 1.0, target_w, target_h)
    painter.drawPixmap(target_rect, pm, QRectF(pm.rect()))

    painter.restore()
