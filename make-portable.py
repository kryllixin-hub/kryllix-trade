"""Builds the portable zip of Kryllix Trade (runs on macOS, Linux and Windows with Python 3.10+).

Usage: python make-portable.py --version 1.2.0 [--out dist]

The zip is written with Python's zipfile so entries use forward slashes and the launcher
scripts keep their executable bit, which Windows' Compress-Archive does not guarantee.
"""
from __future__ import annotations

import argparse
import re
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EXECUTABLE_SUFFIXES = {".sh", ".command"}


def _files(root: Path, version: str) -> list[tuple[str, bytes, int]]:
    """Returns (path inside the zip, content, unix mode) for everything that ships."""
    entries: list[tuple[str, bytes, int]] = [
        ("app.py", (root / "app.py").read_bytes(), 0o644),
        ("buying.py", (root / "buying.py").read_bytes(), 0o644),
        ("silver.py", (root / "silver.py").read_bytes(), 0o644),
        ("version.txt", f"{version}\n".encode("ascii"), 0o644),
    ]
    for path in sorted((root / "static").rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            entries.append((path.relative_to(root).as_posix(), path.read_bytes(), 0o644))
    for path in sorted((root / "portable").iterdir()):
        data = path.read_bytes()
        if path.suffix in EXECUTABLE_SUFFIXES:
            entries.append((path.name, data.replace(b"\r\n", b"\n"), 0o755))
        elif path.suffix == ".bat":
            entries.append((path.name, data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"), 0o644))
        else:
            entries.append((path.name, data, 0o644))
    return entries


def build_portable(version: str, out_dir: Path, root: Path = ROOT) -> Path:
    if not re.fullmatch(r"\d+(\.\d+){1,3}", version):
        raise ValueError(f"Version '{version}' is not valid. Use the form 1.2.0.")
    out_dir.mkdir(parents=True, exist_ok=True)
    folder = f"KryllixTrade-Portable-{version}"
    target = out_dir / f"{folder}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data, mode in _files(root, version):
            info = zipfile.ZipInfo(f"{folder}/{name}", date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # Unix, so macOS/Linux unzip honours the mode bits
            info.external_attr = (0o100000 | mode) << 16
            archive.writestr(info, data)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", required=True)
    parser.add_argument("--out", default="dist")
    arguments = parser.parse_args()
    out_dir = Path(arguments.out)
    if not out_dir.is_absolute():
        out_dir = ROOT / out_dir
    print(build_portable(arguments.version, out_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
