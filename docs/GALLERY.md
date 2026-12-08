# Re-shoot gallery

[Back to the README](../README.md)

One re-shoot for each of the 19 sample shots in the hosted editor, spread across five camera moves. Each video plays the original (left) next to the re-shoot (right). Every re-shoot was made by the hosted editor itself: the camera move comes from the editor's own buttons (Reverse 180°, Side Profile, 360° Orbit, and the new Low Angle and High Angle), then Omni renders it and the continuity check scores it. Where Side Profile would barely move the camera (the person was already in profile), we swung the camera 90° around them instead.

- **Check** is how many items on the continuity sheet the checker marked as kept (people, outfits, props, set, and the new camera angle).
- **Angle change** is our own judgment from a frame about 1 s into each take. *Clear* means the shot really moved to the new angle. *Subtle* means Omni stayed close to the original framing, even where the check passed.
- Omni's safety filter refused the high angle on `ed_12` and `ed_44` (false positives), so those two clips show a side angle and a reverse instead.

## Reverse 180°

**`ed_08`** (Elephants Dream) · check 9/12 · angle change: clear

https://github.com/user-attachments/assets/523c7ce4-1fd5-4edd-a6e4-3854adbfb34b

**`ed_43`** (Elephants Dream) · check 12/16 · angle change: clear

https://github.com/user-attachments/assets/028696a6-5cf7-4965-bdc5-f4db7daf61d7

**`ed_44`** (Elephants Dream) · check 9/9 · angle change: clear

https://github.com/user-attachments/assets/b8bda7da-1f5f-4e6d-9012-579a44b0ff19

**`sin_59`** (Sintel) · check 11/11 · angle change: clear

https://github.com/user-attachments/assets/e0c9cb5f-4ace-4b2a-bdd7-e70ddc12b2af

**`sintel_alley`** (Sintel) · check 8/9 · angle change: subtle

https://github.com/user-attachments/assets/d0a20342-35e0-40b5-9a16-89a4f2cd5bcc

## Side angle

**`ed_01`** (Elephants Dream) · check 11/11 · angle change: clear

https://github.com/user-attachments/assets/ebaba047-28eb-4079-a30c-5b87121ef5d3

**`ed_10`** (Elephants Dream) · check 10/11 · angle change: clear

https://github.com/user-attachments/assets/9695b7d5-8d66-4b39-8f58-4f87b111fd13

**`ed_12`** (Elephants Dream) · check 9/10 · angle change: clear

https://github.com/user-attachments/assets/bb86b076-2b81-4413-a237-f352bc5115c9

**`ed_30`** (Elephants Dream) · check 12/13 · angle change: subtle

https://github.com/user-attachments/assets/6e8c0683-f04e-4aa4-9ca5-e924386741a8

**`ed_door`** (Elephants Dream) · check 10/11 · angle change: clear

https://github.com/user-attachments/assets/d1aabf08-952d-45c8-a19f-d2963fb381ee

## 360° orbit

**`ed_02`** (Elephants Dream) · check 10/11 · angle change: subtle

https://github.com/user-attachments/assets/bf39a7b9-8fe0-4be3-b5ae-e3f846d06306

**`ed_15`** (Elephants Dream) · check 11/13 · angle change: subtle

https://github.com/user-attachments/assets/83fd3dca-f2c1-48fb-a3d4-f74bdc862a08

**`ed_35`** (Elephants Dream) · check 9/11 · angle change: clear

https://github.com/user-attachments/assets/f4c6c5f3-fabb-4076-83b8-e3d35766ccf3

**`ed_53`** (Elephants Dream) · check 9/12 · angle change: clear

https://github.com/user-attachments/assets/a8351d76-040b-440d-8d3f-e8715bef6d05

## Low angle

**`bbb_meadow`** (Big Buck Bunny) · check 8/9 · angle change: clear

https://github.com/user-attachments/assets/ef83a464-8cdf-41c6-8862-ac64c155a5ef

**`ed_19`** (Elephants Dream) · check 8/11 · angle change: subtle

https://github.com/user-attachments/assets/0346f712-efe6-4d1a-bb79-4fc68a5bd0c1

**`ed_38`** (Elephants Dream) · check 11/12 · angle change: clear

https://github.com/user-attachments/assets/8315d24b-2714-4935-8d75-de75d7ee6a1e

**`ed_48`** (Elephants Dream) · check 8/9 · angle change: subtle

https://github.com/user-attachments/assets/e8be716d-42e4-4a1d-8308-94d67a00506a

## High angle

**`ed_20`** (Elephants Dream) · check 10/11 · angle change: clear

https://github.com/user-attachments/assets/3e88339a-465b-497c-8ecc-0715d969ceb1

## Tears of Steel (live action)

Ten 5 s live-action shots from the Blender Foundation's *Tears of Steel* (CC BY 3.0), mapped on the hosted editor and re-shot at all five camera moves. Every take Omni generated is below, original on the left. Omni refused far more of these than of the animated shots, usually saying the shot contains "prominent individuals" or "photorealistic videos of minors" (the shots we checked show adults). We record refusals and never reword prompts to get past the filter. We have not judged the angle change on these takes yet.

