/**
 * 游戏工坊实验室画布的节点数据类型。
 *
 * 画布的素材节点（与导演模式"不为每种素材单开节点类型"的取舍一致，见
 * LabCanvas.tsx 对 character 的处理）：
 * - `image`：角色/世界类目下拖进画布的图片素材，也是文生图/图生图的产出
 *   （分解/2D 转 3D/图生图的输入）。
 * - `model_part`：分解产出的 3D 部件（分解的输出）。
 * - `model`：2D 转 3D 产出的单体模型（2D 转 3D 的输出）。
 * 十种处理卡片节点（镜像导演模式 lab-toolrail 的分组，见 GameLabCanvas.tsx
 * 的圆形工具栏——"图片处理"接一张 image 节点（文生图不接），"模型处理"
 * 接一个 model/model_part 节点）：
 * - `decompose`：素材分解卡片，接一张 image 节点，调 Tripo3D
 *   mesh/smartsegment 产出 N 个 model_part 素材。
 * - `to_model`：2D 转 3D 卡片，接一张 image 节点，调 Tripo3D
 *   generation/image-to-model 产出 1 个 model 素材（不分部件）。
 * - `mesh_complete`：网格补全卡片，接一个 model/model_part 节点，调 Tripo3D
 *   mesh/segment + mesh/complete 修复模型上的破洞，产出 1 个 model 素材。
 * - `mesh_decimate`：拓扑重构卡片，接一个 model/model_part 节点，调 Tripo3D
 *   mesh/decimate 做减面重拓扑，产出 1 个 model 素材。
 * - `texture`：纹理贴图卡片，接一个 model/model_part 节点，调 Tripo3D
 *   models/texture 重新生成贴图，产出 1 个带贴图的 model 素材。
 * - `rig_check`：骨骼检查卡片，接一个模型，调 Tripo3D animations/rig-check
 *   回答"能否绑定 + 推荐骨架"，**不产出素材**（结果只在卡片上展示）。
 * - `auto_rig`：自动绑定卡片，接一个模型，调 Tripo3D animations/rig 加骨架，
 *   产出 1 个带骨架的 model 素材（并记下绑定任务 id）。
 * - `retarget`：动画重定向卡片，接一个已绑定的模型，调 Tripo3D
 *   animations/retarget 套预设动画，产出 1 个带动画的 model 素材。
 * - `text2image`：文生图卡片（镜像导演模式实验室的同一张卡），只吃文字
 *   提示，调 generate_visual 产出一张角色/世界图片素材。
 * - `image_ref`：图生图卡片（镜像导演模式实验室的"图片参考"），吃文字提示
 *   + 一张或多张参考图，调 generate_visual 的 reference_image_paths 产出
 *   一张角色/世界图片素材。
 *
 * - `text_to_motion`：文字转动作卡片（Meshy），接一个角色模型 + 动作描述，
 *   产出 1 个套好动作的角色模型（Meshy 绑定 + text-to-motion + animations）。
 * - `video_to_motion`：视频转动作卡片（Meshy），接一个角色模型 + 一个 `video`
 *   节点，产出 1 个照着视频动作的角色模型。
 * - `video`：拖进画布或在视频转动作卡片上传的视频素材节点。
 *
 * model/model_part 节点除了接收处理卡片产出时用的 `in` 入口（Position.Left）
 * 外，还有一个 `out` 出口（Position.Right），好让 mesh_complete/mesh_decimate
 * 这类"输入也是模型"的处理卡片能接到它们身上，形成链式处理
 * （分解/2D转3D的产出 -> 网格补全 -> 拓扑重构 ...）。
 */

export const GAME_ASSET_DRAG_MIME = 'application/x-game-asset';

export type GameAssetDragPayload = {
  assetId: string;
  filePath: string;
  name: string;
  type: string;
};

export type GameImageNodeData = {
  assetId: string;
  filePath: string;
  name: string;
};

