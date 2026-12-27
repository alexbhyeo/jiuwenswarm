// 「生成实验室流程图」的还原规则。
//
// 这张图是从游戏工程自己的素材数据反推出来的（素材带着 params.source 与
// source_asset_id），所以最值得钉住的是三件事：
// 1. 卡片类型由 params.source 决定，未知来源不画卡片；
// 2. 一次分解产出 N 个部件只画一张卡片，并且卡片到每个部件都有连线；
// 3. 下游卡片排在上游右边一列（同列会出现竖线穿刺，整片画布糊成一坨）。

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { buildLabFlow } from '../node_modules/.cache/game-lab-flow/labFlow.js';

const image = (id, name = '主角图') => ({
  asset_id: id,
  type: 'character',
  name,
  file_path: `/tmp/${id}.png`,
  status: 'ready',
  params: {},
});

const produced = (id, name, source, sourceAssetId, extra = {}) => ({
  asset_id: id,
  type: source === 'decompose' ? 'model_part' : 'model',
  name,
  file_path: `/tmp/${id}.glb`,
  status: 'ready',
  params: { source },
  source_asset_id: sourceAssetId,
  ...extra,
});

test('没有跑过卡片时返回空图（调用方据此不清空画布）', () => {
  const flow = buildLabFlow({ assets: [image('a')] });
  assert.equal(flow.cardCount, 0);
  assert.equal(flow.nodes.length, 0);
  assert.equal(flow.edges.length, 0);
});

test('分解：一张卡片接所有部件，部件各有一条入边', () => {
  const flow = buildLabFlow({
    assets: [
      image('img'),
      produced('p1', 'head', 'decompose', 'img', { decompose_batch_id: 'b1' }),
      produced('p2', 'hair', 'decompose', 'img', { decompose_batch_id: 'b1' }),
    ],
  });

  assert.equal(flow.cardCount, 1);
  const card = flow.nodes.find((n) => n.type === 'decompose');
  assert.ok(card, '应有一张分解卡片');
  assert.equal(card.data.resultCount, 2, 'resultCount 应等于部件数');
  assert.equal(card.data.status, 'success');

  const imageNode = flow.nodes.find((n) => n.type === 'image');
  assert.ok(imageNode);
  const inEdge = flow.edges.find((e) => e.target === card.id);
  assert.equal(inEdge.source, imageNode.id);
  assert.equal(inEdge.sourceHandle, 'image');
  assert.equal(inEdge.targetHandle, 'image');

  const partEdges = flow.edges.filter((e) => e.source === card.id);
  assert.equal(partEdges.length, 2);
  for (const edge of partEdges) {
    assert.equal(edge.sourceHandle, 'parts');
    assert.equal(edge.targetHandle, 'in');
  }

  // 每一列只能放"同一层"的节点：图在卡片左边，部件在卡片右边。退化实现
  // 里部件会和卡片挤在同一列（连线竖着穿刺、卡片互相压住），这条能挡住。
  const partNodeIds = partEdges.map((e) => e.target);
  for (const partId of partNodeIds) {
    const part = flow.nodes.find((n) => n.id === partId);
    assert.ok(part.position.x > card.position.x, `部件 ${partId} 应排在卡片右边`);
  }
  assert.ok(card.position.x > imageNode.position.x, '卡片应排在源图右边');
  // 同一列里同一个节点不会出现两次，两个部件也不在同一格
  const slots = new Set(flow.nodes.map((n) => `${n.position.x},${n.position.y}`));
  assert.equal(slots.size, flow.nodes.length, '节点位置不能重叠');
});

test('文生图卡片：没有输入素材，产出的图片连在卡片的 image 出口上', () => {
  const flow = buildLabFlow({
    assets: [
      {
        asset_id: 'gen',
        type: 'character',
        name: '森林精灵',
        file_path: '/tmp/gen.png',
        status: 'ready',
        params: { source: 'text2image', prompt: 'chibi forest elf' },
      },
    ],
  });

  assert.equal(flow.cardCount, 1);
  const card = flow.nodes.find((n) => n.type === 'text2image');
  assert.ok(card);
  assert.equal(card.data.prompt, 'chibi forest elf');
  assert.equal(card.data.assetType, 'character');
  assert.equal(card.data.resultAssetId, 'gen');
  // 没有输入素材 -> 卡片没有入边
  assert.equal(flow.edges.filter((e) => e.target === card.id).length, 0);

  const outEdge = flow.edges.find((e) => e.source === card.id);
  assert.equal(outEdge.sourceHandle, 'image');
  assert.equal(outEdge.targetHandle, 'in');
  const imageNode = flow.nodes.find((n) => n.id === outEdge.target);
  assert.equal(imageNode.type, 'image');
});

