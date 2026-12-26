import { Handle, Position, useNodeConnections, useNodesData, type NodeProps } from '@xyflow/react';
import { useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { useGameLabActions } from '../GameLabActionsContext';
import {
  MOTION_DURATIONS,
  MOTION_CLIP_NAME_MAX,
  MOTION_PROMPT_MAX,
  MOTION_VIDEO_ACCEPT,
  type GameModelPartNodeData,
  type GameTextToMotionNodeData,
  type GameVideoNodeData,
  type GameVideoToMotionNodeData,
} from '../labTypes';

const trashIcon = (
  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
    <path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m3 0-.9 14a2 2 0 0 1-2 1.9H6.9a2 2 0 0 1-2-1.9L4 6" />
  </svg>
);

function useConnected<T extends { name: string }>(nodeId: string, handleId: string): T | null {
  const connections = useNodeConnections({ id: nodeId, handleType: 'target', handleId });
  const sourceId = connections[0]?.source;
  const sourceData = useNodesData(sourceId ?? '');
  if (!sourceId || !sourceData) return null;
  return sourceData.data as unknown as T;
}

function StatusLine({ status, error, prefix }: { status: string; error?: string; prefix: string }) {
  const { t } = useTranslation();
  if (status === 'success') {
    return (
      <div className="game-lab-node-status game-lab-node-status--success" data-variant="success">
        {t(`${prefix}.statusSuccess`)}
      </div>
    );
  }
  if (status === 'failed') {
    return (
      <div className="game-lab-node-status game-lab-node-status--failed" data-variant="failed">
        {error || t(`${prefix}.statusFailedGeneric`)}
      </div>
    );
  }
  return null;
}

/** 文字转动作卡片（Meshy）：接一个角色模型，按描述生成一段动作并套到角色
 *  上，产出一个带骨骼动画的模型（Mixamo 骨架）。 */
export function GameTextToMotionNode({ id, data }: NodeProps & { data: GameTextToMotionNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const model = useConnected<GameModelPartNodeData>(id, 'model');
  const busy = data.status === 'submitting' || data.status === 'pending';
  const testid = (suffix: string) => `game-workshop-lab-text-to-motion-node${suffix}`;
  const prefix = 'gameWorkshop.lab.textToMotion';

  return (
    <div className="game-lab-node game-lab-node--motion" data-testid={testid('')}>
      <Handle type="target" position={Position.Left} id="model" />
      <div className="game-lab-node-header">
        <span>{t(`${prefix}.title`)}</span>
        <button type="button" title={t('common.delete')} onClick={() => actions.deleteNode(id)} data-testid={testid('-delete')}>
          {trashIcon}
        </button>
      </div>
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {model ? t(`${prefix}.sourceConnected`, { name: model.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        <textarea
          className="game-lab-node-hint-input"
          placeholder={t(`${prefix}.promptPlaceholder`)}
          value={data.prompt}
          maxLength={MOTION_PROMPT_MAX}
          disabled={busy}
          onChange={(e) => actions.patchTextToMotionNode(id, { prompt: e.target.value })}
          data-testid={testid('-prompt')}
        />
        <input
          className="game-lab-node-hint-input"
          placeholder={t('gameWorkshop.lab.motionClipName.placeholder')}
          title={t('gameWorkshop.lab.motionClipName.hintText')}
          value={data.clipName ?? ''}
          maxLength={MOTION_CLIP_NAME_MAX}
          disabled={busy}
          onChange={(e) => actions.patchTextToMotionNode(id, { clipName: e.target.value })}
          data-testid={testid('-clip-name')}
        />
        <select
          className="game-lab-node-granularity"
          value={String(data.duration)}
          disabled={busy}
          onChange={(e) => actions.patchTextToMotionNode(id, { duration: Number(e.target.value) })}
          data-testid={testid('-duration')}
        >
          {MOTION_DURATIONS.map((seconds) => (
            <option key={seconds} value={String(seconds)}>
              {t(`${prefix}.duration`, { seconds })}
            </option>
          ))}
        </select>
        <select
          className="game-lab-node-granularity"
          value={data.mode}
          disabled={busy}
          onChange={(e) =>
            actions.patchTextToMotionNode(id, { mode: e.target.value as GameTextToMotionNodeData['mode'] })
          }
          data-testid={testid('-mode')}
        >
          <option value="prime">{t(`${prefix}.modePrime`)}</option>
          <option value="swift">{t(`${prefix}.modeSwift`)}</option>
        </select>
        <button
          type="button"
          className="game-lab-node-decompose-button"
          disabled={!model || !data.prompt.trim() || busy}
          onClick={() => actions.submitTextToMotion(id)}
          data-testid={testid('-submit')}
        >
          {busy ? t(`${prefix}.statusRunning`) : t(`${prefix}.action`)}
        </button>
        <StatusLine status={data.status} error={data.error} prefix={prefix} />
      </div>
      <Handle type="source" position={Position.Right} id="result" />
    </div>
  );
}

/** 视频转动作卡片（Meshy）：接一个角色模型和一个视频节点（可以直接在卡片上
 *  上传本地视频），照着视频里的动作驱动角色，产出一个带骨骼动画的模型。 */
export function GameVideoToMotionNode({ id, data }: NodeProps & { data: GameVideoToMotionNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const model = useConnected<GameModelPartNodeData>(id, 'model');
  const video = useConnected<GameVideoNodeData>(id, 'video');
  const fileRef = useRef<HTMLInputElement>(null);
  const busy = data.status === 'submitting' || data.status === 'pending' || Boolean(data.uploading);
  const testid = (suffix: string) => `game-workshop-lab-video-to-motion-node${suffix}`;
  const prefix = 'gameWorkshop.lab.videoToMotion';

  return (
    <div className="game-lab-node game-lab-node--motion" data-testid={testid('')}>
      <Handle type="target" position={Position.Left} id="model" style={{ top: '30%' }} />
      <Handle type="target" position={Position.Left} id="video" style={{ top: '62%' }} />
      <div className="game-lab-node-header">
        <span>{t(`${prefix}.title`)}</span>
        <button type="button" title={t('common.delete')} onClick={() => actions.deleteNode(id)} data-testid={testid('-delete')}>
          {trashIcon}
        </button>
      </div>
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {model ? t(`${prefix}.sourceConnected`, { name: model.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        <div className="game-lab-node-connected-hint">
          {video ? t(`${prefix}.videoConnected`, { name: video.name }) : t(`${prefix}.videoMissing`)}
        </div>
        <input
          ref={fileRef}
          type="file"
          accept={MOTION_VIDEO_ACCEPT}
          hidden
          onChange={(e) => {
            const file = e.target.files?.[0];
            e.target.value = '';
            if (file) actions.uploadMotionVideo(id, file);
          }}
          data-testid={testid('-file')}
        />
        <button
          type="button"
          className="game-lab-node-secondary-button"
          disabled={busy}
          onClick={() => fileRef.current?.click()}
          data-testid={testid('-upload')}
        >
          {data.uploading ? t(`${prefix}.uploading`) : t(`${prefix}.upload`)}
        </button>
        <input
          className="game-lab-node-hint-input"
          placeholder={t('gameWorkshop.lab.motionClipName.placeholder')}
          title={t('gameWorkshop.lab.motionClipName.hintVideo')}
          value={data.clipName ?? ''}
          maxLength={MOTION_CLIP_NAME_MAX}
          disabled={busy}
          onChange={(e) => actions.patchVideoToMotionNode(id, { clipName: e.target.value })}
          data-testid={testid('-clip-name')}
        />
        <button
          type="button"
          className="game-lab-node-decompose-button"
          disabled={!model || !video || busy}
          onClick={() => actions.submitVideoToMotion(id)}
          data-testid={testid('-submit')}
        >
          {data.status === 'submitting' || data.status === 'pending'
            ? t(`${prefix}.statusRunning`)
            : t(`${prefix}.action`)}
        </button>
        <StatusLine status={data.status} error={data.error} prefix={prefix} />
      </div>
      <Handle type="source" position={Position.Right} id="result" />
    </div>
  );
}
