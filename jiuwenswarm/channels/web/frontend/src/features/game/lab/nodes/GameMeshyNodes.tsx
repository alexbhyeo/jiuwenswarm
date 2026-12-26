import { Handle, Position, useNodeConnections, useNodesData, type NodeProps } from '@xyflow/react';
import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { gameApi, type MeshyAction } from '../../gameApi';
import { useGameLabActions } from '../GameLabActionsContext';
import {
  MESHY_ASPECT_RATIOS,
  MESHY_IMAGE_MODELS,
  MESHY_MAX_ACTIONS,
  MESHY_MAX_REFERENCES,
  MESHY_POLYCOUNTS,
  type GameImageNodeData,
  type GameMeshyAnimationNodeData,
  type GameMeshyImageNodeData,
  type GameMeshyRigNodeData,
  type GameMeshyTo3dNodeData,
  type GameModelPartNodeData,
} from '../labTypes';

const trashIcon = (
  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round">
    <path d="M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2m3 0-.9 14a2 2 0 0 1-2 1.9H6.9a2 2 0 0 1-2-1.9L4 6" />
  </svg>
);

export function useConnected<T>(nodeId: string, handleId: string): T[] {
  const connections = useNodeConnections({ id: nodeId, handleType: 'target', handleId });
  const sourceData = useNodesData(connections.map((c) => c.source));
  return sourceData.map((d) => d.data as unknown as T);
}

export function Header({ id, title, testid }: { id: string; title: string; testid: string }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  return (
    <div className="game-lab-node-header">
      <span>{title}</span>
      <button type="button" title={t('common.delete')} onClick={() => actions.deleteNode(id)} data-testid={`${testid}-delete`}>
        {trashIcon}
      </button>
    </div>
  );
}

export function Footer({ data, prefix, onSubmit, disabled, testid }: {
  data: { status: string; error?: string };
  prefix: string;
  onSubmit: () => void;
  disabled: boolean;
  testid: string;
}) {
  const { t } = useTranslation();
  const busy = data.status === 'submitting' || data.status === 'pending';
  return (
    <>
      <button
        type="button"
        className="game-lab-node-decompose-button"
        disabled={disabled || busy}
        onClick={onSubmit}
        data-testid={`${testid}-submit`}
      >
        {busy ? t(`${prefix}.statusRunning`) : t(`${prefix}.action`)}
      </button>
      {data.status === 'success' && (
        <div className="game-lab-node-status game-lab-node-status--success" data-variant="success">
          {t(`${prefix}.statusSuccess`)}
        </div>
      )}
      {data.status === 'failed' && (
        <div className="game-lab-node-status game-lab-node-status--failed" data-variant="failed">
          {data.error || t(`${prefix}.statusFailedGeneric`)}
        </div>
      )}
    </>
  );
}

/** Meshy 生图卡片：连了参考图（最多 5 张）走 Meshy 图生图，没连走文生图；
 *  产出一张透明背景的角色/世界图片。 */