test('图生图卡片：每张参考图都连到卡片的 image 端口', () => {
  const flow = buildLabFlow({
    assets: [
      image('ref1', '主角'),
      image('ref2', '武器'),
      {
        asset_id: 'gen',
        type: 'world',
        name: '主角战斗姿势',
        file_path: '/tmp/gen.png',
        status: 'ready',
        params: { source: 'image_ref', prompt: 'side-on battle pose', reference_asset_ids: ['ref1', 'ref2'] },
        source_asset_id: 'ref1',
      },
    ],
  });

  assert.equal(flow.cardCount, 1);
  const card = flow.nodes.find((n) => n.type === 'image_ref');
  assert.ok(card);
  assert.equal(card.data.assetType, 'world');

  const inEdges = flow.edges.filter((e) => e.target === card.id);
  assert.equal(inEdges.length, 2);
  assert.deepEqual(new Set(inEdges.map((e) => e.source)), new Set(['asset:ref1', 'asset:ref2']));
  for (const edge of inEdges) {
    assert.equal(edge.sourceHandle, 'image');
    assert.equal(edge.targetHandle, 'image');
  }
  // 参考图排在卡片左边
  for (const edge of inEdges) {
    const ref = flow.nodes.find((n) => n.id === edge.source);
    assert.ok(ref.position.x < card.position.x);
  }
});

test('纹理贴图：卡片接模型节点的 out 口，产出模型并带回提示词/质量', () => {
  const flow = buildLabFlow({
    assets: [
      image('img'),
      produced('m1', '主角 · 2D转3D', 'to_model', 'img'),
      {
        asset_id: 'm2',
        type: 'model',
        name: '主角 · 贴图',
        file_path: '/tmp/m2.glb',
        status: 'ready',
        params: { source: 'texture', prompt: 'worn leather', quality: 'detailed' },
        source_asset_id: 'm1',
      },
    ],
  });

  assert.equal(flow.cardCount, 2);
  const card = flow.nodes.find((n) => n.type === 'texture');
  assert.ok(card);
  assert.equal(card.data.resultAssetId, 'm2');
  assert.equal(card.data.prompt, 'worn leather');
  assert.equal(card.data.quality, 'detailed');

  const inEdge = flow.edges.find((e) => e.target === card.id);
  assert.equal(inEdge.sourceHandle, 'out');
  assert.equal(inEdge.targetHandle, 'model');

  const outEdge = flow.edges.find((e) => e.source === card.id);
  assert.equal(outEdge.sourceHandle, 'result');
  assert.equal(outEdge.targetHandle, 'in');
});

test('自动绑定与动画重定向：各自一张卡片，串在模型后面', () => {
  const flow = buildLabFlow({
    assets: [
      image('img'),
      produced('m1', '主角 · 2D转3D', 'to_model', 'img'),
      {
        asset_id: 'r1',
        type: 'model',
        name: '主角 · 自动绑定',
        file_path: '/tmp/r1.glb',
        status: 'ready',
        params: { source: 'auto_rig', rig_type: 'biped', spec: 'mixamo' },
        source_asset_id: 'm1',
      },
      {
        asset_id: 'a1',
        type: 'model',
        name: '主角 · 动画',
        file_path: '/tmp/a1.glb',
        status: 'ready',
        params: { source: 'animation_retarget', animation: 'preset:walk', animate_in_place: true },
        source_asset_id: 'r1',
      },
    ],
  });

  assert.equal(flow.cardCount, 3);
  const rig = flow.nodes.find((n) => n.type === 'auto_rig');
  const retarget = flow.nodes.find((n) => n.type === 'retarget');
  assert.ok(rig && retarget);
  assert.equal(rig.data.rigType, 'biped');
  assert.equal(rig.data.spec, 'mixamo');
  assert.equal(retarget.data.animation, 'preset:walk');
  assert.equal(retarget.data.animateInPlace, true);

  const rigIn = flow.edges.find((e) => e.target === rig.id);
  assert.equal(rigIn.sourceHandle, 'out');
  assert.equal(rigIn.targetHandle, 'model');
  const retargetIn = flow.edges.find((e) => e.target === retarget.id);
  assert.equal(retargetIn.source, 'asset:r1');
  assert.equal(retargetIn.sourceHandle, 'out');
  assert.equal(retargetIn.targetHandle, 'model');

  // 骨骼检查没有产出素材，不会被还原成卡片
  assert.equal(flow.nodes.filter((n) => n.type === 'rig_check').length, 0);
});

