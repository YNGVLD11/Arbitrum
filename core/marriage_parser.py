"""Офлайн-распознавание свидетельства о заключении (или расторжении) брака РФ.

Использует локальный OCR-движок RapidOCR и кириллическую модель из
``core.passport_parser`` — без обращений в интернет.

Поддерживает изображения (JPG, PNG, BMP, WEBP, TIFF) и PDF-сканы.
Извлекает данные обоих супругов, дату заключения/расторжения брака и
присвоенные после брака фамилии, затем сопоставляет их с ФИО должника
(если оно уже заполнено в карточке), чтобы автоматически выбрать супруга.
"""

from __future__ import annotations

import difflib
import io
import re
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageEnhance, ImageOps

from core.court_parser import inflect_fio
from core.passport_parser import (
    _box_geometry,
    _get_ocr_engine,
    _iter_result_items,
    _load_image,
    _prepare_image,
)

# --------------------------------------------------------------------------- #
# Месяцы и числительные (для дат словами на бланках ЗАГС)
# --------------------------------------------------------------------------- #

_MONTHS_GEN: Dict[str, int] = {
    "январ": 1,
    "феврал": 2,
    "март": 3,
    "апрел": 4,
    "ма": 5,      # мая
    "июн": 6,
    "июл": 7,
    "август": 8,
    "сентябр": 9,
    "октябр": 10,
    "ноябр": 11,
    "декабр": 12,
}

_DAY_WORDS: Dict[str, int] = {
    "первого": 1, "первое": 1,
    "второго": 2, "второе": 2,
    "третьего": 3, "третье": 3,
    "четвертого": 4, "четвертое": 4,
    "пятого": 5, "пятое": 5,
    "шестого": 6, "шестое": 6,
    "седьмого": 7, "седьмое": 7,
    "восьмого": 8, "восьмое": 8,
    "девятого": 9, "девятое": 9,
    "десятого": 10, "десятое": 10,
    "одиннадцатого": 11, "одиннадцатое": 11,
    "двенадцатого": 12, "двенадцатое": 12,
    "тринадцатого": 13, "тринадцатое": 13,
    "четырнадцатого": 14, "четырнадцатое": 14,
    "пятнадцатого": 15, "пятнадцатое": 15,
    "шестнадцатого": 16, "шестнадцатое": 16,
    "семнадцатого": 17, "семнадцатое": 17,
    "восемнадцатого": 18, "восемнадцатое": 18,
    "девятнадцатого": 19, "девятнадцатое": 19,
    "двадцатого": 20, "двадцатое": 20,
    "тридцатого": 30, "тридцатое": 30,
    "двадцать": 20,
    "тридцать": 30,
}

_YEAR_TENS: Dict[str, int] = {
    "двадцат": 20,
    "тридцат": 30,
    "сороков": 40,
    "пятидесят": 50, "пятьдесят": 50,
    "шестидесят": 60, "шестьдесят": 60,
    "семидесят": 70, "семьдесят": 70,
    "восьмидесят": 80, "восемьдесят": 80,
    "девяност": 90,
}

_YEAR_UNITS: Dict[str, int] = {
    "перв": 1, "втор": 2, "трет": 3, "четверт": 4, "пят": 5,
    "шест": 6, "седьм": 7, "восьм": 8, "девят": 9, "десят": 10,
    "одиннадцат": 11, "двенадцат": 12, "тринадцат": 13, "четырнадцат": 14,
    "пятнадцат": 15, "шестнадцат": 16, "семнадцат": 17, "восемнадцат": 18,
    "девятнадцат": 19,
}

_DIGIT_LOOKALIKES = str.maketrans({
    "О": "0", "о": "0", "O": "0", "o": "0",
    "З": "3", "з": "3",
    "Б": "6", "б": "6",
    "В": "8", "B": "8",
    "Ч": "4",
    "I": "1", "l": "1",
    "—": "-", "–": "-", "‐": "-", "‑": "-",
    "\u00a0": " ",
})

# Служебные слова бланков ЗАГС — не могут быть ФИО или фамилией.
_FORM_NOISE_RE = re.compile(
    r"(?:свидетельств|заключени[иея]|расторжени[иея]|брак[аеу]?|"
    r"фамил|фамиан|фамиаи|фамиди|имя|ими|отчеств|ество|"
    r"граждан|национальн|вносится|запис[иь]|акт[ае]?|"
    r"дата\s*ро|дата\s*выдач|место\s*ро|место\s*гос|число|месяц|прописью|"
    r"составлена|после\s*закл|присвоены|мужу|жене|"
    r"руководител|орган[ае]?|отдел|гознак|мпф|москва|"
    r"россия|узбекистан|казахстан|украин|беларус|таджикистан|киргиз|"
    r"област|край|республик|район|город|сср|рсфср|бухара)",
    re.IGNORECASE,
)

