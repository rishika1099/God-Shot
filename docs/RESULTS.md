# Results

[Back to the README](../README.md)

Measured results so far. Every number here comes from runs we made; nothing is estimated.

## Map accuracy: not measured yet

The accuracy evaluation (one-call Argon baseline vs. the corrected map, scored on human labels) has not been run on the frozen test split. Until it is, we make no accuracy claim. How to run it is in the README's Evaluation section.

## Re-shoots on the hosted editor (December 2026)

We re-shot the 19 sample shots in the hosted editor at five camera moves each: Reverse 180°, Side angle, 360° orbit, Low angle and High angle. Each camera move came from the editor's own buttons, and each re-shoot went through the full checked pipeline (3D guide, continuity sheet, Omni, check, and one retry take when items failed). One re-shoot per shot is shown in the [gallery](GALLERY.md).

**Finished: 95 of 95** (88 videos and 7 refused by Omni's safety filter).

### Continuity check scores

The score is the share of continuity items (people, outfits, props, set, and the new camera angle) the checker marked as kept.

| Camera move | Videos | Mean check score | Median time per re-shoot |
|---|---|---|---|
| Reverse 180° | 19 | 0.87 | 7.5 min |
| Side angle | 18 | 0.87 | 7.7 min |
| 360° orbit | 16 | 0.86 | 9.4 min |
| Low angle | 19 | 0.84 | 9.2 min |
| High angle | 16 | 0.83 | 7.8 min |
| **All** | **88** | **0.86** | **8.1 min** |

7 of the 88 scored a perfect 1.0 and the lowest scored 0.5. Times include queueing behind other jobs on the single hosted instance (the fastest run reused a cached take and took 28 s; the slowest took 23 min).

### Did the angle actually change?

For the 19 gallery takes we looked at a frame about 1 s in and compared it with the original:

- **13 clear changes:** the shot really moved to the new angle (for example the reverses on `ed_08`, `ed_43` and `ed_44`, and the low angle on Big Buck Bunny).
- **6 subtle changes:** Omni stayed close to the original framing even though the check passed (`ed_02`, `ed_15`, `ed_19`, `ed_30`, `ed_48`, `sintel_alley`).

The check score alone does not catch this, which is the main thing to improve: a take that ignores the camera move should fail the camera-angle items.

### Safety refusals

Omni refused 7 of 95 requests (7%), all on ordinary animated shots:

| Shot | Camera move | Where it was refused |
|---|---|---|
| `ed_01` | High angle | Prompt (input) |
| `ed_01` | 360° orbit | Prompt (input) |
| `ed_44` | High angle | Prompt (input) |
| `ed_44` | 360° orbit | Prompt (input) |
| `ed_12` | High angle | Generated video (output) |
| `ed_08` | 360° orbit | Generated video (output) |
| `ed_43` | Side angle | Generated video (output) |

High angles and orbits were refused 3 times each out of 19. One more take (`ed_20` low angle) was blocked once as third-party content and went through on the retry. We record refusals and move on; we do not reword prompts to get past the filter.

## Live action: Tears of Steel (December 2026)

We added 10 live-action 5 s shots from the Blender Foundation's *Tears of Steel* (CC BY 3.0), built their maps on Vertex, and re-shot each at the same five camera moves on the hosted editor. Every take is in the [gallery](GALLERY.md#tears-of-steel-live-action).

**Finished: 50 of 50** (26 videos and 24 refused by Omni).

| Camera move | Videos | Mean check score |
|---|---|---|
| Reverse 180° | 3 | 0.86 |
| Side angle | 6 | 0.86 |
| 360° orbit | 4 | 0.84 |
| Low angle | 5 | 0.89 |
| High angle | 8 | 0.89 |
| **All** | **26** | **0.87** |

The lowest score was 0.67 (`tos_07` side angle), and the median re-shoot took 10.1 min.

**Omni refused 24 of 50 live-action requests (48%), against 7 of 95 (7%) on the animated shots.** The reasons it gave:

| Reason Omni gave | Refusals | Shots |
|---|---|---|
| "contains certain prominent individuals" (refused at submission) | 11 | `tos_02`, `tos_03`, `tos_04`, `tos_05`, `tos_10` |
| "unable to process photorealistic videos of minors" | 10 | every angle of `tos_01` and `tos_08` |
| "reputational harms" in the generated video | 2 | `tos_05`, `tos_06` |
| "dangerous content" in the generated video | 1 | `tos_03` |

The "minors" refusals look like false positives: the frames we checked from `tos_01` and `tos_08` show adults. Reverses were refused most (7 of 10) and high angles least (2 of 10). As with the animated shots, we record refusals and never reword prompts to get past the filter. Practical takeaway: Omni re-shoots of real actors are unreliable, and some shots cannot be re-shot at all.

## What broke in the test run

This batch, plus uploading 10 new Tears of Steel shots, was run as a stress test. Everything that broke, and what we did about it:

| What broke | Why | Fix |
|---|---|---|
| Uploading a clip to the hosted editor failed at once with `GEMINI_API_KEY not set` | The hosted service runs on Vertex only, and the verify/correct loop's verifier needs an API key | With no key, the run now saves the round 0 map marked "Not verified" instead of failing ([#38](https://github.com/rishika1099/God-Shot/pull/38)) |
| The server was killed (out of memory) with four re-shoots at once, and every job in flight was lost | Each checked re-shoot holds frames, takes and 3D point clouds in memory, on one 16 GiB instance | Re-shoot and run jobs now share 2 slots (`GODSHOT_MAX_HEAVY_JOBS`); extra jobs wait as "queued" (#38) |
| Two jobs were lost at 06:33 with no deploy and no memory problem | Cloud Run recycled the instance on its own ("AUTOSCALING"); jobs run in background threads, which do not keep an instance alive. The `signal 11` in the log is native threads dying during a normal shutdown | Not fixed: the batch driver resubmits. A real fix is a durable job runner (for example Cloud Run Jobs); `--min-instances 1` would make it rarer but keeps a 4 CPU, 16 GiB instance running around the clock |
| After a restart the editor polled a lost job forever | Jobs live in memory, so a restart forgets them and the API answered a bare 404 | The 404 now says the server was probably restarted, and the editor stops on it (#38). The batch driver resubmits lost jobs |
| Two map builds died on a broken pipe while sending the video | A transient network error on a large inline video request, with no retry | Model calls now retry the same model on network errors and 5xx (#38) |
| One map build was rate limited (429) and quietly fell back to the weaker flash model | The fallback kicked in on the first 429 | The same model is retried after 10 s and 30 s before any fallback (#38). The two rebuilt maps hit 429s and then succeeded on Argon |
| One map build hung for 3 hours on a single model call | Model clients had no request timeout | Requests now time out after 10 min (`GODSHOT_HTTP_TIMEOUT_S`) and are retried like other network errors (#38) |
| Two Tears of Steel takes failed with "not done after 300 s" | Under load Omni took longer than our 300 s limit; two of the three generations completed later anyway | The limit is now 600 s (`GODSHOT_OMNI_TIMEOUT_S`) (#38). Re-run on the new limit, `tos_04` side finished in 3.3 min and scored 0.92 |
| Side Profile barely moved the camera on 9 of 19 shots (under 45 degrees) | It places the camera beside the people, which is where the original camera already was when they stand along its line of sight | It now swings 90 degrees around them in that case; all 19 move 52 to 90 degrees (#38). The batch used a 90 degree turn for the side angle |
| 6 of 19 gallery takes kept roughly the original framing, yet passed the check | The camera-angle items are too easy to pass | Not fixed yet (see above) |
| Omni refused some requests | Its safety filter, mostly on high angles; one take was blocked as third-party content, and a live-action Tears of Steel reverse was blocked as "photorealistic videos of minors" (the shot shows adults) | Not something to fix: recorded and skipped, never reworded |
| The bucket mount logs `OutOfOrderError` on almost every video it writes | ffmpeg's `faststart` goes back to the start of the file to move the index, and gcsfuse prefers files written front to back | Harmless so far: gcsfuse recovers, and the hosted test map and reel decode in full. Writing to local disk and copying once would silence it |

After the fixes were deployed, a fresh hosted upload produced a full map and reel marked "Not verified", and two at a time has been stable. (Two later "lost job" lines came from the laptop running the batch going to sleep across a deploy, not from the server.)
