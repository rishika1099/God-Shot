# Results

[Back to the README](../README.md)

Measured results so far. Every number here comes from runs we made; nothing is estimated.

## Map accuracy: not measured yet

The accuracy evaluation (one-call Argon baseline vs. the corrected map, scored on human labels) has not been run on the frozen test split. Until it is, we make no accuracy claim. How to run it is in the README's Evaluation section.

## Re-shoots on the hosted editor (December 2026)

We re-shot the 19 sample shots in the hosted editor at five camera moves each: Reverse 180°, Side angle, 360° orbit, Low angle and High angle. Each camera move came from the editor's own buttons, and each re-shoot went through the full checked pipeline (3D guide, continuity sheet, Omni, check, and one retry take when items failed). One re-shoot per shot is shown in the [gallery](GALLERY.md).

**Status: 43 of 95 finished** (38 videos and 5 refused by Omni's safety filter). The rest of the batch is still running, and this page will be updated when it ends.

### Continuity check scores

The score is the share of continuity items (people, outfits, props, set, and the new camera angle) the checker marked as kept.

| Camera move | Videos | Mean check score | Median time per re-shoot |
|---|---|---|---|
| Reverse 180° | 11 | 0.90 | 9.8 min |
| Side angle | 9 | 0.88 | 12.4 min |
| 360° orbit | 7 | 0.86 | 14.6 min |
| Low angle | 7 | 0.88 | 10.8 min |
| High angle | 4 | 0.90 | 7.8 min |
| **All** | **38** | **0.89** | **11.4 min** |

5 of the 38 scored a perfect 1.0. Times include queueing behind other jobs on the single hosted instance (the fastest run reused a cached take and took 28 s; the slowest took 23 min).

### Did the angle actually change?

For the 19 gallery takes we looked at a frame about 1 s in and compared it with the original:

- **13 clear changes:** the shot really moved to the new angle (for example the reverses on `ed_08`, `ed_43` and `ed_44`, and the low angle on Big Buck Bunny).
- **6 subtle changes:** Omni stayed close to the original framing even though the check passed (`ed_02`, `ed_15`, `ed_19`, `ed_30`, `ed_48`, `sintel_alley`).

The check score alone does not catch this, which is the main thing to improve: a take that ignores the camera move should fail the camera-angle items.

### Safety refusals

Omni refused 5 of 43 requests (12%), all on ordinary animated shots:

| Shot | Camera move | Where it was refused |
|---|---|---|
| `ed_01` | High angle | Prompt (input) |
| `ed_01` | 360° orbit | Prompt (input) |
| `ed_12` | High angle | Generated video (output) |
| `ed_44` | High angle | Prompt (input) |
| `ed_08` | 360° orbit | Generated video (output) |

High angles were refused 3 times out of 7 attempts. We record refusals and move on; we do not reword prompts to get past the filter.

### Reliability

Running four checked re-shoots at once ran the hosted instance out of memory once, and the jobs in flight were lost and resubmitted. Two at a time has been stable.