_NUM_DATE_RE = re.compile(r"(?<!\d)(\d{1,2})\s*[.\-/]\s*(\d{1,2})\s*[.\-/]\s*((?:19|20)\d{2})(?!\d)")
_TEXT_DATE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*[»\"'\s]*([а-яё]{3,12})\s*((?:19|20)\d{2})(?!\d)",
    re.IGNORECASE,
)
_CYR_WORD_RE = re.compile(r"[А-ЯЁа-яё]+(?:-[А-ЯЁа-яё]+)?")


# --------------------------------------------------------------------------- #
# Подготовка изображения и OCR
# --------------------------------------------------------------------------- #


def _prepare_zags_gray(image: Image.Image, max_side: int = 2200) -> Image.Image:
    """Мягкая предобработка для бланков ЗАГС (розовый/зелёный гильошированный фон).

    В отличие от паспорта, здесь нет красной серии/номера, а усиление зелёного
    канала делает розовый фоновый орнамент темнее, мешая чтению тонкого шрифта.
    """
    prepared = ImageOps.exif_transpose(image)
    if prepared.mode != "RGB":
        prepared = prepared.convert("RGB")

    w, h = prepared.size
    longest = max(w, h)
    if longest <= 0:
        raise ValueError("Пустое изображение")

    if longest > max_side:
        ratio = max_side / float(longest)
        prepared = prepared.resize(
            (max(1, int(w * ratio)), max(1, int(h * ratio))),
            Image.LANCZOS,
        )
    elif longest < 1400:
        ratio = 1400.0 / float(longest)
        prepared = prepared.resize(
            (max(1, int(w * ratio)), max(1, int(h * ratio))),
            Image.LANCZOS,
        )

    gray = ImageOps.autocontrast(ImageOps.grayscale(prepared), cutoff=1)
    gray = ImageEnhance.Sharpness(gray).enhance(1.3)
    return gray.convert("RGB")


def _ocr_zags_lines(image: Image.Image) -> List[str]:
    """Распознаёт бланк ЗАГС без переворота отдельных мелких боксов (use_cls=False).

    На бланках ЗАГС мелкие числа года (например «1989») классификатор ориентации
    иногда переворачивает вверх ногами («6861»). Отключение ``use_cls`` убирает
    эту ошибку, а мягкая группировка по вертикальному центру склеивает
    «28», «июля», «1989» в единую строку.
    """
    engine = _get_ocr_engine()
    if engine is None:
        raise RuntimeError(
            "Распознавание недоступно: не установлен rapidocr-onnxruntime "
            "или не найдена кириллическая модель в assets/models."
        )

    buf = io.BytesIO()
    image.save(buf, format="PNG")
    payload = buf.getvalue()

    try:
        try:
            result = engine(payload, use_cls=False)
        except TypeError:
            result = engine(payload)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Ошибка распознавания изображения: {exc}") from exc

    if isinstance(result, tuple):
        result = result[0] if result else None

    items = list(_iter_result_items(result))
    if not items:
        return []

    def _order(item):
        top, _bottom, left = _box_geometry(item[0])
        return (top, left)

    sorted_items = sorted(items, key=_order)
    lines: List[List[Tuple[float, str]]] = []
    cur_bounds: Optional[Tuple[float, float]] = None

    for box, text, _score in sorted_items:
        txt = (text or "").strip()
        if not txt:
            continue
        top, bottom, left = _box_geometry(box)
        height = max(1.0, bottom - top)
        if cur_bounds is None:
            lines.append([(left, txt)])
            cur_bounds = (top, bottom)
            continue

        cur_top, cur_bottom = cur_bounds
        cur_h = max(1.0, cur_bottom - cur_top)
        overlap = min(cur_bottom, bottom) - max(cur_top, top)
        if overlap >= 0.45 * min(cur_h, height):
            lines[-1].append((left, txt))
            cur_bounds = (min(cur_top, top), max(cur_bottom, bottom))
        else:
            lines.append([(left, txt)])
            cur_bounds = (top, bottom)

    ordered: List[str] = []
    for line in lines:
        joined = " ".join(part for _left, part in sorted(line, key=lambda x: x[0]))
        joined = re.sub(r"\s+", " ", joined).strip()
        if joined:
            ordered.append(joined)
    return ordered


