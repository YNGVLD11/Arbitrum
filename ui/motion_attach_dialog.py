import html
import os
import hashlib
import shutil
import tempfile
from datetime import datetime
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QPixmap, QPainter, QPen, QColor, QFont, QPainterPath, QFontDatabase
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QLineEdit, QListWidget, QTextEdit, QSplitter, QFrame,
    QMessageBox
)
from docx import Document
from docx.shared import Cm
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from core.docx_render import replace_placeholders
from core.logging_setup import get_logger
from core.paths import get_debtor_dir, build_doc_filename, unique_filepath
from core.publications_generator import format_short_fio
from ui.inquiry_success_dialog import InquirySuccessDialog
from ui.settings_dialog import AppSettings
from ui.themes import get_app_icon

logger = get_logger(__name__)


def generate_debtor_signature_png(debtor_fio: str, out_dir: str) -> str:
    """Генерирует изображение рукописной подписи должника на прозрачном PNG.

    Файл создаётся во временном каталоге диалога и удаляется при его закрытии:
    раньше он навсегда оставался в %TEMP% с предсказуемым именем.
    """
    fio = (debtor_fio or "Должник").strip()
    parts = fio.split()
    if len(parts) >= 2:
        sig_text = f"{parts[0][0].upper()} {parts[1][:3]}"
    elif parts:
        sig_text = parts[0][:4]
    else:
        sig_text = "Д"

    h = int(hashlib.md5(fio.encode("utf-8")).hexdigest()[:8], 16)
    angle = -14 + (h % 9)  # наклон от -14 до -6 градусов

    w, height = 260, 140
    pm = QPixmap(w, height)
    pm.fill(Qt.transparent)

    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.TextAntialiasing, True)

    # Выбираем рукописный шрифт из доступных в Windows
    available = set(QFontDatabase.families())
    font_name = "Segoe Script"
    for candidate in ("Monotype Corsiva", "Gabriola", "Segoe Script", "Mistral", "Times New Roman"):
        if candidate in available:
            font_name = candidate
            break

    pen_color = QColor("#111827")
    p.setPen(QPen(pen_color, 1.8, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))

    # Рисуем овальный росчерк-петлю вокруг подписи
    loop_path = QPainterPath()
    loop_path.moveTo(w * 0.68, height * 0.78)
    loop_path.cubicTo(w * 0.15, height * 0.98, w * 0.04, height * 0.55, w * 0.28, height * 0.25)
    loop_path.cubicTo(w * 0.58, height * 0.02, w * 0.96, height * 0.08, w * 0.88, height * 0.52)
    loop_path.cubicTo(w * 0.84, height * 0.68, w * 0.76, height * 0.74, w * 0.66, height * 0.72)
    p.drawPath(loop_path)

    # Рисуем текст инициалов под углом
    p.save()
    p.translate(w * 0.50, height * 0.54)
    p.rotate(angle)
    font = QFont(font_name, 40)
    font.setItalic(True)
    p.setFont(font)
    p.drawText(QRectF(-110, -45, 220, 90), Qt.AlignCenter, sig_text)
    p.restore()

    p.end()

    sig_hash = hashlib.md5(fio.encode("utf-8")).hexdigest()[:10]
    out_path = os.path.join(out_dir, f"debtor_signature_{sig_hash}.png")
    pm.save(out_path, "PNG")
    return out_path


def _remove_table_borders(table):
    """Убирает все границы у таблицы в Word."""
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for b_name in ("top", "left", "bottom", "right", "insideH", "insideV"):
        b = OxmlElement(f"w:{b_name}")
        b.set(qn("w:val"), "none")
        borders.append(b)
    tbl_pr.append(borders)