test('不同批次的分解各画一张卡片', () => {
  const flow = buildLabFlow({
    assets: [
      image('img'),
      produced('p1', 'head', 'decompose', 'img', { decompose_batch_id: 'b1' }),
      produced('p2', 'head', 'decompose', 'img', { decompose_batch_id: 'b2' }),
    ],
  });
  assert.equal(flow.cardCount, 2);
});

test('2D 转 3D 与网格处理：卡片带 resultAssetId，下游排到右边一列', () => {
  const flow = buildLabFlow({
    assets: [
      image('img'),
      produced('m1', '主角 · 2D转3D', 'to_model', 'img'),
      produced('m2', '主角 · 网格补全', 'mesh_complete', 'm1'),
      produced('m3', '主角 · 拓扑重构', 'mesh_decimate', 'm2'),
    ],
  });

  assert.equal(flow.cardCount, 3);
  const toModel = flow.nodes.find((n) => n.type === 'to_model');
  const complete = flow.nodes.find((n) => n.type === 'mesh_complete');
  const decimate = flow.nodes.find((n) => n.type === 'mesh_decimate');
  assert.ok(toModel && complete && decimate);
  assert.equal(toModel.data.resultAssetId, 'm1');
  assert.equal(complete.data.resultAssetId, 'm2');
  assert.equal(decimate.data.resultAssetId, 'm3');

  // 列递增：图 -> 2D转3D -> 网格补全 -> 拓扑重构
  assert.ok(toModel.position.x > 0);
  assert.ok(complete.position.x > toModel.position.x);
  assert.ok(decimate.position.x > complete.position.x);

  // 网格卡片的输入必须是模型节点的 out 口
  const completeIn = flow.edges.find((e) => e.target === complete.id);
  assert.equal(completeIn.targetHandle, 'model');
  assert.equal(completeIn.sourceHandle, 'out');
});

test('2D 转 3D：选了「适合绑定」的卡片还原时带回面数，未选的不带', () => {
  const flow = buildLabFlow({
    assets: [
      image('img'),
      image('img2', '配角图'),
      produced('m1', '主角 · 2D转3D', 'to_model', 'img', { params: { source: 'to_model', face_limit: 50000 } }),
      produced('m2', '配角 · 2D转3D', 'to_model', 'img2'),
    ],
  });

  const cards = flow.nodes.filter((n) => n.type === 'to_model');
  const capped = cards.find((n) => n.data.resultAssetId === 'm1');
  const adaptive = cards.find((n) => n.data.resultAssetId === 'm2');
  assert.equal(capped.data.faceLimit, 50000);
  assert.equal('faceLimit' in adaptive.data, false);
});

test('文字转动作：卡片接模型的 out 口，带回描述/时长/模式', () => {
  const flow = buildLabFlow({
    assets: [
      image('img'),
      produced('m1', '主角 · 2D转3D', 'to_model', 'img'),
      produced('t1', '主角 · 文字转动作', 'text_to_motion', 'm1', {
        params: { source: 'text_to_motion', prompt: '挥手', duration: 3.5, mode: 'swift' },
      }),
    ],
  });

  const card = flow.nodes.find((n) => n.type === 'text_to_motion');
  assert.ok(card);
  assert.deepEqual(
    { prompt: card.data.prompt, duration: card.data.duration, mode: card.data.mode, result: card.data.resultAssetId },
    { prompt: '挥手', duration: 3.5, mode: 'swift', result: 't1' }
  );
  const input = flow.edges.find((e) => e.target === card.id);
  assert.equal(input.source, 'asset:m1');
  assert.equal(input.sourceHandle, 'out');
  assert.equal(input.targetHandle, 'model');
  const output = flow.edges.find((e) => e.source === card.id);
  assert.equal(output.sourceHandle, 'result');
  assert.equal(output.target, 'asset:t1');
});