# --------------------------------------------------------------------------- #
# Вспомогательные функции разбора дат и имён
# --------------------------------------------------------------------------- #


def _month_from_word(word: str) -> Optional[int]:
    w = (word or "").lower().replace("ё", "е").strip(" .,«»\"'")
    if len(w) < 3:
        return None
    if w in ("мая", "май", "мае"):
        return 5
    for stem, num in _MONTHS_GEN.items():
        if stem == "ма":
            continue
        if w.startswith(stem):
            return num
    # Фолбэк по нечёткому совпадению (например «июлй», «февралй»)
    month_names = [
        ("января", 1), ("февраля", 2), ("марта", 3), ("апреля", 4),
        ("мая", 5), ("июня", 6), ("июля", 7), ("августа", 8),
        ("сентября", 9), ("октября", 10), ("ноября", 11), ("декабря", 12),
    ]
    best_num, best_ratio = None, 0.0
    for name, num in month_names:
        ratio = difflib.SequenceMatcher(None, w, name).ratio()
        if ratio > best_ratio:
            best_ratio = ratio
            best_num = num
    return best_num if best_ratio >= 0.72 else None


def _format_date(day: int, month: int, year: int) -> str:
    if 1 <= day <= 31 and 1 <= month <= 12 and 1900 <= year <= 2099:
        return f"{day:02d}.{month:02d}.{year:04d}"
    return ""


def _parse_date_from_text(text: str) -> str:
    """Извлекает дату ДД.ММ.ГГГГ из строки (цифровой или «08 февраля 1985»)."""
    if not text:
        return ""
    norm_digits = text.translate(_DIGIT_LOOKALIKES)

    m = _NUM_DATE_RE.search(norm_digits)
    if m:
        res = _format_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if res:
            return res

    m2 = _TEXT_DATE_RE.search(norm_digits)
    if m2:
        month = _month_from_word(m2.group(2))
        if month:
            res = _format_date(int(m2.group(1)), month, int(m2.group(3)))
            if res:
                return res

    # Формат актовой записи: «2017 июля 29» или «2017 года июля месяца 29 числа»
    m3 = re.search(
        r"(?<!\d)((?:19|20)\d{2})\s*(?:года|рода|г\.?)?\s*([а-яё]{3,12})\s*(?:месяца)?\s*(\d{1,2})(?!\d)",
        norm_digits,
        re.IGNORECASE,
    )
    if m3:
        month = _month_from_word(m3.group(2))
        if month:
            res = _format_date(int(m3.group(3)), month, int(m3.group(1)))
            if res:
                return res

    # Фолбэк: когда между числом, месяцем и годом вклинилась мелкая бланковая подпись
    # (например «28 национальность (вносится...) ИЮЛЯ 1989»)
    years = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", norm_digits)
    days = re.findall(r"(?<!\d)(\d{1,2})(?!\d)", norm_digits)
    if years and days:
        for w in re.findall(r"[а-яё]{3,12}", norm_digits.lower()):
            month = _month_from_word(w)
            if month:
                for d_s in days:
                    res = _format_date(int(d_s), month, int(years[0]))
                    if res:
                        return res
                break

    return ""


def _parse_russian_date_words(text: str) -> str:
    """Парсит дату прописью: «двадцать девятого июля две тысячи семнадцатого года»."""
    low = (text or "").lower().replace("ё", "е")
    words = re.findall(r"[а-я]+", low)
    if len(words) < 4:
        return ""

    # Ищем месяц как якорь
    for idx, w in enumerate(words):
        month = _month_from_word(w)
        if not month or idx == 0:
            continue

        # День: 1-2 слова слева от месяца
        day_tokens = words[max(0, idx - 2):idx]
        day = 0
        for dt in day_tokens:
            if dt in _DAY_WORDS:
                day += _DAY_WORDS[dt]
        if not (1 <= day <= 31):
            continue

        # Год: слова справа от месяца (до слова «года» или +6 слов)
        year_tokens = words[idx + 1:idx + 7]
        year = 0
        if "тысяча" in year_tokens or "тысячи" in year_tokens:
            if "две" in year_tokens[:2]:
                year = 2000
            elif "девятьсот" in year_tokens:
                year = 1900
        elif "девятьсот" in year_tokens:
            year = 1900

        if year:
            for yt in year_tokens:
                if yt in ("две", "тысячи", "тысяча", "девятьсот", "года", "год"):
                    continue
                matched_part = False
                for stem, val in _YEAR_TENS.items():
                    if yt.startswith(stem):
                        year += val
                        matched_part = True
                        break
                if matched_part:
                    continue
                for stem, val in _YEAR_UNITS.items():
                    if yt.startswith(stem):
                        year += val
                        break
            res = _format_date(day, month, year)
            if res:
                return res

    return ""


