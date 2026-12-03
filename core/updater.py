import hashlib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import QApplication

from core.logging_setup import get_logger

logger = get_logger(__name__)

CURRENT_VERSION = "v1.6.3"
GITHUB_REPO = "YNGVLD11/Arbitrum"
LATEST_RELEASE_WEB_URL = f"https://github.com/{GITHUB_REPO}/releases/latest"
API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

# Имя файла обновления задаётся жёстко: брать «первый попавшийся .exe» из
# ассетов релиза нельзя — под это правило легко подсунуть посторонний файл.
INSTALLER_ASSET_NAME = "ArbitrumSetup.exe"


class UpdateVerificationError(RuntimeError):
    """Скачанный файл не совпал по контрольной сумме."""


def _sha256_of_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_digest(value: str) -> str:
    """Приводит 'sha256:abc…' / 'abc…' к нижнему регистру без префикса."""
    if not value:
        return ""
    text = value.strip().lower()
    if text.startswith("sha256:"):
        text = text[len("sha256:"):]
    return text.strip()


class CheckUpdateThread(QThread):
    """Проверяет наличие новой версии на GitHub.

    Сначала используется веб-редирект releases/latest (у него нет лимита
    GitHub API), затем REST API как запасной вариант.
    """
    check_finished = Signal(bool, str, str, str, str)  # has_update, version, notes, url, sha256
    check_failed = Signal(str)

    def run(self):
        try:
            tag_name = ""
            body = ""
            download_url = ""
            expected_sha = ""

            # 1. Веб-редирект: узнаём тег последнего релиза.
            try:
                req = urllib.request.Request(
                    LATEST_RELEASE_WEB_URL,
                    headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                )
                with urllib.request.urlopen(req, timeout=8) as response:
                    final_url = response.geturl()
                    tag_candidate = final_url.rstrip("/").split("/")[-1].strip()
                    if tag_candidate and tag_candidate not in ("releases", "latest"):
                        tag_name = tag_candidate
                        download_url = (
                            f"https://github.com/{GITHUB_REPO}/releases/download/"
                            f"{tag_name}/{INSTALLER_ASSET_NAME}"
                        )
                        page_html = response.read().decode("utf-8", errors="ignore")
                        m = re.search(r'class="markdown-body[^>]*>(.*?)</div>', page_html, re.DOTALL)
                        if m:
                            clean = re.sub(r"<[^>]+>", "", m.group(1))
                            body = html.unescape(clean).strip()
            except Exception:
                logger.info("Не удалось получить тег через веб-страницу релиза", exc_info=True)
                tag_name = ""

            # 2. REST API: даёт ещё и контрольную сумму ассета (digest).
            api_data = {}
            try:
                api_req = urllib.request.Request(API_URL, headers={"User-Agent": "Arbitrum-App"})
                with urllib.request.urlopen(api_req, timeout=8) as response:
                    if response.status == 200:
                        api_data = json.loads(response.read().decode("utf-8"))
            except Exception:
                logger.info("GitHub API недоступен", exc_info=True)

            if api_data:
                tag_name = (api_data.get("tag_name") or tag_name).strip()
                body = api_data.get("body") or body or "Описание обновления отсутствует."
                for asset in api_data.get("assets", []):
                    if (asset.get("name") or "").lower() == INSTALLER_ASSET_NAME.lower():
                        download_url = asset.get("browser_download_url") or download_url
                        expected_sha = _normalize_digest(asset.get("digest") or "")
                        break

            if not tag_name:
                self.check_failed.emit("Не удалось получить информацию о последней версии.")
                return

            if not body:
                body = "Доступна новая версия программы."

            if not expected_sha:
                logger.warning(
                    "Для релиза %s нет контрольной суммы — автоматическая установка будет недоступна",
                    tag_name,
                )

            has_update = self._is_newer(tag_name)
            self.check_finished.emit(has_update, tag_name, body, download_url, expected_sha)

        except Exception as e:  # noqa: BLE001 - поток обязан сообщить об ошибке
            logger.exception("Ошибка проверки обновлений")
            self.check_failed.emit(str(e))

    @staticmethod
    def _is_newer(new_tag: str) -> bool:
        cur_clean = CURRENT_VERSION.lstrip("v").strip()
        new_clean = new_tag.lstrip("v").strip()
        if not new_clean or new_clean == cur_clean:
            return False
        try:
            cur_parts = [int(p) for p in cur_clean.split(".")]
            new_parts = [int(p) for p in new_clean.split(".")]
            return new_parts > cur_parts
        except ValueError:
            return new_clean != cur_clean


