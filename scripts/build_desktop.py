"""Build a customer distribution using an explicit resource allowlist."""

from pathlib import Path
import subprocess
import sys
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]


def main():
    assets = ROOT / "assets"
    assets.mkdir(exist_ok=True)
    icon = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    draw = ImageDraw.Draw(icon)
    draw.rounded_rectangle((8, 8, 248, 248), radius=52, fill="#176b4b")
    font = ImageFont.truetype("C:/Windows/Fonts/segoeuib.ttf", 176)
    draw.text((128, 117), "D", font=font, fill="white", anchor="mm")
    icon.save(
        assets / "dem-workspace.ico",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", str(ROOT / "DEMWorkspace.spec")],
        cwd=ROOT,
        check=True,
    )
    subprocess.run(
        [sys.executable, str(ROOT / "scripts/check_release_privacy.py")], cwd=ROOT, check=True
    )


if __name__ == "__main__":
    main()