export type GameModelPartNodeData = {
  assetId: string;
  filePath: string;
  name: string;
  status: string;
  /** 产出这张素材的卡片（素材 params.source 的快照）。自动绑定 / 动画重定向
   *  的产出都带骨架（`auto_rig` / `animation_retarget`），节点据此在缩略图上
   *  叠加骨骼；画布快照里没有这个字段的旧模型节点按"普通模型"渲染。 */
  source?: string;
  /** Refining cards keep or drop a rig, so their outputs carry what the GLB
   *  holds (from params.joints / params.clips) instead of relying on source. */
  skinned?: boolean;
  hasClips?: boolean;
};

/** Rig flags of a model asset, for model nodes (see GameModelPartNodeData). */
export function modelRigFlags(params: Record<string, unknown> | undefined): { skinned?: boolean; hasClips?: boolean } {
  const joints = Number(params?.joints ?? 0);
  const clips = Array.isArray(params?.clips) ? params.clips.length : 0;
  return {
    ...(joints > 0 ? { skinned: true } : {}),
    ...(clips > 0 ? { hasClips: true } : {}),
  };
}

export type GameDecomposeNodeData = {
  hint: string;
  granularity: 'coarse' | 'medium' | 'fine';
  status: 'idle' | 'submitting' | 'pending' | 'success' | 'failed';
  error?: string;
  placeholderAssetId?: string;
  jobId?: string;
  decomposeBatchId?: string;
  resultCount?: number;
};

/** An uncapped 2D-to-3D model is often over a million triangles, too heavy
 *  for a game and slow to rig; the card's "game-ready" choice caps it at this
 *  many (matches GAME_READY_FACE_LIMIT in game_item_decompose.py). */
export const GAME_READY_FACE_LIMIT = 50_000;

type GameSingleResultNodeData = {
  status: 'idle' | 'submitting' | 'pending' | 'success' | 'failed';
  error?: string;
  placeholderAssetId?: string;
  jobId?: string;
  resultAssetId?: string;
};

export type GameToModelNodeData = GameSingleResultNodeData & {
  /** Face cap sent as Tripo3D `face_limit`; absent means adaptive (often over
   *  a million faces). */
  faceLimit?: number;
};

/** 网格补全/拓扑重构卡片共用的数据形状——跟 GameToModelNodeData 一样
 *  （都是"接一个输入节点、提交一次、轮询到成功产出一个结果"），只是输入
 *  节点换成了模型而不是图片，也没有面数选项，见 GameMeshOpNode.tsx。*/
export type GameMeshOpNodeData = GameSingleResultNodeData & {
  /** Retopology only: target triangle count (Tripo face_limit); unset = automatic. */
  faceLimit?: number;
};

/** Retopology target triangle counts (Tripo accepts 500–20,000). */
export const DECIMATE_FACE_LIMITS = [20_000, 15_000, 10_000, 5_000, 2_000];

/** 纹理贴图卡片的数据形状：与网格处理同为"接一个模型、提交一次、轮询到
 *  成功产出一个模型"，只是多了可选的风格提示词与贴图质量两个参数。 */
export type GameTextureNodeData = GameMeshOpNodeData & {
  prompt: string;
  quality: 'fast' | 'standard' | 'detailed' | 'extreme';
};

/** 骨骼检查卡片：不产出素材，结果（riggable / 推荐骨架）直接落在节点上。
 *  因为后端不会为它建占位素材，刷新后只能按 jobId 重新接上轮询。 */
export type GameRigCheckNodeData = {
  status: 'idle' | 'submitting' | 'pending' | 'success' | 'failed';
  error?: string;
  jobId?: string;
  riggable?: boolean;
  rigType?: string;
};

/** 自动绑定卡片：接一个模型、产出一个带骨架的模型；rigType/spec 是提交时
 *  的可选项，成功后由后端写进素材 params，供流程图还原。 */
export type GameAutoRigNodeData = GameMeshOpNodeData & {
  rigType: string;
  spec: string;
};

/** 动画重定向卡片：接一个已绑定的模型，套用 animation 预设。 */
export type GameRetargetNodeData = GameMeshOpNodeData & {
  animation: string;
  animateInPlace: boolean;
};

