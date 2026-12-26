"""Package tracked source files without configuration, profiles, or credentials."""

import argparse
from pathlib import Path
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DIRECTORIES = {
    "dem_bot",
    "dem_tool",
    "scripts",
    "tests",
    "docs",
    "public",
    ".github",
}
ROOT_FILES = {
    "app.py",
    "README.md",
    "SECURITY.md",
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    ".gitignore",
    ".editorconfig",
    "CAI_BOT.bat",
    "CAU_HINH_API.bat",
    "MO_BOT.bat",
    "CAU_HINH_SHEET.bat",
    "CAU_HINH_SEATALK.bat",
    "CAU_HINH_SEATALK_NHOM.bat",
    "CAU_HINH_NHAN_LENH_SEATALK.bat",
    "CAU_HINH_GUI_MAIL.bat",
    "NHAP_CAU_HINH_CU.bat",
}
SUFFIXES = {
    ".py",
    ".md",
    ".txt",
    ".toml",
    ".html",
    ".css",
    ".js",
    ".yml",
    ".yaml",
    ".json",
}
EXCLUDED_DIRS = {
    "data",
    "dist",
    "build",
    "exports",
    "backups",
    "__pycache__",
    ".git",
    ".venv",
    "venv",
    ".ruff_cache",
    ".pytest_cache",
    "node_modules",
}


def included(path, root=ROOT):
    relative = path.relative_to(root)
    if path.is_symlink() or any(part in EXCLUDED_DIRS for part in relative.parts):
        return False
    if len(relative.parts) == 1:
        return path.name in ROOT_FILES
    if relative.parts[0] not in DIRECTORIES or (path.suffix.lower() not in SUFFIXES):
        return False
    name = path.name.lower()
    if name == "private.json":
        return False
    if any(
        word in name for word in ("client_secret", "storage_state", "credential", "token", "cookie")
    ):
        return False
    return not name.endswith((".bak", ".backup", ".tmp", "~"))


def build_archive(output, root=ROOT):
    root = Path(root).resolve()
    tracked = (
        subprocess.run(
            ["git", "-C", str(root), "ls-files", "--cached", "-z"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        .stdout.decode("utf-8")
        .split("\0")
    )
    paths = []
    for name in tracked:
        if not name:
            continue
        path = root / name
        if path.is_file() and included(path, root):
            if not path.resolve().is_relative_to(root):
                raise ValueError("Source outside project.")
            paths.append(path)
    if not paths:
        raise ValueError("Stage source files in a Git checkout before packaging.")
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(paths):
            archive.write(path, Path("DEM-SEATALK-BOT") / path.relative_to(root))
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", nargs="?", default=ROOT / "dist" / "DEM_SEATALK_BOT_SOURCE.zip")
    args = parser.parse_args()
    try:
        output = build_archive(args.output)
    except (ValueError, FileNotFoundError, subprocess.CalledProcessError):
        raise SystemExit("Cần Git checkout và stage mã nguồn trước khi đóng gói.") from None
    print(output)


if __name__ == "__main__":
    main()
