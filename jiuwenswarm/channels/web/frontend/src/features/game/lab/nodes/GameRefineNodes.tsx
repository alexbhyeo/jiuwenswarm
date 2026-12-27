import { Handle, Position, type NodeProps } from '@xyflow/react';
import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { gameApi, type GameRefineStatus } from '../../gameApi';
import { useGameLabActions } from '../GameLabActionsContext';
import {
  ACTION_MERGE_MAX_INPUTS,
  CLEANUP_HEIGHTS,
  CLEANUP_ROTATIONS,
  type GameActionMergeNodeData,
  type GameBlenderCleanupNodeData,
  type GameModelPartNodeData,
  type GameStaffWalkNodeData,
  type GameWheelSpinNodeData,
  STAFF_HANDS,
  STAFF_PACES,
  STAFF_STRIDES,
  WHEEL_CAPSULES,
  WHEEL_PERIODS,
} from '../labTypes';
import { Footer, Header, useConnected } from './GameMeshyNodes';

/** Whether the cleanup card will run in Blender or the built-in tools. Shared request. */
function useRefineStatus(): GameRefineStatus | null {
  const [status, setStatus] = useState<GameRefineStatus | null>(null);
  useEffect(() => {
    let cancelled = false;
    gameApi
      .blenderStatus()
      .then((next) => {
        if (!cancelled) setStatus(next);
      })
      .catch(() => {
        if (!cancelled) setStatus({ blender: { available: false, path: null, version: null, enabled: true, error: null } });
      });
    return () => {
      cancelled = true;
    };
  }, []);
  return status;
}

function EngineLine({ text, testid }: { text: string; testid: string }) {
  return (
    <div className="game-lab-node-connected-hint game-lab-refine-engine" data-testid={`${testid}-engine`}>
      {text}
    </div>
  );
}

/** 模型清理卡片：有 Blender 时修复网格（合并重复点、去掉碎片、统一法线）
 *  并摆正；没有 Blender 时用内置方式只做摆正（站到地面、居中、旋转、缩放到
 *  指定身高）。建议放在 Meshy 图转3D 之后、绑定之前。 */
