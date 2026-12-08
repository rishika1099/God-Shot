# Re-shoot pipeline details

[Back to the README](../README.md)

## Keeping the original's look: continuity sheet, check, look transfer

Video models fill in anything the prompt leaves out with their own defaults: clear sky, a hood that was never there, a collar that drops halfway. Three options keep a re-shoot looking like the same film:

- **Continuity sheet** (`--continuity auto`, or a JSON path): one cached model call writes down, from the original clip, each person's face, hair, clothes and how they are worn, the setting, weather and atmosphere (fog, snow, dust, smoke) and how visibility changes over the shot, the light, the palette and the image texture, plus a must-keep list of yes/no statements. All of it goes into the prompt. Make the sheet first with `python -m godshot continuity CLIP --orig scene.json -o sheet.json`, fix any wrong line, and pass the file, so mistakes are caught before paying for a take. Hand-written `--appearance` text still replaces the sheet's people.
- **Check and retry** (`--check N`): each take is checked frame by frame against the must-keep list, plus a line about the new camera angle worked out from the edited map (for example "seen in profile from their right side"), so a take that keeps the look but ignores the move also fails. The sheet also records each person's character design (face shape, nose, proportions, age, how worn they look), and the check fails a lookalike in the right clothes or a change of image style. Failed items become fix lines for up to N more takes. The best take is kept as `reshoot_checked.mp4`. This needs no Decisions API, so it works with Vertex alone.
- **Face close-ups** (on with `--check`): one cached model call finds each person's head and shoulders in a few frames of the original; the crops become the identity references for the generator and are shown to the check. Hand-given `--identity-ref` stills win.
- **Look transfer** (`--look-match`): measures haze, softness, glow, colour and grain in the original and moves the take toward them before the label is burned in. A take crisper than the original is blurred to match; light spill (bloom) is added if the original glows more. Nothing is ever sharpened or de-hazed. Haze is added only where the take is clearer than the original at the same moment, in the original's haze colour, more on far pixels when the 3D extras are installed. Letterbox bars are ignored.

```bash
python -m godshot reshoot CLIP --orig scene.json --edited edited.json -o out/reshoot \
  --mode reproject --continuity auto --check 1 --look-match
```

When the new angle sees almost nothing the original camera saw (for example a 180 degree reverse), the guide holds little real footage and the generator has to invent the people and the set. The result then carries a warning with the share of real footage in the guide (CLI, `reshoot_checked.json`, `reshoot_best.json` and the web message).

When a model is rate limited (HTTP 429), every model call (extraction, text edits, novel-view analysis, acting beats, correction, prompt polish, checks) moves on to the models in `GODSHOT_MODEL_FALLBACKS` and logs which one answered.

In the web editor, a re-shoot with no `GEMINI_API_KEY` (Vertex only) uses the continuity sheet, one check-and-retry and look transfer, and the finished message shows the continuity score. With the key it keeps the Decisions API conformance score.

The editor map is an overhead plan (x, y, yaw), so camera height and tilt are not editable: low and high angles can only come from a text edit.

## Optional: run the models on Vertex AI

Argon, Hydrogen, and Omni can run on Vertex AI, billed to a Google Cloud project (for example one funded by course credits) instead of the Gemini API key. Sign in once, then set the project in `.env`:

```bash
gcloud auth application-default login
```

```
GODSHOT_VERTEX_PROJECT=your-gcp-project-id
GODSHOT_VERTEX_LOCATION=global
```

The project needs the Vertex AI API enabled. Extraction, correction, acting beats, text edits, and Omni then run on Vertex. Vertex has no Files API, so clips (up to 20 MB) are sent inline. The Decisions API verifier is not on Vertex and still needs `GEMINI_API_KEY`, so verification and scoring a take still need that key.

Omni on Vertex refuses inputs it recognizes as showing prominent people (`prohibited_content`), which can include actors in open-licensed films.

## Optional backend: Wan VACE on fal.ai

Omni is the default. Wan VACE 14B (`fal-ai/wan-vace-14b`) can generate the guided takes instead. It receives the same guide video with `task=depth`, so fal extracts depth from the guide and Wan paints the scene over that geometry, matching the guide's frame count and fps. Scoring, retries, and labels are unchanged.

```bash
pip install -r requirements-wan.txt
```

Then set `GODSHOT_RESHOOT_BACKEND=wan_vace` and `FAL_KEY` in `.env`, or pass `--backend wan_vace` to `reshoot`. Notes:

- **Cost:** about $0.04 (480p) to $0.08 (720p) per output second, billed by fal.
- **Privacy:** the guide and reference frames are uploaded to fal's CDN, where URLs are public. Uploads are set to expire after 1 hour.
- **Text mode** (no guide) always uses Omni.
- **Status:** tested offline only; no live fal run yet.

## Direct agents (CLI option)

`--direct` adds a small agent team that directs performance and requested changes. It does not change the camera path or map positions.

```mermaid
sequenceDiagram
    autonumber
    participant U as User
    participant A as Scene analyst (Argon)
    participant I as Interpreter (Hydrogen)
    participant D as Director (Argon)
    participant O as Omni
    participant V as Decision 1
    participant C as Critic (Argon)

    U->>A: Original clip and map
    A-->>I: Intent, beats, performance, must-preserve items
    U->>I: Map diff and optional request
    I-->>D: Typed changes, locked items, success checks
    D-->>O: Performance direction
    O-->>V: Generated take
    V-->>C: Conformance, preservation, fulfilment
    alt Critic asks for revision
        C-->>O: Corrections for one more take
        O-->>V: Revised take
    else Critic accepts
        C-->>U: Keep best take
    end
```
