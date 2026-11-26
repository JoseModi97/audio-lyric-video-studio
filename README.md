# Audio & Lyric Video Studio

Build timed subtitles and lyric videos on Windows. The core workflow uses local Whisper, Qt, and FFmpeg. The installer includes a multilingual Whisper base model for CPU transcription and the media tools for playback and export.

See the [release history](CHANGELOG.md) for source tags and archived Windows installer versions.

## Open a project

1. Run the Windows x64 `-setup.exe` from `release/`. Use **Launch Studio** on the Finish page to open the app, or open **Audio & Lyric Video Studio** from the Start menu.
2. Create a project and choose a local audio file or a video containing audio. Keep the original in place or use **Relink Media** if it moves. The project keeps its edits, cue history, and cache in a separate folder.
3. Paste or import reference lyrics, import existing SRT/VTT timings, or run automatic transcription. With **Use reference lyrics as final captions** selected, Studio puts your wording into timed captions and checks uncertain word times against the local audio. Review cues marked **Review**, the **Unmatched** details, and markers labeled **Estimated** to see where timing still needs attention.
4. Play and scrub the waveform. Press **Space** to play or pause. Scroll over the audio or lyrics lane to zoom around the pointer, or drag the **Zoom** slider. In the lyrics lane, drag either edge of a caption to adjust its timing and right-click a caption to delete it. Use **Undo** or **Redo** above the timeline to step through changes. Use the **Transport** and **Edit** menus for keyboard shortcuts, split, merge, nudge, loop, and tap timing.
5. Choose a style and export subtitles, a black-background or styled video, or a package with After Effects assets. For a portable SRT round-trip, select **Include project metadata** and keep the companion `.srt.lyric.json` file alongside the SRT.

### Overlapping vocals

Transcription looks for ad-libs and displays detected words in a separate lower position in the preview and styled video. Each ad-lib follows its own timing while the official lyrics keep their original position. When you have reference lyrics, put `[Ad-lib] Hey!` on its own line to give Studio the intended wording for a backing vocal. Unmarked lines guide the official lyrics.

Clear vocals on different sides of a stereo mix are easier to distinguish. Ad-libs that share the same position in the mix or sit low under the lead can be missed.

### Uninstall Studio

Close Studio, then uninstall it from **Settings → Apps → Installed apps**. Uninstall removes the application, bundled tools, Start menu shortcut, and Studio preferences, including the recent-project list. Project folders and their local caches, exports, source media, and separately installed models stay on disk. Upgrades keep Studio preferences.

The editor works with local files. Keep local copies of your audio, lyrics, and artwork and use media you have rights to process. After Effects is needed to open a package in After Effects. Creating the package works directly in Studio.

Close a project before deleting it. On Home, choose **Delete…** beside it in **Recent projects**. The confirmation lists the project file and the project folders that will be permanently deleted.

In the Caption Editor, select a caption and use **Change case → Whole section** to apply a case change to the surrounding section. **Undo** reverses the whole change in one step.

## Word captions and markers

Select **Word captions** in the preview to display one word at a time and export word-level subtitles or video. Studio uses the current caption wording, including aligned reference lyrics and your edits. It removes punctuation for the word display and uses the detected onset whenever it can match the word. Timing is estimated within the line for words without a match. You can switch back to **Line captions** to see full lines.

Open the **Word Markers** workspace to see the waveform and marker list together. The list follows playback and highlights the word at the playhead. Click a marker on the waveform or select it in the list to edit its start time and word. Use **Add at playhead** to place a new marker and **Reset from captions** to regenerate the track. Saved edits are used for word captions and marker export.

Choose **Export audio and lyrics** in **Word Markers**, or select **Audio with Word Markers** in the Export dialog. Studio creates a folder with `audio.wav` and `lyrics.txt`. The WAV contains one embedded After Effects marker at the start of each exported word. The TXT has the same words in marker order.

In After Effects, enable **Create Layer Markers From Footage XMP Metadata** in Preferences and add `audio.wav` at the start of the composition. In TypeMonkey, paste the contents of `lyrics.txt`, enable **Marker Synch**, and select the WAV layer as the marker guide. Keep the pasted words in order so they stay paired with the markers.

Studio uses its own **Dark** theme by default. Switch to **Light** on Home, under **View → Theme**, or in **Preferences**. Studio saves your choice independently of Windows.

## Models and hardware

Use the bundled **base** model for the installed CPU workflow. To add a larger converted Faster-Whisper model, place it under `%LOCALAPPDATA%\AudioLyricVideoStudio\models\<name>` or select its directory in the transcription dialog. The directory needs `config.json`, `model.bin`, `tokenizer.json`, and either `vocabulary.txt` or `vocabulary.json`. The application only loads models already on disk. CUDA transcription depends on the installed NVIDIA runtime. The CPU profile is available from the same dialog.

Automatic H.264/H.265 export tries supported Windows hardware encoders and then uses software encoding. Select **CPU** in the export dialog to force software. Use the font report to check the fonts on another PC before reopening a project there.

## Development and installer build

Use 64-bit Python 3.11 or newer for a source checkout. Install the project dependencies into a virtual environment, make FFmpeg and FFprobe available on the development path, then run:

```powershell
python -m pip install -e ".[test]"
python -m lyric_studio
python -m pytest
```

Run `python -m lyric_studio --worker health` to inspect the local paths and model choices. The worker supports `transcribe`, `waveform`, and `export` commands for local integration testing. See [Windows packaging](packaging/README.md) for compiler and dependency preparation, setup builds, and offline acceptance checks.

The timeline editor and project home have SVG references for Figma import. Use the [Dark editor](design/timeline-editor.svg), [Light editor](design/timeline-editor-light.svg), [Dark home](design/project-home.svg), and [Light home](design/project-home-light.svg) layouts.
