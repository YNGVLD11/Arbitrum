"""Офлайн-распознавание паспорта РФ по фотографии, скану или скриншоту.

Модуль полностью автономен: OCR-движок RapidOCR и кириллическая модель
распознавания лежат в ``assets/models`` и никуда в интернет не ходят.
Китайская модель, которая идёт в комплекте с ``rapidocr-onnxruntime``, для
русских паспортов бесполезна, поэтому при инициализации подменяется
кириллической рецензией (``cyrillic_PP-OCRv5_mobile_rec_infer.onnx``,
словарь символов — ``cyrillic_dict.txt``).

Порядок работы:

    text = ocr → предобработка → строки в порядке чтения → регулярки →
    dict со стандартными ключами карточки должника.

Всё, что не удалось распознать, возвращается пустой строкой — вызывающая
сторона сама решает, подставлять ли значение в поле карточки.
"""

from __future__ import annotations

import functools
import io
import os
import re
import sys
from typing import Iterable

from PIL import Image, ImageEnhance, ImageOps

# --------------------------------------------------------------------------- #
# Ресурсы и модель
# --------------------------------------------------------------------------- #

#: Кириллическая модель распознавания (rec), кладётся в ``assets/models``.
_MODEL_CANDIDATES = (
    "cyrillic_PP-OCRv5_mobile_rec_infer.onnx",
    "cyrillic_PP-OCRv3_rec_infer.onnx",
)
#: Словарь символов модели: по одному символу в строке, UTF-8.
_DICT_CANDIDATES = ("cyrillic_dict.txt",)

#: Форматы, которые открываются напрямую через Pillow.
_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff")

#: Больше этого размера картинку перед OCR уменьшаем: качество не растёт,
#: а время распознавания растёт линейно.
_MAX_SIDE = 3000
#: Меньше этого — увеличиваем: мелкий шрифт модель читает плохо.
_MIN_SIDE = 1200


def resource_path(*parts: str) -> str:
    """Путь к ресурсу приложения и в исходниках, и в собранном exe.

    В onedir-сборке PyInstaller данные лежат в ``sys._MEIPASS`` (``_internal``),
    в исходниках — рядом с пакетами проекта.
    """
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, *parts)


def _model_files() -> tuple[str, str]:
    """Возвращает (путь к модели, путь к словарю); пустая строка — не найдено."""
    model = ""
    for name in _MODEL_CANDIDATES:
        candidate = resource_path("assets", "models", name)
        if os.path.isfile(candidate):
            model = candidate
            break

    dictionary = ""
    for name in _DICT_CANDIDATES:
        candidate = resource_path("assets", "models", name)
        if os.path.isfile(candidate):
            dictionary = candidate
            break

    return model, dictionary


def _prepare_rapidocr() -> None:
    """Готовит ``rapidocr_onnxruntime`` к работе с внешней cyrillic-моделью.

    Здесь две проблемы пакета 1.2.x:

    * подпакеты (``ch_ppocr_v3_rec`` и др.) он импортирует как модули верхнего
      уровня, подкладывая свой каталог в ``sys.path``. В собранном PyInstaller
      exe файлов на диске нет — модули лежат в PYZ, поэтому такой импорт
      падает. Регистрируем алиасы в ``sys.modules`` заранее;
    * аргумент ``rec_keys_path`` попадает в конфиг распознавателя под своим
      именем, а сам распознаватель читает ``keys_path``. Без патча внешняя
      модель без встроенного словаря валится с
      ``AssertionError: character_dict_path should not be None``.

    На новых версиях пакета обе операции безвредны.
    """
    try:
        import rapidocr_onnxruntime  # noqa: F401
        from rapidocr_onnxruntime import (  # явные импорты нужны PyInstaller'у
            ch_ppocr_v2_cls,
            ch_ppocr_v3_det,
            ch_ppocr_v3_rec,
        )
    except Exception:
        return

    for alias, package in (
        ("ch_ppocr_v3_det", ch_ppocr_v3_det),
        ("ch_ppocr_v3_rec", ch_ppocr_v3_rec),
        ("ch_ppocr_v2_cls", ch_ppocr_v2_cls),
    ):
        sys.modules.setdefault(alias, package)

    cls = getattr(ch_ppocr_v3_rec, "TextRecognizer", None)
    original = getattr(cls, "__init__", None)
    if cls is None or original is None or getattr(original, "_arbitrum_shim", False):
        return

    @functools.wraps(original)
    def patched(self, config, _original=original):
        if "keys_path" not in config and config.get("rec_keys_path"):
            config = dict(config)
            config["keys_path"] = config["rec_keys_path"]
        _original(self, config)

    patched._arbitrum_shim = True
    cls.__init__ = patched