/** 文生图/图生图卡片共用的数据形状：两张卡都是"读文字提示 + 可选参考图，
 *  同步调一次 game.assets.generate，成功后产出一张图片素材"。与分解/
 *  2D 转 3D 的差别是后端调用是同步的（generate_visual 自己等到出图），
 *  所以没有 placeholderAssetId/jobId 这套轮询字段。 */
export type GameImageGenNodeData = {
  prompt: string;
  /** 产出图片归到「角色」还是「世界」——游戏工坊的图片素材只有这两个类目
   *  （见 GAME_ASSET_TYPES），分解/2D 转 3D 也只吃这两个类目。 */
  assetType: 'character' | 'world';
  status: 'idle' | 'submitting' | 'success' | 'failed';
  error?: string;
  resultAssetId?: string;
};

/** A video asset on the canvas (dragged from the rail or uploaded on a
 *  video-to-motion card); its `video` handle feeds video-to-motion. */
export type GameVideoNodeData = {
  assetId: string;
  filePath: string;
  name: string;
};

/** Meshy text to motion: prompt (≤400 chars), 2–10 s in 0.5 s steps, and
 *  `prime` (FBX, higher quality) or `swift` (BVH, cheaper). */
export type GameTextToMotionNodeData = GameMeshOpNodeData & {
  prompt: string;
  /** Name for the clip in the GLB; empty takes the first words of the prompt. */
  clipName?: string;
  duration: number;
  mode: 'prime' | 'swift';
};

/** Meshy video to motion: a character model plus a connected video node.
 *  `uploading` is set while a picked local video is being uploaded. */
export type GameVideoToMotionNodeData = GameMeshOpNodeData & {
  uploading?: boolean;
  /** Name for the clip in the GLB; empty takes the video's name. */
  clipName?: string;
};

export const MOTION_DURATIONS = [2, 2.5, 3, 3.5, 4, 4.5, 5, 5.5, 6, 6.5, 7, 7.5, 8, 8.5, 9, 9.5, 10];
export const MOTION_PROMPT_MAX = 400;
export const MOTION_CLIP_NAME_MAX = 40;
/** Meshy takes MP4, MOV or AVI up to 200 MB, 2–60 s long. */
export const MOTION_VIDEO_MAX_BYTES = 200_000_000;
export const MOTION_VIDEO_ACCEPT = '.mp4,.mov,.avi,video/mp4,video/quicktime,video/x-msvideo';

/** Meshy 生图: text to image, or image to image when reference images are
 *  connected (up to 5). `poseMode` only applies without references. */
export type GameMeshyImageNodeData = GameMeshOpNodeData & {
  prompt: string;
  aiModel: string;
  aspectRatio: string;
  poseMode: '' | 'a-pose' | 't-pose';
  assetType: 'character' | 'world';
};

/** Meshy 图转3D: textured, remeshed model; A-pose by default so it rigs well. */
export type GameMeshyTo3dNodeData = GameMeshOpNodeData & {
  poseMode: '' | 'a-pose' | 't-pose';
  polycount: number;
  texture: boolean;
};

/** Meshy 绑定: biped (Mixamo skeleton) or quadruped. */
export type GameMeshyRigNodeData = GameMeshOpNodeData & {
  rigType: 'biped' | 'quadruped';
};

/** Meshy 动作库: up to 10 library actions, applied in one GLB. */
export type GameMeshyAnimationNodeData = GameMeshOpNodeData & {
  actionIds: number[];
  actionNames: string[];
};

export const MESHY_IMAGE_MODELS = ['nano-banana-2', 'nano-banana', 'nano-banana-pro', 'gpt-image-2'];
export const MESHY_ASPECT_RATIOS = ['1:1', '3:4', '4:3', '9:16', '16:9'];
export const MESHY_POLYCOUNTS = [10_000, 30_000, 50_000, 100_000];
export const MESHY_MAX_REFERENCES = 5;
export const MESHY_MAX_ACTIONS = 10;

