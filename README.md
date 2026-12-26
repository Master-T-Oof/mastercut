# MasterCut

A desktop video editor for making ads: every ad on one screen, its storyboard, and a Premiere-style timeline. It is a normal
Windows program written in Python (Qt), with no browser, server or account.

An AI assistant in a terminal, such as Claude Code, can edit the same ad while it is open, and you see each change
happen on the timeline.

## What it does

- **Timeline** with the usual Premiere keys: razor, ripple, roll, slip, slide, stretch, link, markers, in and out points.
  `Ctrl+Alt+K` shows them all.
- **Project panel, sequences and versions:** "Hook 1 V1", "Hook 1 V2". An approved version is locked.
- **Movable panels** and a sound device picker.
- **Captions** made from the voice-over's own word timings.
- **Phone preview** with the TikTok and Reels buttons on top of your picture.
- **Check my ad:** compares the voice and captions with the script, and looks for problems in picture and sound.
- **Export** one sequence or all of them, in 9:16, 4:5 and 1:1, or in the shape you edit in.
- **Storyboard page** to approve shots, ask for a redo and leave notes.
- **Briefs:** turn a written brief into an ad with its script, board and one sequence per hook.

## Install (Windows 10 or 11)

1. Install [Python](https://www.python.org/downloads/) 3.12 or newer, and FFmpeg:

   ```powershell
   winget install Gyan.FFmpeg
   ```
2. Download this repository and open `install.bat` once. It sets everything up inside this folder.
3. Open `MasterCut.bat`.

For a desktop shortcut:

```powershell
.venv\Scripts\python mastercut\studio_app.py --icon
```

It does not run on Mac or Linux.

## First ad

Press **New ad**, name it, then drag in your clips, voice and music (or `Ctrl+I`). Everything saves by itself in
`projects/<ad>/`.

### Automatic captions

This needs one more package, and a speech model of about 1.6 GB that downloads on first use:

```powershell
.venv\Scripts\python -m pip install faster-whisper
```

Then read the voice-over once. `1` is the ad's number:

```powershell
.venv\Scripts\python mastercut\transcribe.py voice.wav --ad 1
```

```powershell
.venv\Scripts\python mastercut\edit_core.py 1 do "autocaps"
```

The timings count from the start of the voice file, so put the voice at 0:00.

### Briefs

Copy `examples/briefs.example.json` to `briefs.json` next to this file and fill in your own, or name another file in the
`VIDEO_BRIEFS` environment variable. MasterCut only reads it. The **Briefs** tab then has a button that makes the next ad from a brief.

## Editing with an assistant

```powershell
.venv\Scripts\python mastercut\edit_core.py 1 show
```

```powershell
.venv\Scripts\python mastercut\edit_core.py 1 do "split r5 at=12.3; trim r3 end=9.2"
```

```powershell
.venv\Scripts\python mastercut\edit_core.py 1 notes
```

The top of `mastercut/edit_core.py` lists every edit. Start your assistant in this folder and ask it to read that first.

3D sketches of shots are optional and need [a scene maker of your own](docs/3d-maker.md).

## Tests

```powershell
.venv\Scripts\python tests\run.py
```

They take one to two minutes and never touch your ads.

## Licence

[GPL 3.0](LICENSE): use it, change it and share it; if you give out a changed version, share its code under the same licence.
The timeline follows ideas from [lossless-studio](licenses/lossless-studio-MIT.txt) (MIT).
