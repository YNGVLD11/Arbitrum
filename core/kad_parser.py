import logging
import os
import sys
import tempfile
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def _get_profile_dir() -> str:
    """Постоянный профиль браузера для КАД.

    Хранится в профиле пользователя: в каталоге программы (Program Files или
    Local Program Files) писать нельзя, а сессионные cookie – это персональные
    данные, которым не место рядом с исходниками.
    """
    if getattr(sys, "frozen", False):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        root = os.path.join(base, "Arbitrum", "cache")
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        root = os.path.join(base, "data", "cache")
    profile_dir = os.path.join(root, "kad_profile")
    try:
        os.makedirs(profile_dir, exist_ok=True)
        return profile_dir
    except OSError:
        fallback = os.path.join(tempfile.gettempdir(), "arbitrum_kad_profile")
        os.makedirs(fallback, exist_ok=True)
        return fallback


def _launch_persistent_browser(p, profile_dir: str, headless: bool = True):
    """Запускает системный Edge или Chrome с постоянным профилем (сохраняет куки).

    Сайт kad.arbitr.ru блокирует и «подвешивает» настоящий headless-режим
    (HeadlessChrome), из-за чего загрузка висит до таймаута. Поэтому всегда
    запускается полноценный браузер: при ``headless=True`` окно уводится за
    пределы экрана (``-32000,-32000``), чтобы не мешать пользователю и при
    этом загружать карточку за пару секунд; при ``headless=False`` окно
    показывается на экране (например, чтобы пройти капчу).
    """
    args = [
        "--disable-blink-features=AutomationControlled",
        "--window-size=1280,900",
    ]
    if headless:
        args.append("--window-position=-32000,-32000")
    else:
        args.append("--window-position=120,80")

    for channel in ("msedge", "chrome", None):
        try:
            kwargs: Dict[str, Any] = {
                "user_data_dir": profile_dir,
                "headless": False,
                "locale": "ru-RU",
                "viewport": {"width": 1280, "height": 900},
                "args": args,
            }
            if channel:
                kwargs["channel"] = channel
            return p.chromium.launch_persistent_context(**kwargs)
        except Exception:
            continue
    raise RuntimeError(
        "Не удалось запустить браузер (Edge/Chrome) для проверки КАД. "
        "Убедитесь, что установлен Microsoft Edge или Google Chrome, а также пакет playwright."
    )


def _dismiss_kad_popups(page) -> None:
    """Закрывает всплывающие промо-баннеры kad.arbitr.ru, перекрывающие форму поиска."""
    try:
        close_btn = page.locator(
            ".b-promo_notification-popup-close, .js-promo_notification-popup-close, "
            ".b-promo_notification .close"
        ).first
        if close_btn.count() > 0 and close_btn.is_visible():
            close_btn.click(timeout=2000)
    except Exception:
        pass
    try:
        page.evaluate(
            """() => {
                document.querySelectorAll(
                    '.b-promo_notification, .b-promo_notification-popup_wrapper'
                ).forEach(el => el.remove());
            }"""
        )
    except Exception:
        pass


