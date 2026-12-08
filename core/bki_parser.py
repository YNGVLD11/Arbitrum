"""Парсер кредитных отчётов (ОКБ «Кредистория» / НБКИ) и работа со справочником кредиторов.

Для отчётов ОКБ («Кредистория») разбирает строго сводную таблицу раздела
«ДЕЙСТВУЮЩИЕ КРЕДИТНЫЕ ДОГОВОРЫ»:
  * пропускает оглавление и раздел «ЗАКРЫТЫЕ КРЕДИТНЫЕ ДОГОВОРЫ»;
  * отбирает только договоры с ненулевой «Общей задолженностью» (> 0);
  * объединяет (дедуплицирует) повторяющиеся организации;
  * обогащает ИНН, ОГРН и адресом из справочника ``assets/creditors_db.json``,
    а для отсутствующих в справочнике организаций дополнительно извлекает
    ИНН и ОГРН из карточек «Сведения об источнике» в активном разделе отчёта.

Для прочих отчётов (НБКИ, сканы) сохраняется универсальный парсер.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple

import pypdf

from core.database import get_creditors_json_path
from core.logging_setup import get_logger

logger = get_logger(__name__)

_CREDITORS_CACHE: Optional[List[Dict[str, Any]]] = None
_CREDITORS_CACHE_KEY: Any = None


def load_creditors_db() -> List[Dict[str, Any]]:
    """Загружает и кэширует справочник кредиторов из creditors_db.json."""
    global _CREDITORS_CACHE, _CREDITORS_CACHE_KEY
    path = get_creditors_json_path()
    mtime = None
    if os.path.exists(path):
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = None

    cache_key = (path, mtime)
    if _CREDITORS_CACHE is not None and _CREDITORS_CACHE_KEY == cache_key:
        return _CREDITORS_CACHE

    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, list):
                _CREDITORS_CACHE = data
                _CREDITORS_CACHE_KEY = cache_key
                return _CREDITORS_CACHE
        except Exception:
            logger.warning("Не удалось загрузить справочник кредиторов: %s", path, exc_info=True)

    _CREDITORS_CACHE = []
    _CREDITORS_CACHE_KEY = cache_key
    return _CREDITORS_CACHE


def save_creditors_db(items: List[Dict[str, Any]]) -> None:
    """Сохраняет справочник кредиторов в creditors_db.json и сбрасывает кэш."""
    global _CREDITORS_CACHE, _CREDITORS_CACHE_KEY
    path = get_creditors_json_path()
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(items, fh, ensure_ascii=False, indent=2)
    _CREDITORS_CACHE = None
    _CREDITORS_CACHE_KEY = None


def _norm_org_name(name: str) -> str:
    """Нормализует название организации для дедупликации и поиска."""
    s = (name or "").lower().replace("ё", "е")
    s = re.sub(r'[«»"\'().,\-–—]', " ", s)
    s = re.sub(
        r"\b(пао|оао|зао|ао|ооо|нао|кб|акб|скб|мфк|мкк|пко|банк|россии|россия)\b",
        " ",
        s,
    )
    s = re.sub(r"\s+", " ", s).strip()
    return s


def find_creditor_in_db(
    name: str = "",
    inn: str = "",
    ogrn: str = "",
    db: Optional[List[Dict[str, Any]]] = None,
) -> Optional[Dict[str, Any]]:
    """Ищет кредитора в справочнике по ИНН, ОГРН, названию или алиасам."""
    items = db if db is not None else load_creditors_db()
    inn_clean = re.sub(r"\D", "", inn or "")
    ogrn_clean = re.sub(r"\D", "", ogrn or "")
    name_low = (name or "").strip().lower().replace("ё", "е")
    name_norm = _norm_org_name(name)

    # 1. Точное совпадение по ИНН / ОГРН
    if inn_clean:
        for item in items:
            if re.sub(r"\D", "", item.get("inn", "")) == inn_clean:
                return item
    if ogrn_clean:
        for item in items:
            if re.sub(r"\D", "", item.get("ogrn", "")) == ogrn_clean:
                return item

    if not name_low:
        return None

    # 2. Точное совпадение по имени или алиасу
    for item in items:
        cand_names = [item.get("name", "")] + list(item.get("aliases") or [])
        for cn in cand_names:
            cn_low = (cn or "").strip().lower().replace("ё", "е")
            if not cn_low:
                continue
            if cn_low == name_low:
                return item

    # 3. Совпадение по нормализованному названию или вхождению алиаса
    if len(name_norm) >= 3:
        for item in items:
            cand_names = [item.get("name", "")] + list(item.get("aliases") or [])
            for cn in cand_names:
                cn_norm = _norm_org_name(cn)
                if not cn_norm or len(cn_norm) < 3:
                    continue
                if cn_norm == name_norm or (len(cn_norm) >= 4 and cn_norm in name_norm):
                    return item

    return None


# --------------------------------------------------------------------------- #
# Разбор сводной таблицы ОКБ («Кредистория»): «ДЕЙСТВУЮЩИЕ КРЕДИТНЫЕ ДОГОВОРЫ»
# --------------------------------------------------------------------------- #

_OKB_ACTIVE_HEADING_RE = re.compile(
    r"ДЕЙСТВУЮЩИЕ\s+КРЕДИТНЫЕ\s+ДОГОВОРЫ",
    re.IGNORECASE,
)
_OKB_CLOSED_HEADING_RE = re.compile(
    r"ЗАКРЫТЫЕ\s+КРЕДИТНЫЕ\s+ДОГОВОРЫ",
    re.IGNORECASE,
)
_OKB_TABLE_HEADER_RE = re.compile(
    r"Источник\s+данных.{0,60}?Общая\s+задолженность",
    re.IGNORECASE | re.DOTALL,
)
_OKB_SUMMARY_STOP_RE = re.compile(
    r"Внимательно\s+проверьте\s+кредитора|"
    r"Если\s+не\s+хватает\s+ещ[её]\s+немного|"
    r"ЗАКРЫТЫЕ\s+КРЕДИТНЫЕ\s+ДОГОВОРЫ|"
    r"Сведения\s+об\s+источнике",
    re.IGNORECASE,
)
_OKB_DETAIL_HEADER_RE = re.compile(r"^\s*(\d{1,3})\.\s+(.+?)\s+[-–—]\s+")
_OKB_PAGE_RUNNING_RE = re.compile(
    r"^(?:Сформирован\s+\d|№\s*Источник\s+данных|"
    r"Сумма\s+и\s+валюта|обязательства\s+Общая|Просроченная|"
    r"задолженность\s+Статус|Статус\s+платежа)",
    re.IGNORECASE,
)
_OKB_CONTRACT_LINE_RE = re.compile(
    r"^(?:Договор|Кредит|За[еёй]м|Микроза|Поручительство|"
    r"Независимая\s+гарантия|Иной|Лизинг|Овердрафт|Ипотек|Кредитная\s+карта|"
    r"Торговое\s+финансирование|Банковская\s+гарантия)",
    re.IGNORECASE,
)
# Суммы в сводной таблице: «79 166,9 р.», «0 р.», «1 000 USD», либо прочерк «-» / «—»
_OKB_MONEY_TOKEN_RE = re.compile(
    r"(?<!\d)(\d{1,3}(?:[ \u00a0]\d{3})*(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)"
    r"\s*(?:р\.|руб\.?|₽|USD|EUR|€|\$)",
    re.IGNORECASE,
)
_OKB_INN_RE = re.compile(r"ИНН[\s:№¹²³⁴⁵⁶⁷⁸⁹⁰*]*(\d{10,12})", re.IGNORECASE)
_OKB_OGRN_RE = re.compile(r"ОГРН(?:ИП)?[\s:№¹²³⁴⁵⁶⁷⁸⁹⁰*]*(\d{13,15})", re.IGNORECASE)


def _parse_ru_amount(num_str: str) -> float:
    cleaned = num_str.replace("\u00a0", "").replace(" ", "").replace(",", ".")
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def _extract_okb_row_debt(row_lines: List[str]) -> Optional[float]:
    """Извлекает значение колонки «Общая задолженность» (2-я денежная колонка) из строки таблицы.

    Возвращает ``float`` (включая ``0.0``), либо ``None``, если в строке не удалось
    распознать денежные колонки.
    """
    joined = " ".join(row_lines).replace("\u00a0", " ")

    # Ищем строку(и) с денежными суммами
    amounts = [_parse_ru_amount(m.group(1)) for m in _OKB_MONEY_TOKEN_RE.finditer(joined)]
    if len(amounts) >= 2:
        # В таблице ОКБ порядок колонок фиксирован:
        # [0] Сумма и валюта обязательства | [1] Общая задолженность | [2] Просроченная задолженность
        return amounts[1]

    # Случай, когда 1-я колонка (Сумма обязательства) — прочерк «-» или «—»,
    # например: «- 15 000 р. 0 р.» -> первая найденная сумма — Общая задолженность
    if len(amounts) == 1:
        if re.search(r"(?:^|\s)[-–—]\s+\d", joined):
            return amounts[0]
        # «89 396 р. - -» -> задолженность отсутствует
        if re.search(r"(?:р\.|руб\.?|₽)\s+[-–—]", joined, re.IGNORECASE):
            return 0.0
    return None


def _parse_okb_summary_rows(table_lines: List[str]) -> List[Dict[str, Any]]:
    """Разбирает строки сводной таблицы «ДЕЙСТВУЮЩИЕ КРЕДИТНЫЕ ДОГОВОРЫ».

    Возвращает список ``{"row_num": int, "name": str, "total_debt": Optional[float]}``.
    """
    rows: List[Tuple[int, List[str]]] = []
    expected_num = 1

    for raw_line in table_lines:
        line = raw_line.replace("\u00a0", " ").strip()
        if not line:
            continue
        if _OKB_PAGE_RUNNING_RE.match(line):
            continue

        m_start = re.match(r"^(\d{1,3})\s+(.+)$", line)
        if m_start:
            num = int(m_start.group(1))
            rest = m_start.group(2).strip()
            # Новая строка таблицы начинается со следующего порядкового номера
            # и НЕ начинается с валюты/даты (защита от переноса суммы «89 396 р.»)
            if (
                expected_num <= num <= expected_num + 2
                and not re.match(r"^(?:\d{3}\s*(?:р\.|руб|₽)|р\.|руб|₽)", rest, re.IGNORECASE)
                and re.search(r"[А-ЯЁA-Za-zа-яё]", rest)
            ):
                rows.append((num, [rest]))
                expected_num = num + 1
                continue

        if rows:
            rows[-1][1].append(line)

    parsed: List[Dict[str, Any]] = []
    for row_num, chunk in rows:
        # Имя кредитора — 1-я строка (и возможно перенос на 2-ю, до строки вида договора / сумм)
        name_parts = [chunk[0]]
        for extra in chunk[1:]:
            if _OKB_CONTRACT_LINE_RE.match(extra):
                break
            if _OKB_MONEY_TOKEN_RE.search(extra):
                break
            if re.search(r"просрочк|без\s+просрочек|\d{2}\.\d{2}\.\d{4}", extra, re.IGNORECASE):
                break
            # Если строка похожа на продолжение вида договора («заем»), останавливаемся
            if extra.lower() in ("заем", "заём", "кредит", "карта", "ипотека"):
                break
            # Продолжение длинного названия организации обычно содержит заглавные буквы/кавычки
            if re.search(r"[А-ЯЁA-Z«\"]", extra) and len(name_parts) < 3:
                name_parts.append(extra)
            else:
                break

        org_name = re.sub(r"\s+", " ", " ".join(name_parts)).strip(" ,.;:-")
        total_debt = _extract_okb_row_debt(chunk)
        if org_name:
            parsed.append({
                "row_num": row_num,
                "name": org_name,
                "total_debt": total_debt,
            })
    return parsed


def _parse_okb_active_report(
    pages_text: List[str],
    db: List[Dict[str, Any]],
) -> Optional[List[Dict[str, str]]]:
    """Разбирает отчёт ОКБ («Кредистория») по таблице «ДЕЙСТВУЮЩИЕ КРЕДИТНЫЕ ДОГОВОРЫ».

    Возвращает:
      * ``None``, если PDF не является отчётом ОКБ с таблицей действующих договоров;
      * ``list[dict]`` (в том числе ``[]``), если раздел ОКБ найден.
    """
    # 1. Ищем страницу с реальным разделом (а не оглавлением)
    summary_start_page = -1
    for i, text in enumerate(pages_text):
        if _OKB_ACTIVE_HEADING_RE.search(text) and _OKB_TABLE_HEADER_RE.search(text):
            summary_start_page = i
            break

    if summary_start_page < 0:
        return None

    # 2. Собираем строки сводной таблицы (с поддержкой многостраничной таблицы)
    table_lines: List[str] = []
    summary_end_page = summary_start_page
    in_table = False

    for page_idx in range(summary_start_page, len(pages_text)):
        page_text = pages_text[page_idx]
        if page_idx > summary_start_page and _OKB_CLOSED_HEADING_RE.search(page_text):
            break

        stopped = False
        for line in page_text.splitlines():
            stripped = line.strip()
            if not in_table:
                if re.search(r"Статус\s+платежа", stripped, re.IGNORECASE):
                    in_table = True
                continue

            if _OKB_SUMMARY_STOP_RE.search(stripped) or _OKB_DETAIL_HEADER_RE.match(stripped):
                stopped = True
                break
            table_lines.append(stripped)

        summary_end_page = page_idx
        if stopped:
            break

    rows = _parse_okb_summary_rows(table_lines)
    if not rows:
        return []

    # 3. Фильтруем по ненулевой «Общей задолженности» и собираем номера строк для дообогащения
    active_rows = [
        r for r in rows
        if r["total_debt"] is None or r["total_debt"] > 0.0
    ]
    if not active_rows:
        return []

    # Предварительно определяем, каких организаций нет в creditors_db.json (нужны ИНН/ОГРН из карточек)
    need_details_by_row: Dict[int, str] = {}
    for r in active_rows:
        matched = find_creditor_in_db(r["name"], db=db)
        if not matched or not matched.get("inn") or not matched.get("ogrn"):
            need_details_by_row[r["row_num"]] = _norm_org_name(r["name"])

    # 4. Дообогащаем ИНН и ОГРН из детальных карточек «Сведения об источнике» в активном разделе
    extracted_reqs: Dict[str, Tuple[str, str]] = {}  # norm_name -> (inn, ogrn)
    if need_details_by_row:
        needed_norms = set(need_details_by_row.values())
        for page_idx in range(summary_end_page, len(pages_text)):
            if len(extracted_reqs) >= len(needed_norms):
                break
            p_text = pages_text[page_idx]
            if page_idx > summary_start_page and _OKB_CLOSED_HEADING_RE.search(p_text):
                # Дошли до закрытых кредитов — дальше не смотрим
                if not re.search(r"Действующие\s+кредитные\s+договоры", p_text[:250], re.IGNORECASE):
                    break

            for m_hdr in re.finditer(r"(?m)^\s*(\d{1,3})\.\s+(.+?)\s+[-–—]\s+", p_text):
                rnum = int(m_hdr.group(1))
                norm_key = need_details_by_row.get(rnum)
                if not norm_key or norm_key in extracted_reqs:
                    continue
                snippet = p_text[m_hdr.start():m_hdr.start() + 1400]
                inn_m = _OKB_INN_RE.search(snippet)
                ogrn_m = _OKB_OGRN_RE.search(snippet)
                inn_val = inn_m.group(1) if inn_m else ""
                ogrn_val = ogrn_m.group(1) if ogrn_m else ""
                if inn_val or ogrn_val:
                    extracted_reqs[norm_key] = (inn_val, ogrn_val)

    # 5. Дедупликация и финальная сборка (в порядке появления в таблице)
    result_map: Dict[str, Dict[str, str]] = {}
    for r in active_rows:
        raw_name = r["name"]
        if _is_bki_or_noise(raw_name):
            continue
        norm_key = _norm_org_name(raw_name)
        ext_inn, ext_ogrn = extracted_reqs.get(norm_key, ("", ""))

        matched = find_creditor_in_db(raw_name, inn=ext_inn, ogrn=ext_ogrn, db=db)
        if matched:
            final_name = matched.get("name") or raw_name
            final_inn = matched.get("inn") or ext_inn
            final_ogrn = matched.get("ogrn") or ext_ogrn
            final_addr = matched.get("address") or ""
        else:
            final_name = raw_name
            final_inn = ext_inn
            final_ogrn = ext_ogrn
            final_addr = ""

        dedup_key = re.sub(r"\D", "", final_inn) or norm_key
        if not dedup_key:
            continue
        if dedup_key not in result_map:
            result_map[dedup_key] = {
                "name": final_name,
                "inn": final_inn,
                "ogrn": final_ogrn,
                "address": final_addr,
            }
        else:
            existing = result_map[dedup_key]
            if not existing["inn"] and final_inn:
                existing["inn"] = final_inn
            if not existing["ogrn"] and final_ogrn:
                existing["ogrn"] = final_ogrn
            if not existing["address"] and final_addr:
                existing["address"] = final_addr

    return list(result_map.values())


# --------------------------------------------------------------------------- #
# Извлечение текста PDF и универсальный фолбэк (НБКИ / сканы)
# --------------------------------------------------------------------------- #


def _extract_pages_from_pdf(pdf_path: str) -> List[str]:
    """Извлекает текст постранично из PDF через pypdf с фолбэком на OCR.

    Для отчётов ОКБ («Кредистория») прекращает чтение, как только после
    раздела «ДЕЙСТВУЮЩИЕ КРЕДИТНЫЕ ДОГОВОРЫ» начинается «ЗАКРЫТЫЕ КРЕДИТНЫЕ
    ДОГОВОРЫ» — это ускоряет разбор объёмных 150-страничных отчётов в разы.
    """
    pages: List[str] = []
    okb_active_seen = False
    try:
        reader = pypdf.PdfReader(pdf_path)
        for page in reader.pages:
            txt = page.extract_text() or ""
            if okb_active_seen and _OKB_CLOSED_HEADING_RE.search(txt):
                if not re.search(r"Действующие\s+кредитные\s+договоры", txt[:250], re.IGNORECASE):
                    break
            pages.append(txt)
            if not okb_active_seen and _OKB_ACTIVE_HEADING_RE.search(txt) and _OKB_TABLE_HEADER_RE.search(txt):
                okb_active_seen = True
    except Exception:
        logger.warning("Ошибка чтения PDF через pypdf: %s", pdf_path, exc_info=True)

    total_chars = sum(len(p.strip()) for p in pages)
    if total_chars >= 120:
        return pages

    # Фолбэк на OCR, если PDF — скан
    try:
        import pypdfium2 as pdfium  # type: ignore
        from core.passport_parser import _get_ocr_engine, _iter_result_items

        ocr = _get_ocr_engine()
        if ocr is None:
            return pages
        doc = pdfium.PdfDocument(pdf_path)
        ocr_pages: List[str] = []
        max_pages = min(len(doc), 30)
        try:
            for i in range(max_pages):
                page = doc[i]
                try:
                    bitmap = page.render(scale=2.0)
                    pil_img = bitmap.to_pil()
                finally:
                    page.close()
                result = ocr(pil_img)
                if isinstance(result, tuple):
                    result = result[0] if result else None
                items = _iter_result_items(result)
                ocr_pages.append("\n".join(txt for _b, txt, _s in items if txt))
        finally:
            doc.close()
        if any(p.strip() for p in ocr_pages):
            return ocr_pages
    except Exception:
        logger.info("OCR-фолбэк для БКИ недоступен или не дал результата", exc_info=True)

    return pages


# Паттерн для поиска юридических лиц (банков, МФО, ПКО) в тексте отчётов НБКИ и прочих БКИ
_ORG_REGEX = re.compile(
    r"(?:"
    r"(?:ПАО|АО|ООО|ОАО|ЗАО|НАО|КБ|АКБ|СКБ)\s+"
    r"(?:(?:МФК|МКК|ПКО|КБ|АКБ|СКБ|Банк)\s+)?"
    r"(?:[«\"][^»\"\n]{2,80}[»\"]|[А-ЯЁA-Z][А-ЯЁа-яёA-Za-z0-9\- ]{2,55})"
    r"|"
    r"(?:Банк|МФК|МКК|ПКО)\s+[«\"][^»\"\n]{2,70}[»\"]"
    r")",
    re.MULTILINE,
)

# Слова-признаки, что найденное юрлицо относится к самому БКИ (исключаем)
_BKI_STOPWORDS = (
    "нбки", "национальное бюро кредитных историй",
    "окб", "объединенное кредитное бюро", "объединённое кредитное бюро",
    "скоринг бюро", "эквифакс", "кредитная история",
    "центральный каталог", "банк россии", "цб рф",
)

_CREDITOR_KEYWORDS = (
    "банк", "мфк", "мкк", "пко", "займ", "кредит", "финанс",
    "коллект", "деньги", "капитал", "траст", "эос", "феникс",
    "филберт", "пкб", "сбер", "втб", "альфа", "тинькофф", "тбанк",
    "совком", "почта", "отп", "мкб", "уралсиб", "ренессанс", "хоум",
    "райффайзен", "газпром", "росбанк", "россельхоз", "промсвязь",
    "фнс", "налогов",
)


def _is_bki_or_noise(name: str) -> bool:
    low = (name or "").lower().replace("ё", "е")
    if any(sw in low for sw in _BKI_STOPWORDS):
        return True
    if len(low.strip()) < 4:
        return True
    return False


def _looks_like_creditor(name: str) -> bool:
    low = (name or "").lower().replace("ё", "е")
    return any(kw in low for kw in _CREDITOR_KEYWORDS)


def parse_bki_pages(pages_text: List[str], db: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, str]]:
    """Извлекает список уникальных кредиторов из постраничного текста отчёта БКИ."""
    if not pages_text:
        return []

    creditors_db = db if db is not None else load_creditors_db()

    # 1. Приоритет — структурированный разбор сводной таблицы ОКБ «ДЕЙСТВУЮЩИЕ КРЕДИТНЫЕ ДОГОВОРЫ»
    okb_result = _parse_okb_active_report(pages_text, creditors_db)
    if okb_result is not None:
        return okb_result

    # 2. Универсальный фолбэк (НБКИ / нестандартные форматы)
    text = "\n".join(p for p in pages_text if p and p.strip()).strip()
    if not text:
        return []

    found_map: Dict[str, Dict[str, str]] = {}

    def _add_creditor(name: str, inn: str = "", ogrn: str = "", address: str = "") -> None:
        clean_name = re.sub(r"\s+", " ", (name or "").strip(" ,.;:-"))
        if not clean_name or _is_bki_or_noise(clean_name):
            return

        matched = find_creditor_in_db(clean_name, inn=inn, ogrn=ogrn, db=creditors_db)
        if matched:
            final_name = matched.get("name") or clean_name
            final_inn = matched.get("inn") or inn
            final_ogrn = matched.get("ogrn") or ogrn
            final_addr = matched.get("address") or address
        else:
            final_name = clean_name
            final_inn = inn
            final_ogrn = ogrn
            final_addr = address

        key = re.sub(r"\D", "", final_inn) or _norm_org_name(final_name)
        if not key:
            return
        if key not in found_map:
            found_map[key] = {
                "name": final_name,
                "inn": final_inn,
                "ogrn": final_ogrn,
                "address": final_addr,
            }
        else:
            existing = found_map[key]
            if not existing["inn"] and final_inn:
                existing["inn"] = final_inn
            if not existing["ogrn"] and final_ogrn:
                existing["ogrn"] = final_ogrn
            if not existing["address"] and final_addr:
                existing["address"] = final_addr

    text_low = text.lower().replace("ё", "е")
    for item in creditors_db:
        inn = re.sub(r"\D", "", item.get("inn", ""))
        if inn and len(inn) >= 10 and inn in text:
            _add_creditor(item["name"], inn=inn, ogrn=item.get("ogrn", ""), address=item.get("address", ""))
            continue
        names = [item.get("name", "")] + list(item.get("aliases") or [])
        for alias in names:
            al = (alias or "").strip().lower().replace("ё", "е")
            if len(al) < 4:
                continue
            pat = r"(?<![а-яa-z0-9])" + re.escape(al) + r"(?![а-яa-z0-9])"
            if re.search(pat, text_low):
                _add_creditor(item["name"], inn=inn, ogrn=item.get("ogrn", ""), address=item.get("address", ""))
                break

    for m in _ORG_REGEX.finditer(text):
        org_raw = m.group(0).strip()
        if _is_bki_or_noise(org_raw):
            continue
        start = max(0, m.start() - 40)
        end = min(len(text), m.end() + 200)
        window = text[start:end]

        inn_m = _OKB_INN_RE.search(window)
        ogrn_m = _OKB_OGRN_RE.search(window)
        inn_val = inn_m.group(1) if inn_m else ""
        ogrn_val = ogrn_m.group(1) if ogrn_m else ""

        if _looks_like_creditor(org_raw) or inn_val or ogrn_val:
            _add_creditor(org_raw, inn=inn_val, ogrn=ogrn_val)

    return list(found_map.values())


def parse_bki_pdf(pdf_path: str) -> List[Dict[str, str]]:
    """Извлекает список уникальных кредиторов из PDF кредитного отчёта (ОКБ / НБКИ).

    Возвращает список словарей:
    ``[{"name": str, "inn": str, "ogrn": str, "address": str}, ...]``
    """
    if not pdf_path or not os.path.isfile(pdf_path):
        raise FileNotFoundError(f"Файл отчёта не найден: {pdf_path}")

    pages = _extract_pages_from_pdf(pdf_path)
    return parse_bki_pages(pages)
