"""Парсер кредитных отчётов (НБКИ / ОКБ) и работа со справочником кредиторов.

Извлекает список уникальных кредиторов (банков, МФО, ПКО) из PDF-файла
кредитного отчёта и обогащает их реквизитами (ИНН, ОГРН, почтовый адрес)
из локального справочника ``assets/creditors_db.json``.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Dict, List, Optional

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
    s = re.sub(r'[«»"\'().,]', " ", s)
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


def _extract_text_from_pdf(pdf_path: str) -> str:
    """Извлекает текст из PDF через pypdf с фолбэком на OCR (rapidocr-onnxruntime)."""
    text_parts: List[str] = []
    try:
        reader = pypdf.PdfReader(pdf_path)
        for page in reader.pages:
            txt = page.extract_text() or ""
            if txt.strip():
                text_parts.append(txt)
    except Exception:
        logger.warning("Ошибка чтения PDF через pypdf: %s", pdf_path, exc_info=True)

    full_text = "\n".join(text_parts).strip()
    if len(full_text) >= 120:
        return full_text

    # Фолбэк на OCR, если PDF – скан
    try:
        import pypdfium2 as pdfium  # type: ignore
        from rapidocr_onnxruntime import RapidOCR  # type: ignore

        ocr = RapidOCR()
        doc = pdfium.PdfDocument(pdf_path)
        ocr_parts: List[str] = []
        max_pages = min(len(doc), 30)
        for i in range(max_pages):
            page = doc[i]
            bitmap = page.render(scale=2.0)
            pil_img = bitmap.to_pil()
            result, _ = ocr(pil_img)
            if result:
                ocr_parts.append("\n".join(line[1] for line in result if len(line) > 1))
        if ocr_parts:
            return "\n".join(ocr_parts)
    except Exception:
        logger.info("OCR-фолбэк для БКИ недоступен или не дал результата", exc_info=True)

    return full_text


# Паттерн для поиска юридических лиц (банков, МФО, ПКО) в тексте отчётов НБКИ и ОКБ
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

# Слова-признаки, что найденное юрлицо относится к кредиторам (а не к самому БКИ)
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


def parse_bki_pdf(pdf_path: str) -> List[Dict[str, str]]:
    """Извлекает список уникальных кредиторов из PDF кредитного отчёта (НБКИ / ОКБ).

    Возвращает список словарей:
    ``[{"name": str, "inn": str, "ogrn": str, "address": str}, ...]``
    """
    if not pdf_path or not os.path.isfile(pdf_path):
        raise FileNotFoundError(f"Файл отчёта не найден: {pdf_path}")

    text = _extract_text_from_pdf(pdf_path)
    if not text.strip():
        return []

    db = load_creditors_db()
    found_map: Dict[str, Dict[str, str]] = {}

    def _add_creditor(name: str, inn: str = "", ogrn: str = "", address: str = "") -> None:
        clean_name = re.sub(r"\s+", " ", (name or "").strip(" ,.;:-"))
        if not clean_name or _is_bki_or_noise(clean_name):
            return

        # Обогащаем из справочника
        matched = find_creditor_in_db(clean_name, inn=inn, ogrn=ogrn, db=db)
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
            # Дополняем пустые поля, если встретились позже
            existing = found_map[key]
            if not existing["inn"] and final_inn:
                existing["inn"] = final_inn
            if not existing["ogrn"] and final_ogrn:
                existing["ogrn"] = final_ogrn
            if not existing["address"] and final_addr:
                existing["address"] = final_addr

    # 1. Ищем явные упоминания кредиторов из справочника (по ИНН или названию/алиасу)
    text_low = text.lower().replace("ё", "е")
    for item in db:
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

    # 2. Ищем организации по регулярному выражению (включая тех, кого нет в справочнике)
    for m in _ORG_REGEX.finditer(text):
        org_raw = m.group(0).strip()
        if _is_bki_or_noise(org_raw):
            continue
        # Берём контекст вокруг совпадения для поиска ИНН/ОГРН
        start = max(0, m.start() - 40)
        end = min(len(text), m.end() + 200)
        window = text[start:end]

        inn_m = re.search(r"ИНН[:\s№]*(\d{10,12})", window, re.IGNORECASE)
        ogrn_m = re.search(r"ОГРН[:\s№]*(\d{13,15})", window, re.IGNORECASE)
        inn_val = inn_m.group(1) if inn_m else ""
        ogrn_val = ogrn_m.group(1) if ogrn_m else ""

        if _looks_like_creditor(org_raw) or inn_val or ogrn_val:
            _add_creditor(org_raw, inn=inn_val, ogrn=ogrn_val)

    return list(found_map.values())
