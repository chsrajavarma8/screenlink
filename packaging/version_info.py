"""Write packaging/version_info.txt (Windows file properties) from screenlink.__version__."""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
version = re.search(r'__version__ = "([^"]+)"', (ROOT / "screenlink" / "__init__.py").read_text()).group(1)
t = tuple([*(int(x) for x in re.findall(r"\d+", version)[:3]), 0, 0, 0, 0][:4])

TEMPLATE = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('CompanyName', 'Chekuri Satyanarayana Raja Varma'),
      StringStruct('FileDescription', 'ScreenLink - self-hosted remote desktop'),
      StringStruct('FileVersion', '{version}'),
      StringStruct('InternalName', 'ScreenLink'),
      StringStruct('LegalCopyright', 'Copyright (c) 2026 Chekuri Satyanarayana Raja Varma. MIT License.'),
      StringStruct('OriginalFilename', 'ScreenLink.exe'),
      StringStruct('ProductName', 'ScreenLink'),
      StringStruct('ProductVersion', '{version}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
"""

if __name__ == "__main__":
    (HERE / "version_info.txt").write_text(TEMPLATE, encoding="utf-8")
    print("version", version)
