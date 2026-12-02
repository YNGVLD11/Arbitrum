"""Сборка приложения «Арбитрум».

Единственный способ сборки: `python build_exe.py` → каталог `dist/ArbitrumApp`.
Дальше установщик: `iscc installer.iss` → `dist/ArbitrumSetup.exe`.

Раньше здесь был свой набор флагов (--onefile), который не совпадал ни с одним
spec-файлом и давал второй, «левой» exe на 165 МБ.
"""

import os
import subprocess
import sys


def _say(text: str) -> None:
    """Печать без падений на консоли в cp1251."""
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode("ascii"))


def build() -> int:
    project_dir = os.path.dirname(os.path.abspath(__file__))
    spec_path = os.path.join(project_dir, "Arbitrum.spec")
    if not os.path.exists(spec_path):
        _say(f"[ERROR] spec not found: {spec_path}")
        return 1

    icon_path = os.path.join(project_dir, "assets", "app_icon.ico")
    if not os.path.exists(icon_path):
        _say(f"[ERROR] icon not found: {icon_path}")
        return 1

    _say("=== Building Arbitrum (onedir) ===")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--distpath", os.path.join(project_dir, "dist"),
        "--workpath", os.path.join(project_dir, "build"),
        spec_path,
    ]
    result = subprocess.run(cmd)
    if result.returncode != 0:
        _say("[ERROR] build failed")
        return result.returncode

    _say("")
    _say("[OK] App folder: dist/ArbitrumApp/Arbitrum.exe")
    _say("Next: iscc installer.iss  ->  dist/ArbitrumSetup.exe")
    return 0


if __name__ == "__main__":
    sys.exit(build())
