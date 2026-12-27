import '@google/model-viewer';
import { Handle, Position, type NodeProps } from '@xyflow/react';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useGameLabActions } from '../GameLabActionsContext';
import { modelViewerLighting, useLabLighting } from '../labLighting';
import type { GameModelPartNodeData } from '../labTypes';
import { rawFileUrl } from './gameRawFileUrl';
import { ModelViewerModal } from './ModelViewerModal';
import { SkeletonModelViewer } from './SkeletonModelViewer';

const trashIcon = (
  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
    <path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m3 0-.9 14a2 2 0 0 1-2 1.9H6.9a2 2 0 0 1-2-1.9L4 6" />
  </svg>
);

const downloadIcon = (
  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
    <path d="M12 3v12m0 0-4-4m4 4 4-4M4 19h16" />
  </svg>
);

/** 单个 3D 模型结果节点：缩略图直接用 <model-viewer> 渲染模型本身（见
 *  modelViewerJsx.d.ts 的类型声明），点击弹出可拖拽旋转查看的大图
 *  （ModelViewerModal）+ 下载/重命名/删除。同时服务两种产出——分解卡片
 *  产出的部件（type="model_part"）和 2D 转 3D 卡片产出的单体模型
 *  （type="model"）——两者数据形状、交互完全一致，只用 `type` 区分
 *  testid/类名，不拆成两个组件。末尾的 `out` 源端口让网格补全/拓扑重构这类
 *  "输入也是模型"的处理卡片能接到这个节点身上，见 GameMeshOpNode.tsx。 */
export function GameModelPartNode({ id, type, data }: NodeProps & { data: GameModelPartNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const [editing, setEditing] = useState(false);
  const [draftName, setDraftName] = useState(data.name);
  const [viewerOpen, setViewerOpen] = useState(false);
  const [lighting] = useLabLighting();
  const modelUrl = rawFileUrl(data.filePath);
  const variant = type === 'model' ? 'model' : 'model-part';
  const testid = (suffix: string) => `game-workshop-lab-${variant}-node${suffix}`;
  // 自动绑定的产出叠一层骨骼，让"绑上了什么骨架"一眼可见（用户给的参考图
  // 就是模型 + 骨架线）；动画重定向的产出同样带骨架，而且带一段动画，预览
  // 里会动起来。缩略图不开放拖拽，点击放大后再在弹窗里自由旋转。
  // Meshy 动作卡片的产出同样带骨骼和动画（Mixamo 骨架）。
  const animated =
    data.source === 'animation_retarget' ||
    data.source === 'text_to_motion' ||
    data.source === 'video_to_motion' ||
    data.source === 'meshy_animation' ||
    Boolean(data.hasClips);
  const rigged = data.source === 'auto_rig' || data.source === 'meshy_rig' || Boolean(data.skinned) || animated;
  const badge = animated
    ? t('gameWorkshop.lab.model.animatedBadge')
    : t('gameWorkshop.lab.model.skeletonBadge');

  return (
    <div className={`game-lab-node game-lab-node--${variant}`} data-testid={testid('')}>
      <Handle type="target" position={Position.Left} id="in" />
      <div className="game-lab-node-media game-lab-node-media--model">
        {rigged ? (
          <SkeletonModelViewer
            src={modelUrl}
            alt={data.name}
            className="nodrag game-lab-node-model-thumb game-lab-skeleton-viewer"
            showSkeleton
            onActivate={() => setViewerOpen(true)}
            testId={testid('-skeleton')}
          />
        ) : (
          <model-viewer
            src={modelUrl}
            alt={data.name}
            className="nodrag game-lab-node-model-thumb"
            autoplay
            onClick={() => setViewerOpen(true)}
            data-testid={testid('-thumb')}
            {...modelViewerLighting(lighting)}
          />
        )}
        {rigged && (
          <span className="game-lab-node-badge" data-testid={testid('-skeleton-badge')}>
            {badge}
          </span>
        )}
        <div className="game-lab-node-media-actions">
          <a href={modelUrl} download title={t('common.download')} data-testid={testid('-download')}>
            {downloadIcon}
          </a>
          <button
            type="button"
            title={t('common.delete')}
            onClick={() => actions.deleteNode(id)}
            data-testid={testid('-delete')}
          >
            {trashIcon}
          </button>
        </div>
      </div>
      {editing ? (
        <input
          className="game-lab-node-name-input nodrag"
          autoFocus
          value={draftName}
          onChange={(e) => setDraftName(e.target.value)}
          onBlur={() => {
            setEditing(false);
            if (draftName.trim() && draftName !== data.name) actions.renameNode(id, draftName.trim());
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter') (e.target as HTMLInputElement).blur();
          }}
          data-testid={testid('-name-input')}
        />
      ) : (
        <div className="game-lab-node-name" onClick={() => setEditing(true)} data-testid={testid('-name')}>
          {data.name}
        </div>
      )}
      {viewerOpen && (
        <ModelViewerModal src={modelUrl} alt={data.name} showSkeleton={rigged} onClose={() => setViewerOpen(false)} />
      )}
      <Handle type="source" position={Position.Right} id="out" />
    </div>
  );
}
