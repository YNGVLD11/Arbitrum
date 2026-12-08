import os
import re
from datetime import datetime
import docx
from docx.shared import Cm, Pt, Inches
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml, OxmlElement
from docx.oxml.ns import nsdecls, qn

from core.court_parser import inflect_fio
from core.docx_render import replace_placeholders
from core.logging_setup import get_logger

logger = get_logger(__name__)

# Ширина подписи в документах (см).
SIGNATURE_WIDTH_CM = 2.4


def _is_female_fio(fio: str) -> bool:
    """Определяет женский род по отчеству (…вна / …чна / …шна)."""
    parts = (fio or "").split()
    if len(parts) < 3:
        return False
    patronymic = parts[2].lower()
    return patronymic.endswith(("вна", "чна", "шна", "ична", "инична"))



def set_cell_borders(cell, top="single", bottom="single", left="single", right="single",
                     color="000000", sz="4"):
    """Устанавливает тонкие рамки таблицы."""
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = parse_xml(
        f'<w:tcBorders {nsdecls("w")}>\n'
        f'  <w:top w:val="{top}" w:sz="{sz}" w:space="0" w:color="{color}"/>\n'
        f'  <w:left w:val="{left}" w:sz="{sz}" w:space="0" w:color="{color}"/>\n'
        f'  <w:bottom w:val="{bottom}" w:sz="{sz}" w:space="0" w:color="{color}"/>\n'
        f'  <w:right w:val="{right}" w:sz="{sz}" w:space="0" w:color="{color}"/>\n'
        f'</w:tcBorders>'
    )
    tcPr.append(tcBorders)


def set_cell_margins(cell, top=20, bottom=20, left=60, right=60):
    """Сверхкомпактные внутренние отступы ячейки таблицы."""
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = parse_xml(
        f'<w:tcMar {nsdecls("w")}>\n'
        f'  <w:top w:w="{top}" w:type="dxa"/>\n'
        f'  <w:bottom w:w="{bottom}" w:type="dxa"/>\n'
        f'  <w:left w:w="{left}" w:type="dxa"/>\n'
        f'  <w:right w:w="{right}" w:type="dxa"/>\n'
        f'</w:tcMar>'
    )
    tcPr.append(tcMar)


def clean_address(addr: str) -> str:
    """Удаляет 6-значный почтовый индекс и начальные запятые."""
    if not addr:
        return ""
    res = re.sub(r"^\s*\d{6}\s*,\s*", "", addr.strip())
    res = re.sub(r"^\s*\d{6}\s*", "", res)
    return res.strip()


def clean_snils_digits(snils: str) -> str:
    """Удаляет тире и пробелы из СНИЛС (только цифры)."""
    if not snils:
        return ""
    return re.sub(r"[^\d]", "", snils)


def abbreviate_court(court_name: str) -> str:
    """Сокращает 'Арбитражный суд ...' до 'АС ...'."""
    if not court_name:
        return ""
    c = court_name.strip()
    c = re.sub(r"^Арбитражный\s+суд\s+", "АС ", c, flags=re.IGNORECASE)
    return c


def format_short_fio(full_name: str) -> str:
    """Иванов Иван Иванович -> Иванов И. И."""
    if not full_name:
        return ""
    parts = full_name.strip().split()
    if len(parts) == 1:
        return parts[0]
    elif len(parts) == 2:
        return f"{parts[0]} {parts[1][0]}."
    else:
        return f"{parts[0]} {parts[1][0]}. {parts[2][0]}."