@functools.lru_cache(maxsize=1)
def _get_ocr_engine():
    """Ленивая инициализация RapidOCR с локальной кириллической моделью.

    Создаётся один раз за процесс: загрузка ONNX-модели занимает сотни
    миллисекунд, повторять её на каждый скриншот нельзя. ``None`` означает,
    что OCR недоступен (пакет не установлен) — вызывающая сторона покажет
    понятное сообщение вместо трейсбека.
    """
    _prepare_rapidocr()

    try:
        from rapidocr_onnxruntime import RapidOCR
    except Exception:
        return None

    model, dictionary = _model_files()
    kwargs: dict[str, str] = {}
    if model:
        kwargs["rec_model_path"] = model
    if dictionary:
        kwargs["rec_keys_path"] = dictionary

    try:
        return RapidOCR(**kwargs)
    except Exception:
        # Модель повреждена или несовместима с версией пакета: работаем на
        # встроенных моделях пакета, чтобы диалог не падал целиком.
        try:
            return RapidOCR()
        except Exception:
            return None


# --------------------------------------------------------------------------- #
# Подготовка изображения
# --------------------------------------------------------------------------- #


def _render_pdf_first_page(source) -> Image.Image:
    """Рендерит первую страницу PDF в изображение.

    Пробуем pypdfium2 (лёгкий, без внешних зависимостей), затем PyMuPDF.
    Оба варианта необязательны — паспорт обычно присылают картинкой.
    """
    try:
        import pypdfium2 as pdfium  # type: ignore

        document = pdfium.PdfDocument(source)
        page = document[0]
        try:
            bitmap = page.render(scale=3.0)
            return bitmap.to_pil()
        finally:
            page.close()
            document.close()
    except ImportError:
        pass

    try:
        import fitz  # type: ignore  (PyMuPDF)

        if isinstance(source, io.BytesIO):
            pdf = fitz.open(stream=source, filetype="pdf")
        else:
            pdf = fitz.open(source)
        try:
            page = pdf.load_page(0)
            pixmap = page.get_pixmap(dpi=300)
            return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
        finally:
            pdf.close()
    except ImportError:
        pass

    raise RuntimeError(
        "Не удалось открыть PDF: установите pypdfium2 (pip install pypdfium2) "
        "или сохраните страницу паспорта картинкой."
    )


def _load_image(source) -> Image.Image:
    """Открывает картинку/PDF из пути, байтов или готового ``PIL.Image``."""

    def _open():
        if isinstance(source, Image.Image):
            return source
        if isinstance(source, (bytes, bytearray, memoryview)):
            payload = bytes(source)
            buffer = io.BytesIO(payload)
            if payload[:5] == b"%PDF-":
                return _render_pdf_first_page(buffer)
            return Image.open(buffer)
        if isinstance(source, (str, os.PathLike)):
            path = str(source)
            if not os.path.isfile(path):
                raise FileNotFoundError(f"Файл не найден: {path}")
            if os.path.splitext(path)[1].lower() == ".pdf":
                return _render_pdf_first_page(path)
            return Image.open(path)
        raise TypeError(f"Неподдерживаемый тип источника: {type(source)!r}")

    try:
        image = _open()
        image.load()
    except (FileNotFoundError, TypeError, RuntimeError):
        raise
    except Exception as exc:  # noqa: BLE001 — битый или недокачанный файл
        raise RuntimeError(
            "Не удалось открыть файл как изображение. Поддерживаются "
            "JPG, PNG, BMP, WEBP, TIFF и PDF."
        ) from exc
    return image


