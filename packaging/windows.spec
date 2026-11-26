from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs

root = Path(SPECPATH).parent
datas = collect_data_files("faster_whisper", includes=["assets/*"])
binaries = collect_dynamic_libs("ctranslate2")

analysis = Analysis(
    [str(root / "launcher.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=[
        "PySide6.QtMultimedia",
        "faster_whisper",
    ],
    excludes=["hf_xet", "IPython", "matplotlib", "pytest", "torch"],
)

modules = PYZ(analysis.pure)

application = EXE(
    modules,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="AudioLyricVideoStudio",
    console=False,
    upx=False,
)

# The GUI and worker share one runtime. The worker keeps standard streams for
# structured progress and error messages read by the GUI.
worker = EXE(
    modules,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="AudioLyricVideoStudioWorker",
    console=True,
    upx=False,
)

bundle = COLLECT(
    application,
    worker,
    analysis.binaries,
    analysis.datas,
    name="AudioLyricVideoStudio",
    upx=False,
)
