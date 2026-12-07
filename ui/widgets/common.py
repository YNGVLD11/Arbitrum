"""Общие переиспользуемые UI-виджеты (HintLineEdit, CompleterPopupFilter)."""

from __future__ import annotations

from PySide6.QtCore import Qt, QObject, QEvent, QPoint, QTimer
from PySide6.QtWidgets import QLineEdit


class CompleterPopupFilter(QObject):
    """Привязывает выпадающий список QCompleter строго под целевым QLineEdit."""

    def __init__(self, line_edit: QLineEdit, parent=None):
        super().__init__(parent)
        self.line_edit = line_edit

    def eventFilter(self, obj, event):
        res = super().eventFilter(obj, event)
        if event.type() in (QEvent.Show, QEvent.Resize):
            if self.line_edit and self.line_edit.isVisible():
                pos = self.line_edit.mapToGlobal(QPoint(0, self.line_edit.height() + 2))
                obj.move(pos)
        return res


class HintLineEdit(QLineEdit):
    """QLineEdit с подсказкой при наведении и «умной» маской ввода.

    Маска отображается только когда поле в фокусе или содержит значение,
    оставляя чистый placeholder в пустом состоянии.
    """

    def __init__(self, placeholder: str = "", hint_text: str = "", parent=None):
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.hint_text = hint_text or placeholder
        self.setToolTip(self.hint_text)
        self.setObjectName("formLineEdit")
        self._mask_pattern = ""
        self._empty_mask_text = ""

    def setInputMask(self, mask: str):
        self._mask_pattern = mask or ""
        if self._mask_pattern:
            probe = QLineEdit()
            probe.setInputMask(self._mask_pattern)
            self._empty_mask_text = probe.text()
        else:
            self._empty_mask_text = ""
        if self.hasFocus() or self.has_content():
            super().setInputMask(self._mask_pattern)
        else:
            super().setInputMask("")

    def _is_meaningful(self, raw: str) -> bool:
        if not raw:
            return False
        if self._empty_mask_text and raw == self._empty_mask_text:
            return False
        return any(c.isalnum() for c in raw)

    def has_content(self) -> bool:
        return self._is_meaningful(super().text())

    def text(self) -> str:
        if not self.has_content():
            return ""
        return super().text()

    def setText(self, text):
        val_str = "" if text is None else str(text)
        if self._is_meaningful(val_str):
            if self._mask_pattern and not super().inputMask():
                super().setInputMask(self._mask_pattern)
            super().setText(val_str)
        else:
            if not self.hasFocus() and self._mask_pattern:
                super().setInputMask("")
            super().setText("")

    def mousePressEvent(self, event):
        was_empty = not self.has_content()
        super().mousePressEvent(event)
        if event.button() == Qt.LeftButton and self._mask_pattern and was_empty:
            self.setCursorPosition(0)

    def focusInEvent(self, event):
        if self._mask_pattern and not super().inputMask():
            cur = self.text()
            super().setInputMask(self._mask_pattern)
            if cur:
                super().setText(cur)
        super().focusInEvent(event)
        if self._mask_pattern and not self.has_content():
            QTimer.singleShot(0, lambda: self.setCursorPosition(0))

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if self._mask_pattern and not self.has_content():
            super().setInputMask("")
            super().setText("")
