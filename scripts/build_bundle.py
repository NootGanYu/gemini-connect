"""Build the desktop installer ZIP, standalone wheel and browser extensions."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]


def build_bundle():
    version = tomllib.loads((ROOT / "backend/pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    name = f"gemini-connect-{version}"
    output = ROOT / "dist"
    # Only copy tracked inputs. Local settings, caches and old binaries stay out of the ZIP.
    tracked = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "LICENSE", "README*.md", "GLOSSARY.md", "guides",
         ".claude/skills", "skills", "backend", "extension", "plugins", "scripts"],
        cwd=ROOT,
    ).decode().split("\0")
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / name
        for path in filter(None, tracked):
            target = stage / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, target)

        subprocess.run(["node", "extension/build.mjs"], cwd=stage, check=True)
        dist = stage / "dist"
        backend = Path(tmp) / "wheel-src"
        shutil.copytree(stage / "backend", backend)
        package = backend / "gemini_connect"
        shutil.copytree(stage / "extension/src", package / "ui_assets")
        shutil.copytree(stage / "skills/gemini-connect-local-code", package / "skills/gemini-connect-local-code")
        subprocess.run(["uv", "build", "--wheel", "--out-dir", str(dist)], cwd=backend, check=True)
        wheel, = dist.glob("*.whl")
        icons = stage / "extension/src/icons"
        with ZipFile(wheel) as archive:
            for icon in icons.glob("icon*"):
                if archive.read(f"gemini_connect/ui_assets/icons/{icon.name}") != icon.read_bytes():
                    raise ValueError(f"Wheel icon mismatch: {icon.name}")
        for browser in ("chromium", "firefox"):
            with ZipFile(dist / f"gemini-connect-{browser}.zip") as archive:
                for icon in (dist / browser / "icons").glob("icon*"):
                    if archive.read(f"icons/{icon.name}") != (icons / icon.name).read_bytes():
                        raise ValueError(f"{browser} icon mismatch: {icon.name}")

        bundle = Path(tmp) / f"{name}-local-skills.zip"
        with ZipFile(bundle, "w", compression=ZIP_DEFLATED) as archive:
            for item in sorted(stage.rglob("*")):
                if item.is_file() and item.name != ".gitignore":
                    archive.write(item, item.relative_to(tmp))
        output.mkdir(exist_ok=True)
        for item in (bundle, wheel, *dist.glob("gemini-connect-*.zip")):
            shutil.copy2(item, output / item.name)
            print(output / item.name)


if __name__ == "__main__":
    build_bundle()
