"""Prepare the offline installer payload from explicit local build inputs."""

import hashlib
from importlib import metadata
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig


MODEL_FILES = {
    "config.json": "56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a",
    "model.bin": "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9",
    "tokenizer.json": "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
    "vocabulary.txt": "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
}


def copy_file(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def is_notice(relative: Path) -> bool:
    name = relative.name.casefold()
    return relative.suffix.casefold() not in {".py", ".pyc"} and (
        name.startswith(("license", "copying", "notice", "thirdparty", "third-party"))
        or "licenses" in relative.parts
    )


def stage(inputs: Path, ffmpeg: Path, model: Path) -> None:
    if sysconfig.get_platform() != "win-amd64":
        raise RuntimeError("Use 64-bit Python on Windows to build this installer.")
    runtime = inputs / "runtime"
    notices = inputs / "THIRD-PARTY-LICENSES"
    encoders = subprocess.run(
        [str(ffmpeg / "bin" / "ffmpeg.exe"), "-hide_banner", "-encoders"],
        check=True,
        capture_output=True,
        text=True,
    )
    available = {line.split()[1] for line in encoders.stdout.splitlines() if len(line.split()) >= 2}
    mandatory = {"aac", "libvpx-vp9", "libx264", "libx265", "prores_ks"}
    if missing := mandatory - available:
        raise ValueError(f"The selected FFmpeg build is missing encoders: {', '.join(sorted(missing))}")

    for name, expected in MODEL_FILES.items():
        source = model / name
        with source.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != expected:
            raise ValueError(f"Incorrect baseline model asset: {source}")
        copy_file(source, runtime / "models" / "base" / name)

    for name in ("ffmpeg.exe", "ffprobe.exe"):
        source = ffmpeg / "bin" / name
        copy_file(source, runtime / name)
        version = subprocess.run([str(source), "-version"], check=True, capture_output=True)
        (notices / "FFmpeg").mkdir(parents=True, exist_ok=True)
        (notices / "FFmpeg" / f"{source.stem}-build.txt").write_bytes(version.stdout)
    copy_file(ffmpeg / "LICENSE", notices / "FFmpeg" / "LICENSE")
    copy_file(ffmpeg / "README.txt", notices / "FFmpeg" / "README.txt")
    copy_file(Path(sys.base_prefix) / "LICENSE.txt", notices / "Python" / "LICENSE.txt")

    package_info = []
    for distribution in metadata.distributions():
        name = distribution.metadata["Name"]
        if not name:
            continue
        package_info.append(f"{name}=={distribution.version}")
        license_index = []
        release_licenses = notices / "Packages" / name
        for relative in sorted(distribution.files or ()):
            if ".." in relative.parts or not is_notice(relative):
                continue
            source = distribution.locate_file(relative)
            if source.is_file():
                installed = f"{len(license_index) + 1:02d}-{relative.name}"
                copy_file(source, release_licenses / installed)
                license_index.append(f"{installed}  {relative.as_posix()}")
        if license_index:
            (release_licenses / "Index.txt").write_text(
                "\n".join(license_index) + "\n", encoding="utf-8"
            )
    (notices / "Build dependencies.txt").write_text(
        "\n".join(sorted(set(package_info), key=str.casefold)) + "\n", encoding="utf-8"
    )

    license_source = Path(__file__).with_name("licenses")
    for source in license_source.iterdir():
        copy_file(source, notices / "Additional upstream licenses" / source.name)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("Usage: stage-inputs.py INPUTS FFMPEG_DIRECTORY MODEL_DIRECTORY")
    stage(*(Path(argument) for argument in sys.argv[1:]))