test('视频转动作：模型连 model 口、视频节点连 video 口', () => {
  const video = { asset_id: 'v1', type: 'video', name: '跳舞视频', file_path: '/tmp/v1.mp4', status: 'ready', params: {} };
  const flow = buildLabFlow({
    assets: [
      image('img'),
      video,
      produced('m1', '主角 · 2D转3D', 'to_model', 'img'),
      produced('vm', '主角 · 视频转动作', 'video_to_motion', 'm1', {
        params: { source: 'video_to_motion', video_asset_id: 'v1', video_name: '跳舞视频' },
      }),
    ],
  });

  const card = flow.nodes.find((n) => n.type === 'video_to_motion');
  assert.ok(card);
  assert.equal(card.data.resultAssetId, 'vm');
  const videoNode = flow.nodes.find((n) => n.id === 'asset:v1');
  assert.equal(videoNode.type, 'video');
  assert.equal(videoNode.data.filePath, '/tmp/v1.mp4');
  const inputs = flow.edges.filter((e) => e.target === card.id);
  const byHandle = Object.fromEntries(inputs.map((e) => [e.targetHandle, e]));
  assert.equal(byHandle.model.source, 'asset:m1');
  assert.equal(byHandle.model.sourceHandle, 'out');
  assert.equal(byHandle.video.source, 'asset:v1');
  assert.equal(byHandle.video.sourceHandle, 'video');
  assert.ok(card.position.x > videoNode.position.x, 'the card sits right of its video');
});

test('Meshy 卡片：生图（多张参考图）→ 图转3D → 绑定 → 动作库，各自带回设置', () => {
  const flow = buildLabFlow({
    assets: [
      image('poster', '海报'),
      { ...image('ci', '主角 Meshy'), params: { source: 'meshy_image', prompt: '只画主角', ai_model: 'nano-banana-2', aspect_ratio: '1:1', reference_asset_ids: ['poster'] }, source_asset_id: 'poster' },
      produced('m3', '主角 · Meshy 图转3D', 'meshy_to_3d', 'ci', { params: { source: 'meshy_to_3d', pose_mode: 'a-pose', target_polycount: 30000, texture: true } }),
      produced('mr', '主角 · Meshy 绑定', 'meshy_rig', 'm3', { params: { source: 'meshy_rig', rig_type: 'biped' } }),
      produced('ma', '主角 · Meshy 动作库', 'meshy_animation', 'mr', { params: { source: 'meshy_animation', action_ids: [0, 97], action_names: ['Idle', 'Left Slash'] } }),
    ],
  });

  const byType = Object.fromEntries(flow.nodes.filter((n) => n.type.startsWith('meshy_')).map((n) => [n.type, n]));
  assert.deepEqual(Object.keys(byType).sort(), ['meshy_animation', 'meshy_image', 'meshy_rig', 'meshy_to_3d']);
  assert.equal(byType.meshy_image.data.prompt, '只画主角');
  assert.equal(byType.meshy_image.data.aiModel, 'nano-banana-2');
  assert.equal(byType.meshy_image.data.assetType, 'character');
  assert.deepEqual(
    { pose: byType.meshy_to_3d.data.poseMode, polycount: byType.meshy_to_3d.data.polycount, texture: byType.meshy_to_3d.data.texture },
    { pose: 'a-pose', polycount: 30000, texture: true }
  );
  assert.equal(byType.meshy_rig.data.rigType, 'biped');
  assert.deepEqual(byType.meshy_animation.data.actionIds, [0, 97]);
  assert.deepEqual(byType.meshy_animation.data.actionNames, ['Idle', 'Left Slash']);

  const into = (type) => flow.edges.filter((e) => e.target === byType[type].id);
  const outOf = (type) => flow.edges.find((e) => e.source === byType[type].id);
  assert.deepEqual(into('meshy_image').map((e) => [e.source, e.sourceHandle, e.targetHandle]), [['asset:poster', 'image', 'image']]);
  assert.equal(outOf('meshy_image').sourceHandle, 'image');
  assert.deepEqual(into('meshy_to_3d').map((e) => [e.source, e.targetHandle]), [['asset:ci', 'image']]);
  assert.equal(outOf('meshy_to_3d').sourceHandle, 'model');
  assert.deepEqual(into('meshy_rig').map((e) => [e.source, e.sourceHandle, e.targetHandle]), [['asset:m3', 'out', 'model']]);
  assert.deepEqual(into('meshy_animation').map((e) => [e.source, e.targetHandle]), [['asset:mr', 'model']]);
  assert.equal(outOf('meshy_animation').sourceHandle, 'result');
});

