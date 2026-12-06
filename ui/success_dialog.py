import os
import subprocess
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QMessageBox
)
from core.validator import RussianPostValidator
from core.logging_setup import get_logger
from ui.file_list import format_file_size
from ui.themes import get_app_icon, repolish

logger = get_logger(__name__)


class BuildSuccessDialog(QDialog):
    """
    Диалог успешного завершения сборки отчета с автоматической валидацией
    на соответствие требованиям сервиса zakaznoe.pochta.ru.
    """
    def __init__(self, result_meta: dict, parent=None):
        super().__init__(parent)
        self.result_meta = result_meta
        self.output_path = result_meta.get("output_path", "")

        self.setWindowTitle("Сборка отчёта завершена")
        self.setWindowIcon(get_app_icon())
        self.setMinimumSize(500, 340)
        self.resize(520, 380)
        self.setWindowFlags(Qt.Dialog | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)

        self._init_ui()

    def closeEvent(self, event):
        self.accept()
        event.accept()

    def _init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)

        # Заголовок
        title_layout = QVBoxLayout()
        title_layout.setSpacing(2)

        is_docx = self.output_path.lower().endswith(".docx")
        layout_mode = self.result_meta.get("layout_mode", "2up")

        if is_docx:
            t_txt = "Word-документ успешно собран"
            s_txt = "Документы объединены в единый файл Word (.docx)"
        elif layout_mode == "standard":
            t_txt = "PDF-документ успешно собран"
            s_txt = "Документы объединены по одной странице на лист"
        else:
            t_txt = "PDF-документ успешно собран"
            s_txt = "Файл скомпонован в формате A4 2 страницы на листе"

        title_lbl = QLabel(t_txt)
        title_lbl.setObjectName("dialogTitle")
        title_layout.addWidget(title_lbl)

        sub_lbl = QLabel(s_txt)
        sub_lbl.setObjectName("hintLabel")
        title_layout.addWidget(sub_lbl)
        layout.addLayout(title_layout)

        # Карточка сведений о файле
        card = QFrame()
        card.setObjectName("cardFrame")
        card_layout = QVBoxLayout(card)
        card_layout.setSpacing(4)

        fname = os.path.basename(self.output_path)
        name_lbl = QLabel(f"<b>{fname}</b>")
        card_layout.addWidget(name_lbl)

        sheets = self.result_meta.get("total_sheets", 0)
        pages = self.result_meta.get("total_input_pages", 0) or self.result_meta.get("total_source_pages", 0)
        size = format_file_size(self.result_meta.get("file_size", 0) or self.result_meta.get("output_size_bytes", 0))

        if is_docx or layout_mode == "standard":
            d_txt = f"Страниц: <b>{pages}</b>  •  Размер: <b>{size}</b>"
        else:
            d_txt = f"Листов A4 (2-up): <b>{sheets}</b>  •  Исходных страниц: <b>{pages}</b>  •  Размер: <b>{size}</b>"

        details_lbl = QLabel(d_txt)
        details_lbl.setObjectName("hintLabel")
        card_layout.addWidget(details_lbl)

        path_lbl = QLabel(f"Путь: {self.output_path}")
        path_lbl.setObjectName("captionLabel")
        path_lbl.setWordWrap(True)
        card_layout.addWidget(path_lbl)

        layout.addWidget(card)

        # Блок валидации для сервиса zakaznoe.pochta.ru
        if not is_docx and os.path.isfile(self.output_path):
            val_res = RussianPostValidator.validate_pdf(self.output_path)
            val_card = QFrame()
            val_card.setObjectName("resultCard")
            val_layout = QVBoxLayout(val_card)
            val_layout.setContentsMargins(12, 10, 12, 10)
            val_layout.setSpacing(4)

            if val_res.is_valid and not val_res.warnings:
                val_card.setProperty("state", "ok")
                status_header = QLabel("Соответствие zakaznoe.pochta.ru: подтверждено")
                status_header.setObjectName("resultTitle")
                status_header.setProperty("state", "ok")
                val_layout.addWidget(status_header)

                desc_text = (
                    f"Листов: {val_res.page_count} (лимит 19) • "
                    f"Размер: {val_res.file_size_mb:.2f} МБ (лимит 20 МБ) • "
                    f"Формат: А4 книжный (210 x 297 мм)"
                )
                desc_lbl = QLabel(desc_text)
                desc_lbl.setObjectName("resultBody")
                val_layout.addWidget(desc_lbl)
                repolish(val_card)
                repolish(status_header)
                repolish(desc_lbl)
            elif val_res.is_valid and val_res.warnings:
                val_card.setProperty("state", "warn")
                status_header = QLabel("Соответствие zakaznoe.pochta.ru: предупреждение")
                status_header.setObjectName("resultTitle")
                status_header.setProperty("state", "warn")
                val_layout.addWidget(status_header)

                for w in val_res.warnings:
                    w_lbl = QLabel(w)
                    w_lbl.setObjectName("resultBody")
                    w_lbl.setWordWrap(True)
                    val_layout.addWidget(w_lbl)
                    repolish(w_lbl)
                repolish(val_card)
                repolish(status_header)
            else:
                val_card.setProperty("state", "error")
                status_header = QLabel("Соответствие zakaznoe.pochta.ru: не пройдено")
                status_header.setObjectName("resultTitle")
                status_header.setProperty("state", "error")
                val_layout.addWidget(status_header)

                for err in val_res.errors[:3]:
                    err_lbl = QLabel(f"• {err}")
                    err_lbl.setObjectName("resultBody")
                    err_lbl.setWordWrap(True)
                    val_layout.addWidget(err_lbl)
                    repolish(err_lbl)
                repolish(val_card)
                repolish(status_header)

            layout.addWidget(val_card)

        layout.addStretch()

        # Кнопки действий
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(8)

        self.open_file_btn = QPushButton("Открыть файл")
        self.open_file_btn.setObjectName("primaryButton")
        self.open_file_btn.clicked.connect(self._open_file)
        btn_layout.addWidget(self.open_file_btn)

        self.show_folder_btn = QPushButton("Показать в папке")
        self.show_folder_btn.clicked.connect(self._show_in_folder)
        btn_layout.addWidget(self.show_folder_btn)

        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.accept)
        btn_layout.addWidget(close_btn)

        layout.addLayout(btn_layout)

    def _open_file(self):
        if os.path.exists(self.output_path):
            try:
                os.startfile(os.path.abspath(self.output_path))
            except OSError:
                logger.warning("Не удалось открыть файл: %s", self.output_path, exc_info=True)
                QMessageBox.information(
                    self, "Не удалось открыть",
                    f"Файл создан, но открыть его автоматически не получилось:\n{self.output_path}"
                )
        self.accept()

    def _show_in_folder(self):
        if os.path.exists(self.output_path):
            try:
                subprocess.Popen(["explorer", "/select,", os.path.abspath(self.output_path)])
            except OSError:
                logger.warning("Не удалось открыть проводник: %s", self.output_path, exc_info=True)
        self.accept()
