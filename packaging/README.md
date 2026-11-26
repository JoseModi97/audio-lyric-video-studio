# Windows installer

The build produces a per-user x64 setup executable for standard editions of Windows 10 (1809 or later) and Windows 11. The setup wizard runs the embedded MSI silently, so installation and the **Launch Studio** checkbox are in one window. Windows Installer handles upgrades from earlier MSI releases and registers the app in **Installed apps**. The setup executable includes the Python and Qt runtimes, FFmpeg, FFprobe, and multilingual Whisper base model. Windows N is outside this target because its base image omits the Windows media libraries used by Qt Multimedia.

## Build prerequisites

Use x64 CPython 3.14, PowerShell 7, [Inno Setup 7](https://jrsoftware.org/isdl.php), and a .NET runtime for the [WiX 5.0.2 tool](https://www.nuget.org/packages/wix/5.0.2). Create a separate Python build environment with the packages in [requirements-windows.txt](requirements-windows.txt). The file pins the wheel hashes used by the build. A wheelhouse can be downloaded separately and installed with `pip install --no-index --find-links <wheelhouse> -r packaging/requirements-windows.txt`.

Provide these local build inputs.

- A Windows x64 [Gyan FFmpeg build](https://www.gyan.dev/ffmpeg/builds/) directory containing `bin/ffmpeg.exe`, `bin/ffprobe.exe`, `LICENSE`, and `README.txt`. The supplied FFmpeg must support libx264 and libx265 for CPU video export and libvpx-vp9 for transparent WebM.
- The [Systran multilingual Whisper base snapshot](https://huggingface.co/Systran/faster-whisper-base/tree/ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66). Supply the directory containing `config.json`, `model.bin`, `tokenizer.json`, and `vocabulary.txt`. The packager verifies the SHA-256 of each file against the pinned snapshot.
- An unpacked `wix.dll` from the WiX tool package. The NuGet package can be unpacked as ZIP. The assembly is under `tools/net6.0/any`.
- An unpacked `WixToolset.UI.wixext.dll` from the matching [WiX UI 5.0.2 extension](https://www.nuget.org/packages/WixToolset.UI.wixext/5.0.2), under `wixext5`.

From the repository root, run the following with actual build inputs.

```powershell
./packaging/build-windows.ps1 `
  -Python 'C:/build/venv/Scripts/python.exe' `
  -WixDll 'C:/build/wix/tools/net6.0/any/wix.dll' `
  -WixUiDll 'C:/build/wix-ui/wixext5/WixToolset.UI.wixext.dll' `
  -Iscc 'C:/build/Inno Setup 7/ISCC.exe' `
  -FfmpegDirectory 'C:/build/ffmpeg' `
  -ModelDirectory 'C:/build/whisper-base' `
  -ProductVersion '0.1.11'
```

The build is offline once inputs are present. The setup executable and its SHA-256 checksum go in `release`. The build prints the path to its frozen application directory for diagnosis and smoke testing. To wrap an already-built Studio MSI, run `./packaging/build-setup.ps1 -Iscc <path-to-ISCC.exe> -Msi <path-to-Studio.msi>`.

## Installation verification

1. On a clean x64 Windows system with networking disabled, run the setup executable. Check that it shows one wizard and offers **Launch Studio** on the Finish page. Try finishing with the option checked and unchecked, then open **Audio & Lyric Video Studio** from Start.
2. Open a local WAV or MP3 and load a local TXT reference. Process it with the bundled **base** model in the **Fast CPU** profile. Confirm that waveform playback, word detection, cue highlighting, and alignment confidence work offline.
3. Edit the active cue while audio plays, adjust a cue boundary, then save and reopen the project. Export SRT, a black-background MP4, and a styled MP4 and inspect each result.
4. Repeat with available GPU acceleration on compatible hardware. Intel Quick Sync, supported NVIDIA and AMD video encoders, and NVIDIA CUDA transcription depend on the machine's drivers and installed GPU runtimes. The core workflow uses CPU fallbacks.
5. Uninstall from **Installed apps**. Project folders are user documents and remain available.
6. Repeat with an earlier Studio MSI already installed. Check that **Installed apps** lists Studio once and that the Start menu shortcut opens the updated version. Run the setup executable again to verify a repair of the same version.

The packager stores component licenses and build identifiers beside the application. FFmpeg from Gyan is GPLv3. Before redistributing the installer, arrange access to complete corresponding FFmpeg source, including the relevant linked dependencies and build scripts, and to the corresponding Qt and PyAV library sources. Keep the recorded revisions and notices with the binary package. See [FFmpeg's redistribution checklist](https://ffmpeg.org/legal.html) and [Qt's LGPL obligations](https://www.qt.io/development/open-source-lgpl-obligations). Local builds are unsigned unless signed with the publisher's Windows signing certificate.