def _prepare_image(image: Image.Image) -> Image.Image:
    """Ориентация по EXIF, размер и контраст — всё, что нужно до OCR.

    Фото с телефона часто приходит «повёрнутым»: ``exif_transpose``
    разворачивает его по тегу ориентации. Далее картинка приводится к
    удобному для модели размеру и усиливается по контрасту: серия и номер
    напечатаны красным, на серии сканов они бледные, и без усиления модель
    читает их как пустое место.
    """
    prepared = ImageOps.exif_transpose(image)
    if prepared.mode != "RGB":
        prepared = prepared.convert("RGB")

    width, height = prepared.size
    longest = max(width, height)
    if longest <= 0:
        raise ValueError("Пустое изображение")

    if longest > _MAX_SIDE:
        ratio = _MAX_SIDE / float(longest)
        prepared = prepared.resize(
            (max(1, int(width * ratio)), max(1, int(height * ratio))),
            Image.LANCZOS,
        )
    elif longest < _MIN_SIDE:
        ratio = _MIN_SIDE / float(longest)
        prepared = prepared.resize(
            (max(1, int(width * ratio)), max(1, int(height * ratio))),
            Image.LANCZOS,
        )

    return _enhance_contrast(prepared)


def _enhance_contrast(image: Image.Image) -> Image.Image:
    """Повышает контраст, отдельно подчёркивая красную печать.

    В зелёном канале красный шрифт почти чёрный, а чёрный текст остаётся
    чёрным, поэтому смесь «серое + зелёный канал» делает серию/номер и штампы
    контрастнее, не теряя остальной текст.
    """
    gray = ImageOps.autocontrast(ImageOps.grayscale(image), cutoff=1)
    green = ImageOps.autocontrast(image.split()[1], cutoff=1)
    mixed = Image.blend(gray, green, 0.45)
    mixed = ImageEnhance.Contrast(mixed).enhance(1.7)
    mixed = ImageEnhance.Sharpness(mixed).enhance(1.5)
    return mixed.convert("RGB")


# --------------------------------------------------------------------------- #
# OCR
# --------------------------------------------------------------------------- #


def _iter_result_items(result) -> Iterable[tuple[object, str, float]]:
    """Приводит ответ RapidOCR к последовательности (бокс, текст, вес).

    Разные версии пакета возвращают либо список ``[[box, text, score], …]``,
    либо объект с полями ``boxes``/``txts``/``scores``.
    """
    if result is None:
        return []

    boxes = getattr(result, "boxes", None)
    texts = getattr(result, "txts", None)
    if boxes is not None and texts is not None:
        scores = getattr(result, "scores", None) or []
        items = []
        for index, text in enumerate(texts):
            box = boxes[index] if index < len(boxes) else None
            score = float(scores[index]) if index < len(scores) else 0.0
            items.append((box, str(text), score))
        return items

    if isinstance(result, (list, tuple)):
        return [
            (item[0], str(item[1]), float(item[2]) if len(item) > 2 else 0.0)
            for item in result
            if isinstance(item, (list, tuple)) and len(item) >= 2
        ]

    return []


def _box_geometry(box) -> tuple[float, float, float]:
    """Возвращает (верх, низ, левый край) бокса в пикселях."""
    points = []
    try:
        for point in box:
            points.append((float(point[0]), float(point[1])))
    except Exception:
        return (0.0, 0.0, 0.0)
    if not points:
        return (0.0, 0.0, 0.0)

    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return (min(ys), max(ys), min(xs))


