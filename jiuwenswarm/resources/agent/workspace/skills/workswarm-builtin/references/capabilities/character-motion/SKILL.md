---
name: character-motion
description: "Create a movement for any rigged two-legged 3D character, and make two characters perform together: dances, martial arts, greetings, gestures, walks and other written choreography. You write the movement as a small text file of poses and steps in body proportions; the script fits it to the character, keeps planted feet still, lets long skirts, capes and hair swing on bones of their own, and measures the result. Use it when a ready-made or generated clip is missing, looks wrong, slides, or tears the clothes. Triggers on make the character dance, zapin, joget, silat, wave, bow, custom animation, choreography, two characters dancing together, skirt tearing in animation, 角色跳舞, 舞蹈动作, 双人舞, 自定义动作, 编舞, 武术动作, 裙子穿模, 脚底打滑."
description_cn: "为任意已绑定的双足 3D 角色编写动作，也能让两个角色一起表演：舞蹈、武术、行礼、手势、行走等。用一份按身体比例书写的姿势与步伐文件描述动作，脚本自动适配不同体型，落地的脚不打滑，长裙、披风、长发用独立骨骼摆动，并对结果做实测检查。适用于现成动作缺失、动作不对、脚底打滑或衣服被撕扯的情况。"
---

# Character motion

Write a movement once, let the script perform it on the character, and judge the pictures. The movement is described in the
character's own proportions, so one file fits a tall fighter and a round toddler.

## Rules

- Never overwrite the source model. Write every result to a new file.
- A script that ends without an error is not a pass. Look at the sheet before calling a movement good.
- Change one thing per round, and keep it only if the sheet or the numbers improve. After 6 rounds without progress, stop and
  report what is still wrong.
- Needs Blender (`BLENDER_PATH`, or a normal install). No paid service is used. Rebuilding or re-rigging a character with
  Tripo or Meshy costs credits: ask the user first.
- A real dance or martial art belongs to people. Look it up first, and say which parts come from a source and which are
  your interpretation. Never call the result authentic.

## Fit

| Character | What to do |
|---|---|
| Two arms, two legs, humanoid skeleton | Go ahead, whatever its proportions |
| No skeleton | Rig it first (自动绑定 or Meshy 绑定), then come back |
| Skeleton sideways, hands crossed | Turn the model to the front (模型清理, rotate) and rig again |
| Four legs, no legs, floating | Not supported. Say so |
| Walks leaning on a staff | Use the skill `staff-walk-rigging` |
| Arm grown together with the leg or hip | It will tear (`edge_stretch`). Needs a rebuilt model in an A-pose |
| Long hair grown together with the sleeves | Keep the hands low and close, or rebuild the model |
| Gown that lies on the floor or trails | Feet and train will cut each other. Say so, or choose a movement without steps |

Fingers have no bones: a fist, a finger sign or a held cloth cannot be made. A tool already in the hand moves with it.

## Steps

Run the helper with the Python environment of JiuwenSwarm. `<skill>` is this folder and `<work>` a new empty folder.

1. **Research.** For a named dance or style, collect from at least two sources: count, tempo, which foot moves where on which
   beat, where the hands are, typical figures. Write down what you could not find.
2. **Inspect.** `python <skill>/scripts/motion_job.py inspect <model.glb> <work>`
   Prints joints, proportions, and whether a skirt was found and where its hem is.
3. **Write** `<work>/dance.json`. Start from the closest file in `<skill>/examples/`. Begin with the steps and three or four
   keys; add detail once the feet are right.
4. **Build.** `python <skill>/scripts/motion_job.py build <model.glb> <work> --motion dance.json --name round1 [--setup setup.json]`
   Writes `round1.glb`, the measured report `round1.json` and the sheet `round1.png` (front, and the same beats from the
   left). Exit code 1 means the report has faults; the files are kept so you can look.
5. **Look closer** where the sheet or `where` in the report points:
   `python <skill>/scripts/motion_job.py look <work>/round1.glb <work> --beats 10,11.5 --focus feet --view front,left`
   Focus: `body`, `feet`, `hands`, `left_hand`, `right_hand`, `face`, `waist`. View: `front`, `three-quarter`, `left`,
   `right`, `back`.
6. **Watch the timing.** `python <skill>/scripts/motion_job.py film <work>/round1.glb <work>` makes a small GIF.
7. **Deliver** the last good file and the report. In the app, add it to the project with the `game.assets.import` request.

## The movement file

```json
{
  "name": "Greeting", "tempo": 100, "length": 8, "loop": true, "bounce": 0.02,
  "poses": {
    "rest": {"left": {"at": [1.3, 0.1, 0.85]}, "right": {"at": [1.3, 0.1, 0.85]}},
    "wave": {"right": {"at": [1.95, 0.35, 2.4], "fingers": [0.5, 0.1, 1], "palm": [0, 1, 0], "elbow": [0.6, -0.2, -0.8]}}
  },
  "keys": [
    {"at": 0, "pose": "rest"},
    {"at": 2, "pose": "wave", "look": -6, "tilt": 3},
    {"at": 4, "pose": "wave", "mirror": true, "dip": 0.05}
  ],
  "steps": [{"at": 3, "foot": "L", "out": 0.25}, {"at": 5, "foot": "L"}]
}
```

`tempo` is in beats per minute; `length` and every `at` of a key or step are in beats. A looping movement returns to its first
key by itself. `in_place` keeps a walk on the spot. `bounce` is a small dip on every beat, `breath` the size of the breathing,
`weight_shift` (0 to 1) how far the body leans over the standing foot. `about` and `sources` are notes for people.

**Body**, in any pose or key. Angles are in degrees, lengths in leg lengths.