def generate_kommersant_doc(debtor_data: dict, manager_settings, output_path: str):
    """Генерирует заявку-договор в АО «Коммерсантъ» по шаблону-плейсхолдеру."""
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    template_path = os.path.join(base_dir, "assets", "templates", "Шаблон_Коммерсантъ_Заявка.docx")

    if not os.path.exists(template_path):
        raise FileNotFoundError(f"Файл шаблона заявки Коммерсантъ не найден: {template_path}")

    doc = docx.Document(template_path)

    today_str = datetime.now().strftime("%d.%m.%Y")

    raw = debtor_data.get("parsed_raw") or {}
    debtor_fio = debtor_data.get("full_name") or raw.get("debtor_fio") or ""
    debtor_fio_gen = raw.get("debtor_fio_gen") or inflect_fio(debtor_fio, "gent") or debtor_fio
    debtor_fio_accs = inflect_fio(debtor_fio, "accs") or debtor_fio

    birth_date = debtor_data.get("birth_date") or raw.get("debtor_birth_date") or ""
    birth_place = debtor_data.get("birth_place") or raw.get("debtor_birth_place") or ""
    address = debtor_data.get("address") or raw.get("debtor_address") or ""
    inn = debtor_data.get("inn") or raw.get("debtor_inn") or ""
    snils = debtor_data.get("snils") or raw.get("debtor_snils") or ""
    court_name = debtor_data.get("court_name") or raw.get("court_name") or ""
    case_number = debtor_data.get("case_number") or raw.get("case_number") or ""
    decision_date = debtor_data.get("decision_date") or raw.get("decision_date") or ""

    mgr_fio = getattr(manager_settings, "manager_fio", "") or ""
    mgr_phone = getattr(manager_settings, "manager_phone", "") or ""
    mgr_email = getattr(manager_settings, "manager_email", "") or ""
    mgr_inn = getattr(manager_settings, "manager_inn", "") or ""
    mgr_snils = getattr(manager_settings, "manager_snils", "") or ""
    mgr_addr = getattr(manager_settings, "manager_corr_address", "") or ""
    # Данные СРО берутся из настроек. Раньше здесь были зашиты реквизиты
    # конкретной СРО – заявка от управляющего из другой СРО содержала ложные
    # сведения о членстве.
    mgr_sro = getattr(manager_settings, "manager_sro", "") or ""

    def set_clean_text(paragraph, text: str):
        """Сохраняет форматирование первого run и заменяет текст."""
        if not paragraph.runs:
            paragraph.add_run(text)
            return
        for r in paragraph.runs[1:]:
            paragraph._p.remove(r._r)
        paragraph.runs[0].text = text

    # Заполнение шаблона по именованным плейсхолдерам.
    court_short = abbreviate_court(court_name)
    clean_addr = clean_address(address)
    snils_no_dash = clean_snils_digits(snils)
    mgr_snils_no_dash = clean_snils_digits(mgr_snils)

    birth_part = f"{birth_date}, " if birth_date else ""
    place_part = f"{birth_place}, " if birth_place else ""

    sro_part = f"член {mgr_sro} " if mgr_sro else ""
    sro_requisites = getattr(manager_settings, "manager_sro_requisites", "") or ""

    reduced_text = (
        f"{court_short} реш. {decision_date} по делу {case_number} признал банкротом "
        f"{debtor_fio_accs} ({birth_part}{place_part}СНИЛС {snils_no_dash}, ИНН {inn}, {clean_addr}) "
        f"и ввел реализацию имущества сроком на 6 мес. "
        f"ФУ {mgr_fio} (ИНН {mgr_inn}, СНИЛС {mgr_snils_no_dash}), "
        f"{sro_part}"
        + (f"({sro_requisites}). " if sro_requisites else ". ")
        + f"Требования - 2 мес. с публикации: {mgr_addr}. С/з не назначено."
    )

    mapping = {
        "TODAY_DATE": today_str,
        "MANAGER_FIO": mgr_fio,
        "MANAGER_SRO": mgr_sro,
        "MANAGER_ADDRESS": mgr_addr,
        "MANAGER_SNILS": mgr_snils,
        "MANAGER_INN": mgr_inn,
        "MANAGER_PHONE": mgr_phone,
        "MANAGER_EMAIL": mgr_email,
        "MANAGER_SHORT_FIO": format_short_fio(mgr_fio),
        "DEBTOR_FIO": debtor_fio,
        "DEBTOR_BIRTH_DATE": birth_date,
        "DEBTOR_BIRTH_PLACE": birth_place,
        "DEBTOR_ADDRESS": address,
        "DEBTOR_INN": inn,
        "DEBTOR_SNILS": snils,
        "COURT_NAME": court_name,
        "CASE_NUMBER": case_number,
        "DECISION_DATE": decision_date,
        "PUBLICATION_TEXT": reduced_text,
    }
    leftover = replace_placeholders(doc, mapping)
    if leftover:
        logger.warning("Незаполненные плейсхолдеры в заявке Коммерсантъ: %s", sorted(leftover))

    short_mgr = format_short_fio(mgr_fio)
    # Подпись – только пользовательская, из профиля. В шаблон факсимиле
    # не входит (раньше в нём лежала опубликованная подпись).
    from core.database import get_signature_path
    user_sig_path = get_signature_path()
    has_user_sig = os.path.exists(user_sig_path)
    drawing_el = None
    if len(doc.tables) > 1:
        t1 = doc.tables[1]
        if len(t1.rows) > 0 and len(t1.rows[0].cells) > 1:
            drawings = t1.rows[0].cells[1].paragraphs[0]._p.xpath('.//w:drawing')
            if drawings and has_user_sig:
                drawing_el = drawings[0]
                # Replace drawing image blob with user's signature
                blips = t1.rows[0].cells[1]._tc.xpath('.//a:blip')
                if blips:
                    rId = blips[0].get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed')
                    if rId and rId in doc.part.related_parts:
                        try:
                            with open(user_sig_path, 'rb') as f_sig:
                                doc.part.related_parts[rId]._blob = f_sig.read()
                        except Exception:
                            pass

        # Удаляем Table 1 и соседние пустые абзацы из тела документа
        body = doc._body._element
        tbl1_el = t1._tbl
        prev = tbl1_el.getprevious()
        nxt = tbl1_el.getnext()
        if prev is not None and prev.tag.endswith('p') and not prev.xpath('.//w:t'):
            body.remove(prev)
        if nxt is not None and nxt.tag.endswith('p') and not nxt.xpath('.//w:t'):
            body.remove(nxt)
        body.remove(tbl1_el)

    # Добавляем чистый абзац подписи с рисунком на той же строке
    p_sig = doc.add_paragraph()
    p_sig.paragraph_format.space_before = Pt(4)
    p_sig.paragraph_format.space_after = Pt(0)
    p_sig.paragraph_format.line_spacing = 1.0

    r_sig_txt = p_sig.add_run(f"Заказчик:  {short_mgr} финансовый управляющий    ")
    r_sig_txt.font.name = "Arial"
    r_sig_txt.font.size = Pt(8.5)
    r_sig_txt.bold = True

    if drawing_el is not None:
        # Корректируем размеры рисунка для идеальной компактности
        wp_inline = drawing_el.xpath('.//wp:inline')
        if wp_inline:
            ext_list = wp_inline[0].xpath('.//wp:extent')
            if ext_list:
                ext_list[0].set('cx', '520000')
                ext_list[0].set('cy', '520000')
        xfrm_list = drawing_el.xpath('.//a:xfrm/a:ext')
        if xfrm_list:
            xfrm_list[0].set('cx', '520000')
            xfrm_list[0].set('cy', '520000')

        # Опускаем картинку на базовую линию текста через w:position, чтобы она была на одном вертикальном уровне
        r_sig_img = OxmlElement('w:r')
        rPr = OxmlElement('w:rPr')
        pos = OxmlElement('w:position')
        pos.set(qn('w:val'), '-18')
        rPr.append(pos)
        r_sig_img.append(rPr)
        r_sig_img.append(drawing_el)
        p_sig._p.append(r_sig_img)

    # Устанавливаем комфортные отступы документа, чтобы весь контент гарантированно умещался на 1 листе
    for section in doc.sections:
        section.top_margin = Pt(28)
        section.bottom_margin = Pt(28)

    doc.save(output_path)