test('未知来源、pending 素材、指向已删素材的卡片都按规则跳过容错', () => {
  const flow = buildLabFlow({
    assets: [
      image('img'),
      { ...produced('weird', 'x', 'some_other_source', 'img') },
      { ...produced('pend', 'y', 'to_model', 'img'), status: 'pending' },
      produced('orphan', '孤儿模型', 'to_model', 'gone'),
    ],
  });
  // weird / pend 不出卡片；orphan 的源素材已被删，卡片仍画出来但没有入边
  assert.equal(flow.cardCount, 1);
  const card = flow.nodes.find((n) => n.type === 'to_model');
  assert.ok(card);
  assert.equal(flow.edges.filter((e) => e.target === card.id).length, 0);
});

test('循环依赖不会栈溢出', () => {
  const flow = buildLabFlow({
    assets: [
      produced('a', 'a', 'mesh_complete', 'b'),
      produced('b', 'b', 'mesh_complete', 'a'),
    ],
  });
  assert.equal(flow.cardCount, 2);
  assert.ok(flow.nodes.length >= 2);
});

// 端口名最容易写错，而且错了不报错——连线会找不到落点、悬在卡片外面。
// 这里把每个节点类型真正声明的 handle（抄自 nodes/*.tsx 的 <Handle id=...>）
// 钉死，重建出来的每条边都必须落在合法端口上。
const HANDLES = {
  image: { target: ['in'], source: ['image'] },
  model: { target: ['in'], source: ['out'] },
  model_part: { target: ['in'], source: ['out'] },
  decompose: { target: ['image'], source: ['parts'] },
  to_model: { target: ['image'], source: ['model'] },
  mesh_complete: { target: ['model'], source: ['result'] },
  mesh_decimate: { target: ['model'], source: ['result'] },
  texture: { target: ['model'], source: ['result'] },
  auto_rig: { target: ['model'], source: ['result'] },
  retarget: { target: ['model'], source: ['result'] },
  rig_check: { target: ['model'], source: [] },
  text2image: { target: [], source: ['image'] },
  image_ref: { target: ['image'], source: ['image'] },
};

test('每条边都落在节点真实存在的端口上', () => {
  const flow = buildLabFlow({
    assets: [
      image('img', '主角图'),
      {
        asset_id: 'gen',
        type: 'character',
        name: '生成图',
        file_path: '/tmp/gen.png',
        status: 'ready',
        params: { source: 'image_ref', prompt: 'p', reference_asset_ids: ['img'] },
        source_asset_id: 'img',
      },
      produced('p1', 'head', 'decompose', 'img', { decompose_batch_id: 'b1' }),
      produced('m1', '主角 · 2D转3D', 'to_model', 'img'),
      produced('m2', '主角 · 网格补全', 'mesh_complete', 'm1'),
      produced('m3', '主角 · 拓扑重构', 'mesh_decimate', 'm2'),
      {
        asset_id: 'm4',
        type: 'model',
        name: '主角 · 贴图',
        file_path: '/tmp/m4.glb',
        status: 'ready',
        params: { source: 'texture', prompt: '', quality: 'standard' },
        source_asset_id: 'm3',
      },
      {
        asset_id: 'm5',
        type: 'model',
        name: '主角 · 自动绑定',
        file_path: '/tmp/m5.glb',
        status: 'ready',
        params: { source: 'auto_rig', rig_type: 'biped', spec: 'tripo' },
        source_asset_id: 'm4',
      },
      {
        asset_id: 'm6',
        type: 'model',
        name: '主角 · 动画',
        file_path: '/tmp/m6.glb',
        status: 'ready',
        params: { source: 'animation_retarget', animation: 'preset:idle', animate_in_place: false },
        source_asset_id: 'm5',
      },
    ],
  });

  const typeById = new Map(flow.nodes.map((n) => [n.id, n.type]));
  assert.ok(flow.edges.length > 0);
  for (const edge of flow.edges) {
    const sourceType = typeById.get(edge.source);
    const targetType = typeById.get(edge.target);
    assert.ok(sourceType && targetType, `边的两端都必须是图里的节点: ${edge.id}`);
    assert.ok(
      HANDLES[sourceType].source.includes(edge.sourceHandle),
      `${sourceType} 没有 source 端口 ${edge.sourceHandle}（边 ${edge.id}）`
    );
    assert.ok(
      HANDLES[targetType].target.includes(edge.targetHandle),
      `${targetType} 没有 target 端口 ${edge.targetHandle}（边 ${edge.id}）`
    );
  }
});

