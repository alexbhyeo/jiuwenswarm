import { Handle, Position, type NodeProps } from '@xyflow/react';
import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useGameLabActions } from '../GameLabActionsContext';
import {
  EXPORT_SIZE_LIMITS,
  EXPORT_TRIANGLE_LIMITS,
  MOTION_CLIP_NAME_MAX,
  type GameClipEditNodeData,
  type GameClipRow,
  type GameExportCheck,
  type GameExportNodeData,
  type GameModelPartNodeData,
} from '../labTypes';
import { Footer, Header, useConnected } from './GameMeshyNodes';

/** 动作编辑卡片：读出连接模型里的全部动作片段，可以改名、取消勾选删除、
 *  上下移动调整顺序、勾选"原地"去掉向前的位移（角色停在格子上播放）。
 *  产出一个新模型，原模型不变。内置实现，不需要 Blender，不花积分。 */
export function GameClipEditNode({ id, data }: NodeProps & { data: GameClipEditNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const [model] = useConnected<GameModelPartNodeData>(id, 'model');
  const busy = data.status === 'submitting' || data.status === 'pending';
  const testid = 'game-workshop-lab-clip-edit-node';
  const prefix = 'gameWorkshop.lab.clipEdit';
  const rows = data.clips ?? [];
  const modelId = model?.assetId;

  useEffect(() => {
    if (modelId && modelId !== data.loadedFor && !busy) actions.loadClips(id, modelId);
    // Reload only when a different model is connected.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [modelId]);

  const setRows = (next: GameClipRow[]) => actions.patchMeshyNode(id, { clips: next });
  const update = (i: number, patch: Partial<GameClipRow>) => setRows(rows.map((r, k) => (k === i ? { ...r, ...patch } : r)));
  const move = (i: number, step: number) => {
    const j = i + step;
    if (j < 0 || j >= rows.length) return;
    const next = [...rows];
    [next[i], next[j]] = [next[j], next[i]];
    setRows(next);
  };
  const kept = rows.filter((r) => r.keep).length;

  return (
    <div className="game-lab-node game-lab-node--motion game-lab-node--clip-edit" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="model" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {model ? t(`${prefix}.sourceConnected`, { name: model.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        {data.loadError && <div className="game-lab-node-status game-lab-node-status--failed">{data.loadError}</div>}
        {model && !data.loadError && rows.length === 0 && (
          <div className="game-lab-node-connected-hint">{data.loadedFor === modelId ? t(`${prefix}.noClips`) : t(`${prefix}.loading`)}</div>
        )}
        {rows.length > 0 && (
          <div className="game-lab-clip-rows nowheel" data-testid={`${testid}-rows`}>
            {rows.map((row, i) => (
              <div key={`${row.index}`} className={`game-lab-clip-row${row.keep ? '' : ' game-lab-clip-row--off'}`} data-testid={`${testid}-row`}>
                <input
                  type="checkbox"
                  checked={row.keep}
                  disabled={busy}
                  title={t(`${prefix}.keep`)}
                  onChange={(e) => update(i, { keep: e.target.checked })}
                  data-testid={`${testid}-keep`}
                />
                <input
                  className="game-lab-clip-name"
                  value={row.name}
                  maxLength={MOTION_CLIP_NAME_MAX}
                  disabled={busy || !row.keep}
                  onChange={(e) => update(i, { name: e.target.value })}
                  data-testid={`${testid}-name`}
                />
                <span className="game-lab-clip-duration">{t(`${prefix}.seconds`, { seconds: row.duration.toFixed(1) })}</span>
                <label className="game-lab-clip-inplace" title={t(`${prefix}.inPlaceHint`)}>
                  <input
                    type="checkbox"
                    checked={row.inPlace}
                    disabled={busy || !row.keep}
                    onChange={(e) => update(i, { inPlace: e.target.checked })}
                    data-testid={`${testid}-in-place`}
                  />
                  {t(`${prefix}.inPlace`)}
                </label>
                <button type="button" className="game-lab-clip-move" disabled={busy || i === 0} onClick={() => move(i, -1)} title={t(`${prefix}.up`)} data-testid={`${testid}-up`}>
                  ↑
                </button>
                <button type="button" className="game-lab-clip-move" disabled={busy || i === rows.length - 1} onClick={() => move(i, 1)} title={t(`${prefix}.down`)} data-testid={`${testid}-down`}>
                  ↓
                </button>
              </div>
            ))}
          </div>
        )}
        <Footer data={data} prefix={prefix} onSubmit={() => actions.submitClipEdit(id)} disabled={!model || kept === 0} testid={testid} />
      </div>
      <Handle type="source" position={Position.Right} id="result" />
    </div>
  );
}

/** 导出到游戏卡片：先按游戏的预算检查模型（面数、文件大小、骨架、必需动作），
 *  再把模型复制到游戏工程的文件夹，用游戏加载的文件名（例如 SP03.glb）。
 *  只能写到用户目录下已存在的文件夹，默认不覆盖已有文件。不产出新素材。 */
export function GameExportNode({ id, data }: NodeProps & { data: GameExportNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const [model] = useConnected<GameModelPartNodeData>(id, 'model');
  const busy = data.status === 'checking' || data.status === 'exporting';
  const testid = 'game-workshop-lab-export-node';
  const prefix = 'gameWorkshop.lab.exportGame';
  const patch = (p: Partial<GameExportNodeData>) => actions.patchMeshyNode(id, { ...p, checks: undefined, passed: undefined, checkedFor: undefined });
  const checked = Boolean(data.checks && data.checkedFor === model?.assetId);
  const failing = checked && data.passed === false;

  return (
    <div className="game-lab-node game-lab-node--motion game-lab-node--export" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="model" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {model ? t(`${prefix}.sourceConnected`, { name: model.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        <div className="game-lab-node-section-label">{t(`${prefix}.budget`)}</div>
        <select className="game-lab-node-granularity" value={String(data.maxTriangles)} disabled={busy} onChange={(e) => patch({ maxTriangles: Number(e.target.value) })} data-testid={`${testid}-triangles`}>
          {EXPORT_TRIANGLE_LIMITS.map((n) => (
            <option key={n} value={String(n)}>
              {n ? t(`${prefix}.maxTriangles`, { count: n.toLocaleString('en-US') }) : t(`${prefix}.noTriangleLimit`)}
            </option>
          ))}
        </select>
        <select className="game-lab-node-granularity" value={String(data.maxMb)} disabled={busy} onChange={(e) => patch({ maxMb: Number(e.target.value) })} data-testid={`${testid}-size`}>
          {EXPORT_SIZE_LIMITS.map((n) => (
            <option key={n} value={String(n)}>
              {n ? t(`${prefix}.maxMb`, { mb: n }) : t(`${prefix}.noSizeLimit`)}
            </option>
          ))}
        </select>
        <select className="game-lab-node-granularity" value={data.skeleton} disabled={busy} onChange={(e) => patch({ skeleton: e.target.value as GameExportNodeData['skeleton'] })} data-testid={`${testid}-skeleton`}>
          <option value="mixamo">{t(`${prefix}.skeletonMixamo`)}</option>
          <option value="rigged">{t(`${prefix}.skeletonRigged`)}</option>
          <option value="none">{t(`${prefix}.skeletonNone`)}</option>
        </select>
        <input
          className="game-lab-node-hint-input"
          placeholder={t(`${prefix}.requiredClipsPlaceholder`)}
          value={data.requiredClips}
          disabled={busy}
          onChange={(e) => patch({ requiredClips: e.target.value })}
          data-testid={`${testid}-clips`}
        />
        <button type="button" className="game-lab-node-secondary-button" disabled={!model || busy} onClick={() => actions.runExportCheck(id)} data-testid={`${testid}-check`}>
          {data.status === 'checking' ? t(`${prefix}.checking`) : t(`${prefix}.check`)}
        </button>
        {checked && (
          <ul className="game-lab-export-checks" data-testid={`${testid}-results`}>
            {(data.checks ?? []).map((c) => (
              <li key={c.key} className={c.ok ? 'game-lab-export-check--ok' : 'game-lab-export-check--fail'} data-variant={c.ok ? 'ok' : 'fail'}>
                {c.ok ? '✓' : '✗'} {t(`${prefix}.checks.${c.key === 'clips' && !c.ok ? 'clipsMissing' : c.key}`, checkParams(c))}
              </li>
            ))}
            {(data.checks ?? []).length === 0 && <li>{t(`${prefix}.noChecks`)}</li>}
          </ul>
        )}
        <div className="game-lab-node-section-label">{t(`${prefix}.target`)}</div>
        <input
          className="game-lab-node-hint-input"
          placeholder={t(`${prefix}.folderPlaceholder`)}
          value={data.targetDir}
          disabled={busy}
          onChange={(e) => actions.patchMeshyNode(id, { targetDir: e.target.value })}
          data-testid={`${testid}-folder`}
        />
        <input
          className="game-lab-node-hint-input"
          placeholder={t(`${prefix}.fileNamePlaceholder`)}
          value={data.fileName}
          disabled={busy}
          onChange={(e) => actions.patchMeshyNode(id, { fileName: e.target.value })}
          data-testid={`${testid}-file`}
        />
        <label className="game-lab-node-checkbox">
          <input type="checkbox" checked={data.overwrite} disabled={busy} onChange={(e) => actions.patchMeshyNode(id, { overwrite: e.target.checked })} data-testid={`${testid}-overwrite`} />
          {t(`${prefix}.overwrite`)}
        </label>
        <button
          type="button"
          className="game-lab-node-decompose-button"
          disabled={!model || busy || !data.targetDir.trim() || !data.fileName.trim()}
          onClick={() => actions.runExport(id)}
          data-testid={`${testid}-submit`}
        >
          {data.status === 'exporting' ? t(`${prefix}.exporting`) : failing ? t(`${prefix}.exportAnyway`) : t(`${prefix}.action`)}
        </button>
        {data.status === 'done' && data.exportedPath && (
          <div className="game-lab-node-status game-lab-node-status--success" data-variant="success">
            {t(`${prefix}.done`, { path: data.exportedPath })}
          </div>
        )}
        {data.status === 'failed' && (
          <div className="game-lab-node-status game-lab-node-status--failed" data-variant="failed">
            {data.error || t(`${prefix}.failed`)}
          </div>
        )}
      </div>
    </div>
  );
}

function checkParams(c: GameExportCheck): Record<string, string | number> {
  if (c.key === 'clips') {
    return { missing: (c.missing ?? []).join(', '), have: Array.isArray(c.value) ? c.value.join(', ') : '' };
  }
  if (c.key === 'skeleton') return { joints: Number(c.value), detail: c.detail ?? '', limit: String(c.limit) };
  return { value: typeof c.value === 'number' ? c.value.toLocaleString('en-US') : '', limit: typeof c.limit === 'number' ? c.limit.toLocaleString('en-US') : '' };
}
