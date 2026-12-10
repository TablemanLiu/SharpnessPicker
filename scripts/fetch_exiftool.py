"""下载 Windows 版 ExifTool 到仓库根目录（不入 git，仅本机/打包流程使用）。

用法:
    python scripts/fetch_exiftool.py            # 使用脚本内置默认版本
    python scripts/fetch_exiftool.py 13.58      # 指定版本

解压后在仓库根目录得到 exiftool-<ver>_64/ 目录，内含
exiftool(-k).exe 与 exiftool_files/，与 ExifTool 官方发行包一致。
pyinstaller 打包时会通过 SharpnessPicker.spec 把该目录整体带入 EXE。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_VERSION = "13.58"
REPO_ROOT = Path(__file__).resolve().parent.parent


def download(version: str, dest: Path) -> Path:
    url = f"https://exiftool.org/exiftool-{version}_64.zip"
    print(f"下载 {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "SharpnessPicker-setup/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as fh:
        shutil.copyfileobj(resp, fh)
    return dest


def main(argv: list[str]) -> int:
    version = argv[1] if len(argv) > 1 else DEFAULT_VERSION
    target = REPO_ROOT / f"exiftool-{version}_64"
    if (target / "exiftool_files").is_dir():
        print(f"已存在，跳过: {target}")
        return 0

    with tempfile.TemporaryDirectory() as tmp:
        archive = download(version, Path(tmp) / "exiftool.zip")
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(REPO_ROOT)

    exe = next((target.glob("exiftool*.exe")), None)
    if exe is None:
        print(f"解压后未找到 exiftool 可执行文件，请检查 {target}", file=sys.stderr)
        return 1
    print(f"完成: {exe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