export function GameMeshyImageNode({ id, data }: NodeProps & { data: GameMeshyImageNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const refs = useConnected<GameImageNodeData>(id, 'image');
  const busy = data.status === 'submitting' || data.status === 'pending';
  const testid = 'game-workshop-lab-meshy-image-node';
  const prefix = 'gameWorkshop.lab.meshyImage';
  const patch = (p: Partial<GameMeshyImageNodeData>) => actions.patchMeshyNode(id, p);

  return (
    <div className="game-lab-node game-lab-node--motion" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="image" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {refs.length
            ? t(`${prefix}.refsConnected`, { count: refs.length, max: MESHY_MAX_REFERENCES })
            : t(`${prefix}.refsNone`)}
        </div>
        <textarea
          className="game-lab-node-hint-input"
          placeholder={t(`${prefix}.promptPlaceholder`)}
          value={data.prompt}
          disabled={busy}
          onChange={(e) => patch({ prompt: e.target.value })}
          data-testid={`${testid}-prompt`}
        />
        <select className="game-lab-node-granularity" value={data.aiModel} disabled={busy} onChange={(e) => patch({ aiModel: e.target.value })} data-testid={`${testid}-model`}>
          {MESHY_IMAGE_MODELS.map((model) => (
            <option key={model} value={model}>
              {model}
            </option>
          ))}
        </select>
        <select className="game-lab-node-granularity" value={data.aspectRatio} disabled={busy} onChange={(e) => patch({ aspectRatio: e.target.value })} data-testid={`${testid}-aspect`}>
          {MESHY_ASPECT_RATIOS.map((ratio) => (
            <option key={ratio} value={ratio}>
              {t(`${prefix}.aspect`, { ratio })}
            </option>
          ))}
        </select>
        {refs.length === 0 && (
          <select
            className="game-lab-node-granularity"
            value={data.poseMode}
            disabled={busy}
            onChange={(e) => patch({ poseMode: e.target.value as GameMeshyImageNodeData['poseMode'] })}
            data-testid={`${testid}-pose`}
          >
            <option value="">{t('gameWorkshop.lab.meshyPose.none')}</option>
            <option value="a-pose">{t('gameWorkshop.lab.meshyPose.aPose')}</option>
            <option value="t-pose">{t('gameWorkshop.lab.meshyPose.tPose')}</option>
          </select>
        )}
        <select
          className="game-lab-node-granularity"
          value={data.assetType}
          disabled={busy}
          onChange={(e) => patch({ assetType: e.target.value as GameMeshyImageNodeData['assetType'] })}
          data-testid={`${testid}-type`}
        >
          <option value="character">{t(`${prefix}.typeCharacter`)}</option>
          <option value="world">{t(`${prefix}.typeWorld`)}</option>
        </select>
        <Footer
          data={data}
          prefix={prefix}
          onSubmit={() => actions.submitMeshyImage(id)}
          disabled={!data.prompt.trim() || refs.length > MESHY_MAX_REFERENCES}
          testid={testid}
        />
      </div>
      <Handle type="source" position={Position.Right} id="image" />
    </div>
  );
}

/** Meshy 图转3D 卡片：接一张角色/世界图片，产出带贴图、重拓扑的模型；默认
 *  A 字姿势，方便后面绑定。 */
export function GameMeshyTo3dNode({ id, data }: NodeProps & { data: GameMeshyTo3dNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const [image] = useConnected<GameImageNodeData>(id, 'image');
  const busy = data.status === 'submitting' || data.status === 'pending';
  const testid = 'game-workshop-lab-meshy-to-3d-node';
  const prefix = 'gameWorkshop.lab.meshyTo3d';
  const patch = (p: Partial<GameMeshyTo3dNodeData>) => actions.patchMeshyNode(id, p);

  return (
    <div className="game-lab-node game-lab-node--motion" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="image" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {image ? t(`${prefix}.sourceConnected`, { name: image.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        <select
          className="game-lab-node-granularity"
          value={data.poseMode}
          disabled={busy}
          onChange={(e) => patch({ poseMode: e.target.value as GameMeshyTo3dNodeData['poseMode'] })}
          data-testid={`${testid}-pose`}
        >
          <option value="a-pose">{t('gameWorkshop.lab.meshyPose.aPose')}</option>
          <option value="t-pose">{t('gameWorkshop.lab.meshyPose.tPose')}</option>
          <option value="">{t('gameWorkshop.lab.meshyPose.none')}</option>
        </select>
        <select
          className="game-lab-node-granularity"
          value={String(data.polycount)}
          disabled={busy}
          onChange={(e) => patch({ polycount: Number(e.target.value) })}
          data-testid={`${testid}-polycount`}
        >
          {MESHY_POLYCOUNTS.map((count) => (
            <option key={count} value={String(count)}>
              {t(`${prefix}.polycount`, { count: count / 10_000, faces: count.toLocaleString('en-US') })}
            </option>
          ))}
        </select>
        <label className="game-lab-node-checkbox">
          <input type="checkbox" checked={data.texture} disabled={busy} onChange={(e) => patch({ texture: e.target.checked })} data-testid={`${testid}-texture`} />
          {t(`${prefix}.texture`)}
        </label>
        <Footer data={data} prefix={prefix} onSubmit={() => actions.submitMeshyTo3d(id)} disabled={!image} testid={testid} />
      </div>
      <Handle type="source" position={Position.Right} id="model" />
    </div>
  );
}

/** Meshy 绑定卡片：给模型加骨架（双足为 Mixamo 骨架），产出带骨骼的模型；之后
 *  的 Meshy 动作卡片会直接复用这次绑定。 */
export function GameMeshyRigNode({ id, data }: NodeProps & { data: GameMeshyRigNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const [model] = useConnected<GameModelPartNodeData>(id, 'model');
  const busy = data.status === 'submitting' || data.status === 'pending';
  const testid = 'game-workshop-lab-meshy-rig-node';
  const prefix = 'gameWorkshop.lab.meshyRig';

  return (
    <div className="game-lab-node game-lab-node--motion" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="model" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {model ? t(`${prefix}.sourceConnected`, { name: model.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        <select
          className="game-lab-node-granularity"
          value={data.rigType}
          disabled={busy}
          onChange={(e) => actions.patchMeshyNode(id, { rigType: e.target.value as GameMeshyRigNodeData['rigType'] })}
          data-testid={`${testid}-type`}
        >
          <option value="biped">{t(`${prefix}.biped`)}</option>
          <option value="quadruped">{t(`${prefix}.quadruped`)}</option>
        </select>
        <Footer data={data} prefix={prefix} onSubmit={() => actions.submitMeshyRig(id)} disabled={!model} testid={testid} />
      </div>
      <Handle type="source" position={Position.Right} id="result" />
    </div>
  );
}

const LIBRARY_CATEGORIES = ['', 'DailyActions', 'WalkAndRun', 'Fighting', 'BodyMovements', 'Dancing', 'quadruped'];
const LIBRARY_LIST_LIMIT = 60;

/** Meshy 动作库卡片：从 Meshy 动作库（约 800 个）里选最多 10 个动作，一次套到
 *  角色上，产出一个包含所有动作片段的模型。没绑定过的角色会先自动绑定。 */
export function GameMeshyAnimationNode({ id, data }: NodeProps & { data: GameMeshyAnimationNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const [model] = useConnected<GameModelPartNodeData>(id, 'model');
  const busy = data.status === 'submitting' || data.status === 'pending';
  const testid = 'game-workshop-lab-meshy-animation-node';
  const prefix = 'gameWorkshop.lab.meshyAnimation';
  const [library, setLibrary] = useState<MeshyAction[]>([]);
  const [loadError, setLoadError] = useState('');
  const [search, setSearch] = useState('');
  const [category, setCategory] = useState('');
  const [preview, setPreview] = useState<MeshyAction | null>(null);
  // A finished card folds its picker away so it stays compact on the canvas.
  const [editing, setEditing] = useState(data.status !== 'success');
  useEffect(() => {
    if (data.status === 'success') setEditing(false);
  }, [data.status]);

  useEffect(() => {
    let cancelled = false;
    gameApi
      .meshyAnimationLibrary()
      .then((items) => {
        if (!cancelled) setLibrary(items);
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const matches = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return library.filter((item) => {
      if (category === 'quadruped' ? item.rig_type !== 'quadruped' : category && item.category !== category) return false;
      return !needle || item.name.toLowerCase().includes(needle);
    });
  }, [library, search, category]);

  const toggle = (item: MeshyAction) => {
    const index = data.actionIds.indexOf(item.action_id);
    if (index >= 0) {
      actions.patchMeshyNode(id, {
        actionIds: data.actionIds.filter((_, i) => i !== index),
        actionNames: data.actionNames.filter((_, i) => i !== index),
      });
    } else if (data.actionIds.length < MESHY_MAX_ACTIONS) {
      actions.patchMeshyNode(id, {
        actionIds: [...data.actionIds, item.action_id],
        actionNames: [...data.actionNames, item.name],
      });
    }
    setPreview(item);
  };

  return (
    <div className="game-lab-node game-lab-node--motion game-lab-node--meshy-animation" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="model" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {model ? t(`${prefix}.sourceConnected`, { name: model.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        <div className="game-lab-node-connected-hint" data-testid={`${testid}-selected`}>
          {data.actionNames.length
            ? t(`${prefix}.selected`, { names: data.actionNames.join('、'), count: data.actionIds.length, max: MESHY_MAX_ACTIONS })
            : t(`${prefix}.selectedNone`, { max: MESHY_MAX_ACTIONS })}
        </div>
        {!busy && !editing && (
          <button type="button" className="game-lab-node-secondary-button" onClick={() => setEditing(true)} data-testid={`${testid}-edit`}>
            {t(`${prefix}.edit`)}
          </button>
        )}
        {!busy && editing && (
          <>
            <input
              className="game-lab-node-hint-input game-lab-meshy-search"
              placeholder={t(`${prefix}.searchPlaceholder`)}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              data-testid={`${testid}-search`}
            />
            <select className="game-lab-node-granularity" value={category} onChange={(e) => setCategory(e.target.value)} data-testid={`${testid}-category`}>
              {LIBRARY_CATEGORIES.map((key) => (
                <option key={key || 'all'} value={key}>
                  {t(`${prefix}.categories.${key || 'all'}`)}
                </option>
              ))}
            </select>
            <div className="game-lab-meshy-actions nowheel" data-testid={`${testid}-list`}>
              {loadError && <div className="game-lab-node-status game-lab-node-status--failed">{loadError}</div>}
              {!loadError && library.length === 0 && <div className="game-lab-node-connected-hint">{t(`${prefix}.loading`)}</div>}
              {matches.slice(0, LIBRARY_LIST_LIMIT).map((item) => (
                <label key={item.action_id} className="game-lab-node-checkbox" onMouseEnter={() => setPreview(item)}>
                  <input
                    type="checkbox"
                    checked={data.actionIds.includes(item.action_id)}
                    onChange={() => toggle(item)}
                    data-testid={`${testid}-action`}
                    data-action-id={item.action_id}
                  />
                  {item.name}
                </label>
              ))}
              {matches.length > LIBRARY_LIST_LIMIT && (
                <div className="game-lab-node-connected-hint">{t(`${prefix}.more`, { count: matches.length - LIBRARY_LIST_LIMIT })}</div>
              )}
            </div>
            {preview?.preview_url && (
              <img className="game-lab-meshy-preview" src={preview.preview_url} alt={preview.name} data-testid={`${testid}-preview`} />
            )}
          </>
        )}
        <Footer
          data={data}
          prefix={prefix}
          onSubmit={() => actions.submitMeshyAnimation(id)}
          disabled={!model || data.actionIds.length === 0}
          testid={testid}
        />
      </div>
      <Handle type="source" position={Position.Right} id="result" />
    </div>
  );
}