def _clean_name_token(word: str) -> str:
    """Нормализует отдельное слово ФИО: убирает крайние знаки и приводит к Title Case."""
    w = re.sub(r"[^А-ЯЁа-яё\-]", "", (word or "").strip())
    if not w:
        return ""
    return "-".join(part[:1].upper() + part[1:].lower() for part in w.split("-") if part)


def _extract_name_words(line: str) -> List[str]:
    """Возвращает кириллические слова из строки, если она похожа на фамилию/имя/отчество.

    Устойчива к случаям, когда мелкая подстрочная подпись бланка («фамилия»,
    «фамидир», «отчество») попала в одну строку с реальным ФИО.
    """
    if not line:
        return []
    if re.search(r"\d", line):
        return []
    # Строки, которые целиком являются служебными (не содержат ФИО)
    if re.search(
        r"свидетельств|граждан|национальн|вносится|составлена|присвоены|"
        r"дата\s*ро|дата\s*выдач|место\s*ро|место\s*гос|отдел\s+запис|"
        r"руководител|гознак|област|республик|край|район|город|сср|рсфср",
        line,
        re.IGNORECASE,
    ):
        return []
    # Убираем отдельные вклинившиеся бланковые подписи
    cleaned = re.sub(
        r"\b(?:фами[лда][а-яё]{0,5}|им[яи]|отчеств[а-яё]*|ество|мужу|жене)\b",
        " ",
        line,
        flags=re.IGNORECASE,
    )
    raw_words = _CYR_WORD_RE.findall(cleaned)
    words = []
    for w in raw_words:
        if len(w) < 2 or _FORM_NOISE_RE.search(w):
            continue
        tok = _clean_name_token(w)
        if tok:
            words.append(tok)
    return words


