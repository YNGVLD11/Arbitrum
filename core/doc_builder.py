"""Единый диспетчер пакетной генерации документов по должнику.

Объединяет генерацию:
  * Группа А – Публикации и суд: Согласие АУ, Заявка в «Коммерсантъ», ЕФРСБ,
    Ходатайство о приобщении (если выбрано).
  * Группа Б – Запросы в госорганы (16 шаблонов).
  * Группа В – Участникам дела (Банки, Уведомление кредиторам, Работодателю,
    Должнику/супругу).

Автоматически раскладывает файлы по подпапкам дела (``Суд/``, ``Публикации/``,
``Запросы/``) и возвращает набор ключей чек-листа, которые можно отметить
как выполненные.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from core.converter import convert_word_to_pdf
from core.inquiry_generator import TEMPLATES_CONFIG, generate_single_inquiry, detect_region_info, _region_by_id
from core.logging_setup import get_logger
from core.paths import (
    build_consent_filename,
    build_doc_filename,
    format_debtor_initials,
    get_debtor_dir,
    safe_filename,
    unique_filepath,
)
from core.publications_generator import (
    generate_consent_doc,
    generate_efrsb_doc,
    generate_kommersant_doc,
)

logger = get_logger(__name__)

# Группа А – Публикации и суд
GROUP_A_DOCS = [
    {"id": "pub_consent", "name": "Согласие АУ", "subfolder": "Суд", "checklist_key": "consent"},
    {"id": "pub_kommersant", "name": "Заявка в «Коммерсантъ»", "subfolder": "Публикации", "checklist_key": "kommersant"},
    {"id": "pub_efrsb", "name": "Текст публикации ЕФРСБ", "subfolder": "Публикации", "checklist_key": "efrsb"},
]

# Группа В – Участникам дела (подмножество TEMPLATES_CONFIG)
GROUP_C_IDS = {"banks", "creditors_notify", "employer", "debtor_spouse"}

# Группа Б – Запросы в госорганы (все остальные шаблоны из TEMPLATES_CONFIG)
GROUP_B_DOCS = [t for t in TEMPLATES_CONFIG if t["id"] not in GROUP_C_IDS]
GROUP_C_DOCS = [t for t in TEMPLATES_CONFIG if t["id"] in GROUP_C_IDS]

# Стартовый пакет: основные публикации + ключевые госорганы + уведомления
STARTER_PACK_IDS = (
    {"pub_consent", "pub_kommersant", "pub_efrsb"}
    | {t["id"] for t in GROUP_B_DOCS}
    | {"banks", "creditors_notify", "debtor_spouse"}
)


def get_templates_dir() -> str:
    """Возвращает каталог с .docx шаблонами."""
    base = getattr(sys, "_MEIPASS", None) or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets", "templates")


def build_documents_batch(
    debtor_record: Dict[str, Any],
    selected_ids: List[str],
    manager_settings: Any,
    output_base_dir: str,
    region_id: Optional[str] = None,
    progress_callback: Optional[Callable[[int, str], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> Dict[str, Any]:
    """Пакетно формирует выбранные документы для должника.

    Args:
        debtor_record: словарь должника (из БД или формы; может содержать ``parsed_raw``).
        selected_ids: список ID из GROUP_A_DOCS / GROUP_B_DOCS / GROUP_C_DOCS.
        manager_settings: экземпляр AppSettings (или объект с полями manager_*).
        output_base_dir: корневой каталог сохранения из настроек.
        region_id: явно выбранный ID региона (если None – автоопределение).
    """
    raw = dict(debtor_record.get("parsed_raw") or {})
    # Объединяем плоские поля с raw_data и настройками АУ
    merged_data: Dict[str, Any] = dict(raw)
    for k, v in debtor_record.items():
        if k != "parsed_raw" and v not in (None, ""):
            merged_data.setdefault(k, v)

    debtor_fio = (
        merged_data.get("debtor_fio")
        or debtor_record.get("full_name")
        or "Должник"
    ).strip()
    case_number = (
        merged_data.get("case_number")
        or debtor_record.get("case_number")
        or ""
    ).strip()

    # Подставляем реквизиты АУ из настроек
    for attr in (
        "manager_fio", "manager_fio_gen", "manager_gender",
        "manager_phone", "manager_email",
        "manager_inn", "manager_snils", "manager_corr_address",
        "manager_sro", "manager_sro_requisites",
    ):
        val = getattr(manager_settings, attr, "") or ""
        if val:
            merged_data[attr] = val

    # Для генераторов публикаций нужен словарь в формате debtor_record с parsed_raw
    pub_debtor = dict(debtor_record)
    pub_debtor["full_name"] = debtor_fio
    pub_debtor["case_number"] = case_number
    pub_debtor["parsed_raw"] = merged_data

    templates_dir = get_templates_dir()
    selected_set = set(selected_ids or [])

    # Собираем очередь задач
    queue: List[Dict[str, Any]] = []
    for item in GROUP_A_DOCS:
        if item["id"] in selected_set:
            queue.append({"kind": "pub", **item})
    for item in GROUP_B_DOCS:
        if item["id"] in selected_set:
            queue.append({"kind": "gov", **item})
    for item in GROUP_C_DOCS:
        if item["id"] in selected_set:
            queue.append({"kind": "party", **item})

    total = len(queue) or 1
    generated_files: List[str] = []
    warnings: List[str] = []
    completed_checklist: Dict[str, bool] = {}

    needs_region = any(q["kind"] in ("gov", "party") for q in queue)
    region_info: Dict[str, Any] = {}
    if needs_region:
        region_info = (
            _region_by_id(region_id)
            if region_id
            else detect_region_info(
                merged_data.get("debtor_address", "") or debtor_record.get("address", ""),
                merged_data.get("court_name", ""),
            )
        )
        if not region_info:
            warnings.append(
                "Регион не определён – адресаты в запросах в госорганы не заполнены. "
                "Выберите регион вручную или проверьте адрес должника."
            )

    debtor_root_dir = get_debtor_dir(output_base_dir, debtor_fio, case_number, create=True)
    today_str = datetime.now().strftime("%d.%m.%Y")
    cancelled = False

    gov_generated = False
    creditors_generated = False

    for idx, task in enumerate(queue):
        if is_cancelled and is_cancelled():
            cancelled = True
            warnings.append("Формирование документов отменено пользователем.")
            break

        if progress_callback:
            pct = int((idx / total) * 100)
            progress_callback(pct, f"Формирование: {task['name']}...")

        kind = task["kind"]
        tid = task["id"]

        try:
            if kind == "pub":
                sub = task["subfolder"]
                target_dir = get_debtor_dir(output_base_dir, debtor_fio, case_number, subfolder=sub, create=True)
                if tid == "pub_consent":
                    fname = build_consent_filename(
                        manager_fio_gen=getattr(manager_settings, "manager_fio_gen", "") or "",
                        debtor_fio=debtor_fio,
                        ext=".docx",
                        manager_fio_fallback=getattr(manager_settings, "manager_fio", "") or "",
                    )
                    out_path = unique_filepath(target_dir, fname)
                    generate_consent_doc(pub_debtor, manager_settings, out_path)
                    completed_checklist["consent"] = True
                    pdf_path = os.path.splitext(out_path)[0] + ".pdf"
                    try:
                        convert_word_to_pdf(out_path, pdf_path)
                        if os.path.exists(pdf_path):
                            generated_files.append(pdf_path)
                    except Exception as pdf_exc:  # noqa: BLE001
                        logger.warning("Не удалось конвертировать согласие АУ в PDF: %s", out_path, exc_info=True)
                        warnings.append(f"{task['name']} (PDF): не удалось сконвертировать в PDF ({pdf_exc})")
                elif tid == "pub_kommersant":
                    fname = safe_filename(f"Заявка_({format_debtor_initials(debtor_fio)}).docx", default="Заявка.docx")
                    out_path = unique_filepath(target_dir, fname)
                    generate_kommersant_doc(pub_debtor, manager_settings, out_path)
                    completed_checklist["kommersant"] = True
                    pdf_path = os.path.splitext(out_path)[0] + ".pdf"
                    try:
                        convert_word_to_pdf(out_path, pdf_path)
                        if os.path.exists(pdf_path):
                            generated_files.append(pdf_path)
                    except Exception as pdf_exc:  # noqa: BLE001
                        logger.warning("Не удалось конвертировать заявку Коммерсантъ в PDF: %s", out_path, exc_info=True)
                        warnings.append(f"{task['name']} (PDF): не удалось сконвертировать в PDF ({pdf_exc})")
                elif tid == "pub_efrsb":
                    out_path = unique_filepath(target_dir, "ЕФРСБ_введение.docx")
                    generate_efrsb_doc(pub_debtor, manager_settings, out_path)
                    completed_checklist["efrsb"] = True
                else:
                    continue
                generated_files.append(out_path)
            else:
                # Запросы в госорганы и участникам дела
                target_dir = get_debtor_dir(output_base_dir, debtor_fio, case_number, subfolder="Запросы", create=True)
                tmpl_file = task["file"]
                tmpl_path = os.path.join(templates_dir, tmpl_file)
                if not os.path.exists(tmpl_path):
                    warnings.append(f"Шаблон не найден: {tmpl_file}")
                    continue
                agency_label = task["name"].replace(" / ", " и ").replace("/", " и ")
                out_name = build_doc_filename(f"Запрос – {agency_label}", debtor_fio, ".docx")
                out_path = os.path.join(target_dir, out_name)
                generate_single_inquiry(tmpl_path, out_path, merged_data, region_info=region_info)
                generated_files.append(out_path)
                if kind == "gov":
                    gov_generated = True
                if tid in ("creditors_notify", "banks"):
                    creditors_generated = True
        except PermissionError:
            logger.warning("Файл занят другой программой: %s", task["name"])
            warnings.append(f"{task['name']}: файл открыт в Word – закройте его и повторите.")
        except Exception as exc:  # noqa: BLE001
            logger.exception("Ошибка генерации документа %s", task["name"])
            warnings.append(f"{task['name']}: {exc}")

    if gov_generated:
        completed_checklist["inquiries"] = True
    if creditors_generated:
        completed_checklist["creditors_notified"] = True

    if progress_callback and not cancelled:
        progress_callback(100, "Формирование документов завершено!")

    return {
        "output_dir": debtor_root_dir,
        "files_count": len(generated_files),
        "files": generated_files,
        "warnings": warnings,
        "completed_checklist": completed_checklist,
        "cancelled": cancelled,
    }