/** 模型清理: repair (Blender only), turn, scale to a height, ground and centre.
 *  `height` 0 keeps the model's size. */
export type GameBlenderCleanupNodeData = GameMeshOpNodeData & {
  height: number;
  rotateDeg: number;
  ground: boolean;
  center: boolean;
  repair: boolean;
};

/** 摩天轮旋转 (Blender): rebuild a Ferris wheel model's wheel and make it turn.
 *  `capsules` 0 keeps the count the model shows; `period` is seconds per turn;
 *  `level` keeps every capsule upright while the wheel turns. */
export type GameWheelSpinNodeData = GameMeshOpNodeData & {
  capsules: number;
  period: number;
  level: boolean;
};
export const WHEEL_CAPSULES = [0, 16, 20, 24, 28, 32, 40];
export const WHEEL_PERIODS = [10, 15, 20, 30, 60];

/** 持杖行走 (Blender): a walk in which a rigged character plants the staff it
 *  holds. `seconds` is one cycle (two steps); `stride` is half a stride as a
 *  share of the leg length. */
export type GameStaffWalkNodeData = GameMeshOpNodeData & {
  hand: 'auto' | 'left' | 'right';
  seconds: number;
  stride: number;
};
export const STAFF_HANDS: GameStaffWalkNodeData['hand'][] = ['auto', 'left', 'right'];
export const STAFF_PACES = [
  { id: 'brisk', seconds: 1 },
  { id: 'normal', seconds: 1.25 },
  { id: 'stately', seconds: 1.5 },
];
export const STAFF_STRIDES = [
  { id: 'small', stride: 0.26 },
  { id: 'normal', stride: 0.36 },
  { id: 'large', stride: 0.46 },
];

/** 动作合并: several animated models of one skeleton into one GLB. The first
 *  connected model keeps its mesh; the others only give their clips. */
export type GameActionMergeNodeData = GameMeshOpNodeData;

/** Option lists, matching game_item_blender.py. */
export const CLEANUP_HEIGHTS = [0, 1, 1.5, 1.7, 1.8, 2, 3];
export const CLEANUP_ROTATIONS = [0, 90, 180, 270];
export const ACTION_MERGE_MAX_INPUTS = 20;

/** One clip row on the clip editor card. `index` is its position in the
 *  source file; row order on the card is the output order. */
export type GameClipRow = { index: number; name: string; duration: number; keep: boolean; inPlace: boolean };

/** 动作编辑: rename, drop, reorder clips and make them play in place. */
export type GameClipEditNodeData = GameMeshOpNodeData & {
  clips: GameClipRow[];
  /** Asset the rows were read from; a different connected model reloads them. */
  loadedFor?: string;
  loadError?: string;
};

export type GameExportCheck = {
  key: 'triangles' | 'file_size' | 'skeleton' | 'clips';
  ok: boolean;
  value: number | string[];
  limit: number | string | string[];
  detail?: string;
  missing?: string[];
};

/** 导出到游戏: budget check, then copy into the game's folder. */
export type GameExportNodeData = {
  status: 'idle' | 'checking' | 'exporting' | 'done' | 'failed';
  targetDir: string;
  fileName: string;
  maxTriangles: number;
  maxMb: number;
  skeleton: 'none' | 'rigged' | 'mixamo';
  requiredClips: string;
  overwrite: boolean;
  checks?: GameExportCheck[];
  passed?: boolean;
  checkedFor?: string;
  exportedPath?: string;
  exportedAt?: number;
  error?: string;
};

// Presets reach high-detail characters (Tripo 2D-to-3D gives ~50k triangles, ~13 MB with clips and props).
export const EXPORT_TRIANGLE_LIMITS = [0, 5_000, 10_000, 15_000, 20_000, 30_000, 50_000, 60_000, 80_000, 100_000];
export const EXPORT_SIZE_LIMITS = [0, 2, 3, 5, 10, 15, 20, 30, 50];
export const EXPORT_DEFAULT_TRIANGLES = 60_000;
export const EXPORT_DEFAULT_MB = 15;