def generate_efrsb_doc(debtor_data: dict, manager_settings, output_path: str):
    """
    Генерирует текст сообщения для ЕФРСБ (Word-документ) с чистыми абзацами (Enter)
    без символов разрыва строки Shift+Enter.
    """
    doc = docx.Document()

    for section in doc.sections:
        section.top_margin = Inches(0.8)
        section.bottom_margin = Inches(0.8)
        section.left_margin = Inches(0.8)
        section.right_margin = Inches(0.8)

    raw = debtor_data.get("parsed_raw") or {}
    debtor_fio = debtor_data.get("full_name") or raw.get("debtor_fio") or ""
    debtor_fio_gen = raw.get("debtor_fio_gen") or inflect_fio(debtor_fio, "gent") or debtor_fio
    debtor_fio_accs = inflect_fio(debtor_fio, "accs") or debtor_fio

    birth_date = debtor_data.get("birth_date") or raw.get("debtor_birth_date") or ""
    birth_place = debtor_data.get("birth_place") or raw.get("debtor_birth_place") or ""
    address = debtor_data.get("address") or raw.get("debtor_address") or ""
    inn = debtor_data.get("inn") or raw.get("debtor_inn") or ""
    snils = debtor_data.get("snils") or raw.get("debtor_snils") or ""
    court_name = debtor_data.get("court_name") or raw.get("court_name") or ""
    case_number = debtor_data.get("case_number") or raw.get("case_number") or ""
    decision_date = debtor_data.get("decision_date") or raw.get("decision_date") or ""

    mgr_fio = getattr(manager_settings, "manager_fio", "") or ""
    mgr_phone = getattr(manager_settings, "manager_phone", "") or ""
    mgr_email = getattr(manager_settings, "manager_email", "") or ""
    mgr_inn = getattr(manager_settings, "manager_inn", "") or ""
    mgr_snils = getattr(manager_settings, "manager_snils", "") or ""
    mgr_addr = getattr(manager_settings, "manager_corr_address", "") or ""
    mgr_sro = getattr(manager_settings, "manager_sro", "") or ""
    approved_verb = "утверждена" if _is_female_fio(mgr_fio) else "утвержден"
    sro_suffix = f" – член {mgr_sro}" if mgr_sro else ""

    # Заголовок
    p_title = doc.add_paragraph()
    p_title.paragraph_format.space_before = Pt(0)
    p_title.paragraph_format.space_after = Pt(14)
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_t = p_title.add_run("СООБЩЕНИЕ О ВВЕДЕНИИ РЕАЛИЗАЦИИ ИМУЩЕСТВА (ДЛЯ ЕФРСБ)")
    r_t.bold = True
    r_t.font.name = "Times New Roman"
    r_t.font.size = Pt(12)

    paragraphs_text = [
        f"Решением {court_name} от {decision_date} г. по делу № {case_number} "
        f"{debtor_fio} (дата рождения: {birth_date} г., место рождения: {birth_place}, "
        f"СНИЛС: {snils}, ИНН: {inn}, адрес регистрации по месту жительства: {address}) "
        f"признан(а) несостоятельным(ой) (банкротом) и введена процедура реализации имущества гражданина.",

        f"Финансовым управляющим {approved_verb} {mgr_fio} (ИНН {mgr_inn}, СНИЛС {mgr_snils}, "
        f"телефон: {mgr_phone}, эл. почта: {mgr_email}){sro_suffix}.",

        f"Реестр требований кредиторов подлежит закрытию по истечении двух месяцев с даты опубликования "
        f"сообщения о введении реализации имущества {debtor_fio_gen} в газете «Коммерсантъ».",

        f"Адрес для заявления кредиторами требований и направления корреспонденции финансовому управляющему: "
        f"{mgr_addr}."
    ]

    for p_txt in paragraphs_text:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(8)
        p.paragraph_format.line_spacing = 1.15
        p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        run = p.add_run(p_txt)
        run.font.name = "Times New Roman"
        run.font.size = Pt(11)

    doc.save(output_path)


