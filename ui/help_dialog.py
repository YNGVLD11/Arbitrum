"""Встроенная справка и руководство пользователя для «Арбитрум» v2.0."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ui.themes import THEME_LIGHT, color as theme_color, get_app_icon


class HelpDialog(QDialog):
    """Модальное окно справки с 4 вкладками сверху (в стиле Картотеки)."""

    def __init__(self, theme: str = THEME_LIGHT, parent=None):
        super().__init__(parent)
        self.theme = theme
        self.open_settings_requested = False

        self.setWindowTitle("Справка – Арбитрум")
        self.setWindowIcon(get_app_icon())
        self.resize(820, 600)
        self.setMinimumSize(680, 480)

        self._init_ui()

    def _init_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(12)

        tabs = QTabWidget(self)
        tabs.addTab(self._make_browser_tab(self._html_quick_start()), "1. Быстрый старт")
        tabs.addTab(self._make_browser_tab(self._html_sections()), "2. Разделы и кнопки")
        tabs.addTab(self._make_browser_tab(self._html_fields()), "3. Поля и автозаполнение")
        tabs.addTab(self._make_browser_tab(self._html_database()), "4. База и бэкапы")
        root.addWidget(tabs, stretch=1)

        footer = QHBoxLayout()
        footer.setSpacing(10)

        btn_settings = QPushButton("Перейти в Настройки")
        btn_settings.setObjectName("secondaryButton")
        btn_settings.setFixedHeight(34)
        btn_settings.setCursor(Qt.PointingHandCursor)
        btn_settings.clicked.connect(self._on_open_settings)
        footer.addWidget(btn_settings)

        footer.addStretch()

        btn_close = QPushButton("Закрыть")
        btn_close.setObjectName("primaryButton")
        btn_close.setFixedHeight(34)
        btn_close.setCursor(Qt.PointingHandCursor)
        btn_close.clicked.connect(self.accept)
        footer.addWidget(btn_close)

        root.addLayout(footer)

    def _on_open_settings(self):
        self.open_settings_requested = True
        self.accept()

    def _make_browser_tab(self, body_html: str) -> QWidget:
        text_c = theme_color("text", self.theme)
        muted_c = theme_color("text_muted", self.theme)
        accent_c = theme_color("accent_text", self.theme)
        card_c = theme_color("surface", self.theme)
        border_c = theme_color("border", self.theme)
        soft_c = theme_color("surface_2", self.theme)

        full_html = f"""
        <html>
        <head>
        <style>
            body {{
                font-family: "Inter", "Segoe UI", Arial, sans-serif;
                font-size: 13px;
                line-height: 1.55;
                color: {text_c};
                background-color: {card_c};
                margin: 0;
                padding: 6px 10px;
            }}
            h2 {{
                font-size: 15px;
                color: {accent_c};
                margin: 14px 0 6px 0;
            }}
            h2:first-child {{
                margin-top: 4px;
            }}
            p {{
                margin: 4px 0 8px 0;
            }}
            ul, ol {{
                margin: 4px 0 10px 18px;
                padding: 0;
            }}
            li {{
                margin-bottom: 5px;
            }}
            .box {{
                background-color: {soft_c};
                border: 1px solid {border_c};
                border-radius: 6px;
                padding: 10px 12px;
                margin: 8px 0 12px 0;
            }}
            .muted {{
                color: {muted_c};
            }}
            code {{
                background-color: {soft_c};
                padding: 1px 5px;
                border-radius: 4px;
                font-family: Consolas, monospace;
                font-size: 12px;
            }}
        </style>
        </head>
        <body>{body_html}</body>
        </html>
        """

        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setHtml(full_html)
        browser.setStyleSheet(
            f"QTextBrowser {{ background-color: {card_c}; border: 1px solid {border_c}; border-radius: 6px; padding: 8px; }}"
        )
        return browser

    @staticmethod
    def _html_quick_start() -> str:
        return """
        <h2>Шаг 1. Заполните настройки (один раз)</h2>
        <div class="box">
            Откройте <b>Настройки</b> (внизу слева) и перейдите на вкладку <b>«Реквизиты АУ»</b>:<br>
            • Укажите ФИО, телефон, e-mail, ИНН, СНИЛС, адрес для корреспонденции и данные СРО (10 обязательных полей).<br>
            • Загрузите PNG-файл факсимильной подписи (по желанию – она автоматически встанет в запросы и публикации).<br>
            • На вкладке <b>«Основные / Отчёт»</b> выберите общую папку для сохранения документов и тему оформления.
        </div>

        <h2>Шаг 2. Заведите первое дело</h2>
        <p>Самый быстрый способ – на <b>Рабочем столе</b> нажмите <b>«+ Новое дело по судебному акту»</b> или просто <b>перетащите PDF/Word</b> с решением суда в окно программы. Программа сама извлечёт ФИО, номер дела, суд, ИНН, СНИЛС, адрес и откроет карточку.</p>

        <h2>Шаг 3. Проверьте реквизиты и сформируйте пакет документов</h2>
        <ol>
            <li>На вкладке <b>«1. Реквизиты и участники»</b> проверьте данные, при необходимости распознайте паспорт и добавьте кредиторов (вручную или из PDF-отчёта НБКИ/ОКБ).</li>
            <li>Перейдите на вкладку <b>«2. Документы и запросы»</b>, нажмите <b>«Стартовый пакет»</b> (или отметьте нужные шаблоны) и нажмите <b>«Сформировать выбранные документы»</b>.</li>
            <li>Программа разложит файлы по подпапкам дела (<code>Суд/</code>, <code>Публикации/</code>, <code>Запросы/</code>) и сама отметит выполненные этапы в шапке дела.</li>
        </ol>

        <h2>Шаг 4. Сборка PDF и Почта РФ</h2>
        <p>Когда все документы и сканы готовы, откройте раздел <b>«Сборка PDF / Почта РФ»</b>, выберите должника, добавьте файлы кнопкой <b>«Добавить файлы из папки должника»</b> и соберите единый PDF.</p>
        """

    @staticmethod
    def _html_sections() -> str:
        return """
        <h2>1. Рабочий стол</h2>
        <ul>
            <li><b>Горящие процессуальные сроки:</b> единый список невыполненных задач по всем активным делам (ЕФРСБ – 3 раб. дня, «Коммерсантъ» – 10 дней, запросы – 15 дней).</li>
            <li><b>Галочка слева от задачи:</b> отмечает этап выполненным и убирает задачу из горящих (при необходимости галочку можно вернуть в шапке дела в Картотеке).</li>
            <li><b>Клик по задаче:</b> сразу открывает нужное дело в Картотеке на соответствующей вкладке.</li>
            <li><b>Судебные заседания (КАД):</b> показывает ближайшие даты заседаний, загруженные с <code>kad.arbitr.ru</code>.</li>
        </ul>

        <h2>2. Картотека дел (CRM-досье)</h2>
        <ul>
            <li><b>Список слева:</b> быстрый поиск (ФИО, дело, ИНН, СНИЛС), фильтр <i>В работе / Завершённые / Все</i>, прогресс <code>X/6 этапов</code>, импорт и экспорт.</li>
            <li><b>Закреплённая шапка:</b> статус дела, кнопка <b>«Открыть папку дела»</b> и 6 кликабельных этапов трекера.</li>
            <li><b>Вкладка 1 «Реквизиты и участники»:</b> единая анкета с автосохранением.</li>
            <li><b>Вкладка 2 «Документы и запросы»:</b> генерация публикаций, 16 запросов в госорганы и писем участникам дела.</li>
            <li><b>Вкладка 3 «Сроки и КАД»:</b> расчёт и ручная корректировка сроков + встроенная хронология дела с <code>kad.arbitr.ru</code> и конструктор ходатайства о приобщении.</li>
            <li><b>Вкладка 4 «Скрипты для клиента»:</b> готовые сообщения для должника с копированием в буфер обмена.</li>
        </ul>

        <h2>3. Сборка PDF / Почта РФ</h2>
        <p>Объединяет PDF/DOCX-файлы в один документ (в том числе компактно 2 страницы на лист А4) и проверяет итоговый PDF под требования <code>zakaznoe.pochta.ru</code>. После успешной сборки этап <b>«Финальный отчёт»</b> в карточке должника отмечается автоматически.</p>
        """

    @staticmethod
    def _html_fields() -> str:
        return """
        <h2>Обязательные и необязательные поля карточки должника</h2>
        <ul>
            <li><b>ФИО должника</b> – единственное обязательное поле для сохранения дела в базу.</li>
            <li><b>Дата решения суда</b> – нужна для автоматического расчёта сроков (ЕФРСБ, Коммерсантъ, запросы) и отображения на Рабочем столе.</li>
            <li><b>Номер дела</b> – нужен для загрузки хронологии и заседаний с <code>kad.arbitr.ru</code>.</li>
            <li><b>Адрес регистрации</b> – используется для автоопределения региона в запросах в госорганы (регион также можно выбрать вручную во вкладке «2. Документы и запросы»).</li>
            <li><b>Падежи ФИО (родительный и творительный)</b> – подставляются автоматически после ввода ФИО. Если оставить пустыми, генератор всё равно просклоняет их сам.</li>
        </ul>

        <h2>Полезные инструменты автозаполнения</h2>
        <ul>
            <li><b>Распознавание паспорта (OCR):</b> кнопка в блоке «Должник и паспортные данные». Работает офлайн по фото, PDF или картинке из буфера обмена (можно просто скопировать скрин паспорта и нажать <code>Ctrl+V</code> в карточке).</li>
            <li><b>Автодополнение кредиторов:</b> начните вводить название банка, МФО или ФНС в блоке «Кредиторы» – при выборе из подсказки ИНН, ОГРН и почтовый адрес заполнятся сами.</li>
            <li><b>Импорт из НБКИ / ОКБ:</b> кнопка <b>«Загрузить кредитный отчёт (НБКИ / ОКБ)»</b> вытащит уникальных кредиторов из PDF-отчёта и подтянет их почтовые адреса из справочника.</li>
        </ul>
        """

    @staticmethod
    def _html_database() -> str:
        return """
        <h2>Где хранятся данные</h2>
        <ul>
            <li><b>База данных дел:</b> <code>arbitrum.db</code> (в папке <code>%APPDATA%\\Arbitrum\\data\\arbitrum.db</code>).</li>
            <li><b>Справочник регионов:</b> <code>regions.json</code> – адреса ГИБДД, ИФНС, СФР, Росреестра и др. Редактируется в <b>Настройках → Регионы и ведомства</b>.</li>
            <li><b>Справочник кредиторов:</b> <code>creditors_db.json</code> – база банков, МФО и ПКО для автодополнения и парсера БКИ. Редактируется в <b>Настройках → Справочник кредиторов</b>.</li>
        </ul>

        <h2>Резервное копирование и перенос на другой ПК</h2>
        <div class="box">
            1. Откройте <b>Настройки → Резервные копии</b>.<br>
            2. Нажмите <b>«Создать резервную копию...»</b> – программа сохранит целостный ZIP-архив с базой данных.<br>
            3. На другом компьютере в этом же разделе нажмите <b>«Восстановить из копии...»</b>.<br>
            <span class="muted">Совет: если нужно объединить дела без потери текущих записей, используйте кнопку <b>«Импорт (.txt / .db / .zip)»</b> в Картотеке дел – дубликаты не создадутся, а пустые поля дополнятся.</span>
        </div>
        """