test('生成流程图是幂等的：同一份素材跑两次得到同一张图', () => {
  const project = {
    assets: [
      image('img'),
      produced('m1', '主角 · 2D转3D', 'to_model', 'img'),
      produced('m2', '主角 · 网格补全', 'mesh_complete', 'm1'),
    ],
  };
  const first = buildLabFlow(project);
  const second = buildLabFlow(project);
  assert.deepEqual(
    second.nodes.map((n) => [n.id, n.position.x, n.position.y]),
    first.nodes.map((n) => [n.id, n.position.x, n.position.y])
  );
  assert.deepEqual(second.edges.map((e) => e.id), first.edges.map((e) => e.id));
});

// 摆位规则（用户实际提出的两条要求）：
// 1. 互不依赖的卡片竖着排成一列，好认也省宽度；
// 2. 同一张分解卡产出的部件成组铺开，不要一列排到底。
test('互不依赖的卡片竖着排在同一列', () => {
  const flow = buildLabFlow({
    assets: [
      image('img'),
      produced('m1', '2D转3D · a', 'to_model', 'img'),
      produced('m2', '2D转3D · b', 'to_model', 'img'),
      produced('m3', '2D转3D · c', 'to_model', 'img'),
    ],
  });
  const cards = flow.nodes.filter((n) => n.type === 'to_model');
  assert.equal(cards.length, 3);
  assert.equal(new Set(cards.map((n) => n.position.x)).size, 1, '三张卡片应占同一列');
  assert.equal(new Set(cards.map((n) => n.position.y)).size, 3, '三张卡片应各占一行');
});

test('一次分解的 8 个部件铺成 4 列 × 2 行', () => {
  const assets = [image('img')];
  for (let i = 0; i < 8; i += 1) {
    assets.push(produced(`p${i}`, `part${i}`, 'decompose', 'img', { decompose_batch_id: 'b1' }));
  }
  const flow = buildLabFlow({ assets });
  const parts = flow.nodes.filter((n) => n.type === 'model_part');
  assert.equal(parts.length, 8);
  const xs = [...new Set(parts.map((n) => n.position.x))].sort((a, b) => a - b);
  const ys = [...new Set(parts.map((n) => n.position.y))].sort((a, b) => a - b);
  assert.equal(xs.length, 4, '部件应铺成 4 列');
  assert.equal(ys.length, 2, '部件应铺成 2 行');
  // 先横着填：前 4 个在第一行、后 4 个在第二行
  const firstFour = parts.slice(0, 4);
  assert.equal(new Set(firstFour.map((n) => n.position.y)).size, 1);
  assert.deepEqual(
    firstFour.map((n) => n.position.x),
    xs
  );
});

const refined = (id, name, source, sourceAssetId, params = {}) => ({
  asset_id: id,
  type: 'model',
  name,
  file_path: `/tmp/${id}.glb`,
  status: 'ready',
  params: { source, ...params },
  source_asset_id: sourceAssetId,
});

test('精修：模型清理卡片还原卡片设置，两次清理各画一张卡片', () => {
  const flow = buildLabFlow({
    assets: [
      refined('m', '角色', 'meshy_to_3d', null),
      refined('c1', '角色 · 模型清理', 'blender_cleanup', 'm', { height: 1.7, rotate_deg: 90, repair: false }),
      refined('c2', '角色 · 模型清理', 'blender_cleanup', 'm', {}),
    ],
  });
  const cards = flow.nodes.filter((n) => n.type === 'blender_cleanup');
  assert.equal(cards.length, 2);
  const first = cards.find((n) => n.id.endsWith(':c1'));
  assert.deepEqual(
    { height: first.data.height, rotateDeg: first.data.rotateDeg, repair: first.data.repair, status: first.data.status },
    { height: 1.7, rotateDeg: 90, repair: false, status: 'success' }
  );
  const second = cards.find((n) => n.id.endsWith(':c2'));
  assert.deepEqual(
    { height: second.data.height, rotateDeg: second.data.rotateDeg, ground: second.data.ground, repair: second.data.repair },
    { height: 0, rotateDeg: 0, ground: true, repair: true }
  );
});

