# Command line and output files

[Back to the README](../README.md)

## Command line

```bash
python -m godshot smoke
```

```bash
python -m godshot baseline clips/shot.mp4 -o out/shot
```

Run the full loop and render the reel:

```bash
python -m godshot run clips/shot.mp4 -o out/shot
```

Re-shoot from a map saved by the editor:

```bash
python -m godshot reshoot clips/shot.mp4 --orig out/shot/scene_final.json --edited out/shot/scene_edit_1.json -o out/shot/reshoot --n 2 --mode reproject
```

Add directing agents and a free-text request:

```bash
python -m godshot reshoot clips/shot.mp4 --orig out/shot/scene_final.json --edited out/shot/scene_edit_1.json -o out/shot/directed --n 2 --direct --critic 1 --request "make the actor limp"
```

Score any video against a map:

```bash
python -m godshot conformance path/to/video.mp4 --edited out/shot/scene_edit_1.json
```

## Output files

| File | Contents |
|---|---|
| `scene_r{n}.json` | Scene map for round 0 and each accepted correction |
| `checks_r{n}.json` | Checks and verifier answers for those rounds |
| `scene_final.json` | Final accepted map with low-confidence marks |
| `scene_edit_{n}.json` | Maps saved from the editor |
| `loop_log.json` | Scores, regressions, changes, tokens, and latency |
| `map.mp4`, `reel.mp4` | Animated map and 9:16 reel |
| `reshoot_takes/take_{n}.mp4` | Individual generated takes |
| `reshoot_best.mp4`, `reshoot_best.json` | Best take and its scores |
