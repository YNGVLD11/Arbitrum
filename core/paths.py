"""Безопасная работа с файловыми путями.

Имена файлов собираются из ФИО должника, названий судов и пр. — то есть из
данных, пришедших из PDF, картотеки или ручного ввода. Такие строки содержат
символы, недопустимые в Windows (``\\ / : * ? " < > |``), завершающиеся точки
и пробелы, а также имена зарезервированных устройств (``CON``, ``PRN``…).
Без нормализации это даёт ``OSError`` в середине генерации пачки документов.
"""

from __future__ import annotations

import os
import re

# Символы, запрещённые в именах файлов Windows, плюс управляющие символы.
_ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")

# Зарезервированные имена устройств (без учёта расширения).
_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

MAX_NAME_LEN = 120


def safe_filename(name: str, *, max_len: int = MAX_NAME_LEN, default: str = "Документ") -> str:
    """Возвращает имя файла, безопасное для Windows.

    Пустое или полностью «нелегальное» имя заменяется на ``default``.
    Расширение сохраняется, даже если базовое имя пришлось обрезать.
    """
    raw = (name or "").strip()
    if not raw:
        return default

    base, ext = os.path.splitext(raw)
    base = _ILLEGAL.sub("_", base)
    base = _WHITESPACE.sub(" ", base).strip(" .")

    if not base:
        base = default

    stem = base.split(".")[0].upper()
    if stem in _RESERVED:
        base = f"_{base}"

    limit = max(8, max_len - len(ext))
    if len(base) > limit:
        base = base[:limit].rstrip(" .")

    return f"{base}{ext}"


def safe_dir_name(name: str, *, max_len: int = MAX_NAME_LEN, default: str = "Папка") -> str:
    """То же, что :func:`safe_filename`, но для каталога (без расширения)."""
    return safe_filename(name, max_len=max_len, default=default)


# Кодировки, которые реально встречаются в файлах, подготовленных в Windows:
# Блокнот по умолчанию долго сохранял cp1251, Excel — cp1251/cp866.
_TEXT_ENCODINGS = ("utf-8-sig", "utf-8", "cp1251", "cp866")


def read_text_file(path: str) -> str:
    """Читает текстовый файл, перебирая типичные кодировки.

    ``utf-8`` не единственный вариант: карточку должника часто готовят в
    Блокноте, который сохраняет cp1251. Раньше такой файл падал с
    ``UnicodeDecodeError`` и пользователь видел «не удалось прочитать файл».
    """
    with open(path, "rb") as fh:
        raw = fh.read()

    for encoding in _TEXT_ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue

    # Последний шанс: не терять данные из-за одного битого байта.
    return raw.decode("utf-8", errors="replace")
