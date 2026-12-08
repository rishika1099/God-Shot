# Design

[Back to the README](../README.md)

Why God-Shot is built the way it is, and what each choice costs. Code pointers are given so each claim can be checked.

## A map in the middle

God-Shot never edits video directly. It first turns the shot into an overhead blocking map (`scene.v1`, see [SCENE_CONTRACT.md](SCENE_CONTRACT.md)): the room outline, objects, each person's floor track and facing, and the camera's track.

- **Why:** a map can be checked, corrected and edited by hand. A camera move becomes a change to a few numbers instead of a prompt that a video model may ignore.
- **Cost:** anything the map does not hold (lighting, exact poses, what lies outside the original frame) must come from the original footage or be invented by the video model.

## Checks written by code, answered by a model

The verification loop ([`godshot/checks.py`](../godshot/checks.py), [`godshot/verify.py`](../godshot/verify.py), [`godshot/correct.py`](../godshot/correct.py)) asks yes/no questions that code derives from the map (who is visible, left or right, nearer or farther, pans and dollies). Gemini Decision 1 answers them against the frames, and Argon repairs what fails.

- A repair is kept only if it scores better on the same question bank with at most one regression.
- An uncertain answer counts as a miss, so a candidate cannot score better by making the verifier abstain.
- The verifier steers the loop but is not the final grade. Headline accuracy has to come from human labels (see the README's Evaluation section).

## Edits are deterministic

Map edits ([`godshot/edit.py`](../godshot/edit.py)) are pure functions. A preset rebuilds the camera inside a time window (a key every 0.5 s) and carries the rest of the shot along rigidly. Text edits ask Hydrogen only to choose presets and amounts, then apply them with the same code. The same edit on the same map always gives the same camera.

Camera height and tilt (`height_m`, `pitch_deg` on each camera key) are optional and left out of the saved JSON for a level camera at eye height, so older maps load and save unchanged. In the editor, Low Angle, High Angle and Overhead are a separate layer that combines with any POV preset.

## A 3D guide instead of a text-only prompt

The re-shoot model gets a guide video that shows where everything is from the new camera ([`godshot/reproject.py`](../godshot/reproject.py)).

- **Depth and pose:** Depth Anything V2 Small estimates per-frame depth, scaled to metres using the map. MediaPipe Pose gives 33 body joints per frame. Both are cached per clip, so later edits render in seconds.
- **Small moves** (camera turned at most 50°, moved under 2.8 m, tilted at most 30°, height within 1.2 m of eye level): the original pixels are reprojected into the new view, so the guide is mostly real footage.
- **Large moves:** reprojection would be mostly holes, so the guide draws a clean grey room from the map with posed figures and props instead. The share of real footage in each guide is saved, so a low value warns that the model must invent the set.
- **Blockout mode** ([`godshot/reshoot.py`](../godshot/reshoot.py)) draws only grey boxes and needs no depth model.

## Prompts come from geometry

The shot description ([`describe_shot`](../godshot/reshoot.py)) is a template filled from the map: lens, framing at start and end, each camera move, who enters or leaves, facing, camera height and tilt. The same map always gives the same text, and every sentence traces back to a number in the map.

## Keep the look, then check it

Video models fill gaps with their own defaults. So each re-shoot ([`reshoot_checked`](../godshot/reshoot.py), [`godshot/continuity.py`](../godshot/continuity.py)) first writes a continuity sheet from the original (people, outfits, props, set, plus items about the new camera angle), cuts face close-ups as identity references, and after the take checks every item. If items fail it makes one more take with fix lines and keeps the better one.

The check is evidence, not proof. In our runs some takes passed while staying close to the original angle (see [RESULTS.md](RESULTS.md)).

## Hosted editor

- **Cloud Run, one instance:** background jobs live in that instance's memory, so the service runs at most one instance and polling always reaches the job.
- **Storage:** runs, uploads and the model cache live in a Cloud Storage bucket mounted at `/data`.
- **One job per clip:** a second re-shoot request for the same clip while one runs joins it instead of starting another in the same folder.
- **No keys in the image:** Vertex AI calls use the service's own account.

## Safety and labelling

- Every generated video carries a visible "AI-generated re-shoot" label.
- When Omni's safety filter refuses a take, the run records the refusal and moves on. We do not reword prompts or alter inputs to get past it, even when the refusal looks like a false positive.
- Only openly licensed footage is used (see the README's Data and licenses section).

## Known limits

- **Reverse and large angles:** the far side of the set was never filmed, so Omni invents it, and sometimes drifts back toward the original framing.
- **Speed:** depth runs on CPU in the hosted editor (about 1.3 minutes per new clip), and Omni takes 2 to 4 minutes per take, so a checked re-shoot takes 5 to 15 minutes.
- **Memory:** depth and pose models load per job, so four checked re-shoots at once ran the 16 GB instance out of memory and it restarted, losing the jobs in flight. Two at a time is safe.
- **Rate limits:** when the main Gemini models are rate limited, calls fall back to a faster model, which can make the continuity sheet less consistent.