### `tos_01`

Refused by Omni: Reverse 180° (minors), Side angle (minors), 360° orbit (minors), Low angle (minors), High angle (minors).

### `tos_02`

Refused by Omni: Reverse 180° (prominent individuals).

**Side angle** · check 12/13

https://github.com/user-attachments/assets/558cd4c2-0809-48c9-9fd9-e954afaa2e13

**360° orbit** · check 10/14

https://github.com/user-attachments/assets/2e61c0a7-0bb7-4f7a-99ad-f8a6fc7e3d33

**Low angle** · check 10/12

https://github.com/user-attachments/assets/abc72447-3862-4428-ab1a-b97c95e5677c

**High angle** · check 10/12

https://github.com/user-attachments/assets/f8732a41-006e-464d-8b4d-a26a109b400d

### `tos_03`

Refused by Omni: Reverse 180° (dangerous content), 360° orbit (prominent individuals), Low angle (prominent individuals).

**Side angle** · check 10/12

https://github.com/user-attachments/assets/6d0824b7-d034-4d3e-bec9-2dc91b968df1

**High angle** · check 9/10

https://github.com/user-attachments/assets/799a9502-365f-4d6b-9f87-9ff0662a4f06

### `tos_04`

Refused by Omni: Reverse 180° (prominent individuals), 360° orbit (prominent individuals), Low angle (prominent individuals).

**Side angle** · check 11/12 (first two tries timed out at the old 300 s limit)

https://github.com/user-attachments/assets/5fedf7f5-0c1e-4bce-a350-e71b7ca489d8

**High angle** · check 10/11

https://github.com/user-attachments/assets/e0d5ce2d-0904-4120-9680-9e46142d571b

### `tos_05`

Refused by Omni: Side angle (reputational harms), 360° orbit (prominent individuals).

**Reverse 180°** · check 14/16

https://github.com/user-attachments/assets/7f49fdba-2c34-4e9b-8733-4e5ec61f3fe0

**Low angle** · check 11/12

https://github.com/user-attachments/assets/d47f0069-156f-4b8a-93b2-fa07ce70e24f

**High angle** · check 11/12

https://github.com/user-attachments/assets/0f949ca2-14ae-4c5a-aa19-aff1125b512b

### `tos_06`

Refused by Omni: Reverse 180° (reputational harms).

**Side angle** · check 13/14

https://github.com/user-attachments/assets/41ef1f13-dfd8-4ac3-93cc-e8f7e655ccf6

**360° orbit** · check 12/14

https://github.com/user-attachments/assets/5ad741c5-1769-4bb5-b7a2-b6f28e3f8d44

**Low angle** · check 10/11

https://github.com/user-attachments/assets/c40a3fd3-8c5b-4f98-9a5d-4a488886bb0a

**High angle** · check 10/11

https://github.com/user-attachments/assets/87456a9b-c788-46f4-b246-df7ce4b34cf8

### `tos_07`

**Reverse 180°** · check 8/9

https://github.com/user-attachments/assets/e016b076-4dd0-487b-8555-d7b1acae2a45

**Side angle** · check 6/9

https://github.com/user-attachments/assets/3afe4200-8cbb-42e2-8412-e5eaa47f83fe

**360° orbit** · check 8/9

https://github.com/user-attachments/assets/5d1ba33c-bcfd-48c3-a13d-3e25ddbd1943

**Low angle** · check 8/9

https://github.com/user-attachments/assets/e87fa0cd-46db-4615-aebb-297c2ed3d2ee

**High angle** · check 8/9

https://github.com/user-attachments/assets/1b4da1ab-d2ac-4f0d-94d3-27b4f325005a

### `tos_08`

Refused by Omni: Reverse 180° (minors), Side angle (minors), 360° orbit (minors), Low angle (minors), High angle (minors).

### `tos_09`

**Reverse 180°** · check 9/11

https://github.com/user-attachments/assets/88a059d6-f9f4-4f21-885a-25f61b52db43

**Side angle** · check 9/10

https://github.com/user-attachments/assets/2b4bae89-4f41-4fd9-ad6c-fb4f4ba0e36b

**360° orbit** · check 9/10

https://github.com/user-attachments/assets/40d05b00-c2d2-49a3-89c4-f50dba2ce592

**Low angle** · check 9/10

https://github.com/user-attachments/assets/73b3286c-086e-4bd6-918d-227a4235a9fd

**High angle** · check 9/10

https://github.com/user-attachments/assets/f3cce619-10ea-46f9-b7ba-4ff49fff1b52

### `tos_10`

Refused by Omni: Reverse 180° (prominent individuals), Side angle (prominent individuals), 360° orbit (prominent individuals), Low angle (prominent individuals).

**High angle** · check 9/10

https://github.com/user-attachments/assets/2dd351cd-3d78-4f4f-ac52-5e412987f717
