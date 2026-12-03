"""Package the Apple Silicon app with a Finder drag-to-install layout."""

import importlib.util
import shutil
import subprocess
import tempfile
from pathlib import Path

BACKGROUND = Path(__file__).resolve().parents[1] / "assets/installer/macos-install-background@2x.png"


def require_dmgbuild():
    if importlib.util.find_spec("dmgbuild") is None:
        raise SystemExit("构建 DMG 需要 dmgbuild。请在构建用的 Python 环境运行 python3 -m pip install -r tools/requirements-macos-dmg.txt。")


def build_disk_image(app: Path, output: Path):
    import dmgbuild

    def verify_copied_app(mount_point, _settings):
        bundled_app = Path(mount_point) / app.name
        # The copy to the image can add legacy Finder attributes to an already signed app.
        subprocess.run(["xattr", "-cr", str(bundled_app)], check=True)
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(bundled_app)], check=True)

    width, height = 660, 440
    with tempfile.TemporaryDirectory(prefix="safecode-dmg-", dir=output.parent) as temporary:
        work = Path(temporary)
        background = work / "background.png"
        shutil.copyfile(BACKGROUND, work / "background@2x.png")
        subprocess.run(
            ["sips", "-z", str(height), str(width), str(BACKGROUND), "--out", str(background)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        image = work / output.name
        dmgbuild.build_dmg(
            str(image),
            "Safe Code",
            settings={
                "format": "UDZO",
                "files": [str(app)],
                "symlinks": {"Applications": "/Applications"},
                "background": str(background),
                "window_rect": ((140, 150), (width, height)),
                "icon_size": 96,
                "text_size": 13,
                "icon_locations": {app.name: (179, 210), "Applications": (481, 210)},
                "create_hook": verify_copied_app,
            },
        )
        image.replace(output)
