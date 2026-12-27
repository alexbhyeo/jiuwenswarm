/**
 * 游戏工坊 · 实验室画布——与导演模式 LabCanvas 同一种形态（React Flow
 * 节点图）：图片处理链路（文生图/图生图 -> 分解/2D 转 3D -> 3D 部件与
 * 模型）、模型处理（网格补全/拓扑重构/贴图）与动画处理（骨骼检查/自动
 * 绑定/动画重定向），见 D-20261116-1047-game-workshop-lab §5.5。
 */
import {
  ReactFlow,
  ReactFlowProvider,
  Background,
  Controls,
  useNodesState,
  useEdgesState,
  addEdge,
  useReactFlow,
  type Node,
  type Edge,
  type Connection,
  type NodeTypes,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';
import { gameApi, type GameAsset, type GameProject } from '../gameApi';
import { GameLabActionsProvider } from './GameLabActionsContext';
import { buildLabFlow } from './labFlow';
import {
  GAME_ASSET_DRAG_MIME,
  MOTION_VIDEO_MAX_BYTES,
  modelRigFlags,
  EXPORT_DEFAULT_MB,
  EXPORT_DEFAULT_TRIANGLES,
  type GameAssetDragPayload,
  type GameAutoRigNodeData,
  type GameDecomposeNodeData,
  type GameImageGenNodeData,
  type GameMeshOpNodeData,
  type GameModelPartNodeData,
  type GameRetargetNodeData,
  type GameRigCheckNodeData,
  type GameTextToMotionNodeData,
  type GameTextureNodeData,
  type GameToModelNodeData,
  type GameVideoToMotionNodeData,
  type GameMeshyAnimationNodeData,
  type GameMeshyImageNodeData,
  type GameMeshyRigNodeData,
  type GameMeshyTo3dNodeData,
  type GameBlenderCleanupNodeData,
  type GameWheelSpinNodeData,
  type GameStaffWalkNodeData,
  type GameActionMergeNodeData,
  type GameClipEditNodeData,
  type GameExportNodeData,
} from './labTypes';
import { GameImageNode } from './nodes/GameImageNode';
import { GameModelPartNode } from './nodes/GameModelPartNode';
import { GameDecomposeNode } from './nodes/GameDecomposeNode';
import { GameToModelNode } from './nodes/GameToModelNode';
import { GameMeshOpNode } from './nodes/GameMeshOpNode';
import { GameTextureNode } from './nodes/GameTextureNode';
import { GameText2ImageNode, GameImageRefNode } from './nodes/GameImageGenNode';
import { GameAutoRigNode, GameRetargetNode, GameRigCheckNode } from './nodes/GameAnimationNodes';
import { GameTextToMotionNode, GameVideoToMotionNode } from './nodes/GameMotionNodes';
import {
  GameMeshyAnimationNode,
  GameMeshyImageNode,
  GameMeshyRigNode,
  GameMeshyTo3dNode,
} from './nodes/GameMeshyNodes';
import { GameVideoNode } from './nodes/GameVideoNode';
import { LightingToggle } from './nodes/LightingToggle';
import { GameActionMergeNode, GameBlenderCleanupNode, GameStaffWalkNode, GameWheelSpinNode } from './nodes/GameRefineNodes';
import { GameClipEditNode, GameExportNode } from './nodes/GameToolNodes';
import './gameLab.css';

const nodeTypes: NodeTypes = {
  image: GameImageNode,
  model_part: GameModelPartNode,
  // "model"（2D 转 3D/网格补全/拓扑重构的单体产出）复用同一个组件——见
  // GameModelPartNode.tsx 顶部注释，这几种产出数据形状、交互完全一致。
  model: GameModelPartNode,
  decompose: GameDecomposeNode,
  to_model: GameToModelNode,
  // 网格补全/拓扑重构也共用同一个组件——见 GameMeshOpNode.tsx 顶部注释。
  mesh_complete: GameMeshOpNode,
  mesh_decimate: GameMeshOpNode,
  // 纹理贴图独立成一张卡片（多了提示词/质量两个选项），见 GameTextureNode.tsx。
  texture: GameTextureNode,
  // 动画三件套共用 GameAnimationNodes.tsx 里的三个组件。
  rig_check: GameRigCheckNode,
  auto_rig: GameAutoRigNode,
  retarget: GameRetargetNode,
  // Meshy 动作卡片（GameMotionNodes.tsx）与它们的视频输入节点。
  text_to_motion: GameTextToMotionNode,
  video_to_motion: GameVideoToMotionNode,
  video: GameVideoNode,
  // Meshy 卡片（GameMeshyNodes.tsx）：生图、图转3D、绑定、动作库。
  meshy_image: GameMeshyImageNode,
  meshy_to_3d: GameMeshyTo3dNode,
  meshy_rig: GameMeshyRigNode,
  meshy_animation: GameMeshyAnimationNode,
  // 模型精修卡片（GameRefineNodes.tsx）：模型清理、动作合并。
  blender_cleanup: GameBlenderCleanupNode,
  wheel_spin: GameWheelSpinNode,
  staff_walk: GameStaffWalkNode,
  action_merge: GameActionMergeNode,
  // 动作编辑与导出到游戏（GameToolNodes.tsx）。
  clip_edit: GameClipEditNode,
  game_export: GameExportNode,
  // 文生图/图生图共用同一个组件（GameImageGenNode.tsx），两者只差一个参考
  // 图端口和几句文案。
  text2image: GameText2ImageNode,
  image_ref: GameImageRefNode,
};

// 与导演模式同一个取舍（LabCanvas.tsx 的 LAB_CANVAS_SAVE_DEBOUNCE_MS）：
// 拖拽/连线会连续触发多次节点变化，等操作停下来一小段时间再落盘一次。
const LAB_CANVAS_SAVE_DEBOUNCE_MS = 800;
const DECOMPOSE_POLL_INTERVAL_MS = 5000;

// 工具栏"图片"分组圆形按钮——镜像导演模式 LabCanvas.tsx 的 imageGroupIcon
// 同一个 SVG，保持两边视觉一致。
const imageGroupIcon = (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <rect x="3" y="4" width="18" height="16" rx="2.5" />
    <circle cx="9" cy="10" r="1.8" />
    <path d="m4 18 5.5-5.5a2 2 0 0 1 2.8 0L15 15.2M15.5 12.5l1-1a2 2 0 0 1 2.8 0L21 13.3" />
  </svg>
);

// 工具栏"模型"分组圆形按钮——网格补全/拓扑重构这两张处理卡片接的是已有
// 模型（不是图片），所以跟"图片处理"分开单放一个按钮，不是塞进同一个
// 侧边菜单里；图标画个立方体，跟图片组的图片框区分开。
const modelGroupIcon = (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <path d="M12 3 4 7.5v9L12 21l8-4.5v-9L12 3Z" />
    <path d="M4 7.5 12 12m0 0 8-4.5M12 12v9" />
  </svg>
);

// 工具栏"动画"分组圆形按钮——骨骼检查/自动绑定/动画重定向都接模型，但
// 属于"让模型动起来"的另一类操作，单独一颗按钮、单独一个菜单；图标画一个
// 带关节的小人，跟模型的立方体区分开。
const animationGroupIcon = (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinecap="round" strokeLinejoin="round">
    <circle cx="12" cy="5" r="2.2" />
    <path d="M12 7.2v6.3M12 9.5 8 12m4-2.5 4 2.5M12 13.5 9 19m3-5.5 3 5.5" />
  </svg>
);

type ToolrailMenu = 'image' | 'model' | 'animation' | null;
type ImageProcessKind = 'text2image' | 'imageRef' | 'decompose' | 'toModel' | 'meshyImage' | 'meshyTo3d';
// 顺序即侧边菜单顺序：先放两个"生成图片"的卡片（与导演模式同一分组、同一
// 先后），再接原来的 2D 转 3D / 分解图，最后是只用 Meshy 的生图、图转3D。
const IMAGE_PROCESS_KINDS: ImageProcessKind[] = ['text2image', 'imageRef', 'toModel', 'decompose', 'meshyImage', 'meshyTo3d'];
type ModelProcessKind = 'meshComplete' | 'meshDecimate' | 'texture' | 'blenderCleanup' | 'wheelSpin' | 'exportGame';
const MODEL_PROCESS_KINDS: ModelProcessKind[] = ['meshComplete', 'meshDecimate', 'texture', 'blenderCleanup', 'wheelSpin', 'exportGame'];
type AnimationProcessKind =
  | 'rigCheck'
  | 'autoRig'
  | 'retarget'
  | 'textToMotion'
  | 'videoToMotion'
  | 'meshyRig'
  | 'meshyAnimation'
  | 'staffWalk'
  | 'actionMerge'
  | 'clipEdit';
const ANIMATION_PROCESS_KINDS: AnimationProcessKind[] = [
  'rigCheck',
  'autoRig',
  'retarget',
  'meshyRig',
  'meshyAnimation',
  'textToMotion',
  'videoToMotion',
  'staffWalk',
  'actionMerge',
  'clipEdit',
];

/** Every card polled through game.assets.meshy_check_status. */
const MESHY_NODE_TYPES = new Set([
  'text_to_motion',
  'video_to_motion',
  'meshy_image',
  'meshy_to_3d',
  'meshy_rig',
  'meshy_animation',
]);

/** Refining cards, polled through game.assets.refine_check_status. */
const REFINE_NODE_TYPES = new Set(['blender_cleanup', 'wheel_spin', 'staff_walk', 'action_merge', 'clip_edit']);

function nextNodeId(prefix: string): string {
  return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

interface GameLabCanvasProps {
  project: GameProject;
  onProjectUpdate: (next: GameProject) => void;
  /** 悬浮在画布上的助手面板。必须渲染在 GameLabActionsProvider 内部，
   *  面板才能调用 buildFlow 这类画布动作。 */
  children?: ReactNode;
}

function GameLabCanvasInner({ project, onProjectUpdate, children }: GameLabCanvasProps) {
  const { t } = useTranslation();
  const initial = useRef({ nodes: (project.lab_nodes as Node[]) ?? [], edges: (project.lab_edges as Edge[]) ?? [] })
    .current;
  const [nodes, setNodes, onNodesChange] = useNodesState<Node>(initial.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>(initial.edges);
  const [openMenu, setOpenMenu] = useState<ToolrailMenu>(null);
  const { screenToFlowPosition, fitView } = useReactFlow();
  const wrapperRef = useRef<HTMLDivElement>(null);
  const projectIdRef = useRef(project.project_id);
  projectIdRef.current = project.project_id;
  const pollTimers = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());
  // 与导演模式同一个取舍（LabCanvas.tsx 的 nextSpawnOffset），但步长按本模块
  // 卡片的实际尺寸放大：分解卡产出结果后会纵向长到 ~250px 高（标题+连线提示
  // +提示词框+粒度选择+按钮+结果文案一次性全展开，不像导演模式那样把结果
  // 拆成另外的小节点），卡片本身宽 220px（gameLab.css 的
  // .game-lab-node--decompose/--to-model）。横向错开一张卡的宽度+间距，
  // 纵向错开一点，避免后加的卡片被前一张放大后的卡片完全盖住。
  const spawnOffset = useRef(0);
  const nextSpawnOffset = useCallback(() => {
    const step = spawnOffset.current % 6;
    spawnOffset.current += 1;
    return { dx: step * 260, dy: step * 40 };
  }, []);

  useEffect(
    () => () => {
      pollTimers.current.forEach((timer) => clearTimeout(timer));
      pollTimers.current.clear();
    },
    []
  );

  // 防抖落盘——与导演模式同一套取舍，见上面常量注释。
  useEffect(() => {
    const timer = setTimeout(() => {
      void gameApi.labCanvasSave(projectIdRef.current, nodes, edges).catch(() => {});
    }, LAB_CANVAS_SAVE_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [nodes, edges]);

  const onConnect = useCallback(
    (connection: Connection) => {
      setEdges((eds) => {
        // 图生图的参考图端口允许多条连线（generate_visual 的
        // reference_image_paths 是列表）；其余卡片同一个目标端口只保留
        // 最新一条，与导演模式 onConnect 里的例外一致。
        const targetNode = nodes.find((n) => n.id === connection.target);
        // 动作合并同样接多个模型（第一个提供网格，其余提供动作）。
        if (targetNode?.type === 'image_ref' || targetNode?.type === 'meshy_image' || targetNode?.type === 'action_merge') {
          return addEdge({ ...connection, animated: false }, eds);
        }
        const filtered = eds.filter(
          (e) => !(e.target === connection.target && e.targetHandle === connection.targetHandle)
        );
        return addEdge({ ...connection, animated: false }, filtered);
      });
    },
    [nodes, setEdges]
  );

  const deleteNode = useCallback(
    (nodeId: string) => {
      setNodes((nds) => nds.filter((n) => n.id !== nodeId));
      setEdges((eds) => eds.filter((e) => e.source !== nodeId && e.target !== nodeId));
    },
    [setNodes, setEdges]
  );

  const renameNode = useCallback(
    (nodeId: string, name: string) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, name } } : n)));
    },
    [setNodes]
  );

  const patchDecomposeNode = useCallback(
    (nodeId: string, patch: Partial<GameDecomposeNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const patchToModelNode = useCallback(
    (nodeId: string, patch: Partial<GameToModelNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const patchMeshOpNode = useCallback(
    (nodeId: string, patch: Partial<GameMeshOpNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const patchImageGenNode = useCallback(
    (nodeId: string, patch: Partial<GameImageGenNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const patchTextureNode = useCallback(
    (nodeId: string, patch: Partial<GameTextureNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const patchRigCheckNode = useCallback(
    (nodeId: string, patch: Partial<GameRigCheckNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const patchAutoRigNode = useCallback(
    (nodeId: string, patch: Partial<GameAutoRigNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const patchRetargetNode = useCallback(
    (nodeId: string, patch: Partial<GameRetargetNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const patchTextToMotionNode = useCallback(
    (nodeId: string, patch: Partial<GameTextToMotionNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const patchVideoToMotionNode = useCallback(
    (nodeId: string, patch: Partial<GameVideoToMotionNodeData>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  // 分解成功后，把产出的部件直接摆到画布上——以分解卡片为锚点，向下方铺开
  // 一个宽而矮的网格（而不是往右，右边是工具栏加卡片时新卡片的落点，见
  // nextSpawnOffset），并用边把每个部件连回分解卡片的 "parts" 输出口
  // （镜像用户给的参考图：产出的部件是接在处理卡片上的、而不是只出现在
  // 素材库里）。
  // 分解/2D 转 3D 成功后，把产出的模型直接摆到画布上——以来源处理卡片为
  // 锚点，向下方铺开一个宽而矮的网格（而不是往右，右边是工具栏加卡片时
  // 新卡片的落点，见 nextSpawnOffset），并用边把每个产出连回来源卡片的
  // 输出口（镜像用户给的参考图：产出是接在处理卡片上的、而不是只出现在
  // 素材库里）。分解产出 N 个部件、2D 转 3D 产出 1 个模型，共用这一套
  // 布局/连线逻辑，只是 assets 数组长度不同。
  const spawnModelResultNodes = useCallback(
    (sourceNodeId: string, sourceHandle: string, nodeType: 'model_part' | 'model', assets: GameAsset[]) => {
      if (assets.length === 0) return;
      const COLS = 4;
      const GAP_X = 200;
      const GAP_Y = 170;
      setNodes((nds) => {
        const sourceNode = nds.find((n) => n.id === sourceNodeId);
        const baseX = sourceNode?.position.x ?? 0;
        const baseY = (sourceNode?.position.y ?? 0) + 320;
        const newNodes: Node[] = assets.map((asset, i) => ({
          id: nextNodeId(nodeType),
          type: nodeType,
          position: {
            x: baseX + (i % COLS) * GAP_X,
            y: baseY + Math.floor(i / COLS) * GAP_Y,
          },
          data: {
            assetId: asset.asset_id,
            filePath: asset.file_path ?? '',
            name: asset.name,
            status: asset.status,
            // 自动绑定的产出在节点上叠骨骼（见 GameModelPartNode）。
            source: typeof asset.params?.source === 'string' ? asset.params.source : undefined,
            ...modelRigFlags(asset.params),
          } satisfies GameModelPartNodeData,
        }));
        setEdges((eds) =>
          eds.concat(
            newNodes.map((n) => ({
              id: `e_${sourceNodeId}_${n.id}`,
              source: sourceNodeId,
              sourceHandle,
              target: n.id,
              targetHandle: 'in',
            }))
          )
        );
        return nds.concat(newNodes);
      });
    },
    [setNodes, setEdges]
  );

  // 文生图/图生图成功后的产出是一张图片素材：摆在卡片正下方（与分解/2D
  // 转 3D 的产出同一套摆设方式），并用边把图片连回卡片的 `image` 输出口。
  // 图片节点本身还能当分解/2D 转 3D/图生图的输入，整条链路因此可以一路
  // 从"生成一张图"接到"转成 3D"。
  const spawnImageResultNode = useCallback(
    (sourceNodeId: string, asset: GameAsset) => {
      const sourceNode = nodes.find((n) => n.id === sourceNodeId);
      const newNode: Node = {
        id: nextNodeId('image'),
        type: 'image',
        position: {
          x: sourceNode?.position.x ?? 0,
          y: (sourceNode?.position.y ?? 0) + 320,
        },
        data: {
          assetId: asset.asset_id,
          filePath: asset.file_path ?? '',
          name: asset.name,
        },
      };
      setNodes((nds) => nds.concat(newNode));
      setEdges((eds) =>
        eds.concat({
          id: `e_${sourceNodeId}_${newNode.id}`,
          source: sourceNodeId,
          sourceHandle: 'image',
          target: newNode.id,
          targetHandle: 'in',
        })
      );
    },
    [nodes, setNodes, setEdges]
  );

  // 文生图/图生图提交：后端一次同步调用（generate_visual 自己等到出图），
  // 没有分解/2D 转 3D 那套 pending 轮询。图生图把连进来的图片素材 id 一起
  // 带上，由后端解析成 reference_image_paths。
  const submitImageGen = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const data = node.data as GameImageGenNodeData;
      const prompt = data.prompt.trim();
      if (!prompt) return;
      const isImageRef = node.type === 'image_ref';
      const referenceAssetIds = isImageRef
        ? edges
            .filter((e) => e.target === nodeId && e.targetHandle === 'image')
            .map((e) => nodes.find((n) => n.id === e.source))
            .map((source) => (source?.data as { assetId?: string } | undefined)?.assetId)
            .filter((v): v is string => Boolean(v))
        : [];
      if (isImageRef && referenceAssetIds.length === 0) return;

      patchImageGenNode(nodeId, { status: 'submitting', error: undefined });
      void gameApi
        .generateLabImage(projectIdRef.current, {
          prompt,
          assetType: data.assetType,
          source: isImageRef ? 'image_ref' : 'text2image',
          referenceAssetIds: isImageRef ? referenceAssetIds : undefined,
          name: prompt.slice(0, 24),
        })
        .then((result) => {
          onProjectUpdate(result.project);
          if (result.asset.status === 'ready') {
            patchImageGenNode(nodeId, { status: 'success', resultAssetId: result.asset.asset_id });
            spawnImageResultNode(nodeId, result.asset);
          } else {
            patchImageGenNode(nodeId, {
              status: 'failed',
              error: result.error || result.asset.status,
            });
          }
        })
        .catch((err) => {
          patchImageGenNode(nodeId, {
            status: 'failed',
            error: err instanceof Error ? err.message : String(err),
          });
        });
    },
    [nodes, edges, onProjectUpdate, patchImageGenNode, spawnImageResultNode]
  );

  const pollDecompose = useCallback(
    (nodeId: string, placeholderAssetId: string, jobId: string, decomposeBatchId: string) => {
      const tick = async () => {
        try {
          const result = await gameApi.checkDecomposeStatus(
            projectIdRef.current,
            placeholderAssetId,
            jobId,
            decomposeBatchId
          );
          onProjectUpdate(result.project);
          if (result.status === 'pending') {
            pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
            return;
          }
          pollTimers.current.delete(nodeId);
          if (result.status === 'success') {
            const parts = result.assets ?? [];
            patchDecomposeNode(nodeId, { status: 'success', resultCount: parts.length });
            spawnModelResultNodes(nodeId, 'parts', 'model_part', parts);
          } else {
            patchDecomposeNode(nodeId, { status: 'failed', error: result.error });
          }
        } catch (err) {
          pollTimers.current.delete(nodeId);
          patchDecomposeNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) });
        }
      };
      pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
    },
    [onProjectUpdate, patchDecomposeNode, spawnModelResultNodes]
  );

  const submitDecompose = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const connection = edges.find((e) => e.target === nodeId && e.targetHandle === 'image');
      const sourceNode = connection ? nodes.find((n) => n.id === connection.source) : null;
      const assetId = (sourceNode?.data as { assetId?: string } | undefined)?.assetId;
      if (!assetId) return;
      const data = node.data as GameDecomposeNodeData;
      patchDecomposeNode(nodeId, { status: 'submitting', error: undefined });
      void gameApi
        .decomposeAsset(projectIdRef.current, assetId, data.hint, data.granularity)
        .then((result) => {
          onProjectUpdate(result.project);
          patchDecomposeNode(nodeId, {
            status: 'pending',
            placeholderAssetId: result.placeholder_asset_id,
            jobId: result.job_id,
            decomposeBatchId: result.decompose_batch_id,
          });
          pollDecompose(nodeId, result.placeholder_asset_id, result.job_id, result.decompose_batch_id);
        })
        .catch((err) => {
          patchDecomposeNode(nodeId, {
            status: 'failed',
            error: err instanceof Error ? err.message : String(err),
          });
        });
    },
    [nodes, edges, onProjectUpdate, patchDecomposeNode, pollDecompose]
  );

  const pollToModel = useCallback(
    (nodeId: string, placeholderAssetId: string, jobId: string) => {
      const tick = async () => {
        try {
          const result = await gameApi.checkToModelStatus(projectIdRef.current, placeholderAssetId, jobId);
          onProjectUpdate(result.project);
          if (result.status === 'pending') {
            pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
            return;
          }
          pollTimers.current.delete(nodeId);
          if (result.status === 'success') {
            patchToModelNode(nodeId, { status: 'success', resultAssetId: result.asset?.asset_id });
            if (result.asset) spawnModelResultNodes(nodeId, 'model', 'model', [result.asset]);
          } else {
            patchToModelNode(nodeId, { status: 'failed', error: result.error });
          }
        } catch (err) {
          pollTimers.current.delete(nodeId);
          patchToModelNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) });
        }
      };
      pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
    },
    [onProjectUpdate, patchToModelNode, spawnModelResultNodes]
  );

  const submitToModel = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const connection = edges.find((e) => e.target === nodeId && e.targetHandle === 'image');
      const sourceNode = connection ? nodes.find((n) => n.id === connection.source) : null;
      const assetId = (sourceNode?.data as { assetId?: string } | undefined)?.assetId;
      if (!assetId) return;
      const faceLimit = (node.data as GameToModelNodeData).faceLimit;
      patchToModelNode(nodeId, { status: 'submitting', error: undefined });
      void gameApi
        .toModel(projectIdRef.current, assetId, faceLimit)
        .then((result) => {
          onProjectUpdate(result.project);
          patchToModelNode(nodeId, {
            status: 'pending',
            placeholderAssetId: result.placeholder_asset_id,
            jobId: result.job_id,
          });
          pollToModel(nodeId, result.placeholder_asset_id, result.job_id);
        })
        .catch((err) => {
          patchToModelNode(nodeId, {
            status: 'failed',
            error: err instanceof Error ? err.message : String(err),
          });
        });
    },
    [nodes, edges, onProjectUpdate, patchToModelNode, pollToModel]
  );

  // 网格补全/拓扑重构的连线源是一个 model/model_part 节点（不是 image），
  // 对应处理卡片的目标端口 id 是 "model"（见 GameMeshOpNode.tsx），其余跟
  // submitToModel/pollToModel 完全同构——两段式状态机全在后端，前端只管
  // 一轮轮 poll 同一个 RPC（见 game_item_mesh_ops.py 模块注释）。
  const pollMeshComplete = useCallback(
    (nodeId: string, placeholderAssetId: string, jobId: string) => {
      const tick = async () => {
        try {
          const result = await gameApi.checkMeshCompleteStatus(projectIdRef.current, placeholderAssetId, jobId);
          onProjectUpdate(result.project);
          if (result.status === 'pending') {
            pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
            return;
          }
          pollTimers.current.delete(nodeId);
          if (result.status === 'success') {
            patchMeshOpNode(nodeId, { status: 'success', resultAssetId: result.asset?.asset_id });
            if (result.asset) spawnModelResultNodes(nodeId, 'result', 'model', [result.asset]);
          } else {
            patchMeshOpNode(nodeId, { status: 'failed', error: result.error });
          }
        } catch (err) {
          pollTimers.current.delete(nodeId);
          patchMeshOpNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) });
        }
      };
      pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
    },
    [onProjectUpdate, patchMeshOpNode, spawnModelResultNodes]
  );

  const submitMeshComplete = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const connection = edges.find((e) => e.target === nodeId && e.targetHandle === 'model');
      const sourceNode = connection ? nodes.find((n) => n.id === connection.source) : null;
      const assetId = (sourceNode?.data as { assetId?: string } | undefined)?.assetId;
      if (!assetId) return;
      patchMeshOpNode(nodeId, { status: 'submitting', error: undefined });
      void gameApi
        .meshComplete(projectIdRef.current, assetId)
        .then((result) => {
          onProjectUpdate(result.project);
          patchMeshOpNode(nodeId, {
            status: 'pending',
            placeholderAssetId: result.placeholder_asset_id,
            jobId: result.job_id,
          });
          pollMeshComplete(nodeId, result.placeholder_asset_id, result.job_id);
        })
        .catch((err) => {
          patchMeshOpNode(nodeId, {
            status: 'failed',
            error: err instanceof Error ? err.message : String(err),
          });
        });
    },
    [nodes, edges, onProjectUpdate, patchMeshOpNode, pollMeshComplete]
  );

  const pollMeshDecimate = useCallback(
    (nodeId: string, placeholderAssetId: string, jobId: string) => {
      const tick = async () => {
        try {
          const result = await gameApi.checkMeshDecimateStatus(projectIdRef.current, placeholderAssetId, jobId);
          onProjectUpdate(result.project);
          if (result.status === 'pending') {
            pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
            return;
          }
          pollTimers.current.delete(nodeId);
          if (result.status === 'success') {
            patchMeshOpNode(nodeId, { status: 'success', resultAssetId: result.asset?.asset_id });
            if (result.asset) spawnModelResultNodes(nodeId, 'result', 'model', [result.asset]);
          } else {
            patchMeshOpNode(nodeId, { status: 'failed', error: result.error });
          }
        } catch (err) {
          pollTimers.current.delete(nodeId);
          patchMeshOpNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) });
        }
      };
      pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
    },
    [onProjectUpdate, patchMeshOpNode, spawnModelResultNodes]
  );

  const submitMeshDecimate = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const connection = edges.find((e) => e.target === nodeId && e.targetHandle === 'model');
      const sourceNode = connection ? nodes.find((n) => n.id === connection.source) : null;
      const assetId = (sourceNode?.data as { assetId?: string } | undefined)?.assetId;
      if (!assetId) return;
      patchMeshOpNode(nodeId, { status: 'submitting', error: undefined });
      void gameApi
        .meshDecimate(projectIdRef.current, assetId, (node.data as GameMeshOpNodeData).faceLimit)
        .then((result) => {
          onProjectUpdate(result.project);
          patchMeshOpNode(nodeId, {
            status: 'pending',
            placeholderAssetId: result.placeholder_asset_id,
            jobId: result.job_id,
          });
          pollMeshDecimate(nodeId, result.placeholder_asset_id, result.job_id);
        })
        .catch((err) => {
          patchMeshOpNode(nodeId, {
            status: 'failed',
            error: err instanceof Error ? err.message : String(err),
          });
        });
    },
    [nodes, edges, onProjectUpdate, patchMeshOpNode, pollMeshDecimate]
  );

  // 纹理贴图与拓扑重构同构：接一个 model/model_part 节点，提交一次
  // Tripo3D models/texture 任务，轮询到成功产出一个新模型。
  const pollTexture = useCallback(
    (nodeId: string, placeholderAssetId: string, jobId: string) => {
      const tick = async () => {
        try {
          const result = await gameApi.checkTextureStatus(projectIdRef.current, placeholderAssetId, jobId);
          onProjectUpdate(result.project);
          if (result.status === 'pending') {
            pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
            return;
          }
          pollTimers.current.delete(nodeId);
          if (result.status === 'success') {
            patchTextureNode(nodeId, { status: 'success', resultAssetId: result.asset?.asset_id });
            if (result.asset) spawnModelResultNodes(nodeId, 'result', 'model', [result.asset]);
          } else {
            patchTextureNode(nodeId, { status: 'failed', error: result.error });
          }
        } catch (err) {
          pollTimers.current.delete(nodeId);
          patchTextureNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) });
        }
      };
      pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
    },
    [onProjectUpdate, patchTextureNode, spawnModelResultNodes]
  );

  const submitTexture = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const connection = edges.find((e) => e.target === nodeId && e.targetHandle === 'model');
      const sourceNode = connection ? nodes.find((n) => n.id === connection.source) : null;
      const assetId = (sourceNode?.data as { assetId?: string } | undefined)?.assetId;
      if (!assetId) return;
      const data = node.data as GameTextureNodeData;
      patchTextureNode(nodeId, { status: 'submitting', error: undefined });
      void gameApi
        .texture(projectIdRef.current, assetId, data.prompt.trim() || undefined, data.quality)
        .then((result) => {
          onProjectUpdate(result.project);
          patchTextureNode(nodeId, {
            status: 'pending',
            placeholderAssetId: result.placeholder_asset_id,
            jobId: result.job_id,
          });
          pollTexture(nodeId, result.placeholder_asset_id, result.job_id);
        })
        .catch((err) => {
          patchTextureNode(nodeId, {
            status: 'failed',
            error: err instanceof Error ? err.message : String(err),
          });
        });
    },
    [nodes, edges, onProjectUpdate, patchTextureNode, pollTexture]
  );

  // 骨骼检查：无产出素材，只有 job_id + 结果，所以状态机比其它卡片少一段。
  const pollRigCheck = useCallback(
    (nodeId: string, jobId: string) => {
      const tick = async () => {
        try {
          const result = await gameApi.checkRigCheckStatus(projectIdRef.current, jobId);
          if (result.status === 'pending') {
            pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
            return;
          }
          pollTimers.current.delete(nodeId);
          if (result.status === 'success') {
            patchRigCheckNode(nodeId, {
              status: 'success',
              riggable: result.riggable,
              rigType: result.rig_type,
            });
          } else {
            patchRigCheckNode(nodeId, { status: 'failed', error: result.error });
          }
        } catch (err) {
          pollTimers.current.delete(nodeId);
          patchRigCheckNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) });
        }
      };
      pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
    },
    [patchRigCheckNode]
  );

  const submitRigCheck = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const connection = edges.find((e) => e.target === nodeId && e.targetHandle === 'model');
      const sourceNode = connection ? nodes.find((n) => n.id === connection.source) : null;
      const assetId = (sourceNode?.data as { assetId?: string } | undefined)?.assetId;
      if (!assetId) return;
      patchRigCheckNode(nodeId, { status: 'submitting', error: undefined, riggable: undefined, rigType: undefined });
      void gameApi
        .rigCheck(projectIdRef.current, assetId)
        .then((result) => {
          patchRigCheckNode(nodeId, { status: 'pending', jobId: result.job_id });
          pollRigCheck(nodeId, result.job_id);
        })
        .catch((err) => {
          patchRigCheckNode(nodeId, {
            status: 'failed',
            error: err instanceof Error ? err.message : String(err),
          });
        });
    },
    [nodes, edges, patchRigCheckNode, pollRigCheck]
  );

  // 自动绑定：与网格处理同构（placeholder + 轮询 + 产出模型节点）。
  const pollAutoRig = useCallback(
    (nodeId: string, placeholderAssetId: string, jobId: string) => {
      const tick = async () => {
        try {
          const result = await gameApi.checkRigStatus(projectIdRef.current, placeholderAssetId, jobId);
          onProjectUpdate(result.project);
          if (result.status === 'pending') {
            pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
            return;
          }
          pollTimers.current.delete(nodeId);
          if (result.status === 'success') {
            patchAutoRigNode(nodeId, { status: 'success', resultAssetId: result.asset?.asset_id });
            if (result.asset) spawnModelResultNodes(nodeId, 'result', 'model', [result.asset]);
          } else {
            patchAutoRigNode(nodeId, { status: 'failed', error: result.error });
          }
        } catch (err) {
          pollTimers.current.delete(nodeId);
          patchAutoRigNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) });
        }
      };
      pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
    },
    [onProjectUpdate, patchAutoRigNode, spawnModelResultNodes]
  );

  const submitAutoRig = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const connection = edges.find((e) => e.target === nodeId && e.targetHandle === 'model');
      const sourceNode = connection ? nodes.find((n) => n.id === connection.source) : null;
      const assetId = (sourceNode?.data as { assetId?: string } | undefined)?.assetId;
      if (!assetId) return;
      const data = node.data as GameAutoRigNodeData;
      patchAutoRigNode(nodeId, { status: 'submitting', error: undefined });
      void gameApi
        .rig(projectIdRef.current, assetId, data.rigType, data.spec)
        .then((result) => {
          onProjectUpdate(result.project);
          patchAutoRigNode(nodeId, {
            status: 'pending',
            placeholderAssetId: result.placeholder_asset_id,
            jobId: result.job_id,
          });
          pollAutoRig(nodeId, result.placeholder_asset_id, result.job_id);
        })
        .catch((err) => {
          patchAutoRigNode(nodeId, {
            status: 'failed',
            error: err instanceof Error ? err.message : String(err),
          });
        });
    },
    [nodes, edges, onProjectUpdate, patchAutoRigNode, pollAutoRig]
  );

  // 动画重定向：同样"接模型 -> 提交 -> 轮询 -> 产出模型"，只是后端要求输入
  // 素材带绑定任务 id（没有时后端直接给出可读错误，卡片按失败显示）。
  const pollRetarget = useCallback(
    (nodeId: string, placeholderAssetId: string, jobId: string) => {
      const tick = async () => {
        try {
          const result = await gameApi.checkRetargetStatus(projectIdRef.current, placeholderAssetId, jobId);
          onProjectUpdate(result.project);
          if (result.status === 'pending') {
            pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
            return;
          }
          pollTimers.current.delete(nodeId);
          if (result.status === 'success') {
            patchRetargetNode(nodeId, { status: 'success', resultAssetId: result.asset?.asset_id });
            if (result.asset) spawnModelResultNodes(nodeId, 'result', 'model', [result.asset]);
          } else {
            patchRetargetNode(nodeId, { status: 'failed', error: result.error });
          }
        } catch (err) {
          pollTimers.current.delete(nodeId);
          patchRetargetNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) });
        }
      };
      pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
    },
    [onProjectUpdate, patchRetargetNode, spawnModelResultNodes]
  );

  const submitRetarget = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const connection = edges.find((e) => e.target === nodeId && e.targetHandle === 'model');
      const sourceNode = connection ? nodes.find((n) => n.id === connection.source) : null;
      const assetId = (sourceNode?.data as { assetId?: string } | undefined)?.assetId;
      if (!assetId) return;
      const data = node.data as GameRetargetNodeData;
      patchRetargetNode(nodeId, { status: 'submitting', error: undefined });
      void gameApi
        .retarget(projectIdRef.current, assetId, data.animation, data.animateInPlace)
        .then((result) => {
          onProjectUpdate(result.project);
          patchRetargetNode(nodeId, {
            status: 'pending',
            placeholderAssetId: result.placeholder_asset_id,
            jobId: result.job_id,
          });
          pollRetarget(nodeId, result.placeholder_asset_id, result.job_id);
        })
        .catch((err) => {
          patchRetargetNode(nodeId, {
            status: 'failed',
            error: err instanceof Error ? err.message : String(err),
          });
        });
    },
    [nodes, edges, onProjectUpdate, patchRetargetNode, pollRetarget]
  );

  // Meshy 动作卡片共用一条轮询：后端 meshy_check_status 自己推进
  // "绑定 + 生成动作 -> 套用动作" 两段，前端只管一轮轮调同一个 RPC。
  const pollMotion = useCallback(
    (nodeId: string, placeholderAssetId: string, jobId: string, resultHandle = 'result', refine = false) => {
      const patch = (p: Partial<GameTextToMotionNodeData>) =>
        setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...p } } : n)));
      const tick = async () => {
        try {
          const result: { project: GameProject; status: string; error?: string; asset?: GameAsset } =
            refine
              ? await gameApi.checkRefineStatus(projectIdRef.current, placeholderAssetId, jobId)
              : await gameApi.checkMeshyStatus(projectIdRef.current, placeholderAssetId, jobId);
          onProjectUpdate(result.project);
          if (result.status === 'pending') {
            pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
            return;
          }
          pollTimers.current.delete(nodeId);
          if (result.status === 'success') {
            patch({ status: 'success', resultAssetId: result.asset?.asset_id });
            const asset = result.asset;
            if (asset && (asset.type === 'character' || asset.type === 'world')) spawnImageResultNode(nodeId, asset);
            else if (asset) spawnModelResultNodes(nodeId, resultHandle, 'model', [asset]);
          } else {
            patch({ status: 'failed', error: result.error });
          }
        } catch (err) {
          pollTimers.current.delete(nodeId);
          patch({ status: 'failed', error: err instanceof Error ? err.message : String(err) });
        }
      };
      pollTimers.current.set(nodeId, setTimeout(tick, DECOMPOSE_POLL_INTERVAL_MS));
    },
    [onProjectUpdate, setNodes, spawnImageResultNode, spawnModelResultNodes]
  );

  const connectedAssetId = useCallback(
    (nodeId: string, handle: string): string | undefined => {
      const connection = edges.find((e) => e.target === nodeId && e.targetHandle === handle);
      const sourceNode = connection ? nodes.find((n) => n.id === connection.source) : null;
      return (sourceNode?.data as { assetId?: string } | undefined)?.assetId;
    },
    [nodes, edges]
  );

  const startMotion = useCallback(
    (
      nodeId: string,
      request: Promise<{ project: GameProject; placeholder_asset_id: string; job_id: string }>,
      resultHandle = 'result',
      refine = false
    ) => {
      const patch = (p: Partial<GameTextToMotionNodeData>) =>
        setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...p } } : n)));
      patch({ status: 'submitting', error: undefined });
      void request
        .then((result) => {
          onProjectUpdate(result.project);
          patch({ status: 'pending', placeholderAssetId: result.placeholder_asset_id, jobId: result.job_id });
          pollMotion(nodeId, result.placeholder_asset_id, result.job_id, resultHandle, refine);
        })
        .catch((err) => patch({ status: 'failed', error: err instanceof Error ? err.message : String(err) }));
    },
    [onProjectUpdate, pollMotion, setNodes]
  );

  const submitTextToMotion = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const modelId = connectedAssetId(nodeId, 'model');
      if (!node || !modelId) return;
      const data = node.data as GameTextToMotionNodeData;
      startMotion(nodeId, gameApi.textToMotion(projectIdRef.current, modelId, data.prompt, data.duration, data.mode, data.clipName));
    },
    [nodes, connectedAssetId, startMotion]
  );

  const submitVideoToMotion = useCallback(
    (nodeId: string) => {
      const modelId = connectedAssetId(nodeId, 'model');
      const videoId = connectedAssetId(nodeId, 'video');
      if (!modelId || !videoId) return;
      const clipName = (nodes.find((n) => n.id === nodeId)?.data as GameVideoToMotionNodeData | undefined)?.clipName;
      startMotion(nodeId, gameApi.videoToMotion(projectIdRef.current, modelId, videoId, clipName));
    },
    [nodes, connectedAssetId, startMotion]
  );

  const patchMeshyNode = useCallback(
    (nodeId: string, patch: Record<string, unknown>) => {
      setNodes((nds) => nds.map((n) => (n.id === nodeId ? { ...n, data: { ...n.data, ...patch } } : n)));
    },
    [setNodes]
  );

  const submitMeshyImage = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      if (!node) return;
      const data = node.data as GameMeshyImageNodeData;
      const referenceAssetIds = edges
        .filter((e) => e.target === nodeId && e.targetHandle === 'image')
        .map((e) => (nodes.find((n) => n.id === e.source)?.data as { assetId?: string } | undefined)?.assetId)
        .filter((assetId): assetId is string => Boolean(assetId));
      startMotion(
        nodeId,
        gameApi.meshyImage(projectIdRef.current, {
          prompt: data.prompt,
          referenceAssetIds,
          aiModel: data.aiModel,
          aspectRatio: data.aspectRatio,
          poseMode: referenceAssetIds.length ? '' : data.poseMode,
          assetType: data.assetType,
        }),
        'image'
      );
    },
    [nodes, edges, startMotion]
  );

  const submitMeshyTo3d = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const imageId = connectedAssetId(nodeId, 'image');
      if (!node || !imageId) return;
      const data = node.data as GameMeshyTo3dNodeData;
      startMotion(
        nodeId,
        gameApi.meshyTo3d(projectIdRef.current, imageId, {
          poseMode: data.poseMode,
          polycount: data.polycount,
          texture: data.texture,
        }),
        'model'
      );
    },
    [nodes, connectedAssetId, startMotion]
  );

  const submitMeshyRig = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const modelId = connectedAssetId(nodeId, 'model');
      if (!node || !modelId) return;
      startMotion(nodeId, gameApi.meshyRig(projectIdRef.current, modelId, (node.data as GameMeshyRigNodeData).rigType));
    },
    [nodes, connectedAssetId, startMotion]
  );

  const submitMeshyAnimation = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const modelId = connectedAssetId(nodeId, 'model');
      if (!node || !modelId) return;
      const data = node.data as GameMeshyAnimationNodeData;
      startMotion(nodeId, gameApi.meshyAnimation(projectIdRef.current, modelId, data.actionIds, data.actionNames));
    },
    [nodes, connectedAssetId, startMotion]
  );

  const submitBlenderCleanup = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const modelId = connectedAssetId(nodeId, 'model');
      if (!node || !modelId) return;
      const data = node.data as GameBlenderCleanupNodeData;
      startMotion(
        nodeId,
        gameApi.blenderCleanup(projectIdRef.current, modelId, {
          height: data.height,
          rotateDeg: data.rotateDeg,
          ground: data.ground,
          center: data.center,
          repair: data.repair,
        }),
        'result',
        true
      );
    },
    [nodes, connectedAssetId, startMotion]
  );

  const submitWheelSpin = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const modelId = connectedAssetId(nodeId, 'model');
      if (!node || !modelId) return;
      const data = node.data as GameWheelSpinNodeData;
      startMotion(
        nodeId,
        gameApi.wheelSpin(projectIdRef.current, modelId, { capsules: data.capsules, period: data.period, level: data.level }),
        'result',
        true
      );
    },
    [nodes, connectedAssetId, startMotion]
  );

  const submitStaffWalk = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const modelId = connectedAssetId(nodeId, 'model');
      if (!node || !modelId) return;
      const data = node.data as GameStaffWalkNodeData;
      startMotion(
        nodeId,
        gameApi.staffWalk(projectIdRef.current, modelId, { hand: data.hand, seconds: data.seconds, stride: data.stride }),
        'result',
        true
      );
    },
    [nodes, connectedAssetId, startMotion]
  );

  const submitActionMerge = useCallback(
    (nodeId: string) => {
      // Edge order is connection order: the first model keeps its mesh.
      const assetIds = edges
        .filter((e) => e.target === nodeId && e.targetHandle === 'model')
        .map((e) => (nodes.find((n) => n.id === e.source)?.data as { assetId?: string } | undefined)?.assetId)
        .filter((assetId): assetId is string => Boolean(assetId));
      if (assetIds.length < 2) return;
      startMotion(nodeId, gameApi.actionMerge(projectIdRef.current, assetIds), 'result', true);
    },
    [nodes, edges, startMotion]
  );

  const loadClips = useCallback(
    (nodeId: string, assetId: string) => {
      void gameApi
        .assetClips(projectIdRef.current, assetId)
        .then((clips) =>
          patchMeshyNode(nodeId, {
            loadedFor: assetId,
            loadError: undefined,
            clips: clips.map((c, index) => ({ index, name: c.name, duration: c.duration, keep: true, inPlace: false })),
          })
        )
        .catch((err) => patchMeshyNode(nodeId, { loadedFor: assetId, clips: [], loadError: err instanceof Error ? err.message : String(err) }));
    },
    [patchMeshyNode]
  );

  const submitClipEdit = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const modelId = connectedAssetId(nodeId, 'model');
      if (!node || !modelId) return;
      const rows = (node.data as GameClipEditNodeData).clips.filter((r) => r.keep);
      if (rows.length === 0) return;
      startMotion(
        nodeId,
        gameApi.clipEdit(projectIdRef.current, modelId, rows.map((r) => ({ index: r.index, name: r.name, in_place: r.inPlace }))),
        'result',
        true
      );
    },
    [nodes, connectedAssetId, startMotion]
  );

  const exportSpec = (data: GameExportNodeData) => ({
    max_triangles: data.maxTriangles,
    max_mb: data.maxMb,
    skeleton: data.skeleton,
    required_clips: data.requiredClips,
  });

  const runExportCheck = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const modelId = connectedAssetId(nodeId, 'model');
      if (!node || !modelId) return;
      patchMeshyNode(nodeId, { status: 'checking', error: undefined });
      void gameApi
        .exportCheck(projectIdRef.current, modelId, exportSpec(node.data as GameExportNodeData))
        .then((report) => patchMeshyNode(nodeId, { status: 'idle', checks: report.checks, passed: report.passed, checkedFor: modelId }))
        .catch((err) => patchMeshyNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) }));
    },
    [nodes, connectedAssetId, patchMeshyNode]
  );

  const runExport = useCallback(
    (nodeId: string) => {
      const node = nodes.find((n) => n.id === nodeId);
      const modelId = connectedAssetId(nodeId, 'model');
      if (!node || !modelId) return;
      const data = node.data as GameExportNodeData;
      patchMeshyNode(nodeId, { status: 'exporting', error: undefined });
      void gameApi
        .exportModel(projectIdRef.current, modelId, exportSpec(data), {
          target_dir: data.targetDir.trim(),
          file_name: data.fileName.trim(),
          overwrite: data.overwrite,
        })
        .then((result) => {
          onProjectUpdate(result.project);
          patchMeshyNode(nodeId, {
            status: 'done',
            checks: result.checks,
            passed: result.passed,
            checkedFor: modelId,
            exportedPath: result.export.path,
            exportedAt: result.export.at,
          });
        })
        .catch((err) => patchMeshyNode(nodeId, { status: 'failed', error: err instanceof Error ? err.message : String(err) }));
    },
    [nodes, connectedAssetId, onProjectUpdate, patchMeshyNode]
  );

  /** Upload a local video for a video-to-motion card: register it as a video
   *  asset, put a video node left of the card and connect it. */
  const uploadMotionVideo = useCallback(
    (nodeId: string, file: File) => {
      if (file.size > MOTION_VIDEO_MAX_BYTES) {
        patchVideoToMotionNode(nodeId, { status: 'failed', error: t('gameWorkshop.lab.videoToMotion.tooLarge') });
        return;
      }
      patchVideoToMotionNode(nodeId, { uploading: true, error: undefined, status: 'idle' });
      void gameApi
        .uploadVideo(projectIdRef.current, file)
        .then(({ project: next, asset }) => {
          onProjectUpdate(next);
          const card = nodes.find((n) => n.id === nodeId);
          const videoNodeId = nextNodeId('video');
          const position = card ? { x: card.position.x - 260, y: card.position.y + 120 } : { x: 0, y: 0 };
          setNodes((nds) =>
            nds.concat({
              id: videoNodeId,
              type: 'video',
              position,
              data: { assetId: asset.asset_id, filePath: asset.file_path ?? '', name: asset.name },
            })
          );
          setEdges((eds) =>
            eds
              .filter((e) => !(e.target === nodeId && e.targetHandle === 'video'))
              .concat({
                id: `e_${videoNodeId}__${nodeId}`,
                source: videoNodeId,
                sourceHandle: 'video',
                target: nodeId,
                targetHandle: 'video',
              })
          );
          patchVideoToMotionNode(nodeId, { uploading: false });
        })
        .catch((err) => {
          patchVideoToMotionNode(nodeId, {
            uploading: false,
            status: 'failed',
            error: t('gameWorkshop.lab.videoToMotion.uploadFailed', {
              reason: err instanceof Error ? err.message : String(err),
            }),
          });
        });
    },
    [nodes, onProjectUpdate, patchVideoToMotionNode, setEdges, setNodes, t]
  );

  // 画布从持久化快照挂载时，任何还停在 "pending" 的处理卡片轮询循环早就
  // 随上一次页面会话一起没了——setTimeout 链是纯内存状态，刷新/重新打开
  // 项目不会恢复它，卡片就会永远显示"提交中…/xx中…"，即使后端那边任务
  // 其实已经跑完（成功或失败）。这里在挂载时扫一遍初始快照，把还带着
  // placeholderAssetId/jobId 的 "pending" 卡片重新接上轮询——check_status
  // 这几个 RPC 都是用 job_id 直接查 Tripo3D，占位素材在后端是否还在都无
  // 所谓（mesh_decimate_check_status 甚至不要求占位素材还存在），所以能
  // 安全地在任意时刻重新开始轮询。"submitting" 状态的卡片没法恢复——
  // submit 请求本身是否真的到达后端、后端是否已经建好占位素材，前端全都
  // 无从得知，与其让它永远卡在"提交中…"，不如直接判失败，用户可以重新
  // 点一次提交。
  useEffect(() => {
    initial.nodes.forEach((node) => {
      const data = node.data as
        | (GameDecomposeNodeData & { status?: string })
        | (GameToModelNodeData & { status?: string })
        | (GameMeshOpNodeData & { status?: string })
        | (GameImageGenNodeData & { status?: string })
        | (GameTextureNodeData & { status?: string })
        | (GameRigCheckNodeData & { status?: string })
        | (GameAutoRigNodeData & { status?: string })
        | (GameRetargetNodeData & { status?: string })
        | (GameTextToMotionNodeData & { status?: string })
        | undefined;
      if (!data || typeof data.status !== 'string') return;

      if (data.status === 'pending') {
        if (node.type === 'decompose') {
          const d = data as GameDecomposeNodeData;
          if (d.placeholderAssetId && d.jobId && d.decomposeBatchId) {
            pollDecompose(node.id, d.placeholderAssetId, d.jobId, d.decomposeBatchId);
          }
        } else if (node.type === 'to_model') {
          const d = data as GameToModelNodeData;
          if (d.placeholderAssetId && d.jobId) pollToModel(node.id, d.placeholderAssetId, d.jobId);
        } else if (node.type === 'mesh_complete') {
          const d = data as GameMeshOpNodeData;
          if (d.placeholderAssetId && d.jobId) pollMeshComplete(node.id, d.placeholderAssetId, d.jobId);
        } else if (node.type === 'mesh_decimate') {
          const d = data as GameMeshOpNodeData;
          if (d.placeholderAssetId && d.jobId) pollMeshDecimate(node.id, d.placeholderAssetId, d.jobId);
        } else if (node.type === 'texture') {
          const d = data as GameTextureNodeData;
          if (d.placeholderAssetId && d.jobId) pollTexture(node.id, d.placeholderAssetId, d.jobId);
        } else if (node.type === 'rig_check') {
          const d = data as GameRigCheckNodeData;
          if (d.jobId) pollRigCheck(node.id, d.jobId);
        } else if (node.type === 'auto_rig') {
          const d = data as GameAutoRigNodeData;
          if (d.placeholderAssetId && d.jobId) pollAutoRig(node.id, d.placeholderAssetId, d.jobId);
        } else if (node.type === 'retarget') {
          const d = data as GameRetargetNodeData;
          if (d.placeholderAssetId && d.jobId) pollRetarget(node.id, d.placeholderAssetId, d.jobId);
        } else if (MESHY_NODE_TYPES.has(node.type ?? '')) {
          const d = data as GameTextToMotionNodeData;
          const handle = node.type === 'meshy_image' ? 'image' : node.type === 'meshy_to_3d' ? 'model' : 'result';
          if (d.placeholderAssetId && d.jobId) pollMotion(node.id, d.placeholderAssetId, d.jobId, handle);
        } else if (REFINE_NODE_TYPES.has(node.type ?? '')) {
          const d = data as GameTextToMotionNodeData;
          if (d.placeholderAssetId && d.jobId) pollMotion(node.id, d.placeholderAssetId, d.jobId, 'result', true);
        }
      } else if (node.type === 'game_export' && ['checking', 'exporting'].includes(String(data.status))) {
        // The request did not survive the reload; let the user run it again.
        patchMeshyNode(node.id, { status: 'idle' });
      } else if (data.status === 'submitting') {
        const error = t('gameWorkshop.lab.resumeLostError');
        if (node.type === 'decompose') patchDecomposeNode(node.id, { status: 'failed', error });
        else if (node.type === 'to_model') patchToModelNode(node.id, { status: 'failed', error });
        else if (node.type === 'mesh_complete' || node.type === 'mesh_decimate') {
          patchMeshOpNode(node.id, { status: 'failed', error });
        } else if (node.type === 'texture') {
          patchTextureNode(node.id, { status: 'failed', error });
        } else if (node.type === 'rig_check') {
          patchRigCheckNode(node.id, { status: 'failed', error });
        } else if (node.type === 'auto_rig') {
          patchAutoRigNode(node.id, { status: 'failed', error });
        } else if (node.type === 'retarget') {
          patchRetargetNode(node.id, { status: 'failed', error });
        } else if (node.type === 'text_to_motion') {
          patchTextToMotionNode(node.id, { status: 'failed', error });
        } else if (node.type === 'video_to_motion') {
          patchVideoToMotionNode(node.id, { status: 'failed', error, uploading: false });
        } else if (MESHY_NODE_TYPES.has(node.type ?? '') || REFINE_NODE_TYPES.has(node.type ?? '')) {
          patchMeshyNode(node.id, { status: 'failed', error });
        } else if (node.type === 'text2image' || node.type === 'image_ref') {
          // 文生图/图生图是同步调用，刷新后同样不知道后端是否已经出图
          // （素材可能已经登记进项目，见上方 pending 的注释），按同一取舍
          // 判失败，用户重提一次即可。
          patchImageGenNode(node.id, { status: 'failed', error });
        }
      }
    });
    // 只在挂载时跑一次：initial.nodes 是挂载时的快照（见顶部 useRef），
    // 不应该随 nodes 状态变化反复"恢复"。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const onDragOver = useCallback((e: React.DragEvent) => {
    e.preventDefault();
    e.dataTransfer.dropEffect = 'copy';
  }, []);

  const onDrop = useCallback(
    (e: React.DragEvent) => {
      e.preventDefault();
      const raw = e.dataTransfer.getData(GAME_ASSET_DRAG_MIME);
      if (!raw) return;
      let payload: GameAssetDragPayload;
      try {
        payload = JSON.parse(raw);
      } catch {
        return;
      }
      const isVideo = payload.type === 'video';
      if (payload.type !== 'character' && payload.type !== 'world' && !isVideo) return;
      const position = screenToFlowPosition({ x: e.clientX, y: e.clientY });
      setNodes((nds) =>
        nds.concat({
          id: nextNodeId(isVideo ? 'video' : 'image'),
          type: isVideo ? 'video' : 'image',
          position,
          data: { assetId: payload.assetId, filePath: payload.filePath, name: payload.name },
        })
      );
    },
    [screenToFlowPosition, setNodes]
  );

  const addProcessNode = useCallback(
    (kind: ImageProcessKind | ModelProcessKind | AnimationProcessKind) => {
      const { dx, dy } = nextSpawnOffset();
      const center = wrapperRef.current
        ? screenToFlowPosition({
            x: wrapperRef.current.clientWidth / 2 + dx,
            y: wrapperRef.current.clientHeight / 2 + dy,
          })
        : { x: 300 + dx, y: 200 + dy };
      if (kind === 'decompose') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('decompose'),
            type: 'decompose',
            position: center,
            data: { hint: '', granularity: 'medium', status: 'idle' } satisfies GameDecomposeNodeData,
          })
        );
      } else if (kind === 'toModel') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('to_model'),
            type: 'to_model',
            position: center,
            data: { status: 'idle' } satisfies GameToModelNodeData,
          })
        );
      } else if (kind === 'text2image' || kind === 'imageRef') {
        const nodeType = kind === 'text2image' ? 'text2image' : 'image_ref';
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId(nodeType),
            type: nodeType,
            position: center,
            data: { prompt: '', assetType: 'character', status: 'idle' } satisfies GameImageGenNodeData,
          })
        );
      } else if (kind === 'texture') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('texture'),
            type: 'texture',
            position: center,
            data: { status: 'idle', prompt: '', quality: 'standard' } satisfies GameTextureNodeData,
          })
        );
      } else if (kind === 'rigCheck') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('rig_check'),
            type: 'rig_check',
            position: center,
            data: { status: 'idle' } satisfies GameRigCheckNodeData,
          })
        );
      } else if (kind === 'autoRig') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('auto_rig'),
            type: 'auto_rig',
            position: center,
            data: { status: 'idle', rigType: 'biped', spec: 'tripo' } satisfies GameAutoRigNodeData,
          })
        );
      } else if (kind === 'meshyImage') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('meshy_image'),
            type: 'meshy_image',
            position: center,
            data: {
              status: 'idle',
              prompt: '',
              aiModel: 'nano-banana-2',
              aspectRatio: '1:1',
              poseMode: '',
              assetType: 'character',
            } satisfies GameMeshyImageNodeData,
          })
        );
      } else if (kind === 'meshyTo3d') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('meshy_to_3d'),
            type: 'meshy_to_3d',
            position: center,
            data: { status: 'idle', poseMode: 'a-pose', polycount: 30_000, texture: true } satisfies GameMeshyTo3dNodeData,
          })
        );
      } else if (kind === 'meshyRig') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('meshy_rig'),
            type: 'meshy_rig',
            position: center,
            data: { status: 'idle', rigType: 'biped' } satisfies GameMeshyRigNodeData,
          })
        );
      } else if (kind === 'meshyAnimation') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('meshy_animation'),
            type: 'meshy_animation',
            position: center,
            data: { status: 'idle', actionIds: [], actionNames: [] } satisfies GameMeshyAnimationNodeData,
          })
        );
      } else if (kind === 'textToMotion') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('text_to_motion'),
            type: 'text_to_motion',
            position: center,
            data: { status: 'idle', prompt: '', duration: 4, mode: 'prime' } satisfies GameTextToMotionNodeData,
          })
        );
      } else if (kind === 'videoToMotion') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('video_to_motion'),
            type: 'video_to_motion',
            position: center,
            data: { status: 'idle' } satisfies GameVideoToMotionNodeData,
          })
        );
      } else if (kind === 'blenderCleanup') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('blender_cleanup'),
            type: 'blender_cleanup',
            position: center,
            data: { status: 'idle', height: 0, rotateDeg: 0, ground: true, center: true, repair: true } satisfies GameBlenderCleanupNodeData,
          })
        );
      } else if (kind === 'wheelSpin') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('wheel_spin'),
            type: 'wheel_spin',
            position: center,
            data: { status: 'idle', capsules: 0, period: 20, level: true } satisfies GameWheelSpinNodeData,
          })
        );
      } else if (kind === 'staffWalk') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('staff_walk'),
            type: 'staff_walk',
            position: center,
            data: { status: 'idle', hand: 'auto', seconds: 1.25, stride: 0.36 } satisfies GameStaffWalkNodeData,
          })
        );
      } else if (kind === 'clipEdit') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('clip_edit'),
            type: 'clip_edit',
            position: center,
            data: { status: 'idle', clips: [] } satisfies GameClipEditNodeData,
          })
        );
      } else if (kind === 'exportGame') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('game_export'),
            type: 'game_export',
            position: center,
            data: {
              status: 'idle',
              targetDir: '',
              fileName: '',
              maxTriangles: EXPORT_DEFAULT_TRIANGLES,
              maxMb: EXPORT_DEFAULT_MB,
              skeleton: 'mixamo',
              requiredClips: '',
              overwrite: false,
            } satisfies GameExportNodeData,
          })
        );
      } else if (kind === 'actionMerge') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('action_merge'),
            type: 'action_merge',
            position: center,
            data: { status: 'idle' } satisfies GameActionMergeNodeData,
          })
        );
      } else if (kind === 'retarget') {
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId('retarget'),
            type: 'retarget',
            position: center,
            data: { status: 'idle', animation: 'preset:idle', animateInPlace: false } satisfies GameRetargetNodeData,
          })
        );
      } else {
        // meshComplete / meshDecimate 共用 GameMeshOpNode 组件，只是 node
        // type 不同（见 nodeTypes 顶部的映射）。
        const nodeType = kind === 'meshComplete' ? 'mesh_complete' : 'mesh_decimate';
        setNodes((nds) =>
          nds.concat({
            id: nextNodeId(nodeType),
            type: nodeType,
            position: center,
            data: { status: 'idle' } satisfies GameMeshOpNodeData,
          })
        );
      }
      setOpenMenu(null);
    },
    [screenToFlowPosition, setNodes, nextSpawnOffset]
  );

  // 「生成实验室流程图」：从工程已有的产出素材反推整条链路，整张画布清空重画
  // （与导演模式 buildFlowFromChat 同一个取舍：不叠加、不做增量合并，重复点
  // 结果一致）。没有可画的东西时按 false 返回并把画布留原样，避免用户辛苦连的
  // 线被一次空操作抹掉。落盘交给下面那个 debounce 的自动保存。
  const buildFlow = useCallback(() => {
    const flow = buildLabFlow(project);
    if (flow.cardCount === 0) return false;
    setNodes(flow.nodes as Node[]);
    setEdges(flow.edges as Edge[]);
    // 重建出来的图比画布大得多（一列一层，横向铺开 7 列），不重新取景的话
    // 用户点完只看到左边一小块。等节点上屏后 fit 一次；助手卡片是浮在画布
    // 右侧的，展开时留出它的宽度，免得最右一列被盖住。
    requestAnimationFrame(() => {
      const panelOpen = Boolean(wrapperRef.current?.querySelector('.game-lab-chat'));
      void fitView({
        padding: { top: '32px', right: panelOpen ? '392px' : '32px', bottom: '32px', left: '32px' },
        duration: 260,
      });
    });
    return true;
  }, [fitView, project, setEdges, setNodes]);

  return (
    <GameLabActionsProvider
      value={{
        deleteNode,
        renameNode,
        patchDecomposeNode,
        submitDecompose,
        patchToModelNode,
        submitToModel,
        patchMeshOpNode,
        submitMeshComplete,
        submitMeshDecimate,
        patchImageGenNode,
        submitImageGen,
        patchTextureNode,
        submitTexture,
        patchRigCheckNode,
        submitRigCheck,
        patchAutoRigNode,
        submitAutoRig,
        patchRetargetNode,
        submitRetarget,
        patchTextToMotionNode,
        submitTextToMotion,
        patchVideoToMotionNode,
        submitVideoToMotion,
        uploadMotionVideo,
        patchMeshyNode,
        submitMeshyImage,
        submitMeshyTo3d,
        submitMeshyRig,
        submitMeshyAnimation,
        submitBlenderCleanup,
        submitWheelSpin,
        submitStaffWalk,
        submitActionMerge,
        loadClips,
        submitClipEdit,
        runExportCheck,
        runExport,
        buildFlow,
      }}
    >
      <div className="game-lab-canvas-wrap" ref={wrapperRef}>
        <ReactFlow
          nodes={nodes}
          edges={edges}
          onNodesChange={onNodesChange}
          onEdgesChange={onEdgesChange}
          onConnect={onConnect}
          nodeTypes={nodeTypes}
          onDrop={onDrop}
          onDragOver={onDragOver}
          fitView={false}
          defaultViewport={{ x: 80, y: 40, zoom: 0.85 }}
          /* 默认下限 0.5 会把「生成实验室流程图」重建出来的整条链路卡在
             只能看到一半（fitView 被下限截断）；这条链本身有 7 列，允许缩到
             0.3 才能一眼看全，再自己滚轮放大。 */
          minZoom={0.3}
        >
          <Background />
          <Controls />
        </ReactFlow>

        {/* 悬浮圆形工具栏——镜像导演模式 LabCanvas.tsx 的 lab-toolrail。
            "图片处理"点开侧边菜单选"文生图/图生图/2D转3D/分解图"；
            "模型处理"接一个 model/model_part 节点，点开侧边菜单选"网格
            补全"、"拓扑重构"或"贴图"——两组各自独立的按钮+菜单，往画布
            中心加一张对应的处理卡片。 */}
        <div className="game-lab-toolrail">
          <div className="game-lab-toolrail-item">
            <button
              type="button"
              className={`game-lab-toolrail-btn ${openMenu === 'image' ? 'game-lab-toolrail-btn--active' : ''}`}
              title={t('gameWorkshop.lab.imageGroup')}
              onClick={() => setOpenMenu((v) => (v === 'image' ? null : 'image'))}
              data-testid="game-workshop-lab-toolrail-button"
              data-variant="image"
            >
              {imageGroupIcon}
            </button>
            {openMenu === 'image' && (
              <div className="game-lab-add-menu game-lab-add-menu--side" data-testid="game-workshop-lab-add-menu">
                {IMAGE_PROCESS_KINDS.map((kind) => (
                  <button
                    type="button"
                    key={kind}
                    onClick={() => addProcessNode(kind)}
                    data-testid="game-workshop-lab-add-menu-item"
                    data-variant={kind}
                  >
                    {t(`gameWorkshop.lab.process.${kind}`)}
                  </button>
                ))}
              </div>
            )}
          </div>
          <div className="game-lab-toolrail-item">
            <button
              type="button"
              className={`game-lab-toolrail-btn ${openMenu === 'model' ? 'game-lab-toolrail-btn--active' : ''}`}
              title={t('gameWorkshop.lab.modelGroup')}
              onClick={() => setOpenMenu((v) => (v === 'model' ? null : 'model'))}
              data-testid="game-workshop-lab-toolrail-button"
              data-variant="model"
            >
              {modelGroupIcon}
            </button>
            {openMenu === 'model' && (
              <div className="game-lab-add-menu game-lab-add-menu--side" data-testid="game-workshop-lab-add-menu">
                {MODEL_PROCESS_KINDS.map((kind) => (
                  <button
                    type="button"
                    key={kind}
                    onClick={() => addProcessNode(kind)}
                    data-testid="game-workshop-lab-add-menu-item"
                    data-variant={kind}
                  >
                    {t(`gameWorkshop.lab.process.${kind}`)}
                  </button>
                ))}
              </div>
            )}
          </div>
          <div className="game-lab-toolrail-item">
            <button
              type="button"
              className={`game-lab-toolrail-btn ${openMenu === 'animation' ? 'game-lab-toolrail-btn--active' : ''}`}
              title={t('gameWorkshop.lab.animationGroup')}
              onClick={() => setOpenMenu((v) => (v === 'animation' ? null : 'animation'))}
              data-testid="game-workshop-lab-toolrail-button"
              data-variant="animation"
            >
              {animationGroupIcon}
            </button>
            {openMenu === 'animation' && (
              <div className="game-lab-add-menu game-lab-add-menu--side" data-testid="game-workshop-lab-add-menu">
                {ANIMATION_PROCESS_KINDS.map((kind) => (
                  <button
                    type="button"
                    key={kind}
                    onClick={() => addProcessNode(kind)}
                    data-testid="game-workshop-lab-add-menu-item"
                    data-variant={kind}
                  >
                    {t(`gameWorkshop.lab.process.${kind}`)}
                  </button>
                ))}
              </div>
            )}
          </div>
          <div className="game-lab-toolrail-item">
            {/* Model lighting for every 3D preview on the canvas (labLighting.ts). */}
            <LightingToggle className="game-lab-toolrail-btn game-lab-toolrail-btn--lighting" testId="game-workshop-lab-lighting-toggle" />
          </div>
        </div>

        {children}
      </div>
    </GameLabActionsProvider>
  );
}

export function GameLabCanvas(props: GameLabCanvasProps) {
  const [mountKey, setMountKey] = useState(props.project.project_id);
  useEffect(() => setMountKey(props.project.project_id), [props.project.project_id]);
  return (
    <ReactFlowProvider key={mountKey}>
      <GameLabCanvasInner {...props} />
    </ReactFlowProvider>
  );
}