def _ocr_lines(image: Image.Image) -> list[str]:
    """Распознаёт картинку и возвращает строки в порядке чтения."""
    engine = _get_ocr_engine()
    if engine is None:
        raise RuntimeError(
            "Распознавание недоступно: не установлен rapidocr-onnxruntime "
            "или не найдена кириллическая модель в assets/models."
        )

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    try:
        result = engine(buffer.getvalue())
    except Exception as exc:  # noqa: BLE001 — OCR падает на битых файлах
        raise RuntimeError(f"Ошибка распознавания изображения: {exc}") from exc

    # Старые версии возвращают кортеж (результат, тайминги).
    if isinstance(result, tuple):
        result = result[0] if result else None

    items = _iter_result_items(result)
    if not items:
        return []

    # Группируем боксы в строки по вертикальному перекрытию: у паспорта текст
    # идёт строками, иначе «выдан» и наименование органа склеятся в кашу.
    def _order(item):
        top, _bottom, left = _box_geometry(item[0])
        return (top, left)

    sorted_items = sorted(items, key=_order)
    lines: list[list[tuple[float, str]]] = []
    current: tuple[float, float] | None = None
    for box, text, _score in sorted_items:
        text = (text or "").strip()
        if not text:
            continue

        top, bottom, left = _box_geometry(box)
        height = max(1.0, bottom - top)
        overlap = 0.0 if current is None else min(current[1], bottom) - max(current[0], top)
        if current is None or overlap < 0.5 * height:
            lines.append([])
            current = (top, bottom)
        else:
            current = (min(current[0], top), max(current[1], bottom))
        lines[-1].append((left, text))

    ordered = []
    for line in lines:
        ordered.append(" ".join(part for _left, part in sorted(line, key=lambda x: x[0])))
    return [line.strip() for line in ordered if line.strip()]


# --------------------------------------------------------------------------- #
# Разбор текста
# --------------------------------------------------------------------------- #

#: Перевод «похожих» кириллических символов в цифры — только для числовых
#: регулярных выражений, чтобы не портить слова.
_DIGIT_LOOKALIKES = str.maketrans({
    "О": "0", "о": "0",
    "З": "3", "з": "3",
    "Б": "6", "б": "6",
    "В": "8",
    "Ч": "4",
    "—": "-", "–": "-", "‐": "-", "‑": "-",
    "\u00a0": " ",
})

_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\s?[.\-/\s]\s?(\d{1,2})\s?[.\-/\s]\s?(\d{4})(?!\d)")
_DATE_STREAM_RE = re.compile(r"(?<!\d)(\d{2})(\d{2})(\d{4})(?!\d)")

#: «45 08 123456», «4508 123456», «45-08 123456» — серия и номер подряд.
_SERIES_NUMBER_RE = re.compile(r"(?<![\d.,])(\d{2})\s?(\d{2})[\s\-.]{0,3}(\d{6})(?![\d.,])")
#: Код подразделения «770-001» (дефис иногда распознаётся как точка).
_CODE_RE = re.compile(r"(?<![\d-])(\d{3})\s?[-–—.]\s?(\d{3})(?![\d-])")

_FIO_RE = re.compile(
    r"\b([А-ЯЁ][А-ЯЁа-яё]{1,}(?:-[А-ЯЁ][А-ЯЁа-яё]{1,})?)\s+"
    r"([А-ЯЁ][А-ЯЁа-яё]{1,})\s+"
    r"([А-ЯЁ][А-ЯЁа-яё]{1,})\b"
)

_WATERMARK_RE = re.compile(r"российская\s*федерация|российской\s*федерации", re.IGNORECASE)

_BIRTH_LABEL_RE = re.compile(r"место\s*рождения", re.IGNORECASE)
_ISSUED_LABEL_RE = re.compile(r"(?:паспорт\s+)?выд[аое]н[аи]?|паспорт\s+выд[а-яё]{1,4}", re.IGNORECASE)

#: Признаки строки с наименованием органа, выдавшего паспорт РФ (фолбэк,
#: если бланковая подпись «Паспорт выдан» не распозналась или оказалась ниже).
_AUTHORITY_START_RE = re.compile(
    r"\b(?:"
    r"гу\s*мвд|умвд|омвд|мо\s*мвд|мвд\s+россии|уфмс|оуфмс|тп\s*уфмс|фмс\s+россии|"
    r"отдел(?:ом|ением)?\s+(?:уфмс|оуфмс|мвд|умвд|омвд|по\s+вопросам\s+миграции|внутренних\s+дел)|"
    r"управлением\s+(?:мвд|уфмс|фмс|внутренних\s+дел)|"
    r"овд|ровд|говд|увд|пвс"
    r")\b",
    re.IGNORECASE,
)

