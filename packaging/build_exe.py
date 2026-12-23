"""Build dist/ScreenLink.exe with PyInstaller (Windows), and with --installer also
dist/ScreenLink-Setup.exe with Inno Setup 6 (ISCC.exe on PATH or in its usual folders).

    pip install -r requirements.txt pyinstaller "opencv-python-headless>=4.8" "dxcam>=0.0.5"
    python packaging/build_exe.py [--installer]
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def _iscc() -> str:
    found = shutil.which("ISCC") or shutil.which("iscc")
    if found:
        return found
    for base in (os.environ.get("PROGRAMFILES(X86)"), os.environ.get("PROGRAMFILES"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if base and (Path(base) / "Inno Setup 6" / "ISCC.exe").is_file():
            return str(Path(base) / "Inno Setup 6" / "ISCC.exe")
    sys.exit("ISCC.exe (Inno Setup 6) not found: install it from https://jrsoftware.org/isinfo.php")


def _report(path: Path) -> None:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    print(f"built {path} ({path.stat().st_size / 1e6:.1f} MB)\nsha256 {digest}")


def main() -> int:
    for script in ("make_icon.py", "version_info.py"):
        subprocess.run([sys.executable, str(HERE / script)], check=True)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                    "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build" / "pyinstaller"),
                    str(HERE / "ScreenLink.spec")], check=True, cwd=HERE)
    _report(ROOT / "dist" / "ScreenLink.exe")
    if "--installer" in sys.argv[1:]:
        version = re.search(r'__version__ = "([^"]+)"',
                            (ROOT / "screenlink" / "__init__.py").read_text()).group(1)
        subprocess.run([_iscc(), f"/DAppVersion={version}", str(HERE / "ScreenLink.iss")], check=True, cwd=HERE)
        _report(ROOT / "dist" / "ScreenLink-Setup.exe")
    return 0


if __name__ == "__main__":
    sys.exit(main())