def _clean_birth_place(line: str) -> str:
    """Очищает строку места рождения от бланковых подписей."""
    if not line:
        return ""
    s = line.strip(" .,;:-")
    # Убираем случайное «место рождения» на той же строке
    s = re.sub(r"\b[м]?есто\s+ро[жмт]д[еа]н[а-яё]*\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip(" .,;:-")
    # Исправляем частую OCR-латиницу в «ССР» / «г.»
    s = re.sub(r"\bCCP\b", "ССР", s)
    s = re.sub(r"\bPСФCP\b", "РСФСР", s)
    s = re.sub(r"^Г\.\s*", "г. ", s)
    return s


# --------------------------------------------------------------------------- #
# Структурный разбор строк бланка ЗАГС
# --------------------------------------------------------------------------- #


def _is_birth_date_label(line: str) -> bool:
    return bool(re.search(r"дат[аоы]\s*ро[жмт]д[еа]н", line, re.IGNORECASE))


def _is_name_patronymic_label(line: str) -> bool:
    return bool(re.search(r"(?:им[яи]|hmil).{0,4}отчеств|^\s*отчеств|\bество\s*$", line, re.IGNORECASE))


def _is_surname_label(line: str) -> bool:
    return bool(re.search(r"фами[лда][а-яё]{1,4}", line, re.IGNORECASE))


def _is_citizenship_line(line: str) -> bool:
    return bool(re.search(r"граждан(?:ин|ка|ств)", line, re.IGNORECASE))


def _parse_person_segment(seg_lines: List[str]) -> Dict[str, str]:
    """Разбирает блок одного супруга (фамилия, имя/отчество, дата и место рождения)."""
    person: Dict[str, str] = {
        "surname": "",
        "given_names": "",
        "birth_date": "",
        "birth_place": "",
    }
    if not seg_lines:
        return person

    # 1. Дата рождения и место рождения (по якорю «дата рождения»)
    bd_idx = -1
    for i, ln in enumerate(seg_lines):
        if _is_birth_date_label(ln):
            bd_idx = i
            break

    if bd_idx >= 0:
        # Ищем дату в 1-2 строках выше якоря (или в самой строке)
        for back in range(0, min(3, bd_idx + 1)):
            dt = _parse_date_from_text(seg_lines[bd_idx - back])
            if dt:
                person["birth_date"] = dt
                break
        # Если дата разбилась на две соседние строки (например «28» и «июля 1989»)
        if not person["birth_date"] and bd_idx >= 2:
            combined = f"{seg_lines[bd_idx - 2]} {seg_lines[bd_idx - 1]}"
            person["birth_date"] = _parse_date_from_text(combined)

        # Место рождения — либо на той же строке справа от «дата рождения», либо сразу ниже
        same_line_bp = re.sub(
            r"дат[аоы]\s*ро[жмт]д[еа]н[а-яё]*",
            "",
            seg_lines[bd_idx],
            flags=re.IGNORECASE,
        )
        same_line_bp = _clean_birth_place(same_line_bp)
        if len(same_line_bp) >= 4 and not re.fullmatch(r"[\d.\s]+", same_line_bp):
            person["birth_place"] = same_line_bp
        else:
            for j in range(bd_idx + 1, min(len(seg_lines), bd_idx + 3)):
                cand = seg_lines[j]
                if re.search(r"место\s+ро[жмт]д|заключил|прекращ|фами[лда]", cand, re.IGNORECASE):
                    continue
                bp = _clean_birth_place(cand)
                if len(bp) >= 3:
                    person["birth_place"] = bp
                    break
    else:
        # Фолбэк: первая дата в сегменте
        for ln in seg_lines:
            dt = _parse_date_from_text(ln)
            if dt:
                person["birth_date"] = dt
                break

    # 2. Имя/отчество и фамилия (до строки гражданства / даты рождения)
    upper_limit = len(seg_lines)
    for i, ln in enumerate(seg_lines):
        if _is_citizenship_line(ln) or _is_birth_date_label(ln):
            upper_limit = i
            break
    head = seg_lines[:upper_limit]

    # Явная привязка к «имя, отчество» и «фамилия»
    given_idx = -1
    for i, ln in enumerate(head):
        if _is_name_patronymic_label(ln):
            for back in range(1, min(3, i + 1)):
                words = _extract_name_words(head[i - back])
                if len(words) >= 2:
                    person["given_names"] = " ".join(words[:2])
                    given_idx = i - back
                    break
            break

    if not person["given_names"]:
        # Ищем строку из 2 кириллических слов (Имя Отчество) сверху вниз
        for i, ln in enumerate(head):
            words = _extract_name_words(ln)
            if len(words) == 2:
                person["given_names"] = " ".join(words)
                given_idx = i
                break
            if len(words) == 3 and not person["surname"]:
                person["surname"] = words[0]
                person["given_names"] = f"{words[1]} {words[2]}"
                given_idx = i
                break

    # Фамилия — выше имени/отчества (либо непосредственно над подписью «фамилия»)
    if not person["surname"]:
        for i, ln in enumerate(head):
            if _is_surname_label(ln) and i > 0:
                words = _extract_name_words(head[i - 1])
                if len(words) == 1:
                    person["surname"] = words[0]
                    break
    if not person["surname"]:
        search_end = given_idx if given_idx > 0 else len(head)
        for i in range(search_end - 1, -1, -1):
            words = _extract_name_words(head[i])
            if len(words) == 1:
                person["surname"] = words[0]
                break

    return person


def _parse_zags_lines(lines: List[str]) -> Dict[str, Any]:
    """Извлекает структурированные поля из списка строк одного OCR-прохода."""
    full_text = "\n".join(lines)
    is_divorce = bool(re.search(r"расторжени[иея]\s*брак|брак\s+прекращ", full_text, re.IGNORECASE))

    # Находим границы: заголовок (только в шапке бланка) и «заключили брак» / «брак прекращен»
    start_idx = 0
    for i, ln in enumerate(lines[:min(6, len(lines))]):
        if re.search(r"свидетельств|заключени[иея]\s*брак|расторжени[иея]\s*брак", ln, re.IGNORECASE):
            start_idx = i + 1

    marriage_idx = len(lines)
    for i, ln in enumerate(lines):
        if i < start_idx:
            continue
        if re.search(r"заключил[иа]?\s*(?:6|б)рак|брак\s+прекращ|после\s*заключен|о\s+чем\s+\d{4}", ln, re.IGNORECASE):
            marriage_idx = i
            break

    persons_lines = lines[start_idx:marriage_idx]

    # Делим persons_lines на блок 1 (муж) и блок 2 (жена)
    # Лучший разделитель — строка «место рождения» или строка сразу после первого блока рождения
    split_idx = -1
    bd_positions = [i for i, ln in enumerate(persons_lines) if _is_birth_date_label(ln)]
    if len(bd_positions) >= 2:
        first_bd = bd_positions[0]
        # Ищем «место рождения» или «фамилия» между first_bd и second_bd
        for j in range(first_bd + 1, bd_positions[1]):
            if re.search(r"[м]?есто\s+ро[жмт]д", persons_lines[j], re.IGNORECASE):
                split_idx = j + 1
                break
        if split_idx < 0:
            # Сразу после строки места рождения (first_bd + 2)
            split_idx = min(first_bd + 2, bd_positions[1])
    else:
        # Фолбэк: строка «гражданка» обозначает начало 2-го супруга (отступаем на 2-3 строки вверх)
        for i, ln in enumerate(persons_lines):
            if re.search(r"\bгражданка\b", ln, re.IGNORECASE) and i >= 2:
                split_idx = max(1, i - 3)
                break

    if split_idx > 0:
        husband = _parse_person_segment(persons_lines[:split_idx])
        wife = _parse_person_segment(persons_lines[split_idx:])
    else:
        husband = _parse_person_segment(persons_lines)
        wife = {"surname": "", "given_names": "", "birth_date": "", "birth_place": ""}

    # Присвоенные фамилии после заключения / расторжения брака
    post_husband_surname = ""
    post_wife_surname = ""
    post_idx = -1
    for i, ln in enumerate(lines):
        if re.search(r"присвоен[ыа]?\s+фамил", ln, re.IGNORECASE):
            post_idx = i
            break
    if post_idx >= 0:
        tail = lines[post_idx + 1:min(len(lines), post_idx + 10)]
        for i, ln in enumerate(tail):
            if re.search(r"\bмужу\b", ln, re.IGNORECASE):
                same = _extract_name_words(re.sub(r"\bмужу\b", "", ln, flags=re.IGNORECASE))
                if len(same) == 1:
                    post_husband_surname = same[0]
                elif i > 0:
                    prev_w = _extract_name_words(tail[i - 1])
                    if len(prev_w) == 1:
                        post_husband_surname = prev_w[0]
            elif re.search(r"\bжен[еe]\b", ln, re.IGNORECASE):
                same = _extract_name_words(re.sub(r"\bжен[еe]\b", "", ln, flags=re.IGNORECASE))
                if len(same) == 1:
                    post_wife_surname = same[0]
                elif i > 0:
                    prev_w = _extract_name_words(tail[i - 1])
                    if len(prev_w) == 1:
                        post_wife_surname = prev_w[0]

    # Дата заключения / расторжения брака из трёх независимых источников на бланке
    date_numeric = ""
    date_words = ""
    date_act = ""

    if marriage_idx < len(lines):
        # 1) Цифровая дата рядом с «заключили брак» / «брак прекращен»
        m_window = lines[max(0, marriage_idx - 1):min(len(lines), marriage_idx + 2)]
        for ln in m_window:
            dt = _parse_date_from_text(ln)
            if dt:
                date_numeric = dt
                break

        # 2) Дата прописью (2-4 строки после «заключили брак»)
        words_block = " ".join(lines[marriage_idx:min(len(lines), marriage_idx + 6)])
        date_words = _parse_russian_date_words(words_block)

        # 3) Дата актовой записи («о чем 2017 года июля месяца 29 числа»)
        act_end = min(len(lines), marriage_idx + 10)
        act_block = " ".join(lines[marriage_idx + 1:act_end])
        # Пробуем выделить именно участок около «о чем» / «составлена запись»
        m_act = re.search(
            r"(?<!\d)((?:19|20)\d{2})\s+(?:[а-яё]+\s+){0,2}?([а-яё]{3,12})\s+(?:[а-яё]+\s+){0,2}?(\d{1,2})(?!\d)",
            act_block.translate(_DIGIT_LOOKALIKES),
            re.IGNORECASE,
        )
        if m_act:
            mth = _month_from_word(m_act.group(2))
            if mth:
                date_act = _format_date(int(m_act.group(3)), mth, int(m_act.group(1)))
        if not date_act:
            # Бывает порядок «29 2017 июля» при разрыве строк
            for idx_a in range(marriage_idx + 1, act_end):
                if re.search(r"о\s+чем|месяца|числа|запись\s+акта", lines[idx_a], re.IGNORECASE):
                    seg = " ".join(lines[max(marriage_idx + 1, idx_a - 2):min(len(lines), idx_a + 2)])
                    nums_y = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", seg)
                    nums_d = re.findall(r"(?<!\d)(\d{1,2})(?!\d)", seg)
                    mth = None
                    for w in re.findall(r"[а-яё]+", seg.lower()):
                        mth = _month_from_word(w)
                        if mth:
                            break
                    if nums_y and nums_d and mth:
                        for d_s in nums_d:
                            cand = _format_date(int(d_s), mth, int(nums_y[0]))
                            if cand:
                                date_act = cand
                                break
                    if date_act:
                        break

    return {
        "spouse_status": "divorced" if is_divorce else "married",
        "husband": husband,
        "wife": wife,
        "post_husband_surname": post_husband_surname,
        "post_wife_surname": post_wife_surname,
        "date_numeric": date_numeric,
        "date_words": date_words,
        "date_act": date_act,
    }


def _choose_best_marriage_date(candidates: List[str]) -> str:
    """Выбирает наиболее достоверную дату брака по консенсусу источников."""
    valid = [c for c in candidates if c]
    if not valid:
        return ""
    counts: Dict[str, int] = {}
    for c in valid:
        counts[c] = counts.get(c, 0) + 1
    # При равенстве голосов порядок списка задаёт приоритет (слова/акт > числовая)
    return max(valid, key=lambda c: counts[c])


def _merge_person(primary: Dict[str, str], secondary: Dict[str, str]) -> Dict[str, str]:
    merged = dict(primary)
    for k in ("surname", "given_names", "birth_date", "birth_place"):
        p_val = (merged.get(k) or "").strip()
        s_val = (secondary.get(k) or "").strip()
        if not p_val and s_val:
            merged[k] = s_val
        elif k == "given_names" and len(s_val.split()) > len(p_val.split()):
            merged[k] = s_val
    return merged


def _build_person_info(raw_person: Dict[str, str], post_surname: str) -> Dict[str, str]:
    pre_surname = (raw_person.get("surname") or "").strip()
    final_surname = (post_surname or pre_surname).strip()
    given = (raw_person.get("given_names") or "").strip()
    fio = " ".join(p for p in (final_surname, given) if p).strip()
    pre_fio = " ".join(p for p in (pre_surname, given) if p).strip()
    return {
        "fio": fio,
        "pre_fio": pre_fio,
        "surname": final_surname,
        "pre_surname": pre_surname,
        "given_names": given,
        "birth_date": (raw_person.get("birth_date") or "").strip(),
        "birth_place": (raw_person.get("birth_place") or "").strip(),
    }


def _norm_fio_cmp(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower().replace("ё", "е").replace("й", "и")).strip()


def _fio_similarity(debtor_fio: str, person: Dict[str, str]) -> float:
    """Оценивает сходство ФИО должника с одним из супругов в свидетельстве."""
    d_norm = _norm_fio_cmp(debtor_fio)
    if not d_norm:
        return 0.0
    best = 0.0
    for cand in (person.get("fio", ""), person.get("pre_fio", "")):
        c_norm = _norm_fio_cmp(cand)
        if not c_norm:
            continue
        ratio = difflib.SequenceMatcher(None, d_norm, c_norm).ratio()
        # Дополнительно сравниваем по словам (фамилия + имя)
        d_words = d_norm.split()
        c_words = c_norm.split()
        if len(d_words) >= 2 and len(c_words) >= 2:
            w_score = (
                difflib.SequenceMatcher(None, d_words[0], c_words[0]).ratio()
                + difflib.SequenceMatcher(None, d_words[1], c_words[1]).ratio()
            ) / 2.0
            ratio = max(ratio, w_score)
        best = max(best, ratio)
    return best


def _finalize_spouse_fields(
    spouse: Dict[str, str],
    spouse_status: str,
    marriage_date: str,
    husband: Dict[str, str],
    wife: Dict[str, str],
    matched_debtor_role: str,
) -> Dict[str, Any]:
    fio = (spouse.get("fio") or "").strip()
    return {
        "spouse_status": spouse_status,
        "spouse_fio": fio,
        "spouse_fio_gen": (inflect_fio(fio, "gent") or fio) if fio else "",
        "spouse_fio_instr": (inflect_fio(fio, "ablt") or fio) if fio else "",
        "spouse_birth_date": spouse.get("birth_date", ""),
        "spouse_birth_place": spouse.get("birth_place", ""),
        "marriage_date": marriage_date,
        # Служебные поля для выбора супруга в UI, если ФИО должника ещё не заполнено
        "_husband": husband,
        "_wife": wife,
        "_matched_debtor_role": matched_debtor_role,
    }


# --------------------------------------------------------------------------- #
# Публичный API
# --------------------------------------------------------------------------- #


def parse_marriage_cert_lines(
    lines: List[str],
    debtor_fio: str = "",
    secondary_lines: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Разбирает уже распознанные OCR-строки свидетельства (удобно для тестов)."""
    p1 = _parse_zags_lines(lines)
    if secondary_lines:
        p2 = _parse_zags_lines(secondary_lines)
        husband_raw = _merge_person(p1["husband"], p2["husband"])
        wife_raw = _merge_person(p1["wife"], p2["wife"])
        post_h = p1["post_husband_surname"] or p2["post_husband_surname"]
        post_w = p1["post_wife_surname"] or p2["post_wife_surname"]
        status = "divorced" if (p1["spouse_status"] == "divorced" or p2["spouse_status"] == "divorced") else "married"
        marriage_date = _choose_best_marriage_date([
            p1["date_words"], p2["date_words"],
            p1["date_act"], p2["date_act"],
            p2["date_numeric"], p1["date_numeric"],
        ])
    else:
        husband_raw = p1["husband"]
        wife_raw = p1["wife"]
        post_h = p1["post_husband_surname"]
        post_w = p1["post_wife_surname"]
        status = p1["spouse_status"]
        marriage_date = _choose_best_marriage_date([
            p1["date_words"], p1["date_act"], p1["date_numeric"],
        ])

    husband = _build_person_info(husband_raw, post_h)
    wife = _build_person_info(wife_raw, post_w)

    # Определяем, кто из двоих — должник, а кто — супруг
    h_sim = _fio_similarity(debtor_fio, husband)
    w_sim = _fio_similarity(debtor_fio, wife)

    if h_sim >= 0.62 and h_sim > w_sim + 0.08:
        selected = wife if wife["fio"] else husband
        matched_role = "husband"
    elif w_sim >= 0.62 and w_sim > h_sim + 0.08:
        selected = husband if husband["fio"] else wife
        matched_role = "wife"
    else:
        # ФИО должника не задано или не совпало: выбираем наиболее полно распознанного
        selected = wife if wife["fio"] else husband
        matched_role = ""

    return _finalize_spouse_fields(selected, status, marriage_date, husband, wife, matched_role)


def parse_marriage_cert_image(file_path_or_bytes, debtor_fio: str = "") -> Dict[str, Any]:
    """Распознаёт свидетельство о заключении/расторжении брака из файла или байтов.

    Args:
        file_path_or_bytes: путь к изображению/PDF, байты или ``PIL.Image``.
        debtor_fio: ФИО должника из карточки — используется для автоматического
            выбора второго человека из свидетельства в качестве супруга.
    """
    raw_image = _load_image(file_path_or_bytes)

    # Проход 1: мягкий серый (лучше всего читает даты и мелкий шрифт на розовом фоне)
    gray_img = _prepare_zags_gray(raw_image)
    lines_primary = _ocr_zags_lines(gray_img)
    p1 = _parse_zags_lines(lines_primary)

    # Проход 2 (контрастный) запускаем, если чего-то не хватает (например фамилии жены
    # или даты брака/рождения) — на реальных сканах два прохода идеально дополняют друг друга.
    need_second = not (
        (p1["husband"]["surname"] or p1["post_husband_surname"])
        and p1["husband"]["given_names"]
        and p1["husband"]["birth_date"]
        and (p1["wife"]["surname"] or p1["post_wife_surname"])
        and p1["wife"]["given_names"]
        and p1["wife"]["birth_date"]
        and (p1["date_words"] or p1["date_act"])
    )
    lines_secondary: Optional[List[str]] = None
    if need_second:
        contrast_img = _prepare_image(raw_image)
        lines_secondary = _ocr_zags_lines(contrast_img)

    return parse_marriage_cert_lines(
        lines_primary,
        debtor_fio=debtor_fio,
        secondary_lines=lines_secondary,
    )