_MRZ_CHAR_MAP = str.maketrans({
    "О": "0", "З": "3", "В": "8", "Б": "6", "Ч": "4",
    "А": "A", "Е": "E", "К": "K", "М": "M", "Н": "H",
    "Р": "P", "С": "C", "Т": "T", "Х": "X", "У": "Y",
    "«": "<", "‹": "<", "«": "<",
})


def _valid_date(day: int, month: int, year: int) -> bool:
    return 1 <= day <= 31 and 1 <= month <= 12 and 1900 <= year <= 2100


def _format_date(day: int, month: int, year: int) -> str:
    return f"{day:02d}.{month:02d}.{year:04d}"


def _find_dates(text: str) -> list[tuple[int, str]]:
    """Возвращает [(позиция в тексте, «ДД.ММ.ГГГГ»)] в порядке появления."""
    found: list[tuple[int, str]] = []
    for match in _DATE_RE.finditer(text):
        day, month, year = (int(group) for group in match.groups())
        if _valid_date(day, month, year):
            found.append((match.start(), _format_date(day, month, year)))

    for match in _DATE_STREAM_RE.finditer(text):
        day, month, year = (int(group) for group in match.groups())
        if _valid_date(day, month, year) and all(
            abs(match.start() - position) > 2 for position, _value in found
        ):
            found.append((match.start(), _format_date(day, month, year)))

    found.sort(key=lambda item: item[0])
    return found


def _context(text: str, position: int, before: int = 40, after: int = 40) -> str:
    return text[max(0, position - before): position + after].lower()


def _mrz_check_digit(field: str) -> int:
    """Контрольная цифра ICAO 9303 (веса 7, 3, 1 по модулю 10)."""
    weights = (7, 3, 1)
    total = 0
    for idx, ch in enumerate(field):
        if "0" <= ch <= "9":
            val = ord(ch) - ord("0")
        elif "A" <= ch <= "Z":
            val = ord(ch) - ord("A") + 10
        else:
            val = 0
        total += val * weights[idx % 3]
    return total % 10


def _is_mrz_line(line: str) -> bool:
    """Определяет, относится ли строка OCR к машиночитаемой зоне (MRZ)."""
    compact = line.replace(" ", "").upper().translate(_MRZ_CHAR_MAP)
    if "PNRUS" in compact:
        return True
    if compact.count("<") >= 4 and ("RUS" in compact or re.search(r"\d{9,10}", compact)):
        return True
    if re.search(r"\d{9,10}RUS\d{6}", compact):
        return True
    return False


def _parse_mrz(lines: Iterable[str]) -> dict:
    """Разбирает машиночитаемую запись (две строки ``PNRUS…`` внизу).

    Во второй строке MRZ внутреннего паспорта РФ (44 символа):
      * позиции 0..2 — первые 3 цифры серии;
      * позиции 3..8 — 6 цифр номера;
      * позиция 9 — контрольная цифра (не входит ни в серию, ни в номер);
      * после ``RUS``, даты рождения, пола и блока ``<<<<`` (поз. 28) — 4-я цифра серии.
    """
    result = {"series": "", "number": "", "birth_date": "", "check_ok": False}

    mrz_lines = []
    for line in lines:
        compact = line.replace(" ", "").upper().translate(_MRZ_CHAR_MAP)
        if _is_mrz_line(line):
            mrz_lines.append(compact)

    if not mrz_lines:
        return result

    joined = "\n".join(mrz_lines)

    for line in mrz_lines:
        # 9 цифр документа + 1 контрольная цифра + RUS (иногда контрольная цифра теряется)
        digits_match = re.search(r"(\d{9})(\d)?RUS", line)
        if not digits_match:
            continue
        doc_nine = digits_match.group(1)
        check_ch = digits_match.group(2)
        if check_ch is not None and check_ch.isdigit():
            result["check_ok"] = (_mrz_check_digit(doc_nine) == int(check_ch))

        series_first3 = doc_nine[:3]
        result["number"] = doc_nine[3:9]

        # 4-я цифра серии стоит на позиции 28: после RUS + YYMMDD + check + sex + 7 символов '<'
        # Допускаем 1..10 символов '<' (или ошибочно распознанных 'K'/'C'/'(')
        opt_match = re.search(r"RUS\d{6}\d?[MF<1I][<KC(]{3,12}(\d)", line)
        if opt_match:
            result["series"] = series_first3 + opt_match.group(1)
        if result["number"]:
            break

    birth_match = re.search(r"RUS(\d{2})(\d{2})(\d{2})", joined)
    if birth_match:
        year, month, day = (int(group) for group in birth_match.groups())
        year += 1900 if year > 30 else 2000
        if _valid_date(day, month, year):
            result["birth_date"] = _format_date(day, month, year)

    return result


