"""Build dist/ScreenLink.exe with PyInstaller (Windows).

    pip install -r requirements.txt pyinstaller "opencv-python-headless>=4.8" "dxcam>=0.0.5"
    python packaging/build_exe.py
"""
import hashlib
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def main() -> int:
    for script in ("make_icon.py", "version_info.py"):
        subprocess.run([sys.executable, str(HERE / script)], check=True)
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
                    "--distpath", str(ROOT / "dist"), "--workpath", str(ROOT / "build" / "pyinstaller"),
                    str(HERE / "ScreenLink.spec")], check=True, cwd=HERE)
    exe = ROOT / "dist" / "ScreenLink.exe"
    digest = hashlib.sha256(exe.read_bytes()).hexdigest()
    print(f"built {exe} ({exe.stat().st_size / 1e6:.1f} MB)\nsha256 {digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
