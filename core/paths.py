"""Безопасная работа с файловыми путями.

Имена файлов собираются из ФИО должника, названий судов и пр. – то есть из
данных, пришедших из PDF, картотеки или ручного ввода. Такие строки содержат
символы, недопустимые в Windows (``\\ / : * ? " < > |``), завершающиеся точки
и пробелы, а также имена зарезервированных устройств (``CON``, ``PRN``…).
Без нормализации это даёт ``OSError`` в середине генерации пачки документов.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil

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


_VALID_EXT = re.compile(r"^\.[A-Za-z0-9]{1,10}$")


def safe_filename(name: str, *, max_len: int = MAX_NAME_LEN, default: str = "Документ") -> str:
    """Возвращает имя файла, безопасное для Windows.

    Пустое или полностью «нелегальное» имя заменяется на ``default``.
    Расширение сохраняется, даже если базовое имя пришлось обрезать.
    """
    raw = (name or "").strip()
    if not raw:
        return default

    base, ext = os.path.splitext(raw)
    if not _VALID_EXT.match(ext):
        base, ext = raw, ""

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
    """То же, что :func:`safe_filename`, но для каталога (без отделения расширения)."""
    raw = (name or "").strip()
    if not raw:
        return default

    cleaned = _ILLEGAL.sub("_", raw)
    cleaned = _WHITESPACE.sub(" ", cleaned).strip(" .")
    if not cleaned:
        return default

    stem = cleaned.split(".")[0].upper()
    if stem in _RESERVED:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" .")

    return cleaned or default


def format_debtor_initials(full_name: str) -> str:
    """Преобразует «Иванов Иван Иванович» -> «Иванов И.И.»."""
    parts = [p for p in (full_name or "").strip().split() if p]
    if not parts:
        return "Должник"
    surname = parts[0]
    if len(parts) >= 3:
        return f"{surname} {parts[1][0].upper()}.{parts[2][0].upper()}."
    if len(parts) == 2:
        return f"{surname} {parts[1][0].upper()}."
    return surname


def build_doc_filename(
    doc_title: str,
    debtor_fio: str = "",
    ext: str = ".docx",
    date_str: str = "",
) -> str:
    """Единый формат имени файла: «Тип документа (Фамилия И.О.).ext» или с датой."""
    title = (doc_title or "Документ").strip()
    ext_norm = ext if (not ext or ext.startswith(".")) else f".{ext}"
    parts = [title]
    if date_str:
        parts.append(f"– {date_str.strip()}")
    if debtor_fio and debtor_fio.strip():
        parts.append(f"({format_debtor_initials(debtor_fio)})")
    raw = " ".join(parts) + ext_norm
    return safe_filename(raw, default=f"Документ{ext_norm}")


def build_consent_filename(
    manager_fio_gen: str = "",
    debtor_fio: str = "",
    ext: str = ".docx",
    manager_fio_fallback: str = "",
) -> str:
    """Формат имени файла Согласия АУ:
    «Заявка АУ (Фамилия И.О. АУ в род. падеже) (Фамилия И.О. должника в им. падеже).ext».
    """
    ext_norm = ext if (not ext or ext.startswith(".")) else f".{ext}"
    mgr_gen = (manager_fio_gen or "").strip()
    if not mgr_gen and (manager_fio_fallback or "").strip():
        try:
            from core.court_parser import inflect_fio
            mgr_gen = (inflect_fio(manager_fio_fallback.strip(), "gent") or manager_fio_fallback).strip()
        except Exception:
            mgr_gen = manager_fio_fallback.strip()

    parts = ["Заявка АУ"]
    if mgr_gen:
        parts.append(f"({format_debtor_initials(mgr_gen)})")
    if debtor_fio and debtor_fio.strip():
        parts.append(f"({format_debtor_initials(debtor_fio)})")
    raw = " ".join(parts) + ext_norm
    return safe_filename(raw, default=f"Заявка АУ{ext_norm}")


def unique_filepath(directory: str, filename: str) -> str:
    """Возвращает свободный путь в каталоге, добавляя « (2)», « (3)» при совпадении имени."""
    safe = safe_filename(filename)
    candidate = os.path.join(directory, safe)
    if not os.path.exists(candidate):
        return candidate
    base, ext = os.path.splitext(safe)
    counter = 2
    while True:
        candidate = os.path.join(directory, f"{base} ({counter}){ext}")
        if not os.path.exists(candidate):
            return candidate
        counter += 1


def debtor_folder_name(full_name: str, case_number: str = "") -> str:
    """Единое имя папки должника: «Иванов И.И. (А40-12345-2026)» или «Иванов И.И»."""
    initials = format_debtor_initials(full_name)
    case_clean = re.sub(r"[/\\]+", "-", (case_number or "").strip())
    if case_clean:
        raw = f"{initials} ({case_clean})"
    else:
        raw = initials
    return safe_dir_name(raw, default="Должник")


def get_debtor_dir(
    base_out_dir: str,
    full_name: str,
    case_number: str = "",
    subfolder: str = "",
    create: bool = True,
) -> str:
    """Возвращает путь к единой папке должника (или её подпапке) и создаёт при необходимости."""
    folder = debtor_folder_name(full_name, case_number)
    target = os.path.join(base_out_dir, folder)
    if subfolder:
        target = os.path.join(target, safe_dir_name(subfolder, default="Документы"))
    if create:
        os.makedirs(target, exist_ok=True)
    return target


def _file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def save_attached_file(
    base_out_dir: str,
    full_name: str,
    case_number: str,
    source,
    *,
    default_name: str = "Прикрепленный_файл.png",
    subfolder: str = "Прикрепленные файлы",
) -> str:
    """Копирует прикреплённый для парсинга файл (или байты из буфера) в папку должника.

    Сохраняет в подпапку ``Прикрепленные файлы`` внутри папки должника.
    Если файл с таким именем и тем же содержимым уже есть в папке (например,
    при повторном распознавании), дубликат не создаётся. При разном содержимом
    добавляется суффикс ``(2)``, ``(3)`` и т.д.
    Возвращает путь к сохранённому файлу или ``""``, если сохранить не удалось.
    """
    if not base_out_dir or not (full_name or "").strip():
        return ""

    try:
        target_dir = get_debtor_dir(
            base_out_dir, full_name, case_number, subfolder=subfolder, create=True
        )
    except OSError:
        return ""

    if isinstance(source, (str, os.PathLike)):
        src_path = os.path.normpath(str(source))
        if not os.path.isfile(src_path):
            return ""
        # Если файл уже лежит в целевой подпапке, повторно не копируем
        if os.path.normcase(os.path.dirname(src_path)) == os.path.normcase(target_dir):
            return src_path

        fname = safe_filename(os.path.basename(src_path), default=default_name)
        candidate = os.path.join(target_dir, fname)
        if os.path.exists(candidate):
            try:
                if (
                    os.path.getsize(candidate) == os.path.getsize(src_path)
                    and _file_sha256(candidate) == _file_sha256(src_path)
                ):
                    return candidate
            except OSError:
                pass
            candidate = unique_filepath(target_dir, fname)

        try:
            shutil.copy2(src_path, candidate)
            return candidate
        except OSError:
            return ""

    if isinstance(source, (bytes, bytearray, memoryview)):
        payload = bytes(source)
        if not payload:
            return ""
        dest = unique_filepath(target_dir, default_name)
        try:
            with open(dest, "wb") as fh:
                fh.write(payload)
            return dest
        except OSError:
            return ""

    return ""


def rename_debtor_dir_if_exists(
    base_out_dir: str,
    old_name: str,
    old_case: str,
    new_name: str,
    new_case: str,
) -> tuple[bool, str]:
    """Переименовывает папку должника, если изменились ФИО или номер дела.

    Возвращает ``(renamed, info)``:
      * ``(True, new_dir)`` – папка успешно переименована;
      * ``(False, "")`` – переименование не требуется (имя не менялось или старой папки нет);
      * ``(False, error_text)`` – не удалось переименовать (например, файл открыт в Word).
    """
    if not base_out_dir or not os.path.isdir(base_out_dir):
        return False, ""
    old_dir = get_debtor_dir(base_out_dir, old_name, old_case, create=False)
    new_dir = get_debtor_dir(base_out_dir, new_name, new_case, create=False)
    if os.path.normcase(old_dir) == os.path.normcase(new_dir):
        return False, ""
    if not os.path.isdir(old_dir) or os.path.exists(new_dir):
        return False, ""
    try:
        os.rename(old_dir, new_dir)
        return True, new_dir
    except OSError as exc:
        return False, str(exc)


# Кодировки, которые реально встречаются в файлах, подготовленных в Windows:
# Блокнот по умолчанию долго сохранял cp1251, Excel – cp1251/cp866.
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