def _find_series_number(digit_text: str, raw_low: str) -> tuple[str, str]:
    """Ищет серию (4 цифры) и номер (6 цифр) в обычном тексте (кроме MRZ).

    Числа ищем в «оцифрованном» тексте, а контекст подсказок («серия»,
    «номер») читаем в исходном: там буква «о» осталась буквой.
    """
    best: tuple[int, str, str] | None = None
    for match in _SERIES_NUMBER_RE.finditer(digit_text):
        # Защита от захвата 10-значного блока MRZ вида «4521533894RUS...»
        # (в MRZ это 3 цифры серии + 6 цифр номера + 1 контрольная цифра, а не 4+6).
        tail_after = digit_text[match.end(): match.end() + 8].upper()
        if "RUS" in tail_after or "<" in tail_after:
            continue

        series = match.group(1) + match.group(2)
        number = match.group(3)
        if not series[:2] or series[:2] == "00":
            continue

        window = _context(raw_low, match.start(), before=60, after=20)
        score = 0
        if "серия" in window or "серии" in window:
            score += 3
        if "номер" in window:
            score += 3
        if "паспорт" in window:
            score += 1
        if "выдан" in window or "код" in window or "дата" in window:
            score -= 1

        if best is None or score > best[0]:
            best = (score, series, number)

    return (best[1], best[2]) if best else ("", "")


def _find_code(digit_text: str, raw_low: str) -> str:
    """Код подразделения в формате ``000-000``."""
    fallback = ""
    for match in _CODE_RE.finditer(digit_text):
        code = f"{match.group(1)}-{match.group(2)}"
        window = _context(raw_low, match.start(), before=45, after=15)
        if "код" in window or "подраздел" in window:
            return code
        if not fallback:
            fallback = code
    return fallback