def generate_consent_doc(debtor_data: dict, manager_settings, output_path: str):
    """
    Генерирует Заявление-согласие арбитражного управляющего в суд и СРО
    на базе оригинального шаблона с сохранением всех стилей, отступов и росписи.
    """
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    template_path = os.path.join(base_dir, "assets", "templates", "Шаблон_Согласие_АУ.docx")

    if not os.path.exists(template_path):
        raise FileNotFoundError(f"Файл шаблона заявления-согласия не найден: {template_path}")

    doc = docx.Document(template_path)

    raw = debtor_data.get("parsed_raw") or {}
    debtor_fio = debtor_data.get("full_name") or raw.get("debtor_fio") or ""
    birth_date = debtor_data.get("birth_date") or raw.get("debtor_birth_date") or ""

    court_name = debtor_data.get("court_name") or raw.get("court_name") or "Арбитражный суд"
    case_number = debtor_data.get("case_number") or raw.get("case_number") or ""

    mgr_fio = getattr(manager_settings, "manager_fio", "") or ""
    mgr_fio_gen_cfg = (getattr(manager_settings, "manager_fio_gen", "") or "").strip()
    mgr_gender_cfg = (getattr(manager_settings, "manager_gender", "") or "").strip().lower()
    mgr_addr = getattr(manager_settings, "manager_corr_address", "") or ""
    mgr_sro = getattr(manager_settings, "manager_sro", "") or ""

    # Падеж управляющего в шапке (от кого)
    mgr_gent = mgr_fio_gen_cfg or inflect_fio(mgr_fio, "gent") or mgr_fio
    # Падеж должника (в отношении кого)
    debtor_gent = raw.get("debtor_fio_gen") or inflect_fio(debtor_fio, "gent") or debtor_fio

    short_mgr = format_short_fio(mgr_fio)
    today_str = datetime.now().strftime("%d.%m.%Y")

    # Род управляющего: приоритет — явный выбор в настройках, иначе по отчеству.
    if mgr_gender_cfg in ("female", "male"):
        is_female = (mgr_gender_cfg == "female")
    else:
        is_female = _is_female_fio(mgr_fio)
    membership = (
        f"являющаяся членом {mgr_sro}" if is_female else f"являющийся членом {mgr_sro}"
    ) if mgr_sro else ("являющаяся членом СРО" if is_female else "являющийся членом СРО")

    mapping = {
        "COURT_NAME_UPPER": court_name.upper(),
        "MANAGER_FIO": mgr_fio,
        "MANAGER_FIO_GEN": mgr_gent,
        "MANAGER_ADDRESS": mgr_addr,
        "MANAGER_SRO": mgr_sro,
        "MANAGER_MEMBERSHIP_PHRASE": membership,
        "MANAGER_SHORT_FIO": short_mgr,
        "CASE_NUMBER": case_number,
        "DEBTOR_FIO_GEN": debtor_gent,
        "DEBTOR_BIRTH_DATE": birth_date,
        "TODAY_DATE": today_str,
    }
    leftover = replace_placeholders(doc, mapping)
    if leftover:
        logger.warning("Незаполненные плейсхолдеры в согласии АУ: %s", sorted(leftover))

    # Подпись – только пользовательская. Удаляем возможное встроенное изображение из шаблона.
    from docx.oxml.ns import qn
    from core.database import get_signature_path

    user_sig_path = get_signature_path()
    if doc.tables:
        t = doc.tables[0]
        if len(t.rows) > 0 and len(t.rows[0].cells) > 0:
            sig_cell = t.rows[0].cells[0]
            for drawing in list(sig_cell._tc.iter(qn("w:drawing"))):
                parent = drawing.getparent()
                if parent is not None:
                    parent.remove(drawing)
            if os.path.exists(user_sig_path):
                try:
                    run = sig_cell.paragraphs[0].add_run()
                    run.add_picture(user_sig_path, width=Cm(SIGNATURE_WIDTH_CM))
                except Exception:
                    logger.warning("Не удалось вставить подпись в согласие АУ", exc_info=True)

    doc.save(output_path)
