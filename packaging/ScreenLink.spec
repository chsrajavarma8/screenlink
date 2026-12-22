# PyInstaller spec for ScreenLink.exe (one file, console window).
# Build from the repository root:   python packaging/build_exe.py
from PyInstaller.utils.hooks import collect_submodules

hidden = collect_submodules("screenlink") + collect_submodules("pynput") + collect_submodules("segno")
for optional in ("dxcam", "cv2", "comtypes"):
    try:
        __import__(optional)
        hidden += [optional] + (collect_submodules("dxcam") if optional == "dxcam" else [])
    except ImportError:
        pass

a = Analysis(
    ["screenlink_exe.py"],
    pathex=[".."],
    datas=[("../screenlink/client/web", "screenlink/client/web"), ("../LICENSE", "."),
           ("../TERMS.md", "."), ("../PRIVACY.md", ".")],
    hiddenimports=hidden,
    excludes=["pytest", "mypy", "ruff", "IPython", "matplotlib", "pandas", "scipy"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="ScreenLink",
    console=True,              # the window shows the address and pairing code
    icon="screenlink.ico",
    version="version_info.txt",
    upx=False,
    runtime_tmpdir=None,
)
