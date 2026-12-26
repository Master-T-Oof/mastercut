# 3D sketches: bring your own scene maker

MasterCut can keep, compare, approve and place 3D sketch videos of your shots, but it doesn't draw them itself. To get the
"New 3D scene" and "Change it" buttons, point `MASTERCUT_3D_MAKER` at a Python script of your own. It is called with:

| Call | What it must do |
|---|---|
| `plan <ad folder> --name=<scene> --shots=<1A,2A> [--template=..] [--notes=..]` | write `scene.cpp` and `shots.json` |
| `change --name=<scene> -- <ad folder> <notes>` | rewrite `scene.cpp` as the notes ask |
| `render <ad folder> --name=<scene>` | draw `previs.mp4` from `scene.cpp` |

All files go in `<ad folder>/05-storyboard/previs_cpp/<scene>/`. `scene.cpp` can hold any text your script understands.
`shots.json` is a list like `[{"id": "1", "start": 0, "end": 1.5, "action": "walks in"}]`. When something goes wrong, print
`error: <one plain line>` and exit with a code other than 0; MasterCut shows that line and keeps the old version.

`tests/test_previs_scenes.py` has a tiny working example.