test('摩天轮旋转：卡片还原吊舱数量、周期和吊舱水平，产出标记为带动作', () => {
  const flow = buildLabFlow({
    assets: [
      refined('w', '摩天轮 · 2D转3D', 'to_model', null),
      refined('s', '摩天轮 · 2D转3D · 摩天轮旋转', 'wheel_spin', 'w', { capsules: 28, period: 30, level: false, clips: ['spin'] }),
    ],
  });
  const card = flow.nodes.find((n) => n.type === 'wheel_spin');
  assert.ok(card);
  assert.deepEqual(
    { capsules: card.data.capsules, period: card.data.period, level: card.data.level, status: card.data.status },
    { capsules: 28, period: 30, level: false, status: 'success' }
  );
  assert.ok(flow.edges.some((e) => e.source === 'asset:w' && e.target === card.id && e.targetHandle === 'model'));
  const output = flow.nodes.find((n) => n.id === 'asset:s');
  assert.equal(output.data.hasClips, true);
});

test('持杖行走：卡片还原持杖手、节奏和步幅，产出带骨骼和动作标记', () => {
  const flow = buildLabFlow({
    assets: [
      refined('r', '守护神 · 自动绑定', 'auto_rig', null),
      refined('w', '守护神 · 自动绑定 · 持杖行走', 'staff_walk', 'r', { hand: 'right', seconds: 1.5, stride: 0.46, clips: ['walk'], joints: 23 }),
      refined('d', '守护神 · 自动绑定 · 持杖行走', 'staff_walk', 'r', {}),
    ],
  });
  const settings = (id) => {
    const { hand, seconds, stride, status } = flow.nodes.find((n) => n.type === 'staff_walk' && n.id.endsWith(`:${id}`)).data;
    return { hand, seconds, stride, status };
  };
  assert.deepEqual(settings('w'), { hand: 'right', seconds: 1.5, stride: 0.46, status: 'success' });
  assert.deepEqual(settings('d'), { hand: 'auto', seconds: 1.25, stride: 0.36, status: 'success' });
  const output = flow.nodes.find((n) => n.id === 'asset:w');
  assert.equal(output.data.skinned, true);
  assert.equal(output.data.hasClips, true);
});

test('精修：动作合并卡片接回每个输入模型，产出带骨骼和动作标记', () => {
  const flow = buildLabFlow({
    assets: [
      refined('a', '动作 A', 'meshy_animation', null, { clips: ['Idle'], joints: 28 }),
      refined('b', '动作 B', 'meshy_animation', null, { clips: ['Walk'], joints: 28 }),
      refined('mg', '角色 · 动作合并 2 段', 'action_merge', 'a', {
        reference_asset_ids: ['a', 'b'],
        clips: ['Idle', 'Walk'],
        joints: 28,
      }),
    ],
  });
  const card = flow.nodes.find((n) => n.type === 'action_merge');
  assert.ok(card);
  const inputs = flow.edges.filter((e) => e.target === card.id).map((e) => [e.source, e.targetHandle]);
  assert.deepEqual(inputs, [
    ['asset:a', 'model'],
    ['asset:b', 'model'],
  ]);
  const output = flow.nodes.find((n) => n.id === 'asset:mg');
  assert.equal(output.data.skinned, true);
  assert.equal(output.data.hasClips, true);
});

test('动作编辑卡片接回源模型，还原后重新读取片段；拓扑重构还原目标面数', () => {
  const flow = buildLabFlow({
    assets: [
      refined('a', '角色 · 动作库', 'meshy_animation', null, { clips: ['Idle', 'Wave'], joints: 28 }),
      refined('e', '角色 · 动作编辑 1 段', 'clip_edit', 'a', { clips: ['Wave'], joints: 28 }),
      refined('d', '角色 · 拓扑重构', 'mesh_decimate', 'a', { face_limit: 15000 }),
    ],
  });
  const edit = flow.nodes.find((n) => n.type === 'clip_edit');
  assert.ok(edit);
  assert.deepEqual(edit.data.clips, []);
  assert.equal(edit.data.status, 'success');
  assert.ok(flow.edges.some((e) => e.source === 'asset:a' && e.target === edit.id && e.targetHandle === 'model'));
  const decimate = flow.nodes.find((n) => n.type === 'mesh_decimate');
  assert.equal(decimate.data.faceLimit, 15000);
});
