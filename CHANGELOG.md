# Release history

Git tags use the form `vMAJOR.MINOR.PATCH`. Keep the Python package version and the Windows installer version aligned with the tag for each new release.

## 0.1.15

- Recover full reference lyrics across skipped intros, code-switched verses, and repeated choruses using deterministic per-window reference-prompted transcription and Whisper forced acoustic alignment with vocal-onset trimming.
- Match compound split/merged tokens (e.g., 2-to-1 and 1-to-2 lyric words) and Cyrillic-in-Latin homoglyphs while preventing unrelated trailing words from being absorbed into final cues.
- Detect and expand pinched leading/trailing edge anchors and disable `condition_on_previous_text` drift during primary Whisper decoding (bumping transcription cache to v3).

## 0.1.14

- Pan a zoomed timeline by dragging the range bar and resize its ends to zoom in either workspace.
- Keep the playhead visible when zooming and reveal it from the ruler after panning away.
- Scrub past either edge of the visible timeline while dragging the playhead.

## 0.1.13

- Drag word markers on the waveform to adjust their timing with Undo and Redo.
- Edit and add words beside the preview in Word captions mode, or start a new line caption from the same view.
- Check ambiguous repeated opening words against a short audio segment before generating word captions.
- An Ad-libs toggle controls detection and display in the preview and styled video. It starts off so the reference captions take precedence.

## 0.1.12

- Uninstall removes Studio preferences and recent-project history. Upgrades preserve preferences.
- Waveform and playback preparation stop cleanly when Studio closes or switches projects.

## 0.1.11

- Studio detects ad-libs offline with optional reference lyrics. Overlapping ad-libs have independent timing below the official captions in preview and video export.

## 0.1.10

- Refined reference lyric and word-marker timing with local audio checks.

## Earlier source snapshots

- **0.1.9** uses Space for play and pause and follows the playhead in Word Markers.
- **0.1.8** adds project deletion and whole-section case changes.
- **0.1.7** includes one-word captions, editable word markers, and WAV plus lyric export.
- **0.1.5** updates dialog controls and the app icon and adds caption case actions.
- **0.1.4** includes caption trimming, right-click deletion, undo and redo, and the single setup wizard.
- **0.1.3** includes Light and Dark themes, a startup splash, and pointer-centered timeline zoom.
- **0.1.1** includes supplied reference wording and alignment review details.
- **0.1.0** contains the initial Windows installer source snapshot.

## Windows installer archive

The [SHA-256 manifest](packaging/release-checksums.sha256) records the verified installers from the local release folder. Source tags identify recovered project snapshots. The Python source for 0.1.5 and 0.1.7 through 0.1.12 was checked against the frozen executables retained from those builds.

| Version | Installer format | Source tag |
| --- | --- | --- |
| 0.1.14 | Setup EXE | `v0.1.14` |
| 0.1.13 | Setup EXE | `v0.1.13` |
| 0.1.12 | Setup EXE | `v0.1.12` |
| 0.1.11 | Setup EXE | `v0.1.11` |
| 0.1.10 | Setup EXE | `v0.1.10` |
| 0.1.9 | Setup EXE | `v0.1.9` |
| 0.1.8 | Setup EXE | `v0.1.8` |
| 0.1.7 | Setup EXE | `v0.1.7` |
| 0.1.6 | Setup EXE | Installer archive |
| 0.1.5 | Setup EXE | `v0.1.5` |
| 0.1.4 | Setup EXE and MSI | `v0.1.4` |
| 0.1.3 | MSI | `v0.1.3` |
| 0.1.2 | MSI | Installer archive |
| 0.1.1 | MSI | `v0.1.1` |
| 0.1.0 | MSI | `v0.1.0` |