| Field | Meaning |
|---|---|
| `dip`, `shift`, `forward` | Hips down, to the character's left, forward |
| `lean`, `tilt`, `turn` | Upper body forward, sideways, turned to the left |
| `nod`, `look` | Head down, head turned to the left |

**Hands**, `left` and `right`. All directions are `[out, forward, up]`; out is away from the body on that hand's own side, so
the same numbers on both hands are a mirror image.

| Field | Meaning |
|---|---|
| `at` | Where the wrist goes. Out: 0 middle of the body, 1 shoulder, 2 a whole arm beyond it. Forward: in arm lengths. Up: 0 floor, 1 hips, 2 shoulders, 3 top of the head |
| `fingers` | Where the fingers point |
| `palm` | Where the palm faces |
| `elbow` | Where the elbow points |
| `palms_together` (on the key) | Brings both palms together in front |

Hands are kept outside the clothes automatically. A place out of reach is brought closer (`arm_reach` above 1). `mirror: true` on a key swaps the
sides of its pose; fields written on the key itself are not swapped.

**Steps** say where a foot lands and when. Everything between two steps of a foot stays exactly still.

| Field | Meaning |
|---|---|
| `at`, `foot`, `take` | Beat of landing, `L` or `R`, beats spent in the air (0.7) |
| `forward`, `out` | Distance from the resting place of that foot, in leg lengths |
| `turn_out`, `toe_down` | Foot turned outward, toes down (negative: heel) in degrees |
| `lift` | Foot stays in the air at this height: a kick, or a hanging step |
| `{"place": {"forward", "left", "turn", "about"}}` | Moves the resting place itself: travelling and turning. Later steps are measured from there. `about` `L` or `R` turns on that foot |

A step of 0.35 leg lengths is comfortable, 0.6 is long. Turn at most about 45 degrees per step.

## Two performers

1. Give both movements the same `tempo` and `length`. Build each on its own until it has no faults.
2. `python <skill>/scripts/motion_job.py pair <work>/one.glb <work> --partner <work>/two.glb --apart 0.8 --name duet`
   The partner stands at the first one's left, both facing the viewer, `--apart` heights from middle to middle. To face each other the first
   turns `90` and the partner `-90` with `place`.
3. The report gives the closest gap and every beat at which the bodies cut into each other.

Lengths are in each character's own legs. When two must meet, plan in heights and divide by each `leg_length` from
`inspect`. A hem sticks out further than the toes: leave room for it. `examples/joget-man.json` and
`examples/joget-woman.json` are such a pair, written for `leg_length` 0.255 and 0.399.

## Corrections for one character (`setup.json`)

Start without any. Coordinates: height 1, feet on z = 0, facing -Y, the character's left is +X, behind has a larger y.

```json
{
  "joints": {"LeftForeArm": [0.25, -0.05, 0.47]},
  "weights": [{"box": [[-0.1, 0.05, 0.0], [0.1, 0.4, 0.2]], "take": ["LeftFoot", "LeftLeg"], "give": "Hips"}],
  "chains": [{"name": "Hair", "parent": "Spine2", "points": [[0, 0.09, 0.62], [0, 0.12, 0.5], [0, 0.13, 0.35]],
              "boxes": [[[-0.3, 0.05, 0.3], [0.3, 0.3, 0.6]]], "stiff": 1.5}],
  "skirt": "auto", "hem": 0.08, "stride": 0.8
}
```

| Key | Use it when |
|---|---|
| `joints` | A joint sits outside its limb. Names are those that `inspect` prints |
| `weights` | A surface follows the wrong bone: inside `box`, the weight of `take` goes to `give` |
| `chains` | A cape, tail or long hair should swing. `points` run from the root to the tip; higher `stiff` swings less |
| `skirt`, `hem` | `off` when wide trousers were taken for a skirt; `on` with `hem` when a skirt was missed |
| `stride` | One number that shortens every step, for a narrow skirt or very short legs |

## Checklist for the sheet

| What you see | Correction |
|---|---|
| Arm passes through the chest or face | Move `at` forward or out, or add a key between the two poses |
| Hand is twisted | `fingers` and `palm` must be about at right angles; point the `elbow` down and out |
| Movement looks like a robot | Offset the keys of head and hands from the steps by a quarter beat; add `bounce`, `shift`, `tilt` |
| Movement looks floating | Add `dip` on the landing beat, less `lift`, shorter `take` |
| Knees lock, hips drop suddenly | Step is too long: smaller `forward`, or `stride` |
| Skirt lifts or the leg shows | Smaller steps and lower `lift` |
| Cape or hair is a stiff board, or is pulled by an arm | `chains`; `weights` from the arm bones to `Spine2` |
| Figure cannot be recognised | Compare with your sources again; exaggerate the key pose, hold it half a beat longer |

## Measured checks

Shares of the height, except stretch and reach, which are ratios.

| Value | Limit | Meaning |
|---|---|---|
| `foot_slip` | 0.006 | Planted foot moving on the ground |
| `sink` | 0.02 | Anything below the floor |
| `edge_stretch` | 4.2 | Worst stretch of the surface; visible tears start at about 5 |
| `leg_stretch` | 1.05 | Step too far for the legs |
| `loop_gap` | 0.004 | Jump where the loop restarts |
| `leg_through_skirt` | 0.10 | Share of moments in which a leg shows outside the skirt |

`arm_reach`, `hand_in_body` and, for a pair, `closest` are information only. The numbers cannot tell whether it looks like the dance; only
your eyes and the user can.

## Report

Tell the user, in plain words: the file, length and tempo, what was taken from which source (with links) and what is your
interpretation, corrections made, the measured values, and what still looks imperfect. For a walk, give `speed`: a game must
move the character by that many of its own heights per second or the feet will slide. Mark the result as needing their review until they have
seen it.
