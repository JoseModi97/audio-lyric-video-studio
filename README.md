# Audio & Lyric Video Studio

Build timed subtitles and lyric videos on Windows. The core workflow uses local Whisper, Qt, and FFmpeg. The installer includes a multilingual Whisper base model for CPU transcription and the media tools for playback and export.

See the [release history](CHANGELOG.md) for source tags and archived Windows installer versions.

## Open a project

1. Run the Windows x64 `-setup.exe` from `release/`. Use **Launch Studio** on the Finish page to open the app, or open **Audio & Lyric Video Studio** from the Start menu.
2. Create a project and choose a local audio file or a video containing audio. Keep the original in place or use **Relink Media** if it moves. The project keeps its edits, cue history, and cache in a separate folder.
3. Paste or import reference lyrics, import existing SRT/VTT timings, or run automatic transcription. With **Use reference lyrics as final captions** selected, Studio puts your wording into timed captions and checks uncertain word times against the local audio. Review cues marked **Review**, the **Unmatched** details, and markers labeled **Estimated** to see where timing still needs attention.
4. Play and scrub the timeline. Press **Space** to play or pause. Drag the playhead on the time ruler or drag across the waveform to seek. Hold the pointer near a timeline edge while dragging to keep scrubbing past the visible range. In the lyrics lane, drag either edge of a caption to adjust its timing and right-click a caption to delete it. Use **Undo** or **Redo** above the timeline to step through changes. Use the **Transport** and **Edit** menus for keyboard shortcuts, split, merge, nudge, loop, and tap timing.
5. Choose a style and export subtitles, a black-background or styled video, or a package with After Effects assets. For a portable SRT round-trip, select **Include project metadata** and keep the companion `.srt.lyric.json` file alongside the SRT.

### Timeline navigation

Scroll over the timeline or use the **Zoom** slider to zoom. Drag the middle of the bar beneath the waveform to pan the view at the same scale. Drag either end of the bar to zoom. When the playhead is outside the visible range, click its arrow on the ruler to return to it.

### Ad-libs

**Ad-libs** starts off. Turn it on in the preview controls to show saved backing vocals below the reference captions and detect ad-libs on the next transcription. The setting also applies to styled video export.

### Uninstall Studio

Close Studio, then uninstall it from **Settings → Apps → Installed apps**. Uninstall removes the application, bundled tools, Start menu shortcut, and Studio preferences, including the recent-project list. Project folders and their local caches, exports, source media, and separately installed models stay on disk. Upgrades keep Studio preferences.

The editor works with local files. Keep local copies of your audio, lyrics, and artwork and use media you have rights to process. After Effects is needed to open a package in After Effects. Creating the package works directly in Studio.

Close a project before deleting it. On Home, choose **Delete…** beside it in **Recent projects**. The confirmation lists the project file and the project folders that will be permanently deleted.

In the Caption Editor, select a caption and use **Change case → Whole section** to apply a case change to the surrounding section. **Undo** reverses the whole change in one step.

## Word captions and markers

Select **Word captions** in the preview to see and edit the individual words beside the video. Changes to the word track are used in preview and word-level exports. Use **Add word** to insert a word at the playhead or **Add caption** to start a full line in **Line captions**. Studio uses the current caption wording and detected onsets when generating the word track. Timing is estimated for words without a match.

Open the **Word Markers** workspace to see the waveform and marker list together. The list follows playback and highlights the word at the playhead. Drag a diamond left or right to change its start time while keeping the words in order. Click a marker to seek to it. Use **Undo** to reverse a move and **Reset from captions** to regenerate the track. Saved edits are used for word captions and marker export.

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
