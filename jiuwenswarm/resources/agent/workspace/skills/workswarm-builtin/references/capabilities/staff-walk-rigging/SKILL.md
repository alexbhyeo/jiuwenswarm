---
name: staff-walk-rigging
description: "Make a rigged two-legged 3D character walk while really using the staff, spear or cane it holds: the staff lands with the opposite foot, stays planted, and capes and tails hang on bones of their own. Use for the hard cases the game lab's 持杖行走 (Staff walk) card refuses or gets wrong: a staff that is not found or is fused to the body, a cape stuck to the arm, a tail stuck to a leg, joints in the wrong place. Triggers on staff walk, walking with a cane or spear, cape tearing while walking, tail pinching, 持杖行走, 手杖, 拐杖, 长矛, 披风撕裂, 尾巴变形."
description_cn: "让已绑定的双足 3D 角色真正拄着手里的长杖行走：杖与另一侧的脚同时落地、落地不滑，披风和尾巴用独立骨骼摆动。用于实验室「持杖行走」卡片拒绝或效果不好的疑难角色（找不到手杖、杖和身体粘连、披风跟着手臂被撕扯、尾巴跟着脚变形、关节位置不对）。"
---

# Staff walk rigging

The game lab's **持杖行走 / Staff walk** card does this in one click for ordinary characters. This skill is for the ones it
refuses or gets wrong. You look at the character, correct what the measurements misread, and check the result with your own
eyes. The rig and the walk are always built by the same script the card uses, so never write a second one.

## Rules

- Never overwrite the source model. Write every result to a new file.
- A script that ends without an error is not a pass. Look at the rendered sheets before calling a walk good.
- Change one thing per round, and keep a correction only if the sheet or the numbers improve.
- Stop after 6 rounds and report what is still wrong instead of guessing on.
- Needs Blender (`BLENDER_PATH`, or a normal install). No paid service is used. Regenerating or re-rigging the character with
  Tripo or Meshy costs credits: ask the user first.

## Fit

| Character | What to do |
|---|---|
| No skeleton | Rig it first (自动绑定 or Meshy 绑定), then come back |
| Skeleton sideways, hands crossed | Turn the model to the front (模型清理, rotate) and rig again. Do not patch joints one by one |
| Four legs, no legs, floating | Not supported. Say so |
| Knife, wrench, umbrella: does not reach the floor | Not a walking staff. Say so |
| Staff ends less than about 0.16 of the height above the floor | Fine, it is brought down to the ground |

## Steps

Run the helper with the Python environment of JiuwenSwarm. `<skill>` is this folder and `<work>` a new empty folder.

1. **Inspect.** `python <skill>/scripts/staff_walk_job.py inspect <model.glb> <work>`
   Prints the joints and the staff it found, and renders `<work>/inspect.png`: four views with a grid. Read coordinates off
   that grid.
2. **Compare the numbers with the picture.** Are the joints inside the limbs? Is the staff line on the staff? List the parts
   that must hang on their own: cape, coat tails, tail, long hair.
3. **Build.** `python <skill>/scripts/staff_walk_job.py build <model.glb> <work> --name round1 [--fixes fixes.json] [--seconds 1.25] [--stride 0.36] [--hand auto]`
   Writes `round1.glb`, prints the measured checks and renders `round1.png`: six moments of the walk from the front, side,
   three-quarter and back.
4. **Look at the sheet** and go through the checklist below. Fix one fault, build the next round.
5. **Deliver** the last good file and the report. In the app, add it to the project with the `game.assets.import` request.

## Working frame

All corrections use one frame, whatever the size or direction of the source: height 1, feet on z = 0, facing -Y, hips at x = 0.
His **left** side is **+X**; things behind him have a larger y.

## Corrections (`fixes.json`)

Every key is optional. Start without any.

```json
{
  "staff": {"hand": "right", "bottom": [-0.26, -0.15, 0.01], "top": [-0.41, -0.18, 0.84], "radius": 0.014},
  "joints": {"LeftForeArm": [0.25, -0.05, 0.47]},
  "weights": [{"box": [[-0.1, 0.05, 0.0], [0.1, 0.4, 0.2]], "take": ["LeftFoot", "LeftLeg"], "give": "Hips"}],
  "chains": [
    {"name": "Tail", "parent": "Hips", "points": [[0, 0.04, 0.11], [0, 0.12, 0.08], [0, 0.22, 0.08], [0, 0.38, 0.18]],
     "boxes": [[[-0.09, 0.05, 0], [0.09, 0.5, 0.26]]], "sway": 14, "lift": 2, "lag": 0.13},
    {"name": "Cape", "parent": "Spine2", "points": [[0, 0.10, 0.46], [0, 0.14, 0.30], [0, 0.18, 0.11]],
     "boxes": [[[-0.45, 0.09, 0.12], [0.45, 0.3, 0.44]]], "sway": 4, "lift": 6, "lag": 0.08}
  ]
}
```

| Key | Use it when | Notes |
|---|---|---|
| `staff` | The staff is not found, or the wrong rod is picked | Any two points on the bare shaft's line; `radius` of the bare shaft |
| `joints` | A joint sits outside its limb | Names: Hips, Spine, Spine1, Spine2, Neck, Head, and Left/Right + Shoulder, Arm, ForeArm, Hand, UpLeg, Leg, Foot, ToeBase |
| `weights` | A surface follows the wrong bone | In `box`, the weight of `take` goes to `give`. Keep boxes tight: they cut through everything inside |
| `chains` | A cape or tail should swing | `points` run from the root to the tip, one bone between each pair. `sway` and `lift` are degrees. Boxes skip arms, lower legs and the staff by themselves |

## Checklist for the sheet

| What you see | Likely cause | Correction |
|---|---|---|
| Staff head drifts from the shaft | Head not on the staff's line | `staff` with the right `top` |
| Body part flies along with the staff | Staff is fused to it (`staff_touches_body: true`) | `staff` with a smaller `radius` |
| Cape stretches toward an arm | Arm weight left on it | `weights`: take the arm bones, give `Spine2` |
| Tail or coat pinches at every step | Leg weight on it | A `chains` entry, or `weights` to `Hips` |
| Cape or tail looks like a board | No chain | `chains`, starting with `sway` 4 to 8 |
| Part shears where a chain starts | First point too far from the root, or the box takes in the body | Move the first point up, tighten the box |
| Knees or elbows bend sideways | Joint outside the limb | `joints` |
| Skirt or robe cut by the legs | Stride too long for it | `--stride 0.26` |

## Measured checks

The script refuses a walk outside these limits. They are shares of his height, except the stretches, which are ratios.

| Value | Limit | Meaning |
|---|---|---|
| `staff_slip` | 0.006 | Staff tip moving on the ground while planted |
| `foot_slip` | 0.012 | Foot sliding while flat |
| `sink` | 0.02 | Anything below the floor |
| `edge_stretch` | 3.5 | Worst stretch of the surface; above 2.5 look closely |
| `arm_stretch`, `leg_stretch` | 1.08 | Limb not reaching its target |
| `loop_gap` | 0.002 | Jump where the loop restarts |

These cannot see a cape passing through a leg, or a stiff-looking walk. Only the sheet shows that.

## Report

Tell the user, in plain words: the file, which corrections were needed and why, the measured values, what still looks
imperfect, and `speed`: the clip walks on the spot, so a game must move him at that many of his own heights per second or
his feet will slide. Mark the result as needing their review until they have seen it.