class DownloadUpdateThread(QThread):
    """Скачивает установщик и проверяет его SHA-256."""
    progress = Signal(int, float, float)  # percent, downloaded_mb, total_mb
    download_finished = Signal(str)
    download_failed = Signal(str)

    def __init__(self, download_url: str, expected_sha256: str = "", parent=None):
        super().__init__(parent)
        self.download_url = download_url
        self.expected_sha256 = _normalize_digest(expected_sha256)

    def run(self):
        try:
            if not self.expected_sha256:
                raise UpdateVerificationError(
                    "Релиз не содержит контрольной суммы (SHA-256), поэтому обновление "
                    "не может быть проверено. Скачайте новую версию вручную со страницы релиза."
                )

            target_path = os.path.join(tempfile.gettempdir(), INSTALLER_ASSET_NAME)
            part_path = target_path + ".part"

            for path in (part_path, target_path):
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass

            req = urllib.request.Request(
                self.download_url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                total_size = int(resp.headers.get("content-length", 0) or 0)
                total_mb = round(total_size / (1024 * 1024), 1) if total_size > 0 else 0.0
                downloaded = 0
                block_size = 524288

                with open(part_path, "wb") as fh:
                    while True:
                        buffer = resp.read(block_size)
                        if not buffer:
                            break
                        downloaded += len(buffer)
                        fh.write(buffer)
                        dl_mb = round(downloaded / (1024 * 1024), 1)
                        if total_size > 0:
                            percent = int((downloaded / total_size) * 100)
                            self.progress.emit(min(percent, 99), dl_mb, total_mb)
                        else:
                            self.progress.emit(0, dl_mb, 0.0)

            if total_size > 0 and downloaded < total_size:
                raise RuntimeError(f"Файл загружен не полностью ({downloaded} из {total_size} байт).")

            actual_sha = _sha256_of_file(part_path)
            if actual_sha != self.expected_sha256:
                raise UpdateVerificationError(
                    "Контрольная сумма скачанного файла не совпала с указанной в релизе. "
                    "Обновление отменено, файл удалён."
                )

            os.replace(part_path, target_path)
            logger.info("Обновление скачано и проверено: sha256=%s", actual_sha)
            self.progress.emit(100, total_mb, total_mb)
            self.download_finished.emit(target_path)

        except UpdateVerificationError as exc:
            logger.error("Проверка обновления не пройдена: %s", exc)
            self._cleanup_part()
            self.download_failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Ошибка загрузки обновления")
            self._cleanup_part()
            self.download_failed.emit(str(exc))

    @staticmethod
    def _cleanup_part() -> None:
        part_path = os.path.join(tempfile.gettempdir(), INSTALLER_ASSET_NAME + ".part")
        if os.path.exists(part_path):
            try:
                os.remove(part_path)
            except OSError:
                pass


def restart_and_replace(new_exe_path: str):
    """Запускает скачанный (и уже проверенный) установщик и закрывает приложение."""
    if not getattr(sys, "frozen", False):
        raise RuntimeError(
            "Приложение запущено из исходного кода Python. "
            "Обновление доступно только для скомпилированной версии."
        )

    if not os.path.exists(new_exe_path):
        raise FileNotFoundError(f"Файл обновления не найден: {new_exe_path}")

    # Mark-of-the-Web намеренно НЕ снимается: это единственный механизм,
    # которым Windows предупреждает о запуске скачанного файла.
    is_installer = os.path.basename(new_exe_path).lower().startswith("arbitrumsetup")
    if not is_installer:
        with open(new_exe_path, "rb") as fh:
            header = fh.read(1024 * 1024)
        is_installer = b"Inno Setup" in header or b"InnoSetup" in header

    if not is_installer:
        raise RuntimeError(
            "Скачанный файл не является установщиком Арбитрум. Запуск отменён."
        )

    flags = 0x08000008 if os.name == "nt" else 0  # DETACHED_PROCESS | CREATE_NO_WINDOW
    subprocess.Popen(
        [new_exe_path, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
         "/CLOSEAPPLICATIONS", "/RESTARTAPPLICATIONS"],
        creationflags=flags,
        close_fds=True,
    )

    app = QApplication.instance()
    if app:
        app.closeAllWindows()
        app.quit()
    sys.exit(0)