def fetch_kad_case(
    case_number: str,
    kad_url: str = "",
    timeout_ms: int = 15000,
    headless: bool = True,
) -> Dict[str, Any]:
    """
    Загружает карточку дела с kad.arbitr.ru через Playwright.
    Возвращает словарь:
      - kad_url: прямая ссылка на карточку дела
      - next_hearing: строка с ближайшим заседанием (если есть)
      - events: список словарей (date, doc_type, author, title, reply_to, pdf_url)
      - error: текст ошибки или None
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {
            "kad_url": kad_url,
            "next_hearing": "",
            "events": [],
            "error": "Библиотека playwright не установлена. Установите её командой: pip install playwright",
        }

    case_number = (case_number or "").strip()
    if not case_number and not kad_url:
        return {
            "kad_url": "",
            "next_hearing": "",
            "events": [],
            "error": "Не указан номер дела.",
        }

    try:
        profile_dir = _get_profile_dir()
        with sync_playwright() as p:
            context = _launch_persistent_browser(p, profile_dir, headless=headless)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.set_default_timeout(timeout_ms)

                target_url = kad_url.strip() if kad_url else ""
                if not target_url:
                    page.goto("https://kad.arbitr.ru/", wait_until="domcontentloaded")
                    _dismiss_kad_popups(page)
                    # Поле ввода номера дела
                    case_input = page.locator("#sug-cases input").first
                    case_input.wait_for(state="visible", timeout=timeout_ms)
                    case_input.fill(case_number)
                    _dismiss_kad_popups(page)
                    page.locator("#b-form-submit button").first.click()

                    # Ждём появления ссылки на найденное дело
                    link = page.locator("a.num_case").first
                    link.wait_for(state="visible", timeout=timeout_ms)
                    href = link.get_attribute("href") or ""
                    if href.startswith("/"):
                        target_url = f"https://kad.arbitr.ru{href}"
                    elif href.startswith("http"):
                        target_url = href
                    else:
                        target_url = page.url

                if target_url and page.url != target_url:
                    page.goto(target_url, wait_until="domcontentloaded")

                # Ждём загрузки блока инстанции или проверяем видимую капчу
                try:
                    page.locator(".b-case-instance, .b-chrono-item, #chrono_list_content").first.wait_for(
                        state="attached", timeout=timeout_ms
                    )
                except Exception:
                    captcha_visible = page.locator(".b-captcha:visible, input[name*='captcha' i]:visible").count() > 0
                    if captcha_visible:
                        return {
                            "kad_url": target_url,
                            "next_hearing": "",
                            "events": [],
                            "error": "Сайт КАД запросил проверку (капчу). Откройте дело в браузере кнопкой ниже.",
                        }
                    return {
                        "kad_url": target_url,
                        "next_hearing": "",
                        "events": [],
                        "error": "Не удалось дождаться загрузки карточки дела на kad.arbitr.ru.",
                    }

                # Ближайшее заседание
                next_hearing = ""
                hearing_loc = page.locator(".b-case-hearing, .r-case-hearing").first
                if hearing_loc.count() > 0:
                    next_hearing = " ".join(hearing_loc.inner_text().split())

                # Раскрываем хронологию (синий плюсик), если список ещё не раскрыт
                if page.locator(".b-chrono-item").count() == 0:
                    plus_btn = page.locator(".b-collapse, .js-collapse").first
                    if plus_btn.count() > 0:
                        try:
                            plus_btn.click()
                            page.locator(".b-chrono-item").first.wait_for(state="visible", timeout=10000)
                        except Exception:
                            pass

                # Собираем карточки хронологии через JS для скорости и надёжности
                events: List[Dict[str, str]] = page.evaluate(
                    """() => {
                        const items = Array.from(document.querySelectorAll('.b-chrono-item'));
                        return items.map(el => {
                            const dateEl = el.querySelector('.case-date, .b-chrono-item-header .date, .l-col .b-case-date');
                            const typeEl = el.querySelector('.case-type, .b-chrono-item-header .type, .l-col .b-case-type');
                            const authorEl = el.querySelector('.b-chrono-item-header .author, .r-col .b-case-subject, .b-case-publish_user');
                            const titleEl = el.querySelector('.b-case-result-text, .b-chrono-item-body, .r-col .b-case-text');
                            const replyEl = el.querySelector('.b-case-reply, .b-chrono-item-reply, .additional-info');
                            const pdfEl = el.querySelector('a[href*=".pdf"], a.b-case-result-text--link');

                            let pdfUrl = '';
                            if (pdfEl) {
                                const href = pdfEl.getAttribute('href') || '';
                                pdfUrl = href.startsWith('/') ? ('https://kad.arbitr.ru' + href) : href;
                            }

                            const clean = (node) => node ? node.innerText.replace(/\\s+/g, ' ').trim() : '';

                            return {
                                date: clean(dateEl),
                                doc_type: clean(typeEl),
                                author: clean(authorEl),
                                title: clean(titleEl) || clean(el),
                                reply_to: clean(replyEl),
                                pdf_url: pdfUrl
                            };
                        });
                    }"""
                )

                final_url = page.url or target_url
                return {
                    "kad_url": final_url,
                    "next_hearing": next_hearing,
                    "events": events or [],
                    "error": None,
                }
            finally:
                try:
                    context.close()
                except Exception:
                    pass

    except Exception as exc:
        logger.exception("Ошибка при получении данных с kad.arbitr.ru")
        return {
            "kad_url": kad_url,
            "next_hearing": "",
            "events": [],
            "error": f"Не удалось получить данные с КАД: {exc}",
        }