class MotionAttachDialog(QDialog):
    """Модальное окно создания ходатайства о приобщении документов к материалам дела."""

    def __init__(self, debtor_data: dict, settings: AppSettings, def_date: str = "", parent=None):
        super().__init__(parent)
        self.debtor_data = debtor_data or {}
        self.settings = settings
        self.def_date = (def_date or "").strip()

        fio = self.debtor_data.get("full_name") or self.debtor_data.get("debtor_fio") or "Должник"
        case_num = self.debtor_data.get("case_number") or ""
        # Временный каталог диалога: в нём лежит только изображение подписи,
        # он удаляется при закрытии окна.
        self._tmp_dir = tempfile.mkdtemp(prefix="arbitrum_motion_")
        self._sig_path = generate_debtor_signature_png(fio, self._tmp_dir)

        self.setWindowTitle(f"Ходатайство о приобщении — {case_num or fio}")
        self.setWindowIcon(get_app_icon())
        self.resize(960, 640)
        self.setMinimumSize(780, 520)

        self._init_ui()
        self._update_preview()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setHandleWidth(12)

        # Левая панель: дата определения и список документов
        left_frame = QFrame()
        left_layout = QVBoxLayout(left_frame)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(10)

        lbl_date = QLabel("Дата определения суда:")
        lbl_date.setObjectName("fieldLabel")
        left_layout.addWidget(lbl_date)

        self.edit_date = QLineEdit(self.def_date)
        self.edit_date.setPlaceholderText("Например: 01.01.2026")
        self.edit_date.textChanged.connect(self._update_preview)
        left_layout.addWidget(self.edit_date)

        lbl_docs = QLabel("Список прикладываемых документов:")
        lbl_docs.setObjectName("fieldLabel")
        left_layout.addWidget(lbl_docs)

        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        self.edit_doc = QLineEdit()
        self.edit_doc.setPlaceholderText("Введите название документа и нажмите Enter...")
        self.edit_doc.returnPressed.connect(self._add_doc)
        add_row.addWidget(self.edit_doc, 1)

        self.btn_add = QPushButton("Добавить")
        self.btn_add.setObjectName("primaryButton")
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.clicked.connect(self._add_doc)
        add_row.addWidget(self.btn_add)
        left_layout.addLayout(add_row)

        self.list_docs = QListWidget()
        left_layout.addWidget(self.list_docs, 1)

        list_btns = QHBoxLayout()
        list_btns.setSpacing(6)
        self.btn_up = QPushButton("Вверх")
        self.btn_down = QPushButton("Вниз")
        self.btn_del = QPushButton("Удалить")
        self.btn_up.clicked.connect(self._move_up)
        self.btn_down.clicked.connect(self._move_down)
        self.btn_del.clicked.connect(self._remove_doc)
        list_btns.addWidget(self.btn_up)
        list_btns.addWidget(self.btn_down)
        list_btns.addStretch(1)
        list_btns.addWidget(self.btn_del)
        left_layout.addLayout(list_btns)

        # Правая панель: предпросмотр документа
        right_frame = QFrame()
        right_layout = QVBoxLayout(right_frame)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)

        lbl_prev = QLabel("Предварительный просмотр:")
        lbl_prev.setObjectName("fieldLabel")
        right_layout.addWidget(lbl_prev)

        self.preview_edit = QTextEdit()
        self.preview_edit.setReadOnly(True)
        right_layout.addWidget(self.preview_edit, 1)

        sig_hint = QLabel(
            "Изображение подписи должника формируется программой автоматически "
            "и вставляется в документ."
        )
        sig_hint.setObjectName("captionLabel")
        sig_hint.setWordWrap(True)
        right_layout.addWidget(sig_hint)

        splitter.addWidget(left_frame)
        splitter.addWidget(right_frame)
        splitter.setSizes([420, 520])
        root.addWidget(splitter, 1)

        # Подвал
        footer = QHBoxLayout()
        footer.addStretch(1)
        self.btn_cancel = QPushButton("Отмена")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_generate = QPushButton("Сформировать (.docx)")
        self.btn_generate.setObjectName("primaryButton")
        self.btn_generate.setFixedHeight(36)
        self.btn_generate.setCursor(Qt.PointingHandCursor)
        self.btn_generate.clicked.connect(self._generate_docx)
        footer.addWidget(self.btn_cancel)
        footer.addWidget(self.btn_generate)
        root.addLayout(footer)

    def _add_doc(self):
        text = self.edit_doc.text().strip()
        if not text:
            return
        self.list_docs.addItem(text)
        self.edit_doc.clear()
        self._update_preview()

    def _remove_doc(self):
        row = self.list_docs.currentRow()
        if row >= 0:
            self.list_docs.takeItem(row)
            self._update_preview()

    def _move_up(self):
        row = self.list_docs.currentRow()
        if row > 0:
            item = self.list_docs.takeItem(row)
            self.list_docs.insertItem(row - 1, item)
            self.list_docs.setCurrentRow(row - 1)
            self._update_preview()

    def _move_down(self):
        row = self.list_docs.currentRow()
        if 0 <= row < self.list_docs.count() - 1:
            item = self.list_docs.takeItem(row)
            self.list_docs.insertItem(row + 1, item)
            self.list_docs.setCurrentRow(row + 1)
            self._update_preview()

    def _get_docs_list(self):
        return [self.list_docs.item(i).text() for i in range(self.list_docs.count())]

    def _build_text_parts(self):
        raw = self.debtor_data.get("parsed_raw") or {}
        court = self.debtor_data.get("court_name") or raw.get("court_name") or "Арбитражный суд"
        case_num = self.debtor_data.get("case_number") or raw.get("case_number") or "___"
        debtor_fio = self.debtor_data.get("full_name") or raw.get("debtor_fio") or "___"
        debtor_inn = self.debtor_data.get("inn") or raw.get("debtor_inn") or ""
        debtor_snils = self.debtor_data.get("snils") or raw.get("debtor_snils") or ""
        debtor_addr = self.debtor_data.get("address") or raw.get("debtor_address") or ""
        debtor_short = format_short_fio(debtor_fio)

        def_date = self.edit_date.text().strip() or "___.___.2026"
        docs = self._get_docs_list()

        return {
            "court": court,
            "case_num": case_num,
            "debtor_fio": debtor_fio,
            "debtor_inn": debtor_inn,
            "debtor_snils": debtor_snils,
            "debtor_addr": debtor_addr,
            "debtor_short": debtor_short,
            "def_date": def_date,
            "docs": docs,
        }

    def _update_preview(self):
        p = self._build_text_parts()
        docs_html = ""
        if p["docs"]:
            docs_html = "".join(f"<p style='margin: 4px 0;'>{html.escape(d)}</p>" for d in p["docs"])
        else:
            docs_html = "<p style='font-style: italic;'>[Список документов пуст — добавьте слева или впишите в Word]</p>"

        sig_url = self._sig_path.replace("\\", "/")
        inn_line = f"ИНН {html.escape(p['debtor_inn'])}<br>" if p["debtor_inn"] else ""
        snils_line = f"СНИЛС {html.escape(p['debtor_snils'])}<br>" if p["debtor_snils"] else ""
        addr_line = f"Адрес: {html.escape(p['debtor_addr'])}" if p["debtor_addr"] else ""

        html_out = f"""
        <div style='font-family: "Times New Roman", serif; font-size: 13px; line-height: 1.45; padding: 12px;'>
            <table style='width: 100%; border-collapse: collapse; margin-bottom: 14px;'>
                <tr>
                    <td style='width: 22%; vertical-align: top;'></td>
                    <td style='width: 78%; vertical-align: top;'>В {html.escape(p['court'])}</td>
                </tr>
                <tr>
                    <td style='vertical-align: top; padding-top: 6px;'>Должник:</td>
                    <td style='vertical-align: top; padding-top: 6px;'>
                        {html.escape(p['debtor_fio'])}<br>
                        {inn_line}
                        {snils_line}
                        {addr_line}
                    </td>
                </tr>
                <tr>
                    <td style='vertical-align: top; padding-top: 6px;'></td>
                    <td style='vertical-align: top; padding-top: 6px;'>Дело № {html.escape(p['case_num'])}</td>
                </tr>
            </table>

            <div style='text-align: center; font-weight: bold; margin: 16px 0 12px 0;'>
                ХОДАТАЙСТВО<br>
                о приобщении к делу дополнительных документов
            </div>

            <p style='text-align: justify; margin-bottom: 8px;'>
                Во исполнение определения суда от {html.escape(p['def_date'])} прошу приобщить к материалам дела следующие документы.
            </p>
            {docs_html}

            <div style='margin-top: 18px;'>
                <img src="file:///{sig_url}" width="130" height="70" /><br>
                Должник:<br>
                ______________________/{html.escape(p['debtor_short'])}
            </div>
        </div>
        """
        self.preview_edit.setHtml(html_out)

    def _generate_docx(self):
        p = self._build_text_parts()
        base_dir = self.settings.resolve_output_dir()
        if not base_dir:
            QMessageBox.critical(
                self, "Каталог недоступен",
                "Не удалось определить папку для сохранения. Проверьте путь в настройках."
            )
            return

        case_clean = "" if p["case_num"] == "___" else p["case_num"]
        debtor_fio = "" if p["debtor_fio"] == "___" else p["debtor_fio"]
        target_dir = get_debtor_dir(
            base_dir, debtor_fio or "Должник", case_clean, subfolder="Ходатайства", create=True
        )
        today_str = datetime.now().strftime("%d.%m.%Y")
        filename = build_doc_filename("Ходатайство о приобщении", debtor_fio, ".docx", date_str=today_str)
        save_path = unique_filepath(target_dir, filename)

        try:
            tpl_path = _motion_template_path()
            if not os.path.exists(tpl_path):
                raise FileNotFoundError(f"Шаблон ходатайства не найден: {tpl_path}")

            doc = Document(tpl_path)

            docs = p["docs"] or [""]
            first_item = f"1. {docs[0]}" if len(docs) > 1 else docs[0]

            mapping = {
                "COURT_NAME": p["court"],
                "COURT_ADDRESS": "",
                "DEBTOR_FIO": p["debtor_fio"],
                "DEBTOR_INN": p["debtor_inn"],
                "DEBTOR_SNILS": p["debtor_snils"],
                "DEBTOR_ADDRESS": p["debtor_addr"],
                "CASE_NUMBER": p["case_num"],
                "DEFINITION_DATE": p["def_date"],
                "DEBTOR_SHORT_FIO": p["debtor_short"],
                "DOCUMENT_ITEM": first_item,
            }
            leftover = replace_placeholders(doc, mapping)
            if leftover:
                logger.warning("Незаполненные плейсхолдеры в ходатайстве: %s", sorted(leftover))

            # Остальные документы списка — отдельными абзацами с тем же стилем.
            anchor = next((par for par in doc.paragraphs if par.text.strip() == first_item.strip()), None)
            if anchor is not None and len(docs) > 1:
                anchor_p = anchor._p
                for idx, item in enumerate(docs[1:], start=2):
                    new_par = anchor.insert_paragraph_before(f"{idx}. {item}")
                    anchor_p.addnext(new_par._p)
                    anchor_p = new_par._p
                    if anchor.style:
                        new_par.style = anchor.style
                    new_par.paragraph_format.left_indent = anchor.paragraph_format.left_indent
                    new_par.paragraph_format.first_line_indent = anchor.paragraph_format.first_line_indent

            _insert_signature(doc, self._sig_path)

            doc.save(save_path)
            dlg = InquirySuccessDialog(
                output_dir=target_dir,
                inquiries_count=1,
                parent=self,
                title_text="Ходатайство успешно сформировано!",
                subtitle_text=f"Файл сохранён: {os.path.basename(save_path)}",
            )
            dlg.setWindowTitle("Ходатайство сформировано — Арбитрум")
            dlg.exec()
            self.accept()
        except PermissionError:
            logger.warning("Файл ходатайства занят другой программой: %s", save_path)
            QMessageBox.warning(
                self, "Файл занят",
                "Не удалось сохранить ходатайство: файл открыт в другой программе (Word).\n"
                "Закройте его и попробуйте снова."
            )
        except Exception as e:  # noqa: BLE001 - сообщаем пользователю, а не падаем
            logger.exception("Не удалось сформировать ходатайство")
            QMessageBox.critical(self, "Ошибка", f"Не удалось сохранить документ:\n{e}")

    def closeEvent(self, event):
        self._cleanup()
        super().closeEvent(event)

    def done(self, result):
        self._cleanup()
        super().done(result)

    def _cleanup(self):
        """Удаляет временный каталог с изображением подписи."""
        tmp_dir = getattr(self, "_tmp_dir", "")
        if tmp_dir and os.path.isdir(tmp_dir):
            shutil.rmtree(tmp_dir, ignore_errors=True)
            self._tmp_dir = ""


def _motion_template_path() -> str:
    """Путь к шаблону ходатайства (исходники и собранный бандл)."""
    import sys

    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", "templates", "Ходатайство о приобщении.docx")


def _insert_signature(doc: Document, sig_path: str) -> None:
    """Подставляет изображение подписи в область подписи документа.

    В шаблоне лежит прозрачная заглушка с сохранённым якорем рисунка, поэтому
    подпись встаёт ровно на своё место и не «переезжает».
    """
    if not os.path.exists(sig_path):
        return
    with open(sig_path, "rb") as fh:
        blob = fh.read()

    for rel in doc.part.rels.values():
        if "image" in rel.reltype:
            try:
                rel.target_part._blob = blob
                return
            except Exception:
                logger.warning("Не удалось заменить изображение подписи", exc_info=True)
                return

    # Если в шаблоне не оказалось картинки — добавляем подпись отдельным абзацем.
    try:
        doc.add_paragraph().add_run().add_picture(sig_path, width=Cm(2.6))
    except Exception:
        logger.warning("Не удалось добавить подпись в ходатайство", exc_info=True)