def _clean_issued_by(raw: str) -> str:
    """Убирает водяные знаки, ярлыки и мусор из «Кем выдан»."""
    text = _WATERMARK_RE.sub(" ", raw)
    text = re.sub(r"^\s*паспорт\s*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bкод\s*подразделени[яе]\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\bсерия\b|\bномер\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[«»\"'`]", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip(" .,:;-")


def _collect_issued_lines(tail: str) -> str:
    """Собирает 1–3 строки наименования органа выдачи до даты, кода или ярлыка."""
    stop_labels = (
        "серия", "номер", "дата", "код", "место рождения", "место",
        "пол", "подпись", "личная подпись", "фамилия", "имя", "отчество",
    )

    kept: list[str] = []
    for raw_line in tail.splitlines():
        line = raw_line.strip(" .,:;-")
        if not line:
            continue
        if _is_mrz_line(line):
            break
        if line.lower().startswith(stop_labels):
            if kept:
                break
            continue

        cut = len(line)
        date_match = _DATE_RE.search(line)
        if date_match:
            cut = min(cut, date_match.start())
        code_match = _CODE_RE.search(line)
        if code_match:
            cut = min(cut, code_match.start())

        fragment = line[:cut].strip(" .,:;-")
        if fragment:
            kept.append(fragment)
        if (cut < len(line) and kept) or len(kept) >= 3:
            break

    return _clean_issued_by(" ".join(kept))


def _find_issued_by(text: str) -> str:
    """Наименование органа: текст после «выдан» или по ключевым словам органа (ГУ МВД, УФМС…)."""
    for match in _ISSUED_LABEL_RE.finditer(text):
        tail = text[match.end(): match.end() + 450]
        candidate = _collect_issued_lines(tail)
        if len(candidate) >= 5:
            return candidate

    # Фолбэк: ищем непосредственно наименование органа (ГУ МВД, УФМС, ОВД и т.д.),
    # если бланковая надпись «Паспорт выдан» не прочиталась или оказалась смещена.
    auth_match = _AUTHORITY_START_RE.search(text)
    if auth_match:
        tail = text[auth_match.start(): auth_match.start() + 450]
        candidate = _collect_issued_lines(tail)
        if len(candidate) >= 5:
            return candidate

    return ""


_FIO_STOP_WORDS = {
    "пол", "дата", "место", "паспорт", "код", "серия", "номер", "подпись",
    "выдан", "россия", "федерация", "российская", "российской", "гражданин",
    "гражданина", "рождения", "фамилия", "имя", "отчество", "муж", "жен",
}


def _title_name_word(word: str) -> str:
    return "-".join(part[:1].upper() + part[1:].lower() for part in word.split("-") if part)


def _looks_like_name_word(word: str) -> bool:
    """Одно слово ФИО: «Иванов», «ИВАНОВ», «Иван», «Петрова-Водкина»."""
    if word.lower() in _FIO_STOP_WORDS:
        return False
    return bool(re.fullmatch(r"[А-ЯЁ][А-ЯЁа-яё]{1,}(?:-[А-ЯЁ][А-ЯЁа-яё]{1,})?", word))


def _find_fio(text: str) -> str:
    """ФИО должника: одной строкой или тремя строками бланка.

    В паспорте фамилия, имя и отчество напечатаны отдельными строками
    (часто ЗАГЛАВНЫМИ буквами), поэтому склеиваем три подряд идущих слова
    и приводим к нормальному регистру.
    """
    lines = [line.strip(" .,:;") for line in text.splitlines()]
    for line in lines:
        if not line or any(char.isdigit() for char in line):
            continue
        if _BIRTH_LABEL_RE.search(line) or _ISSUED_LABEL_RE.search(line):
            continue
        if "паспорт" in line.lower() or "федерац" in line.lower():
            continue
        match = _FIO_RE.search(line)
        if match:
            groups = [group.strip() for group in match.groups()]
            if all(g.lower() not in _FIO_STOP_WORDS for g in groups):
                return " ".join(_title_name_word(g) for g in groups)

    for index in range(len(lines) - 2):
        words = lines[index:index + 3]
        if all(_looks_like_name_word(word) for word in words):
            return " ".join(_title_name_word(word) for word in words)

    return ""


def _clean_place(raw: str) -> str:
    """Обрезает «гор. Новосибирск» от хвоста строки (дата, пол, ярлыки)."""
    value = re.split(r"\b\d{2}[.\-/\s]\d{2}[.\-/\s]\d{4}\b", raw)[0]
    value = re.split(r"\bпол\b|\bмужск|\bженск", value, flags=re.IGNORECASE)[0]
    for label in ("паспорт", "код", "серия", "номер", "дата выдачи", "выдан"):
        index = value.lower().find(label)
        if index > 0:
            value = value[:index]
    return re.sub(r"\s+", " ", value).strip(" .,:;-")


def _find_birth_place(text: str) -> str:
    """Место рождения: после ярлыка «Место рождения» или по признакам региона."""
    match = _BIRTH_LABEL_RE.search(text)
    if match:
        rest = text[match.end(): match.end() + 200]
        first_line, _sep, tail = rest.partition("\n")
        value = _clean_place(first_line)
        if not value and tail:
            # Значение перенесено на следующую строку бланка.
            value = _clean_place(tail.split("\n")[0])
        if value:
            return value

    markers = (
        "обл.", "область", "край", "респ", "р-н", "район",
        "г.", "гор.", "пос.", "аул", "улус",
    )
    for line in text.splitlines():
        low = line.lower()
        if any(marker in low for marker in markers) and not _DATE_RE.search(line):
            if "выдан" in low or "паспорт" in low or "федерац" in low:
                continue
            return _clean_place(line)
    return ""


def _pick_issue_date(raw_low: str, dates: list[tuple[int, str]], birth: str) -> str:
    """Дата выдачи: первая дата рядом с «выдан»/кодом, иначе последняя."""
    by_label: list[tuple[int, str]] = []
    for position, value in dates:
        window = _context(raw_low, position, before=70, after=45)
        if "рождени" in window:
            continue
        if "выдан" in window or "код" in window or "подраздел" in window:
            by_label.append((position, value))

    for _position, value in by_label:
        if value != birth:
            return value

    candidates = [value for _position, value in dates if value != birth]
    if candidates:
        # В паспорте дата выдачи стоит ниже даты рождения, обычно у кода
        # подразделения, поэтому берём последнюю подходящую.
        return candidates[-1]

    return ""


# --------------------------------------------------------------------------- #
# Публичный API
# --------------------------------------------------------------------------- #


def parse_passport_image(file_path_or_bytes) -> dict:
    """Распознаёт паспорт РФ и возвращает поля карточки должника.

    Принимает путь к файлу, ``bytes`` (PNG/JPEG/PDF) или ``PIL.Image``.
    Возвращает словарь с ключами карточки; нераспознанные поля — пустые
    строки, чтобы вызывающая сторона могла подставлять значения выборочно:

    ``passport_series`` (4 цифры), ``passport_number`` (6 цифр),
    ``passport_code`` (``000-000``), ``passport_date`` (``ДД.ММ.ГГГГ``),
    ``passport_issued_by``, ``debtor_fio``, ``debtor_birth_date``,
    ``debtor_birth_place``.
    """
    image = _prepare_image(_load_image(file_path_or_bytes))
    lines = _ocr_lines(image)

    result = {
        "passport_series": "",
        "passport_number": "",
        "passport_code": "",
        "passport_date": "",
        "passport_issued_by": "",
        "debtor_fio": "",
        "debtor_birth_date": "",
        "debtor_birth_place": "",
    }
    if not lines:
        return result

    raw_text = "\n".join(lines)
    raw_low = raw_text.lower()
    # Числовые поля разбираем по «оцифрованному» тексту: OCR путает О/0, З/3.
    # Перевод посимвольный, поэтому позиции совпадают с исходным текстом.
    digit_text = raw_text.translate(_DIGIT_LOOKALIKES)

    non_mrz_lines = [line for line in lines if not _is_mrz_line(line)]
    non_mrz_text = "\n".join(non_mrz_lines)
    non_mrz_digit_text = non_mrz_text.translate(_DIGIT_LOOKALIKES)
    non_mrz_low = non_mrz_text.lower()

    mrz = _parse_mrz(lines)
    series, number = _find_series_number(non_mrz_digit_text, non_mrz_low)
    if mrz["series"] and mrz["number"]:
        # Если MRZ прошла проверку контрольной цифры или обычный текст не дал серию/номер —
        # доверяем MRZ (машиночитаемый шрифт читается точнее вертикального красного штампа).
        if mrz.get("check_ok") or not (series and number):
            series, number = mrz["series"], mrz["number"]
    elif not number and mrz["number"]:
        number = mrz["number"]
    result["passport_series"] = series
    result["passport_number"] = number

    result["passport_code"] = _find_code(digit_text, raw_low)

    dates = _find_dates(digit_text)
    birth = mrz["birth_date"]
    if not birth:
        for position, value in dates:
            if "рождени" in _context(raw_low, position, before=60, after=40):
                birth = value
                break
    result["debtor_birth_date"] = birth

    result["passport_date"] = _pick_issue_date(raw_low, dates, birth)
    result["passport_issued_by"] = _find_issued_by(raw_text)
    result["debtor_fio"] = _find_fio(raw_text)
    result["debtor_birth_place"] = _find_birth_place(raw_text)

    return result
