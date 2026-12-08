# Scene contract

[Back to the README](../README.md)

## Scene contract

Every stage shares versioned Pydantic contracts in [`godshot/schema.py`](../godshot/schema.py).

```mermaid
classDiagram
    class SceneV1 {
        clip
        room
        objects
        actors
        camera
        low_confidence
    }
    class Camera {
        hfov_deg
        track
        motion_segments
    }
    class Actor {
        id
        visual_description
        track
        confidence
    }
    class Obj {
        id
        type
        visual_description
        center
        size
        confidence
    }
    class CheckV1 {
        check_id
        template
        entities
        t
        expected
        question
        result
    }
    class LabelV1 {
        clip_id
        source
        split
        labels
    }
    SceneV1 *-- Camera
    SceneV1 *-- "many" Actor
    SceneV1 *-- "many" Obj
    SceneV1 ..> CheckV1 : generates
    LabelV1 ..> SceneV1 : human evaluation
```
