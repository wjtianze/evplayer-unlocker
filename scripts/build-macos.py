"""Build the native macOS app bundle (Swift/AppKit GUI + bundled Python CLI engine).

Run this on macOS with a Python environment that has the project and
requirements-build.txt installed::

    python -m pip install -e .
    python -m pip install -r requirements-build.txt
    python scripts/build-macos.py

Artifacts are written to dist/: ``EVPlayer Unlocker.app``, a zip archive and a
DMG image.  Intermediate files live under macos/build/ (git-ignored).
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import plistlib
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from evplayer_unlocker import __version__ as VERSION  # noqa: E402

APP_NAME = "EVPlayer Unlocker"
BUNDLE_ID = "io.github.wjtianze.evplayer-unlocker"
MIN_MACOS = "13.0"
SWIFT_SOURCES = [
    ROOT / "macos/EVPlayerUnlockerApp/main.swift",
    ROOT / "macos/EVPlayerUnlockerApp/AppDelegate.swift",
]
BUILD = ROOT / "macos/build"
DIST = ROOT / "dist"

# Static arm64 build of FFmpeg 9.1 (GPLv3), pinned by URL and SHA-256.
FFMPEG_VERSION = "9.1"
FFMPEG_URL = "https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/ffmpeg.zip"
FFMPEG_SHA256 = "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1"
FFMPEG_CACHE = BUILD / "cache" / f"ffmpeg-{FFMPEG_VERSION}-arm64.zip"


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(command, check=True, **kwargs)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


# --------------------------------------------------------------------------- #
# FFmpeg (static arm64 binary)
# --------------------------------------------------------------------------- #

def fetch_ffmpeg(override: str | None = None) -> Path:
    """Return the FFmpeg binary to bundle, downloading the pinned build once."""
    if platform.machine() != "arm64":
        raise SystemExit("This build bundles an arm64 FFmpeg; build it on an Apple Silicon Mac.")
    target = BUILD / "ffmpeg"
    target.parent.mkdir(parents=True, exist_ok=True)
    if override:
        source = Path(override).expanduser().resolve()
        if not source.is_file():
            raise SystemExit(f"FFmpeg binary not found: {source}")
        archs = subprocess.run(["/usr/bin/lipo", "-archs", str(source)], capture_output=True, text=True)
        if archs.returncode != 0 or "arm64" not in archs.stdout.split():
            raise SystemExit("The FFmpeg passed with --ffmpeg-bin is not an arm64 Mach-O binary.")
        shutil.copy2(source, target)
    else:
        if not FFMPEG_CACHE.is_file() or sha256(FFMPEG_CACHE) != FFMPEG_SHA256:
            FFMPEG_CACHE.unlink(missing_ok=True)
            FFMPEG_CACHE.parent.mkdir(parents=True, exist_ok=True)
            print(f"Downloading FFmpeg {FFMPEG_VERSION} static arm64 build ...", flush=True)
            downloaded = subprocess.run(
                ["/usr/bin/curl", "-fsSL", "--http1.1", "--retry", "3", "--retry-delay", "2",
                 "--max-time", "300", "-o", str(FFMPEG_CACHE), FFMPEG_URL],
                capture_output=True, text=True)
            if downloaded.returncode != 0:
                FFMPEG_CACHE.unlink(missing_ok=True)
                detail = (downloaded.stderr or "").strip().splitlines()
                reason = detail[-1] if detail else f"curl exit {downloaded.returncode}"
                raise SystemExit(
                    f"Could not download FFmpeg from {FFMPEG_URL}: {reason}. "
                    f"Place the archive at {FFMPEG_CACHE} and rerun, or pass --ffmpeg-bin."
                )
            actual = sha256(FFMPEG_CACHE)
            if actual != FFMPEG_SHA256:
                FFMPEG_CACHE.unlink(missing_ok=True)
                raise SystemExit(f"FFmpeg archive checksum mismatch: {actual} != {FFMPEG_SHA256}")
        with zipfile.ZipFile(FFMPEG_CACHE) as archive:
            members = [name for name in archive.namelist() if Path(name).name == "ffmpeg"]
            if not members:
                raise SystemExit("The FFmpeg archive does not contain an ffmpeg binary.")
            target.write_bytes(archive.read(members[0]))
    target.chmod(0o755)
    version = subprocess.run([str(target), "-version"], capture_output=True, text=True)
    if version.returncode != 0 or f"ffmpeg version {FFMPEG_VERSION}" not in version.stdout:
        raise SystemExit("The bundled FFmpeg binary could not be run or has an unexpected version.")
    return target


# --------------------------------------------------------------------------- #
# Engine (PyInstaller onedir CLI)
# --------------------------------------------------------------------------- #

def build_engine() -> Path:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        raise SystemExit(
            "PyInstaller is not available in this Python environment. "
            "Run: python -m pip install -r requirements-build.txt"
        )
    distpath = BUILD / "pyinstaller-dist"
    workpath = BUILD / "pyinstaller-work"
    specpath = BUILD / "spec"
    env = dict(os.environ)
    # Keep PyInstaller's cache inside the repository; some sandboxes deny
    # writes to ~/Library/Application Support.
    env["PYINSTALLER_CONFIG_DIR"] = str(BUILD / "pyinstaller-config")
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--console",
        "--name", "EVPlayerUnlockerCLI",
        "--paths", str(ROOT / "src"),
        "--distpath", str(distpath), "--workpath", str(workpath), "--specpath", str(specpath),
        "--exclude-module", "tkinter",
        str(ROOT / "scripts/entry.py"),
    ]
    run(command, cwd=ROOT, env=env)
    output = distpath / "EVPlayerUnlockerCLI"
    if not (output / "EVPlayerUnlockerCLI").is_file():
        raise SystemExit("PyInstaller did not produce the CLI engine.")
    return output


# --------------------------------------------------------------------------- #
# GUI (Swift/AppKit)
# --------------------------------------------------------------------------- #

def build_gui() -> Path:
    swiftc = shutil.which("swiftc") or "/usr/bin/swiftc"
    if not Path(swiftc).is_file():
        raise SystemExit("swiftc not found. Install the Xcode Command Line Tools: xcode-select --install")
    machine = platform.machine()
    target_arch = {"arm64": "arm64", "x86_64": "x86_64"}.get(machine)
    if target_arch is None:
        raise SystemExit(f"Unsupported macOS architecture: {machine}")

    info = json.loads(run([swiftc, "-print-target-info"], capture_output=True, text=True).stdout)
    resource_dir = Path(info["paths"]["runtimeResourcePath"])
    # Some Command Line Tools installs carry two module maps for SwiftBridging
    # (usr/include/swift/module.modulemap and bridging.modulemap), which makes
    # the compiler report a duplicate module.  A shadow resource directory whose
    # module map is in a separate include directory avoids the conflict.
    toolchain_usr = resource_dir.parent.parent
    swift_include = toolchain_usr / "include/swift"
    if (swift_include / "module.modulemap").exists() and (swift_include / "bridging.modulemap").exists():
        shadow = BUILD / "toolchain/usr"
        if shadow.exists():
            shutil.rmtree(shadow)
        (shadow / "include/swift").mkdir(parents=True)
        (shadow / "lib").mkdir(parents=True)
        try:
            (shadow / "lib/swift").symlink_to(resource_dir)
            (shadow / "include/swift/bridging").symlink_to(swift_include / "bridging")
        except FileExistsError:
            pass
        shutil.copy2(swift_include / "module.modulemap", shadow / "include/swift/module.modulemap")
        resource_dir = shadow / "lib/swift"

    cache = BUILD / "module-cache"
    cache.mkdir(parents=True, exist_ok=True)
    binary = BUILD / "EVPlayerUnlocker"
    binary.unlink(missing_ok=True)
    command = [
        swiftc, "-O",
        "-target", f"{target_arch}-apple-macosx{MIN_MACOS}",
        "-resource-dir", str(resource_dir),
        "-module-cache-path", str(cache),
        "-o", str(binary),
        *[str(source) for source in SWIFT_SOURCES],
    ]
    run(command, cwd=ROOT)
    if not binary.is_file():
        raise SystemExit("swiftc did not produce the GUI binary.")
    return binary


# --------------------------------------------------------------------------- #
# Bundle assembly
# --------------------------------------------------------------------------- #

def copy_python_license(licenses: Path) -> None:
    base = Path(sys.base_prefix).resolve()
    candidates = [base / "LICENSE.txt", base / "LICENSE"]
    for parent in list(base.parents)[:4]:
        candidates += [parent / "LICENSE.txt", parent / "LICENSE"]
    for candidate in candidates:
        if candidate.is_file():
            shutil.copy2(candidate, licenses / "Python-LICENSE.txt")
            return
    raise SystemExit("Python license file not found next to the interpreter; cannot assemble notices.")


def copy_third_party_licenses(licenses: Path) -> None:
    required = ["pycryptodome", "pyinstaller"]
    extras = ["pyinstaller-hooks-contrib", "altgraph", "macholib", "packaging", "setuptools"]
    installed = []
    for distribution in required + extras:
        try:
            metadata = importlib.metadata.distribution(distribution)
        except importlib.metadata.PackageNotFoundError:
            if distribution in required:
                raise SystemExit(f"Missing third-party license: {distribution}")
            continue
        copied = 0
        for member in metadata.files or []:
            name = Path(str(member)).name
            if name.lower().startswith(("license", "copying")):
                source = Path(metadata.locate_file(member))
                if source.is_file():
                    target = licenses / f"{distribution}-{name}"
                    if not target.exists():
                        shutil.copy2(source, target)
                    copied += 1
        if distribution in required and not copied:
            raise SystemExit(f"Missing third-party license: {distribution}")
        installed.append(distribution)


def make_plist() -> bytes:
    info = {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": APP_NAME,
        "CFBundleExecutable": "EVPlayerUnlocker",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": APP_NAME,
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSApplicationCategoryType": "public.app-category.utilities",
        "LSMinimumSystemVersion": MIN_MACOS,
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "Copyright © 2025 EVPlayer Unlocker contributors. MITNC-1.0.",
        "NSPrincipalClass": "NSApplication",
    }
    return plistlib.dumps(info, fmt=plistlib.FMT_XML, sort_keys=True)


def assemble(gui: Path, engine: Path, ffmpeg: Path) -> Path:
    DIST.mkdir(parents=True, exist_ok=True)
    app = DIST / f"{APP_NAME}.app"
    if app.exists():
        shutil.rmtree(app)
    contents = app / "Contents"
    macos = contents / "MacOS"
    resources = contents / "Resources"
    engine_dir = resources / "engine"
    licenses = resources / "licenses"
    for folder in (macos, engine_dir, licenses):
        folder.mkdir(parents=True, exist_ok=True)

    shutil.copy2(gui, macos / "EVPlayerUnlocker")
    # PyInstaller's onedir layout: <name>/<name> plus sibling _internal/.
    shutil.copy2(engine / "EVPlayerUnlockerCLI", engine_dir / "EVPlayerUnlockerCLI")
    shutil.copytree(engine / "_internal", engine_dir / "_internal", symlinks=True)
    shutil.copy2(ffmpeg, engine_dir / "ffmpeg")
    (contents / "Info.plist").write_bytes(make_plist())
    (contents / "PkgInfo").write_bytes(b"APPL????")

    shutil.copy2(ROOT / "README.md", resources / "README.md")
    shutil.copy2(ROOT / "LICENSE", resources / "LICENSE")
    shutil.copytree(ROOT / "docs", resources / "docs")
    copy_python_license(licenses)
    copy_third_party_licenses(licenses)
    ffmpeg_license = ROOT / "docs/third-party/FFmpeg-COPYING.GPLv3.txt"
    if ffmpeg_license.is_file():
        shutil.copy2(ffmpeg_license, licenses / "FFmpeg-LICENSE.txt")
    build_info = {
        "version": VERSION,
        "python": sys.version.split()[0],
        "architecture": platform.machine(),
        "minimum_macos": MIN_MACOS,
        "dependencies": {
            name: importlib.metadata.version(name) for name in ["pycryptodome", "pyinstaller"]
        },
        "ffmpeg": {
            "version": FFMPEG_VERSION,
            "source": FFMPEG_URL,
            "source_sha256": FFMPEG_SHA256,
        },
        "player_components_included": False,
        "course_data_included": False,
    }
    (resources / "build-info.json").write_text(json.dumps(build_info, indent=2) + "\n", encoding="utf-8")
    return app


def sign_app(app: Path) -> None:
    def strip_finderinfo() -> None:
        subprocess.run(["/usr/bin/xattr", "-dr", "com.apple.FinderInfo", str(app)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    # File providers / Finder can attach FinderInfo to bundle directories
    # (including Python.framework); codesign then refuses the bundle with
    # "detritus not allowed".  The attribute is also re-applied asynchronously
    # by the file provider, so strip it before signing and again before
    # verifying, and retry once if the race is lost.
    strip_finderinfo()
    # Ad-hoc signature: enough for local use, not notarized for distribution.
    for attempt in range(3):
        strip_finderinfo()
        signed = subprocess.run(["/usr/bin/codesign", "--force", "--deep", "--sign", "-", str(app)])
        strip_finderinfo()
        if signed.returncode == 0:
            verified = subprocess.run(
                ["/usr/bin/codesign", "--verify", "--deep", "--strict", "--verbose=2", str(app)])
            if verified.returncode == 0:
                return
        if attempt == 2:
            signed.check_returncode()
            raise SystemExit("codesign verification failed (FinderInfo xattr race).")
        time.sleep(1)


def check_bundle(app: Path) -> None:
    engine = app / "Contents/Resources/engine/EVPlayerUnlockerCLI"
    if not os.access(engine, os.X_OK):
        raise SystemExit("Bundled engine is not executable.")
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    version = run([str(engine), "--version"], capture_output=True, text=True, env=env).stdout.strip()
    if version != VERSION:
        raise SystemExit(f"Bundled engine version mismatch: {version!r} != {VERSION!r}")
    result = run([str(engine), "self-test"], capture_output=True, text=True, env=env)
    if "Self-test passed" not in result.stdout:
        raise SystemExit("Bundled engine self-test did not report success.")
    ffmpeg = app / "Contents/Resources/engine/ffmpeg"
    if not ffmpeg.is_file() or not os.access(ffmpeg, os.X_OK):
        raise SystemExit("Bundled FFmpeg is missing or not executable.")
    ffmpeg_version = run([str(ffmpeg), "-version"], capture_output=True, text=True).stdout
    if f"ffmpeg version {FFMPEG_VERSION}" not in ffmpeg_version:
        raise SystemExit("Bundled FFmpeg version mismatch.")
    for file in app.rglob("*"):
        if not file.is_file():
            continue
        if file.suffix.lower() in {".ev4a", ".mp4", ".partial"} or file.name.lower() in {
            "playerlibrender56_vs.dll", "evplayer.exe", "windows.exe",
        }:
            raise SystemExit("Unexpected private or proprietary payload: " + file.name)
    # Ensure the app can locate its engine through the bundle layout only.
    engine_bundle = app / "Contents/Resources/engine"
    if not (engine_bundle / "_internal").is_dir():
        raise SystemExit("Bundled engine is missing _internal/.")


def package(app: Path, make_dmg: bool = True) -> tuple[Path, Path | None]:
    base = f"evplayer-unlocker-v{VERSION}-macos-{platform.machine()}"
    archive = DIST / (base + ".zip")
    archive.unlink(missing_ok=True)
    # A FinderInfo xattr on the source makes AppleDouble entries with invalid
    # resource forks; copy the real resource data without extended attributes.
    run(["/usr/bin/ditto", "-c", "-k", "--norsrc", "--noextattr", "--keepParent", str(app), str(archive)])
    if not make_dmg:
        return archive, None

    staging = BUILD / "dmg-staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    run(["/usr/bin/ditto", "--norsrc", "--noextattr", str(app), str(staging / app.name)])
    (staging / "Applications").symlink_to("/Applications")
    dmg = DIST / (base + ".dmg")
    dmg.unlink(missing_ok=True)
    # HFS+ keeps the Applications symlink and ad-hoc signatures intact.
    try:
        run(["/usr/bin/hdiutil", "create", "-volname", APP_NAME, "-srcfolder", str(staging),
             "-ov", "-format", "UDZO", "-fs", "HFS+", "-quiet", str(dmg)])
        run(["/usr/bin/hdiutil", "verify", "-quiet", str(dmg)])
    except subprocess.CalledProcessError:
        # Disk-image creation needs privileges that sandboxed shells may deny
        # ("Operation not permitted" from newfs).  The zip is still complete.
        dmg.unlink(missing_ok=True)
        print("warning: hdiutil could not create the DMG; the zip archive is ready.", file=sys.stderr)
        return archive, None
    return archive, dmg


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--no-dmg", action="store_true", help="skip building the DMG disk image")
    parser.add_argument("--ffmpeg-bin", help="use this local arm64 FFmpeg binary instead of downloading the pinned build")
    args = parser.parse_args()
    if sys.platform != "darwin":
        raise SystemExit("Build the macOS package on macOS.")
    BUILD.mkdir(parents=True, exist_ok=True)
    print(f"[1/5] Building CLI engine with PyInstaller ({sys.executable}) ...", flush=True)
    engine = build_engine()
    print("[2/5] Compiling native Swift/AppKit GUI ...", flush=True)
    gui = build_gui()
    print(f"[3/5] Preparing FFmpeg {FFMPEG_VERSION} static arm64 binary ...", flush=True)
    ffmpeg = fetch_ffmpeg(args.ffmpeg_bin)
    print("[4/5] Assembling and ad-hoc signing the app bundle ...", flush=True)
    app = assemble(gui, engine, ffmpeg)
    sign_app(app)
    check_bundle(app)
    print("[5/5] Packaging zip and DMG ...", flush=True)
    archive, dmg = package(app, make_dmg=not args.no_dmg)
    sums = [f"{sha256(archive)}  {archive.name}\n"]
    if dmg is not None:
        sums.append(f"{sha256(dmg)}  {dmg.name}\n")
    (DIST / "SHA256SUMS-macos.txt").write_text("".join(sums), encoding="ascii")
    summary = {
        "app": str(app),
        "zip": str(archive),
        "dmg": str(dmg) if dmg else None,
        "version": VERSION,
        "ffmpeg": FFMPEG_VERSION,
        "sha256": {archive.name: sha256(archive)},
    }
    if dmg:
        summary["sha256"][dmg.name] = sha256(dmg)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
