"""Подстановка значений в шаблоны Word по именованным плейсхолдерам.

Раньше шаблоны заполнялись «по позиции»: ``doc.paragraphs[18]``, ``table.rows[4]``
и поиском строковых якорей вроде «26.06.2026». Любая правка шаблона ломала
генерацию (или, хуже того, записывала ФИО должника в чужую ячейку), а сами
шаблоны содержали реальные персональные данные.

Теперь шаблон содержит ``{{ИМЯ_ПОЛЯ}}``, а код передаёт словарь значений.
Ключи регистронезависимы, лишние пробелы внутри скобок допускаются.
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Set

import docx
from docx.document import Document as DocumentType
from docx.text.paragraph import Paragraph

PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


def _iter_paragraphs(container) -> Iterable[Paragraph]:
    """Обходит абзацы контейнера, включая вложенные таблицы."""
    for paragraph in getattr(container, "paragraphs", []):
        yield paragraph
    for table in getattr(container, "tables", []):
        for row in table.rows:
            for cell in row.cells:
                yield from _iter_paragraphs(cell)


def iter_document_paragraphs(doc: DocumentType) -> Iterable[Paragraph]:
    """Все абзацы документа: тело, таблицы, колонтитулы."""
    yield from _iter_paragraphs(doc)
    for section in doc.sections:
        for part in (section.header, section.footer, section.first_page_header,
                     section.first_page_footer, section.even_page_header,
                     section.even_page_footer):
            if part is not None:
                yield from _iter_paragraphs(part)


def _set_paragraph_text(paragraph: Paragraph, text: str) -> None:
    """Заменяет текст абзаца, сохраняя форматирование первого run."""
    runs = paragraph.runs
    if not runs:
        paragraph.add_run(text)
        return
    runs[0].text = text
    for run in runs[1:]:
        run.text = ""


def render_paragraph(paragraph: Paragraph, mapping: Dict[str, str]) -> bool:
    """Подставляет значения в один абзац. Возвращает True, если что-то заменено."""
    text = paragraph.text
    if "{{" not in text:
        return False

    def _sub(match: re.Match) -> str:
        return mapping.get(match.group(1).upper(), match.group(0))

    new_text = PLACEHOLDER_RE.sub(_sub, text)
    if new_text == text:
        return False
    _set_paragraph_text(paragraph, new_text)
    return True


def replace_placeholders(doc: DocumentType, mapping: Dict[str, str]) -> Set[str]:
    """Подставляет значения по всему документу.

    Ключи словаря можно задавать в любом регистре. Возвращает множество
    плейсхолдеров, которые остались незаполненными — вызывающий код должен
    показать пользователю предупреждение, а не отправлять документ с
    ``{{ДОЛЖНИК}}`` внутри в суд.
    """
    normalized = {str(k).upper(): "" if v is None else str(v) for k, v in mapping.items()}
    for paragraph in iter_document_paragraphs(doc):
        render_paragraph(paragraph, normalized)

    return collect_placeholders(doc)


def collect_placeholders(doc: DocumentType) -> Set[str]:
    """Возвращает имена незаполненных плейсхолдеров документа."""
    found: Set[str] = set()
    for paragraph in iter_document_paragraphs(doc):
        for match in PLACEHOLDER_RE.finditer(paragraph.text):
            found.add(match.group(1).upper())
    return found


def template_placeholders(path: str) -> List[str]:
    """Список плейсхолдеров в файле шаблона (для проверок и тестов)."""
    return sorted(collect_placeholders(docx.Document(path)))


def render_template(template_path: str, output_path: str,
                    mapping: Dict[str, str]) -> Set[str]:
    """Открывает шаблон, подставляет значения и сохраняет результат."""
    doc = docx.Document(template_path)
    leftover = replace_placeholders(doc, mapping)
    doc.save(output_path)
    return leftover