export function GameBlenderCleanupNode({ id, data }: NodeProps & { data: GameBlenderCleanupNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const [model] = useConnected<GameModelPartNodeData>(id, 'model');
  const status = useRefineStatus();
  const hasBlender = Boolean(status?.blender.available);
  const busy = data.status === 'submitting' || data.status === 'pending';
  const testid = 'game-workshop-lab-blender-cleanup-node';
  const prefix = 'gameWorkshop.lab.blenderCleanup';
  const patch = (p: Partial<GameBlenderCleanupNodeData>) => actions.patchMeshyNode(id, p);

  return (
    <div className="game-lab-node game-lab-node--motion" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="model" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {model ? t(`${prefix}.sourceConnected`, { name: model.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        {status && (
          <EngineLine
            testid={testid}
            text={hasBlender ? t('gameWorkshop.lab.refine.engineBlender', { version: status.blender.version }) : t(`${prefix}.engineBuiltin`)}
          />
        )}
        <select className="game-lab-node-granularity" value={String(data.height)} disabled={busy} onChange={(e) => patch({ height: Number(e.target.value) })} data-testid={`${testid}-height`}>
          {CLEANUP_HEIGHTS.map((h) => (
            <option key={h} value={String(h)}>
              {h ? t(`${prefix}.height`, { height: h }) : t(`${prefix}.heightKeep`)}
            </option>
          ))}
        </select>
        <select className="game-lab-node-granularity" value={String(data.rotateDeg)} disabled={busy} onChange={(e) => patch({ rotateDeg: Number(e.target.value) })} data-testid={`${testid}-rotate`}>
          {CLEANUP_ROTATIONS.map((deg) => (
            <option key={deg} value={String(deg)}>
              {deg ? t(`${prefix}.rotate`, { deg }) : t(`${prefix}.rotateNone`)}
            </option>
          ))}
        </select>
        <label className="game-lab-node-checkbox">
          <input type="checkbox" checked={data.ground} disabled={busy} onChange={(e) => patch({ ground: e.target.checked })} data-testid={`${testid}-ground`} />
          {t(`${prefix}.ground`)}
        </label>
        <label className="game-lab-node-checkbox">
          <input type="checkbox" checked={data.center} disabled={busy} onChange={(e) => patch({ center: e.target.checked })} data-testid={`${testid}-center`} />
          {t(`${prefix}.center`)}
        </label>
        <label className="game-lab-node-checkbox" title={hasBlender ? undefined : t(`${prefix}.repairNeedsBlender`)}>
          <input
            type="checkbox"
            checked={data.repair && hasBlender}
            disabled={busy || !hasBlender}
            onChange={(e) => patch({ repair: e.target.checked })}
            data-testid={`${testid}-repair`}
          />
          {hasBlender ? t(`${prefix}.repair`) : t(`${prefix}.repairNeedsBlender`)}
        </label>
        <Footer data={data} prefix={prefix} onSubmit={() => actions.submitBlenderCleanup(id)} disabled={!model} testid={testid} />
      </div>
      <Handle type="source" position={Position.Right} id="result" />
    </div>
  );
}

/** 摩天轮旋转卡片（需要 Blender）：测量摩天轮模型的转轴、轮毂、轮圈和吊舱，
 *  换上结构规整的新转轮（轮毂、交叉拉索辐条、双层桁架轮圈、吊舱支架），
 *  吊舱沿用模型里的样子，输出一个循环的 spin 动作；吊舱可保持水平。 */
export function GameWheelSpinNode({ id, data }: NodeProps & { data: GameWheelSpinNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const [model] = useConnected<GameModelPartNodeData>(id, 'model');
  const status = useRefineStatus();
  const hasBlender = Boolean(status?.blender.available);
  const busy = data.status === 'submitting' || data.status === 'pending';
  const testid = 'game-workshop-lab-wheel-spin-node';
  const prefix = 'gameWorkshop.lab.wheelSpin';
  const patch = (p: Partial<GameWheelSpinNodeData>) => actions.patchMeshyNode(id, p);

  return (
    <div className="game-lab-node game-lab-node--motion" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="model" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {model ? t(`${prefix}.sourceConnected`, { name: model.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        {status && (
          <EngineLine
            testid={testid}
            text={hasBlender ? t('gameWorkshop.lab.refine.engineBlender', { version: status.blender.version }) : t(`${prefix}.needsBlender`)}
          />
        )}
        <select className="game-lab-node-granularity" value={String(data.capsules)} disabled={busy} onChange={(e) => patch({ capsules: Number(e.target.value) })} data-testid={`${testid}-capsules`}>
          {WHEEL_CAPSULES.map((n) => (
            <option key={n} value={String(n)}>
              {n ? t(`${prefix}.capsules`, { count: n }) : t(`${prefix}.capsulesAuto`)}
            </option>
          ))}
        </select>
        <select className="game-lab-node-granularity" value={String(data.period)} disabled={busy} onChange={(e) => patch({ period: Number(e.target.value) })} data-testid={`${testid}-period`}>
          {WHEEL_PERIODS.map((s) => (
            <option key={s} value={String(s)}>
              {t(`${prefix}.period`, { seconds: s })}
            </option>
          ))}
        </select>
        <label className="game-lab-node-checkbox">
          <input type="checkbox" checked={data.level} disabled={busy} onChange={(e) => patch({ level: e.target.checked })} data-testid={`${testid}-level`} />
          {t(`${prefix}.level`)}
        </label>
        <div className="game-lab-node-connected-hint">{t(`${prefix}.hint`)}</div>
        <Footer data={data} prefix={prefix} onSubmit={() => actions.submitWheelSpin(id)} disabled={!model || (status !== null && !hasBlender)} testid={testid} />
      </div>
      <Handle type="source" position={Position.Right} id="result" />
    </div>
  );
}

/** 持杖行走卡片（需要 Blender）：连一个已绑定、手里握着长杖的角色，输出循环的
 *  walk 动作。杖和拳头作为一个整体移动，与另一侧的脚同时落地，落地后杖尖不动；
 *  披风一类的表面不再跟着手臂走。找不到手杖或检查不通过时报错，不产出模型。 */
export function GameStaffWalkNode({ id, data }: NodeProps & { data: GameStaffWalkNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const [model] = useConnected<GameModelPartNodeData>(id, 'model');
  const status = useRefineStatus();
  const hasBlender = Boolean(status?.blender.available);
  const busy = data.status === 'submitting' || data.status === 'pending';
  const testid = 'game-workshop-lab-staff-walk-node';
  const prefix = 'gameWorkshop.lab.staffWalk';
  const patch = (p: Partial<GameStaffWalkNodeData>) => actions.patchMeshyNode(id, p);

  return (
    <div className="game-lab-node game-lab-node--motion" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="model" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint">
          {model ? t(`${prefix}.sourceConnected`, { name: model.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        {status && (
          <EngineLine
            testid={testid}
            text={hasBlender ? t('gameWorkshop.lab.refine.engineBlender', { version: status.blender.version }) : t(`${prefix}.needsBlender`)}
          />
        )}
        <select className="game-lab-node-granularity" value={data.hand} disabled={busy} onChange={(e) => patch({ hand: e.target.value as GameStaffWalkNodeData['hand'] })} data-testid={`${testid}-hand`}>
          {STAFF_HANDS.map((hand) => (
            <option key={hand} value={hand}>
              {t(`${prefix}.hand.${hand}`)}
            </option>
          ))}
        </select>
        <select className="game-lab-node-granularity" value={String(data.seconds)} disabled={busy} onChange={(e) => patch({ seconds: Number(e.target.value) })} data-testid={`${testid}-pace`}>
          {STAFF_PACES.map((p) => (
            <option key={p.id} value={String(p.seconds)}>
              {t(`${prefix}.pace.${p.id}`)}
            </option>
          ))}
        </select>
        <select className="game-lab-node-granularity" value={String(data.stride)} disabled={busy} onChange={(e) => patch({ stride: Number(e.target.value) })} data-testid={`${testid}-stride`}>
          {STAFF_STRIDES.map((s) => (
            <option key={s.id} value={String(s.stride)}>
              {t(`${prefix}.stride.${s.id}`)}
            </option>
          ))}
        </select>
        <div className="game-lab-node-connected-hint">{t(`${prefix}.hint`)}</div>
        <Footer data={data} prefix={prefix} onSubmit={() => actions.submitStaffWalk(id)} disabled={!model || (status !== null && !hasBlender)} testid={testid} />
      </div>
      <Handle type="source" position={Position.Right} id="result" />
    </div>
  );
}

/** 动作合并卡片：连几个同一骨架、带动作的模型（例如几张动作库卡片的产出），
 *  合成一个包含全部动作片段的模型。第一个连上的模型提供网格和骨架，其余
 *  只取动作。内置实现，不需要 Blender。 */
export function GameActionMergeNode({ id, data }: NodeProps & { data: GameActionMergeNodeData }) {
  const { t } = useTranslation();
  const actions = useGameLabActions();
  const models = useConnected<GameModelPartNodeData>(id, 'model');
  const testid = 'game-workshop-lab-action-merge-node';
  const prefix = 'gameWorkshop.lab.actionMerge';
  const [base, ...rest] = models;

  return (
    <div className="game-lab-node game-lab-node--motion" data-testid={testid}>
      <Handle type="target" position={Position.Left} id="model" />
      <Header id={id} title={t(`${prefix}.title`)} testid={testid} />
      <div className="game-lab-node-body nodrag">
        <div className="game-lab-node-connected-hint" data-testid={`${testid}-base`}>
          {base ? t(`${prefix}.base`, { name: base.name }) : t(`${prefix}.sourceMissing`)}
        </div>
        {rest.length > 0 && (
          <div className="game-lab-node-connected-hint" data-testid={`${testid}-clips`}>
            {t(`${prefix}.clipSources`, { names: rest.map((m) => m.name).join('、'), count: rest.length })}
          </div>
        )}
        <EngineLine testid={testid} text={t(`${prefix}.engine`)} />
        <Footer
          data={data}
          prefix={prefix}
          onSubmit={() => actions.submitActionMerge(id)}
          disabled={models.length < 2 || models.length > ACTION_MERGE_MAX_INPUTS}
          testid={testid}
        />
      </div>
      <Handle type="source" position={Position.Right} id="result" />
    </div>
  );
}
