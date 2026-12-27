# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""游戏模式的 RPC 处理器（``game.*``）.

与 ``director_manager.DirectorManager`` 同构：一个方法一个处理器，返回可直接
序列化的 dict。P0 范围（设计 D-20261107-1637 第 8 节）：项目生命周期、脚手架、
素材登记、文件工作区读写、桥接状态；D-20261116-1047-game-workshop-lab 在此
基础上加了素材分解（Tripo3D）与实验室画布持久化。
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from jiuwenswarm.server.runtime.game.game_item_decompose import (
    MAX_FACE_LIMIT,
    MIN_FACE_LIMIT,
    GameItemDecompose,
    GameItemDecomposeError,
)
from jiuwenswarm.server.runtime.game.game_item_mesh_ops import (
    DECIMATE_FACE_LIMITS,
    MESH_COMPLETE_STAGE_SEGMENT,
    GameItemMeshOps,
    GameItemMeshOpsError,
)
from jiuwenswarm.server.runtime.game.game_item_texture import (
    DEFAULT_TEXTURE_QUALITY,
    GameItemTexture,
    GameItemTextureError,
)
from jiuwenswarm.server.runtime.game.game_item_animation import (
    DEFAULT_RIG_SPEC,
    DEFAULT_RIG_TYPE,
    RIG_MODEL_VERSION,
    GameItemAnimation,
    GameItemAnimationError,
)
from jiuwenswarm.server.runtime.game.game_item_meshy import (
    DEFAULT_DURATION,
    DEFAULT_IMAGE_MODEL,
    DEFAULT_MOTION_MODE,
    DEFAULT_POLYCOUNT,
    RIG_REUSE_MARGIN_MS,
    SKELETON,
    GameItemMeshy,
    GameItemMeshyError,
    check_action_ids,
)
from jiuwenswarm.server.runtime.game.game_item_blender import (
    GameItemBlenderError,
    blender_status,
    STAFF_WALK_SCRIPT,
    WHEEL_SPIN_SCRIPT,
    check_cleanup_options,
    check_staff_walk_options,
    check_wheel_spin_options,
    find_blender,
    run_blender_job,
)
from jiuwenswarm.server.runtime.game.game_glb import (
    ClipPlan,
    GlbError,
    clip_info,
    edit_clips,
    glb_stats,
    merge_actions,
    merge_clips,
    normalize_transform,
    rename_clips,
)
from jiuwenswarm.server.runtime.game.game_export import (
    GameExportError,
    check_model,
    export_model,
    parse_spec,
    resolve_target,
)
from jiuwenswarm.server.runtime.game.game_store import (
    GAME_ASSET_TYPES,
    GameAsset,
    GameProject,
    GameStore,
    get_project_assets_dir,
    get_project_dir,
)
from jiuwenswarm.agents.harness.common.tools.edit_chat_tools import (
    edit_chat_configured,
    edit_chat_enabled,
)

from jiuwenswarm.server.runtime.game.godot_bridge import GodotBridge
from jiuwenswarm.server.runtime.game.game_lab_chat import GameLabChat
from jiuwenswarm.server.runtime.game.game_scaffold import scaffold_home_town

logger = logging.getLogger(__name__)

# 代码工作区只暴露工程内这些后缀，避免把任意文件当代码编辑。
_EDITABLE_SUFFIXES = {".gd", ".cs", ".tscn", ".tres", ".godot", ".json", ".cfg", ".md", ".txt"}
_MAX_READ_BYTES = 512 * 1024


class GameRpcError(Exception):
    """带 code 的 RPC 失败，与导演模式的错误形状保持一致."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


# Model refining cards (game_item_blender.py), by asset ``params.source``.
_REFINE_LABELS = {
    "blender_cleanup": "模型清理",
    "action_merge": "动作合并",
    "clip_edit": "动作编辑",
    "wheel_spin": "摩天轮旋转",
    "staff_walk": "持杖行走",
}
MAX_MERGE_INPUTS = 20
# Text / video to motion: readable clip names (Meshy names clips after task ids).
CLIP_NAME_MAX_CHARS = 40
_DEFAULT_CLIP_WORDS = 4
_DEFAULT_CLIP_CHARS = 12


def _clip_name(raw: Any) -> str:
    """Validate an optional clip name from a motion card.

    Raises:
        GameRpcError: The name is longer than ``CLIP_NAME_MAX_CHARS``.
    """
    name = " ".join(str(raw or "").split())
    if len(name) > CLIP_NAME_MAX_CHARS:
        raise GameRpcError("INVALID_PARAMS", f"动作名称不能超过 {CLIP_NAME_MAX_CHARS} 个字符")
    return name


def _default_clip_name(text: str) -> str:
    """A short clip name from a prompt or video name: the first few words
    (or characters, for text without spaces), letters and digits only."""
    cleaned = "".join(ch if ch.isalnum() else " " for ch in text)
    words = cleaned.split()
    if not words:
        return "Motion"
    if not text.isascii():
        # Chinese and similar prompts: the first phrase, cut short.
        return words[0][:_DEFAULT_CLIP_CHARS]
    return " ".join(w.capitalize() for w in words[:_DEFAULT_CLIP_WORDS])[:CLIP_NAME_MAX_CHARS]

# Meshy cards, by asset ``params.source``.
_MESHY_LABELS = {
    "meshy_image": "Meshy 生图",
    "meshy_to_3d": "Meshy 图转3D",
    "meshy_rig": "Meshy 绑定",
    "meshy_animation": "Meshy 动作库",
    "text_to_motion": "文字转动作",
    "video_to_motion": "视频转动作",
}


def _parse_face_limit(value: Any) -> int | None:
    """Read the optional 2D-to-3D ``face_limit``; empty means adaptive.

    Raises:
        GameRpcError: The value is not a whole number within Tripo3D's range.
    """
    if value in (None, "", 0):
        return None
    try:
        face_limit = int(value)
    except (TypeError, ValueError) as exc:
        raise GameRpcError("INVALID_PARAMS", f"face_limit 必须是整数: {value!r}") from exc
    if isinstance(value, float) and value != face_limit:
        raise GameRpcError("INVALID_PARAMS", f"face_limit 必须是整数: {value!r}")
    if not MIN_FACE_LIMIT <= face_limit <= MAX_FACE_LIMIT:
        raise GameRpcError(
            "INVALID_PARAMS",
            f"face_limit 需在 {MIN_FACE_LIMIT} 到 {MAX_FACE_LIMIT} 之间: {face_limit}",
        )
    return face_limit


class GameManager:
    """游戏模式处理器集合；由 AgentServer 在构造时持有."""

    def __init__(self) -> None:
        self._store = GameStore()
        self._bridge = GodotBridge()
        self._decompose = GameItemDecompose()
        self._mesh_ops = GameItemMeshOps()
        self._texture = GameItemTexture()
        self._animation = GameItemAnimation()
        self._lab_chat = GameLabChat()
        self._meshy = GameItemMeshy()
        # Running local refine jobs (Blender or built-in), by placeholder asset id.
        self._refine_jobs: dict[str, asyncio.Task] = {}

    # ------------------------------------------------------------------
    # 项目
    # ------------------------------------------------------------------
    def _require_project(self, project_id: str) -> GameProject:
        if not project_id:
            raise GameRpcError("INVALID_PARAMS", "缺少 project_id")
        project = self._store.get_project(project_id)
        if project is None:
            raise GameRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")
        return project

    async def handle_game_projects_list(self, params: dict) -> dict:
        return {"projects": [p.to_dict() for p in self._store.list_projects()]}

    async def handle_game_projects_create(self, params: dict) -> dict:
        name = str(params.get("name") or "").strip()
        if not name:
            raise GameRpcError("INVALID_PARAMS", "缺少项目名称")
        project = self._store.create_project(name)
        return {"project": project.to_dict()}

    async def handle_game_projects_get(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        return {"project": project.to_dict()}

    async def handle_game_projects_rename(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        name = str(params.get("name") or "").strip()
        if not name:
            raise GameRpcError("INVALID_PARAMS", "缺少项目名称")
        self._require_project(project_id)
        return {"project": self._store.update_project(project_id, name=name).to_dict()}

    async def handle_game_projects_delete(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        self._require_project(project_id)
        self._store.delete_project(project_id)
        # 尽力删除工程目录；失败只记日志，元数据删除已经生效。
        try:
            project_dir = get_project_dir(project_id)
            if project_dir.exists():
                shutil.rmtree(project_dir, ignore_errors=True)
        except OSError:
            logger.exception("[game] 删除工程目录失败: %s", project_id)
        return {"deleted": project_id}

    async def handle_game_projects_scaffold(self, params: dict) -> dict:
        """生成/修复最小可运行 Godot 工程（幂等）."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        project_dir = get_project_dir(project.project_id)
        project_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        created = self._bridge.scaffold(project_dir, project.name)
        status = "scaffolded" if (project_dir / "project.godot").is_file() else project.status
        project = self._store.update_project(project.project_id, status=status)
        return {"project": project.to_dict(), "created": created}

    async def handle_game_projects_build_2d(self, params: dict) -> dict:
        """生成 2D 主城工程（森林冒险形态：主城 + 五个入口 + 灵宠卡）."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        project_dir = get_project_dir(project.project_id)
        project_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        created = scaffold_home_town(project_dir, project.name, project.assets)
        project = self._store.update_project(project.project_id, status="scaffolded")
        return {"project": project.to_dict(), "created": created}

    # ------------------------------------------------------------------
    # 素材
    # ------------------------------------------------------------------
    async def handle_game_assets_list(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        if project_id:
            project = self._require_project(project_id)
            assets = [a.to_dict() for a in project.assets]
        else:
            assets = [a.to_dict() for p in self._store.list_projects() for a in p.assets]
        return {
            "assets": assets,
            "types": list(GAME_ASSET_TYPES),
        }

    async def handle_game_assets_import(self, params: dict) -> dict:
        """把已有文件登记为项目素材（生成工具的产物或用户上传）."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        file_path = str(params.get("file_path") or "").strip()
        asset_type = str(params.get("type") or "").strip() or "prop"
        if not file_path:
            raise GameRpcError("INVALID_PARAMS", "缺少 file_path")
        if asset_type not in GAME_ASSET_TYPES:
            raise GameRpcError(
                "INVALID_PARAMS",
                f"不支持的素材类型 {asset_type}；可选：{', '.join(GAME_ASSET_TYPES)}",
            )
        source = Path(file_path)
        if not source.is_file():
            raise GameRpcError("INVALID_PARAMS", f"文件不存在: {file_path}")
        name = str(params.get("name") or "").strip() or source.stem
        asset = GameAsset(
            asset_id=f"gasset_{source.stem[:12]}_{abs(hash(str(source))) % 10**6:06d}",
            type=asset_type,
            name=name,
            file_path=str(source),
            params={"source": "import"},
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "asset": asset.to_dict()}

    async def handle_game_assets_generate(self, params: dict) -> dict:
        """用 ``generate_visual``/``generate_video`` 生成一张/一段游戏素材
        并登记到项目.

        与导演模式的生成卡同理：参数已由前端完全确定，再走一次 LLM 回合只会
        增加延迟与不确定性，所以这里直接调工具函数。``video`` 类目复用
        导演模式已验证的 ``generate_video``（D-03），不等 Godot-MCP 落地。

        实验室的「文生图 / 图生图」卡片也走这一个 RPC：``source`` 只标记
        素材由哪张卡片产出（``text2image`` / ``image_ref``），供「生成实验室
        流程图」还原卡片；不传时保持创作页原来的 ``generate``。``image_ref``
        的参考图用 ``reference_asset_ids`` 传素材 id，在这里解析成文件路径，
        与导演模式同一套取舍（显式连线优先于直接传路径）。
        """
        project = self._require_project(str(params.get("project_id") or "").strip())
        prompt = str(params.get("prompt") or "").strip()
        asset_type = str(params.get("type") or "").strip() or "character"
        source = str(params.get("source") or "").strip()
        if not prompt:
            raise GameRpcError("INVALID_PARAMS", "缺少 prompt")
        if asset_type not in GAME_ASSET_TYPES:
            raise GameRpcError(
                "INVALID_PARAMS",
                f"不支持的素材类型 {asset_type}；可选：{', '.join(GAME_ASSET_TYPES)}",
            )

        reference_asset_ids = [
            str(aid).strip() for aid in (params.get("reference_asset_ids") or []) if str(aid).strip()
        ]
        reference_image_paths = [str(p) for p in (params.get("reference_image_paths") or []) if p]

        from jiuwenswarm.server.runtime.director.director_manager import (
            _parse_generation_result,
        )

        if reference_asset_ids:
            if asset_type == "video":
                raise GameRpcError("INVALID_PARAMS", "视频生成不接受参考图素材")
            by_id = {a.asset_id: a for a in project.assets}
            missing = [
                aid
                for aid in reference_asset_ids
                if aid not in by_id or by_id[aid].status != "ready" or not by_id[aid].file_path
            ]
            if missing:
                raise GameRpcError(
                    "INVALID_PARAMS", f"参考图素材不存在或未就绪: {', '.join(missing)}"
                )
            reference_image_paths = [str(by_id[aid].file_path) for aid in reference_asset_ids]

        save_dir = str(get_project_assets_dir(project.project_id))
        if asset_type == "video":
            from jiuwenswarm.agents.harness.common.tools.video_gen_tools import (
                video_gen_configured,
                video_gen_enabled,
            )

            if not (video_gen_enabled() and video_gen_configured()):
                raise GameRpcError("NOT_CONFIGURED", "视频生成未配置，请先在设置中配置「视频处理」")

            from jiuwenswarm.agents.harness.common.tools.video_gen_tools import generate_video

            result_str = await generate_video._func(
                prompt=prompt,
                aspect_ratio=str(params.get("aspect_ratio") or "16:9"),
                resolution=str(params.get("resolution") or "720p"),
                duration_seconds=int(params.get("duration_seconds") or 5),
                save_dir=save_dir,
            )
        else:
            from jiuwenswarm.agents.harness.common.tools.visual_gen_tools import generate_visual

            result_str = await generate_visual._func(
                prompt=prompt,
                aspect_ratio=str(params.get("aspect_ratio") or "1:1"),
                resolution=str(params.get("resolution") or "1k"),
                reference_image_paths=reference_image_paths or None,
                save_dir=save_dir,
            )
        parsed = _parse_generation_result(result_str)
        name = str(params.get("name") or "").strip() or prompt[:24]
        gen_params: dict[str, Any] = {"source": source or "generate", "prompt": prompt}
        if reference_image_paths:
            gen_params["reference_image_paths"] = reference_image_paths
        if reference_asset_ids:
            gen_params["reference_asset_ids"] = reference_asset_ids
        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type=asset_type,
            name=name,
            file_path=parsed.get("file_path"),
            status=parsed["status"],
            params=gen_params,
            # 图生图的产出指回第一张参考图（与 2D 转 3D 的 source_asset_id
            # 同一含义）；文生图没有来源素材，保持 None。
            source_asset_id=reference_asset_ids[0] if reference_asset_ids else None,
        )
        project = self._store.append_asset(project.project_id, asset)
        payload = {"project": project.to_dict(), "asset": asset.to_dict()}
        if parsed["status"] == "failed":
            payload["error"] = parsed.get("error") or result_str
        return payload

    async def handle_game_assets_delete(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        asset_id = str(params.get("asset_id") or "").strip()
        decompose_batch_id = str(params.get("decompose_batch_id") or "").strip()
        if decompose_batch_id:
            # 整批删除同一次分解产出的所有部件（D-06），不要求逐个点掉。
            return {
                "project": self._store.delete_assets_by_batch(
                    project.project_id, decompose_batch_id
                ).to_dict()
            }
        if not any(a.asset_id == asset_id for a in project.assets):
            raise GameRpcError("ASSET_NOT_FOUND", f"未找到素材: {asset_id}")
        return {"project": self._store.delete_asset(project.project_id, asset_id).to_dict()}

    # ------------------------------------------------------------------
    # 素材分解（Tripo3D，D-20261116-1047-game-workshop-lab D-04/D-06）
    # ------------------------------------------------------------------
    async def handle_game_assets_decompose(self, params: dict) -> dict:
        """提交一次分解：源素材必须是「角色」或「世界」类目下已就绪的图片
        素材。与导演模式的 video_bridge/视频生成一致——这里只提交任务、
        落一个 pending 占位素材，真正的产物由 check_status 轮询拿回来。
        """
        project = self._require_project(str(params.get("project_id") or "").strip())
        source_asset_id = str(params.get("source_asset_id") or "").strip()
        if not source_asset_id:
            raise GameRpcError("INVALID_PARAMS", "缺少 source_asset_id")
        source = next((a for a in project.assets if a.asset_id == source_asset_id), None)
        if source is None or source.type not in ("character", "world") or source.status != "ready" or not source.file_path:
            raise GameRpcError(
                "INVALID_PARAMS", "分解需要先选中一个已就绪的「角色」或「世界」类目图片素材"
            )
        hint = str(params.get("hint") or "").strip() or None
        granularity = str(params.get("granularity") or "medium").strip()

        try:
            task_id = await self._decompose.submit(source.file_path, hint=hint, granularity=granularity)
        except GameItemDecomposeError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc

        decompose_batch_id = f"gbatch_{secrets.token_hex(4)}"
        placeholder = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model_part",
            name=f"分解中…（来自 {source.name}）",
            status="pending",
            params={"source": "decompose", "job_id": task_id},
            source_asset_id=source_asset_id,
            decompose_batch_id=decompose_batch_id,
        )
        project = self._store.append_asset(project.project_id, placeholder)
        return {
            "project": project.to_dict(),
            "placeholder_asset_id": placeholder.asset_id,
            "decompose_batch_id": decompose_batch_id,
            "job_id": task_id,
        }

    async def handle_game_assets_decompose_check_status(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        placeholder_asset_id = str(params.get("placeholder_asset_id") or "").strip()
        job_id = str(params.get("job_id") or "").strip()
        decompose_batch_id = str(params.get("decompose_batch_id") or "").strip()
        if not (placeholder_asset_id and job_id and decompose_batch_id):
            raise GameRpcError(
                "INVALID_PARAMS", "缺少 placeholder_asset_id / job_id / decompose_batch_id"
            )

        save_dir = str(get_project_assets_dir(project.project_id))
        status = await self._decompose.poll(job_id, save_dir=save_dir)

        if status.status == "pending":
            return {"project": project.to_dict(), "status": "pending"}

        # 先从仍带着占位素材的 project 里取出 source_asset_id，再删占位——
        # 占位无论成功还是失败都要清掉：成功时被真正的部件素材替换，失败时
        # 不留一个永远 pending 的孤儿。
        source_asset_id = next(
            (a.source_asset_id for a in project.assets if a.asset_id == placeholder_asset_id),
            None,
        )
        project = self._store.delete_asset(project.project_id, placeholder_asset_id)

        if status.status == "failed":
            return {"project": project.to_dict(), "status": "failed", "error": status.error}

        created_assets: list[dict[str, Any]] = []
        for part in status.parts:
            asset = GameAsset(
                asset_id=f"gasset_{secrets.token_hex(4)}",
                type="model_part",
                name=part.name,
                file_path=part.file_path,
                status="ready",
                params={"source": "decompose", "rendered_image_path": part.rendered_image_path},
                source_asset_id=source_asset_id,
                decompose_batch_id=decompose_batch_id,
            )
            project = self._store.append_asset(project.project_id, asset)
            created_assets.append(asset.to_dict())
        return {"project": project.to_dict(), "status": "success", "assets": created_assets}

    # ------------------------------------------------------------------
    # 2D 转 3D（Tripo3D image-to-model，单体模型，不分部件）
    # ------------------------------------------------------------------
    async def handle_game_assets_to_model(self, params: dict) -> dict:
        """提交一次 2D 转 3D：源素材必须是「角色」或「世界」类目下已就绪的
        图片素材。与分解同一套取舍——这里只提交任务、落一个 pending 占位
        素材，真正的产物由 check_status 轮询拿回来。
        """
        project = self._require_project(str(params.get("project_id") or "").strip())
        source_asset_id = str(params.get("source_asset_id") or "").strip()
        if not source_asset_id:
            raise GameRpcError("INVALID_PARAMS", "缺少 source_asset_id")
        source = next((a for a in project.assets if a.asset_id == source_asset_id), None)
        if source is None or source.type not in ("character", "world") or source.status != "ready" or not source.file_path:
            raise GameRpcError(
                "INVALID_PARAMS", "2D 转 3D 需要先选中一个已就绪的「角色」或「世界」类目图片素材"
            )

        face_limit = _parse_face_limit(params.get("face_limit"))

        try:
            task_id = await self._decompose.submit_to_model(source.file_path, face_limit=face_limit)
        except GameItemDecomposeError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc

        placeholder_params: dict[str, Any] = {"source": "to_model", "job_id": task_id}
        if face_limit is not None:
            placeholder_params["face_limit"] = face_limit
        placeholder = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"2D转3D 中…（来自 {source.name}）",
            status="pending",
            params=placeholder_params,
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, placeholder)
        return {
            "project": project.to_dict(),
            "placeholder_asset_id": placeholder.asset_id,
            "job_id": task_id,
        }

    async def handle_game_assets_to_model_check_status(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        placeholder_asset_id = str(params.get("placeholder_asset_id") or "").strip()
        job_id = str(params.get("job_id") or "").strip()
        if not (placeholder_asset_id and job_id):
            raise GameRpcError("INVALID_PARAMS", "缺少 placeholder_asset_id / job_id")

        save_dir = str(get_project_assets_dir(project.project_id))
        status = await self._decompose.poll_to_model(job_id, save_dir=save_dir)

        if status.status == "pending":
            return {"project": project.to_dict(), "status": "pending"}

        # 同分解一样：先从仍带着占位素材的 project 里取出源信息，再删占位。
        source = next(
            (a for a in project.assets if a.asset_id == placeholder_asset_id),
            None,
        )
        source_asset_id = source.source_asset_id if source else None
        source_name = source.name.removeprefix("2D转3D 中…（来自 ").removesuffix("）") if source else ""
        face_limit = (source.params or {}).get("face_limit") if source else None
        project = self._store.delete_asset(project.project_id, placeholder_asset_id)

        if status.status == "failed":
            return {"project": project.to_dict(), "status": "failed", "error": status.error}

        result_params: dict[str, Any] = {"source": "to_model"}
        if face_limit is not None:
            result_params["face_limit"] = face_limit
        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"{source_name} · 2D转3D" if source_name else "2D转3D 模型",
            file_path=status.model_file_path,
            status="ready",
            params=result_params,
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "status": "success", "asset": asset.to_dict()}

    # ------------------------------------------------------------------
    # 网格补全 / 拓扑重构（Tripo3D mesh/complete、mesh/decimate；输入都是
    # 一个已存在的 3D 模型素材，不是图片——与分解/2D 转 3D 的来源类目相反）
    # ------------------------------------------------------------------
    def _require_model_source(self, project: GameProject, source_asset_id: str, *, action: str) -> GameAsset:
        if not source_asset_id:
            raise GameRpcError("INVALID_PARAMS", "缺少 source_asset_id")
        source = next((a for a in project.assets if a.asset_id == source_asset_id), None)
        if source is None or source.type not in ("model", "model_part") or source.status != "ready" or not source.file_path:
            raise GameRpcError("INVALID_PARAMS", f"{action}需要先选中一个已就绪的 3D 模型素材")
        return source

    async def handle_game_assets_mesh_complete(self, params: dict) -> dict:
        """提交一次网格补全：源素材必须是已就绪的模型/部件素材。补全是两段式
        流水线（先 mesh/segment 再 mesh/complete，见
        ``game_item_mesh_ops.py`` 模块注释），占位素材的 params 里记着当前
        处于哪一段（``stage``）与该段对应的 Tripo3D task_id，供 check_status
        轮询时推进。
        """
        project = self._require_project(str(params.get("project_id") or "").strip())
        source_asset_id = str(params.get("source_asset_id") or "").strip()
        source = self._require_model_source(project, source_asset_id, action="网格补全")

        try:
            task_id = await self._mesh_ops.submit_mesh_complete(source.file_path)
        except GameItemMeshOpsError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc

        placeholder = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"网格补全中…（来自 {source.name}）",
            status="pending",
            params={"source": "mesh_complete", "stage": MESH_COMPLETE_STAGE_SEGMENT, "job_id": task_id},
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, placeholder)
        return {
            "project": project.to_dict(),
            "placeholder_asset_id": placeholder.asset_id,
            "job_id": task_id,
        }

    async def handle_game_assets_mesh_complete_check_status(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        placeholder_asset_id = str(params.get("placeholder_asset_id") or "").strip()
        if not placeholder_asset_id:
            raise GameRpcError("INVALID_PARAMS", "缺少 placeholder_asset_id")
        placeholder = next((a for a in project.assets if a.asset_id == placeholder_asset_id), None)
        if placeholder is None:
            raise GameRpcError("ASSET_NOT_FOUND", f"未找到占位素材: {placeholder_asset_id}")
        # 当前阶段/task_id 永远以占位素材自己持久化的 params 为准——不信
        # 前端传回来的 job_id，这样即使服务在两段之间重启，也能从正确的
        # 阶段继续轮询（见 game_item_mesh_ops.py 模块注释）。
        stage = str(placeholder.params.get("stage") or MESH_COMPLETE_STAGE_SEGMENT)
        task_id = str(placeholder.params.get("job_id") or "")
        if not task_id:
            raise GameRpcError("INVALID_PARAMS", "占位素材缺少 job_id")

        save_dir = str(get_project_assets_dir(project.project_id))
        status = await self._mesh_ops.poll_mesh_complete(task_id, stage, save_dir=save_dir)

        if status.status == "pending":
            if status.stage and status.task_id and (status.stage != stage or status.task_id != task_id):
                project = self._store.update_asset(
                    project.project_id,
                    placeholder_asset_id,
                    params={**placeholder.params, "stage": status.stage, "job_id": status.task_id},
                )
            return {"project": project.to_dict(), "status": "pending"}

        source_asset_id = placeholder.source_asset_id
        source_name = placeholder.name.removeprefix("网格补全中…（来自 ").removesuffix("）")
        project = self._store.delete_asset(project.project_id, placeholder_asset_id)

        if status.status == "failed":
            return {"project": project.to_dict(), "status": "failed", "error": status.error}

        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"{source_name} · 网格补全" if source_name else "网格补全模型",
            file_path=status.model_file_path,
            status="ready",
            params={"source": "mesh_complete"},
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "status": "success", "asset": asset.to_dict()}

    async def handle_game_assets_mesh_decimate(self, params: dict) -> dict:
        """提交一次拓扑重构：单段流水线，与 2D 转 3D 同构（见
        ``game_item_mesh_ops.submit_mesh_decimate``）。"""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source_asset_id = str(params.get("source_asset_id") or "").strip()
        source = self._require_model_source(project, source_asset_id, action="拓扑重构")
        face_limit = params.get("face_limit")
        if face_limit in (None, "", 0):
            face_limit = None
        elif isinstance(face_limit, bool) or not isinstance(face_limit, int) or face_limit not in DECIMATE_FACE_LIMITS:
            raise GameRpcError("INVALID_PARAMS", f"目标面数只能是 {', '.join(map(str, DECIMATE_FACE_LIMITS))}，或留空自动")

        try:
            task_id = await self._mesh_ops.submit_mesh_decimate(source.file_path, face_limit=face_limit)
        except GameItemMeshOpsError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc

        placeholder = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"拓扑重构中…（来自 {source.name}）",
            status="pending",
            params={"source": "mesh_decimate", "job_id": task_id, **({"face_limit": face_limit} if face_limit else {})},
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, placeholder)
        return {
            "project": project.to_dict(),
            "placeholder_asset_id": placeholder.asset_id,
            "job_id": task_id,
        }

    async def handle_game_assets_mesh_decimate_check_status(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        placeholder_asset_id = str(params.get("placeholder_asset_id") or "").strip()
        job_id = str(params.get("job_id") or "").strip()
        if not (placeholder_asset_id and job_id):
            raise GameRpcError("INVALID_PARAMS", "缺少 placeholder_asset_id / job_id")

        save_dir = str(get_project_assets_dir(project.project_id))
        status = await self._mesh_ops.poll_mesh_decimate(job_id, save_dir=save_dir)

        if status.status == "pending":
            return {"project": project.to_dict(), "status": "pending"}

        source = next((a for a in project.assets if a.asset_id == placeholder_asset_id), None)
        source_asset_id = source.source_asset_id if source else None
        source_name = (
            source.name.removeprefix("拓扑重构中…（来自 ").removesuffix("）") if source else ""
        )
        project = self._store.delete_asset(project.project_id, placeholder_asset_id)

        if status.status == "failed":
            return {"project": project.to_dict(), "status": "failed", "error": status.error}

        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"{source_name} · 拓扑重构" if source_name else "拓扑重构模型",
            file_path=status.model_file_path,
            status="ready",
            params={"source": "mesh_decimate", **({"face_limit": source.params["face_limit"]} if source and source.params.get("face_limit") else {})},
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "status": "success", "asset": asset.to_dict()}

    # ------------------------------------------------------------------
    # 纹理贴图（Tripo3D models/texture；输入是已就绪的模型，产出新模型）
    # ------------------------------------------------------------------
    async def handle_game_assets_texture(self, params: dict) -> dict:
        """提交一次纹理贴图：源素材必须是已就绪的 3D 模型/部件。

        与拓扑重构同构（单段流水线，见 ``game_item_texture.py``）：只有提交
        与轮询两个 RPC，可选项是风格提示词与贴图质量。
        """
        project = self._require_project(str(params.get("project_id") or "").strip())
        source_asset_id = str(params.get("source_asset_id") or "").strip()
        source = self._require_model_source(project, source_asset_id, action="纹理贴图")
        prompt = str(params.get("prompt") or "").strip() or None
        quality = str(params.get("quality") or DEFAULT_TEXTURE_QUALITY).strip()

        try:
            task_id = await self._texture.submit(source.file_path, prompt=prompt, quality=quality)
        except GameItemTextureError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc

        placeholder = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"贴图中…（来自 {source.name}）",
            status="pending",
            params={
                "source": "texture",
                "job_id": task_id,
                "prompt": prompt or "",
                "quality": quality,
                # 上游如果已经绑定过（自动绑定 -> 贴图），把绑定 task_id
                # 一路带下去，后面的动画重定向仍然拿得到它（见
                # game_item_animation.py 对 retarget input 的要求）。
                "rig_task_id": str(source.params.get("rig_task_id") or ""),
            },
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, placeholder)
        return {
            "project": project.to_dict(),
            "placeholder_asset_id": placeholder.asset_id,
            "job_id": task_id,
        }

    async def handle_game_assets_texture_check_status(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        placeholder_asset_id = str(params.get("placeholder_asset_id") or "").strip()
        job_id = str(params.get("job_id") or "").strip()
        if not (placeholder_asset_id and job_id):
            raise GameRpcError("INVALID_PARAMS", "缺少 placeholder_asset_id / job_id")

        save_dir = str(get_project_assets_dir(project.project_id))
        status = await self._texture.poll(job_id, save_dir=save_dir)

        if status.status == "pending":
            return {"project": project.to_dict(), "status": "pending"}

        source = next((a for a in project.assets if a.asset_id == placeholder_asset_id), None)
        source_asset_id = source.source_asset_id if source else None
        prompt = str((source.params if source else {}).get("prompt") or "")
        quality = str((source.params if source else {}).get("quality") or DEFAULT_TEXTURE_QUALITY)
        rig_task_id = str((source.params if source else {}).get("rig_task_id") or "")
        source_name = source.name.removeprefix("贴图中…（来自 ").removesuffix("）") if source else ""
        project = self._store.delete_asset(project.project_id, placeholder_asset_id)

        if status.status == "failed":
            return {"project": project.to_dict(), "status": "failed", "error": status.error}

        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"{source_name} · 贴图" if source_name else "贴图模型",
            file_path=status.model_file_path,
            status="ready",
            params={
                "source": "texture",
                "prompt": prompt,
                "quality": quality,
                # 贴图任务本身是"跑在已绑定模型上的后续任务"，但保留上游的
                # 绑定 task_id 更稳定，动画重定向直接拿它即可。
                "tripo_task_id": job_id,
                "rig_task_id": rig_task_id,
                "rendered_image_path": status.rendered_image_path,
            },
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "status": "success", "asset": asset.to_dict()}

    # ------------------------------------------------------------------
    # 动画（Tripo3D /animations/*：骨骼检查、自动绑定、动画重定向）
    # ------------------------------------------------------------------
    async def handle_game_assets_rig_check(self, params: dict) -> dict:
        """提交一次骨骼检查：只回答"能否绑定/推荐骨架"，不产出素材。"""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source_asset_id = str(params.get("source_asset_id") or "").strip()
        source = self._require_model_source(project, source_asset_id, action="骨骼检查")

        try:
            task_id = await self._animation.submit_rig_check(source.file_path)
        except GameItemAnimationError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc

        return {"project": project.to_dict(), "job_id": task_id}

    async def handle_game_assets_rig_check_status(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        job_id = str(params.get("job_id") or "").strip()
        if not job_id:
            raise GameRpcError("INVALID_PARAMS", "缺少 job_id")

        status = await self._animation.poll_rig_check(job_id)
        if status.status == "pending":
            return {"status": "pending"}
        if status.status == "failed":
            return {"status": "failed", "error": status.error}
        return {
            "status": "success",
            "riggable": status.riggable,
            "rig_type": status.rig_type,
            # 工程没有变化，仍把 project 带上，前端统一按"刷新项目"处理。
            "project": project.to_dict(),
        }

    async def handle_game_assets_rig(self, params: dict) -> dict:
        """提交一次自动绑定：源素材必须是已就绪的 3D 模型/部件。"""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source_asset_id = str(params.get("source_asset_id") or "").strip()
        source = self._require_model_source(project, source_asset_id, action="自动绑定")
        rig_type = str(params.get("rig_type") or DEFAULT_RIG_TYPE).strip()
        spec = str(params.get("spec") or DEFAULT_RIG_SPEC).strip()
        out_format = str(params.get("out_format") or "glb").strip()

        try:
            task_id = await self._animation.submit_rig(
                source.file_path, rig_type=rig_type, spec=spec, out_format=out_format
            )
        except GameItemAnimationError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc

        placeholder = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"自动绑定中…（来自 {source.name}）",
            status="pending",
            params={
                "source": "auto_rig",
                "job_id": task_id,
                "rig_type": rig_type,
                "spec": spec,
                "model_version": RIG_MODEL_VERSION,
            },
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, placeholder)
        return {
            "project": project.to_dict(),
            "placeholder_asset_id": placeholder.asset_id,
            "job_id": task_id,
        }

    async def handle_game_assets_rig_status(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        placeholder_asset_id = str(params.get("placeholder_asset_id") or "").strip()
        job_id = str(params.get("job_id") or "").strip()
        if not (placeholder_asset_id and job_id):
            raise GameRpcError("INVALID_PARAMS", "缺少 placeholder_asset_id / job_id")

        save_dir = str(get_project_assets_dir(project.project_id))
        status = await self._animation.poll_rig(job_id, save_dir=save_dir)
        if status.status == "pending":
            return {"project": project.to_dict(), "status": "pending"}

        source = next((a for a in project.assets if a.asset_id == placeholder_asset_id), None)
        source_asset_id = source.source_asset_id if source else None
        source_params = source.params if source else {}
        rig_type = str(source_params.get("rig_type") or DEFAULT_RIG_TYPE)
        spec = str(source_params.get("spec") or DEFAULT_RIG_SPEC)
        source_name = source.name.removeprefix("自动绑定中…（来自 ").removesuffix("）") if source else ""
        project = self._store.delete_asset(project.project_id, placeholder_asset_id)

        if status.status == "failed":
            return {"project": project.to_dict(), "status": "failed", "error": status.error}

        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"{source_name} · 自动绑定" if source_name else "绑定模型",
            file_path=status.model_file_path,
            status="ready",
            params={
                "source": "auto_rig",
                "rig_type": rig_type,
                "spec": spec,
                "model_version": RIG_MODEL_VERSION,
                # 动画重定向要用绑定任务的 task_id（文档只接受 task_id，不
                # 接受 file_token），见 game_item_animation.py 模块注释。
                "tripo_task_id": job_id,
                "rig_task_id": job_id,
            },
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "status": "success", "asset": asset.to_dict()}

    async def handle_game_assets_retarget(self, params: dict) -> dict:
        """提交一次动画重定向：源素材必须是带 Tripo3D 绑定任务 id 的模型。"""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source_asset_id = str(params.get("source_asset_id") or "").strip()
        source = self._require_model_source(project, source_asset_id, action="动画重定向")
        rig_task_id = str(source.params.get("rig_task_id") or source.params.get("tripo_task_id") or "")
        if not rig_task_id:
            raise GameRpcError(
                "INVALID_PARAMS",
                "动画重定向需要先对模型做「自动绑定」，或使用绑定/贴图后的模型",
            )
        animation = str(params.get("animation") or "").strip()
        animate_in_place = bool(params.get("animate_in_place"))
        out_format = str(params.get("out_format") or "glb").strip()

        try:
            task_id = await self._animation.submit_retarget(
                rig_task_id, animation=animation, animate_in_place=animate_in_place, out_format=out_format
            )
        except GameItemAnimationError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc

        placeholder = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"动画重定向中…（来自 {source.name}）",
            status="pending",
            params={
                "source": "animation_retarget",
                "job_id": task_id,
                "animation": animation,
                "animate_in_place": animate_in_place,
                "input_task_id": rig_task_id,
            },
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, placeholder)
        return {
            "project": project.to_dict(),
            "placeholder_asset_id": placeholder.asset_id,
            "job_id": task_id,
        }

    async def handle_game_assets_retarget_status(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        placeholder_asset_id = str(params.get("placeholder_asset_id") or "").strip()
        job_id = str(params.get("job_id") or "").strip()
        if not (placeholder_asset_id and job_id):
            raise GameRpcError("INVALID_PARAMS", "缺少 placeholder_asset_id / job_id")

        save_dir = str(get_project_assets_dir(project.project_id))
        status = await self._animation.poll_retarget(job_id, save_dir=save_dir)
        if status.status == "pending":
            return {"project": project.to_dict(), "status": "pending"}

        source = next((a for a in project.assets if a.asset_id == placeholder_asset_id), None)
        source_asset_id = source.source_asset_id if source else None
        source_params = source.params if source else {}
        animation = str(source_params.get("animation") or "")
        animate_in_place = bool(source_params.get("animate_in_place"))
        source_name = source.name.removeprefix("动画重定向中…（来自 ").removesuffix("）") if source else ""
        project = self._store.delete_asset(project.project_id, placeholder_asset_id)

        if status.status == "failed":
            return {"project": project.to_dict(), "status": "failed", "error": status.error}

        # Name the clip ("· 动画 walk") so several animations of one rigged
        # model can be told apart in the asset list and by the lab assistant.
        clip = animation.removeprefix("preset:")
        label = f"动画 {clip}" if clip else "动画"
        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"{source_name} · {label}" if source_name else (f"动画模型 {clip}" if clip else "动画模型"),
            file_path=status.model_file_path,
            status="ready",
            params={
                "source": "animation_retarget",
                "animation": animation,
                "animate_in_place": animate_in_place,
                "tripo_task_id": job_id,
            },
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "status": "success", "asset": asset.to_dict()}

    # ------------------------------------------------------------------
    # Meshy 卡片：生图 / 图转 3D / 绑定 / 动作库 / 文字转动作 / 视频转动作
    # （game_item_meshy.py）。每张卡片提交时落一个 pending 占位素材，进度
    # （stage 与各 Meshy 任务 id）都记在占位素材的 params 里，统一由
    # game.assets.meshy_check_status 推进，服务重启后也能接着轮询。
    # ------------------------------------------------------------------
    async def handle_game_assets_meshy_image(self, params: dict) -> dict:
        """Meshy 生图: text to image, or image to image with reference images."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        prompt = str(params.get("prompt") or "").strip()
        asset_type = str(params.get("type") or "character").strip()
        if asset_type not in ("character", "world"):
            raise GameRpcError("INVALID_PARAMS", "生图产出只能归到「角色」或「世界」")
        reference_ids = [str(a).strip() for a in (params.get("reference_asset_ids") or []) if str(a).strip()]
        by_id = {a.asset_id: a for a in project.assets}
        missing = [
            aid
            for aid in reference_ids
            if aid not in by_id or by_id[aid].status != "ready" or not by_id[aid].file_path
            or by_id[aid].type not in ("character", "world", "image")
        ]
        if missing:
            raise GameRpcError("INVALID_PARAMS", f"参考图素材不存在或未就绪: {', '.join(missing)}")
        ai_model = str(params.get("ai_model") or DEFAULT_IMAGE_MODEL).strip()
        aspect_ratio = str(params.get("aspect_ratio") or "1:1").strip()
        pose_mode = str(params.get("pose_mode") or "").strip()
        try:
            task_id = await self._meshy.submit_image(
                prompt,
                [str(by_id[aid].file_path) for aid in reference_ids],
                ai_model=ai_model,
                aspect_ratio=aspect_ratio,
                pose_mode=pose_mode,
            )
        except GameItemMeshyError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        name = str(params.get("name") or "").strip() or prompt[:24]
        extra: dict[str, Any] = {
            "prompt": prompt,
            "ai_model": ai_model,
            "aspect_ratio": aspect_ratio,
            "asset_type": asset_type,
            "name": name,
        }
        if reference_ids:
            extra["reference_asset_ids"] = reference_ids
        if pose_mode:
            extra["pose_mode"] = pose_mode
        return self._add_meshy_placeholder(
            project, "meshy_image", task_id, extra,
            source_asset_id=reference_ids[0] if reference_ids else None,
            placeholder_type=asset_type, source_name=name,
        )

    async def handle_game_assets_meshy_to_3d(self, params: dict) -> dict:
        """Meshy 图转 3D: a textured, remeshed (and by default A-posed) model."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source_asset_id = str(params.get("source_asset_id") or "").strip()
        source = next((a for a in project.assets if a.asset_id == source_asset_id), None)
        if source is None or source.type not in ("character", "world") or source.status != "ready" or not source.file_path:
            raise GameRpcError("INVALID_PARAMS", "图转 3D 需要先连接一个已就绪的「角色」或「世界」图片")
        pose_mode = str(params.get("pose_mode") if params.get("pose_mode") is not None else "a-pose").strip()
        raw_polycount = params.get("target_polycount")
        polycount = DEFAULT_POLYCOUNT if raw_polycount in (None, "") else raw_polycount
        texture = params.get("texture") is not False
        try:
            task_id = await self._meshy.submit_image_to_3d(
                source.file_path, pose_mode=pose_mode, target_polycount=polycount, texture=texture
            )
        except GameItemMeshyError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        extra = {"pose_mode": pose_mode, "target_polycount": polycount, "texture": texture}
        return self._add_meshy_placeholder(project, "meshy_to_3d", task_id, extra, source_asset_id=source.asset_id, source_name=source.name)

    async def handle_game_assets_meshy_rig(self, params: dict) -> dict:
        """Meshy 绑定: a Mixamo skeleton (biped) or a four-legged one (quadruped)."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(project, str(params.get("source_asset_id") or "").strip(), action="Meshy 绑定")
        rig_type = str(params.get("rig_type") or "biped").strip()
        try:
            task_id = await self._submit_meshy_rig(source, rig_type)
        except GameItemMeshyError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        return self._add_meshy_placeholder(project, "meshy_rig", task_id, {"rig_type": rig_type}, source_asset_id=source.asset_id, source_name=source.name)

    async def handle_game_assets_meshy_animation(self, params: dict) -> dict:
        """Meshy 动作库: up to 10 library actions applied in one GLB."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(project, str(params.get("source_asset_id") or "").strip(), action="Meshy 动作库")
        try:
            action_ids = check_action_ids(params.get("action_ids"))
        except GameItemMeshyError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        names = [str(n) for n in (params.get("action_names") or [])][: len(action_ids)]
        extra: dict[str, Any] = {"action_ids": action_ids, "action_names": names}
        return await self._start_motion(project, source, "meshy_animation", "", extra)

    async def handle_game_meshy_animation_library(self, params: dict) -> dict:
        """The Meshy animation library, for the 动作库 card's picker."""
        try:
            actions = await self._meshy.animation_library()
        except GameItemMeshyError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        return {"actions": actions}

    async def handle_game_assets_text_to_motion(self, params: dict) -> dict:
        """Submit text to motion on a character model.

        Starts the Meshy rig (or reuses the character's live rig) and the
        motion task together; ``meshy_check_status`` applies the motion once
        both are done.
        """
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(
            project, str(params.get("source_asset_id") or "").strip(), action="文字转动作"
        )
        prompt = str(params.get("prompt") or "").strip()
        clip_name = _clip_name(params.get("clip_name"))
        mode = str(params.get("mode") or DEFAULT_MOTION_MODE).strip()
        raw_duration = params.get("duration")
        duration = DEFAULT_DURATION if raw_duration in (None, "") else raw_duration
        try:
            motion_task_id = await self._meshy.submit_text_to_motion(prompt, duration, mode)
        except GameItemMeshyError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        extra = {
            "prompt": prompt,
            "duration": float(duration),
            "mode": mode,
            "clip_name": clip_name or _default_clip_name(prompt),
        }
        return await self._start_motion(project, source, "text_to_motion", motion_task_id, extra)

    async def handle_game_assets_video_to_motion(self, params: dict) -> dict:
        """Submit video to motion: a ready video asset drives a character model."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(
            project, str(params.get("source_asset_id") or "").strip(), action="视频转动作"
        )
        video_asset_id = str(params.get("video_asset_id") or "").strip()
        clip_name = _clip_name(params.get("clip_name"))
        video = next((a for a in project.assets if a.asset_id == video_asset_id), None)
        if video is None or video.type != "video" or video.status != "ready" or not video.file_path:
            raise GameRpcError("INVALID_PARAMS", "视频转动作需要先连接一个已就绪的视频素材")
        try:
            motion_task_id = await self._meshy.submit_video_to_motion(video.file_path)
        except GameItemMeshyError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        extra = {
            "video_asset_id": video_asset_id,
            "video_name": video.name,
            "clip_name": clip_name or _default_clip_name(Path(video.name).stem),
        }
        return await self._start_motion(project, source, "video_to_motion", motion_task_id, extra)

    async def _submit_meshy_rig(self, source: GameAsset, rig_type: str) -> str:
        """Rig a character: from its Meshy image-to-3D task when still live,
        otherwise by uploading the GLB."""
        meshy_task_id = str((source.params or {}).get("meshy_task_id") or "")
        task_expires = (source.params or {}).get("meshy_expires_at")
        if meshy_task_id and isinstance(task_expires, (int, float)) and task_expires > time.time() * 1000 + RIG_REUSE_MARGIN_MS:
            return await self._meshy.submit_rig_from_task(meshy_task_id, rig_type=rig_type)
        return await self._meshy.submit_rig(source.file_path or "", rig_type=rig_type)

    def _add_meshy_placeholder(
        self,
        project: GameProject,
        kind: str,
        task_id: str,
        extra: dict[str, Any],
        *,
        source_asset_id: str | None,
        source_name: str,
        placeholder_type: str = "model",
        stage: str = "task",
    ) -> dict:
        placeholder = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type=placeholder_type,
            name=f"{_MESHY_LABELS[kind]}中…（来自 {source_name}）",
            status="pending",
            params={"source": kind, "stage": stage, "job_id": task_id, **extra},
            source_asset_id=source_asset_id,
        )
        project = self._store.append_asset(project.project_id, placeholder)
        return {
            "project": project.to_dict(),
            "placeholder_asset_id": placeholder.asset_id,
            "job_id": task_id,
        }

    async def _start_motion(
        self,
        project: GameProject,
        source: GameAsset,
        kind: str,
        motion_task_id: str,
        extra: dict[str, Any],
    ) -> dict:
        rig = (source.params or {}).get("meshy_rig") or {}
        rig_task_id = str(rig.get("task_id") or "")
        expires_at = rig.get("expires_at")
        reuse = bool(
            rig_task_id
            and isinstance(expires_at, (int, float))
            and expires_at > time.time() * 1000 + RIG_REUSE_MARGIN_MS
        )
        if not reuse:
            try:
                rig_task_id = await self._submit_meshy_rig(source, "biped")
            except GameItemMeshyError as exc:
                raise GameRpcError(exc.code, str(exc)) from exc
        state = {
            # job_id is the motion task (or the rig, for the library card), so
            # the card keeps the same submit/poll shape as the other cards.
            "motion_task_id": motion_task_id,
            "meshy_rig_task_id": rig_task_id,
            "rig_ready": reuse,
            **extra,
        }
        return self._add_meshy_placeholder(
            project, kind, motion_task_id or rig_task_id, state,
            source_asset_id=source.asset_id, source_name=source.name, stage="prepare",
        )

    async def handle_game_assets_meshy_check_status(self, params: dict) -> dict:
        """Advance any Meshy card one step; see the section comment."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        placeholder_asset_id = str(params.get("placeholder_asset_id") or "").strip()
        placeholder = next((a for a in project.assets if a.asset_id == placeholder_asset_id), None)
        if placeholder is None or placeholder.status != "pending":
            raise GameRpcError("ASSET_NOT_FOUND", f"未找到进行中的 Meshy 任务: {placeholder_asset_id}")
        state = dict(placeholder.params or {})
        kind = str(state.get("source") or "")
        if kind not in _MESHY_LABELS:
            raise GameRpcError("INVALID_PARAMS", "这个占位素材不是 Meshy 任务")
        if state.get("stage") == "task":
            return await self._advance_meshy_task(project, placeholder, state)
        if state.get("stage") == "prepare":
            return await self._advance_motion_prepare(project, placeholder, state)
        return await self._advance_motion_apply(project, placeholder, state)

    async def _advance_meshy_task(self, project: GameProject, placeholder: GameAsset, state: dict[str, Any]) -> dict:
        kind = str(state["source"])
        task = await self._meshy.get_task(str(state.get("job_id") or ""))
        if task.status == "pending":
            return {"project": project.to_dict(), "status": "pending"}
        if task.status == "failed":
            return self._finish_meshy_failed(project, placeholder.asset_id, f"Meshy {_MESHY_LABELS[kind]}失败: {task.error}")
        save_dir = str(get_project_assets_dir(project.project_id))
        output = task.output or {}
        try:
            if kind == "meshy_image":
                urls = output.get("image_urls") or []
                if not urls:
                    return self._finish_meshy_failed(project, placeholder.asset_id, "Meshy 生图成功但没有返回图片")
                file_path = await self._meshy.download_model(str(urls[0]), save_dir, prefix="image_meshy", suffix=".png")
            elif kind == "meshy_to_3d":
                url = str((output.get("model_urls") or {}).get("glb") or "")
                if not url:
                    return self._finish_meshy_failed(project, placeholder.asset_id, "Meshy 图转 3D 成功但没有返回 glb 模型")
                file_path = await self._meshy.download_model(url, save_dir, prefix="model_meshy")
            else:  # meshy_rig
                url = str(output.get("rigged_character_glb_url") or "")
                if not url:
                    return self._finish_meshy_failed(project, placeholder.asset_id, "Meshy 绑定成功但没有返回 glb 模型")
                file_path = await self._meshy.download_model(url, save_dir, prefix="model_meshy_rig")
        except GameItemMeshyError as exc:
            return {"project": project.to_dict(), "status": "pending", "error": str(exc)}

        task_id = str(state.get("job_id") or "")
        keep = ("prompt", "ai_model", "aspect_ratio", "pose_mode", "reference_asset_ids", "target_polycount", "texture", "rig_type")
        result_params: dict[str, Any] = {key: state[key] for key in keep if key in state}
        result_params["source"] = kind
        asset_type = "model"
        name = f"{self._meshy_source_name(placeholder, kind)} · {_MESHY_LABELS[kind]}"
        if kind == "meshy_image":
            asset_type = str(state.get("asset_type") or "character")
            name = str(state.get("name") or "Meshy 图片")
            result_params["meshy_task_id"] = task_id
        elif kind == "meshy_to_3d":
            result_params.update({"meshy_task_id": task_id, "meshy_expires_at": task.expires_at})
            if output.get("face_count") is not None:
                result_params["face_count"] = output.get("face_count")
        else:
            result_params.update({"skeleton": SKELETON, "meshy_rig_task_id": task_id})
            result_params["meshy_rig"] = {"task_id": task_id, "expires_at": task.expires_at}
            self._remember_meshy_rig(project, placeholder.source_asset_id, task_id, task.expires_at)
            project = self._store.get_project(project.project_id) or project
        project = self._store.delete_asset(project.project_id, placeholder.asset_id)
        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type=asset_type,
            name=name,
            file_path=file_path,
            status="ready",
            params=result_params,
            source_asset_id=placeholder.source_asset_id,
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "status": "success", "asset": asset.to_dict()}

    async def _advance_motion_prepare(self, project: GameProject, placeholder: GameAsset, state: dict[str, Any]) -> dict:
        kind = str(state["source"])
        failed, waiting = None, False
        if not state.get("rig_ready"):
            rig = await self._meshy.get_task(str(state.get("meshy_rig_task_id") or ""))
            if rig.status == "failed":
                failed = f"Meshy 绑定角色失败: {rig.error}"
            elif rig.status == "success":
                state["rig_ready"] = True
                self._remember_meshy_rig(project, placeholder.source_asset_id, str(state.get("meshy_rig_task_id")), rig.expires_at)
            else:
                waiting = True
        if failed is None and state.get("motion_task_id"):
            motion = await self._meshy.get_task(str(state.get("motion_task_id") or ""))
            if motion.status == "failed":
                failed = f"Meshy {_MESHY_LABELS[kind]}失败: {motion.error}"
            elif motion.status == "pending":
                waiting = True
        if failed is not None:
            return self._finish_meshy_failed(project, placeholder.asset_id, failed)
        if waiting:
            project = self._store.update_asset(project.project_id, placeholder.asset_id, params=state)
            return {"project": project.to_dict(), "status": "pending"}
        try:
            animation_task_id = await self._meshy.submit_animation(
                str(state["meshy_rig_task_id"]),
                str(state.get("motion_task_id") or ""),
                action_ids=list(state.get("action_ids") or []) or None,
            )
        except GameItemMeshyError as exc:
            return self._finish_meshy_failed(project, placeholder.asset_id, str(exc))
        state.update({"stage": "animate", "animation_task_id": animation_task_id})
        project = self._store.update_asset(project.project_id, placeholder.asset_id, params=state)
        return {"project": project.to_dict(), "status": "pending"}

    async def _advance_motion_apply(self, project: GameProject, placeholder: GameAsset, state: dict[str, Any]) -> dict:
        kind = str(state["source"])
        animation = await self._meshy.get_task(str(state.get("animation_task_id") or ""))
        if animation.status == "pending":
            return {"project": project.to_dict(), "status": "pending"}
        if animation.status == "failed":
            return self._finish_meshy_failed(project, placeholder.asset_id, f"Meshy 套用动作失败: {animation.error}")
        url = str(animation.output.get("animation_glb_url") or "")
        if not url:
            return self._finish_meshy_failed(project, placeholder.asset_id, "Meshy 套用动作成功但没有返回 glb 模型")
        try:
            model_path = await self._meshy.download_model(
                url, str(get_project_assets_dir(project.project_id)), prefix="model_motion"
            )
        except GameItemMeshyError as exc:
            return {"project": project.to_dict(), "status": "pending", "error": str(exc)}
        clip_name = str(state.get("clip_name") or "")
        if clip_name:
            try:
                await asyncio.to_thread(rename_clips, model_path, [clip_name])
            except (GlbError, OSError) as exc:  # a naming problem must not fail the card
                logger.warning("Could not name the motion clip %r: %s", clip_name, exc)

        source_name = self._meshy_source_name(placeholder, kind)
        project = self._store.delete_asset(project.project_id, placeholder.asset_id)
        result_params = {
            key: state[key]
            for key in ("prompt", "duration", "mode", "video_asset_id", "video_name", "action_ids", "action_names", "clip_name")
            if key in state
        }
        result_params.update(
            {
                "source": kind,
                "skeleton": SKELETON,
                "meshy_rig_task_id": state.get("meshy_rig_task_id"),
                "animation_task_id": state.get("animation_task_id"),
            }
        )
        if state.get("motion_task_id"):
            result_params["motion_task_id"] = state.get("motion_task_id")
        label = _MESHY_LABELS[kind]
        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"{source_name} · {label}" if source_name else f"{label}模型",
            file_path=model_path,
            status="ready",
            params=result_params,
            source_asset_id=placeholder.source_asset_id,
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "status": "success", "asset": asset.to_dict()}

    @staticmethod
    def _meshy_source_name(placeholder: GameAsset, kind: str) -> str:
        return placeholder.name.removeprefix(f"{_MESHY_LABELS[kind]}中…（来自 ").removesuffix("）")

    def _remember_meshy_rig(
        self,
        project: GameProject,
        source_asset_id: str | None,
        rig_task_id: str,
        expires_at: int | None,
    ) -> None:
        """Keep a character's Meshy rig on it so the next motion card skips rigging."""
        current = self._store.get_project(project.project_id) or project
        source = next((a for a in current.assets if a.asset_id == source_asset_id), None)
        if source is None or expires_at is None:
            return
        rig = {"task_id": rig_task_id, "expires_at": expires_at}
        self._store.update_asset(project.project_id, source.asset_id, params={**(source.params or {}), "meshy_rig": rig})

    def _finish_meshy_failed(self, project: GameProject, placeholder_asset_id: str, error: str) -> dict:
        project = self._store.delete_asset(project.project_id, placeholder_asset_id)
        return {"project": project.to_dict(), "status": "failed", "error": error}

    # ------------------------------------------------------------------
    # 模型精修卡片：模型清理 / 动作合并（game_item_blender.py）。
    # 有 Blender 时清理用 Blender，没有时走内置变换；动作合并始终走内置
    # GLB 合并。任务在后台跑（占位素材 stage 为 local），由
    # refine_check_status 取结果。
    # ------------------------------------------------------------------
    async def handle_game_blender_status(self, params: dict) -> dict:
        """Which engine the refining cards will use, for the cards and settings."""
        status = await blender_status()
        return {"blender": status.to_dict()}

    async def handle_game_assets_blender_cleanup(self, params: dict) -> dict:
        """模型清理: repair (Blender only), turn, scale to height, ground and centre."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(project, str(params.get("source_asset_id") or "").strip(), action="模型清理")
        try:
            options = check_cleanup_options(params)
        except GameItemBlenderError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        blender = find_blender()
        engine = "blender" if blender else "builtin"
        save_dir = str(get_project_assets_dir(project.project_id))
        out_path = self._refine_output_path(save_dir, "clean")
        input_path = source.file_path or ""

        async def work() -> dict[str, Any]:
            if blender:
                job = {"op": "cleanup", "input": input_path, "outputs": [out_path], "cleanup": options}
                result = await run_blender_job(blender, job)
                return {"path": out_path, "params": self._pick_stats(result["outputs"][0])}
            await asyncio.to_thread(
                normalize_transform, input_path, out_path,
                height=options["height"], rotate_deg=options["rotate_deg"],
                ground=options["ground"], center=options["center"],
            )
            return {"path": out_path, "params": {}}

        extra = {**options, "repair": bool(options["repair"] and blender)}
        return self._start_refine_job(project, source, "blender_cleanup", engine, extra, work)

    async def handle_game_assets_wheel_spin(self, params: dict) -> dict:
        """摩天轮旋转: rebuild a Ferris wheel model's wheel in Blender and make it turn."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(project, str(params.get("source_asset_id") or "").strip(), action="摩天轮旋转")
        try:
            options = check_wheel_spin_options(params)
        except GameItemBlenderError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        blender = find_blender()
        if not blender:
            raise GameRpcError("BLENDER_UNAVAILABLE", "摩天轮旋转需要 Blender，请先安装 Blender 或在设置中填写路径")
        save_dir = str(get_project_assets_dir(project.project_id))
        out_path = self._refine_output_path(save_dir, "spin")
        raw_path = out_path.removesuffix(".glb") + "_raw.glb"
        input_path = source.file_path or ""

        async def work() -> dict[str, Any]:
            job = {"input": input_path, "outputs": [raw_path], "spin": options}
            try:
                result = await run_blender_job(blender, job, script=WHEEL_SPIN_SCRIPT)
                await asyncio.to_thread(merge_clips, raw_path, out_path, "spin")
            finally:
                Path(raw_path).unlink(missing_ok=True)
            out = result["outputs"][0]
            found = {
                "triangles": out.get("triangles"),
                "capsules": result.get("capsules", options["capsules"]),
                "capsules_model": result.get("capsules_model"),
                "period": result.get("period", options["period"]),
                "level": result.get("level", options["level"]),
            }
            return {"path": out_path, "params": {k: v for k, v in found.items() if v is not None}}

        return self._start_refine_job(project, source, "wheel_spin", "blender", options, work)

    async def handle_game_assets_staff_walk(self, params: dict) -> dict:
        """持杖行走: a walk in which a rigged character really uses the staff it holds."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(project, str(params.get("source_asset_id") or "").strip(), action="持杖行走")
        try:
            options = check_staff_walk_options(params)
        except GameItemBlenderError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        blender = find_blender()
        if not blender:
            raise GameRpcError("BLENDER_UNAVAILABLE", "持杖行走需要 Blender，请先安装 Blender 或在设置中填写路径")
        out_path = self._refine_output_path(str(get_project_assets_dir(project.project_id)), "staff_walk")
        input_path = source.file_path or ""

        async def work() -> dict[str, Any]:
            job = {"input": input_path, "outputs": [out_path], "staff_walk": options}
            result = await run_blender_job(blender, job, script=STAFF_WALK_SCRIPT)
            # ``hand`` keeps the card's choice (auto); ``staff_hand`` is the hand that was found.
            # ``speed`` (heights per second) is what a game moves the character at so the feet do not slide.
            found = {
                "triangles": result["outputs"][0].get("triangles"),
                "staff_hand": result.get("hand"),
                "speed": result.get("speed"),
                "qa": result.get("qa"),
            }
            return {"path": out_path, "params": {"skeleton": "mixamo", **{k: v for k, v in found.items() if v is not None}}}

        return self._start_refine_job(project, source, "staff_walk", "blender", options, work)

    async def handle_game_assets_action_merge(self, params: dict) -> dict:
        """动作合并: every clip of the connected models in one GLB (built in, no Blender needed)."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        raw_ids = params.get("source_asset_ids")
        if not isinstance(raw_ids, list):
            raise GameRpcError("INVALID_PARAMS", "缺少 source_asset_ids")
        ids = list(dict.fromkeys(str(i or "").strip() for i in raw_ids if str(i or "").strip()))
        if len(ids) < 2:
            raise GameRpcError("INVALID_PARAMS", "动作合并至少需要连接两个模型")
        if len(ids) > MAX_MERGE_INPUTS:
            raise GameRpcError("INVALID_PARAMS", f"动作合并一次最多 {MAX_MERGE_INPUTS} 个模型")
        sources = [self._require_model_source(project, asset_id, action="动作合并") for asset_id in ids]
        base = sources[0]
        save_dir = str(get_project_assets_dir(project.project_id))
        out_path = self._refine_output_path(save_dir, "merged")
        paths = [s.file_path or "" for s in sources]
        labels = [[str(n) for n in (s.params or {}).get("action_names") or []] for s in sources]

        async def work() -> dict[str, Any]:
            result = await asyncio.to_thread(merge_actions, paths, out_path, clip_labels=labels)
            params = {"clips": result.clips, "skipped_channels": result.skipped_channels}
            return {"path": out_path, "suffix": f"{len(result.clips)} 段", "params": params}

        extra: dict[str, Any] = {"reference_asset_ids": ids}
        # The merged GLB keeps the first model's rig, so motion cards can reuse it.
        for key in ("meshy_rig", "skeleton"):
            if key in (base.params or {}):
                extra[key] = base.params[key]
        return self._start_refine_job(project, base, "action_merge", "builtin", extra, work)

    async def handle_game_assets_clips(self, params: dict) -> dict:
        """The clips in a model (name and length), for the clip editor and viewer."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(project, str(params.get("source_asset_id") or "").strip(), action="读取动作")
        try:
            clips = await asyncio.to_thread(clip_info, source.file_path or "")
        except GlbError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        return {"clips": clips}

    async def handle_game_assets_clip_edit(self, params: dict) -> dict:
        """动作编辑: rename, drop, reorder clips and make clips play in place (built in)."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(project, str(params.get("source_asset_id") or "").strip(), action="动作编辑")
        raw = params.get("clips")
        if not isinstance(raw, list) or not raw:
            raise GameRpcError("INVALID_PARAMS", "至少保留一段动作")
        plan: list[ClipPlan] = []
        for item in raw:
            if not isinstance(item, dict) or isinstance(item.get("index"), bool) or not isinstance(item.get("index"), int):
                raise GameRpcError("INVALID_PARAMS", "动作序号无效")
            plan.append(ClipPlan(index=item["index"], name=_clip_name(item.get("name")), in_place=bool(item.get("in_place"))))
        save_dir = str(get_project_assets_dir(project.project_id))
        out_path = self._refine_output_path(save_dir, "clips")
        input_path = source.file_path or ""

        async def work() -> dict[str, Any]:
            names = await asyncio.to_thread(edit_clips, input_path, out_path, plan)
            return {"path": out_path, "suffix": f"{len(names)} 段", "params": {"clips": names}}

        extra: dict[str, Any] = {"clip_plan": [{"index": p.index, "name": p.name, "in_place": p.in_place} for p in plan]}
        for key in ("meshy_rig", "skeleton"):
            if key in (source.params or {}):
                extra[key] = source.params[key]
        return self._start_refine_job(project, source, "clip_edit", "builtin", extra, work)

    async def handle_game_assets_export_check(self, params: dict) -> dict:
        """导出到游戏 · 检查: measure the model against the game's budget."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(project, str(params.get("source_asset_id") or "").strip(), action="导出到游戏")
        try:
            spec = parse_spec(params)
            return await asyncio.to_thread(check_model, source.file_path or "", spec)
        except GameExportError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc

    async def handle_game_assets_export(self, params: dict) -> dict:
        """导出到游戏: check, then copy the model into the game's folder."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        source = self._require_model_source(project, str(params.get("source_asset_id") or "").strip(), action="导出到游戏")
        try:
            spec = parse_spec(params)
            target = resolve_target(str(params.get("target_dir") or ""), str(params.get("file_name") or ""))
            report = await asyncio.to_thread(check_model, source.file_path or "", spec)
            written = await asyncio.to_thread(export_model, source.file_path or "", target, overwrite=bool(params.get("overwrite")))
        except GameExportError as exc:
            raise GameRpcError(exc.code, str(exc)) from exc
        exports = list((source.params or {}).get("exports") or [])[-9:]
        exports.append({"path": written["path"], "at": written["at"], "passed": report["passed"]})
        project = self._store.update_asset(project.project_id, source.asset_id, params={**(source.params or {}), "exports": exports})
        return {"project": project.to_dict(), **report, "export": written}

    async def handle_game_assets_refine_check_status(self, params: dict) -> dict:
        """Advance a refining card: report its background job once finished."""
        project = self._require_project(str(params.get("project_id") or "").strip())
        placeholder_asset_id = str(params.get("placeholder_asset_id") or "").strip()
        placeholder = next((a for a in project.assets if a.asset_id == placeholder_asset_id), None)
        if placeholder is None or placeholder.status != "pending":
            raise GameRpcError("ASSET_NOT_FOUND", f"未找到进行中的精修任务: {placeholder_asset_id}")
        state = dict(placeholder.params or {})
        kind = str(state.get("source") or "")
        if kind not in _REFINE_LABELS:
            raise GameRpcError("INVALID_PARAMS", "这个占位素材不是精修任务")
        job = self._refine_jobs.get(placeholder_asset_id)
        if job is None:
            return self._finish_meshy_failed(project, placeholder_asset_id, "服务重启，精修任务已中断，请重新提交")
        if not job.done():
            return {"project": project.to_dict(), "status": "pending"}
        self._refine_jobs.pop(placeholder_asset_id, None)
        try:
            item = job.result()
        except (GameItemBlenderError, GlbError) as exc:
            return self._finish_meshy_failed(project, placeholder_asset_id, f"{_REFINE_LABELS[kind]}失败: {exc}")
        except Exception as exc:  # report unexpected failures on the card instead of leaving it pending
            logger.exception("Refine job %s failed", placeholder_asset_id)
            return self._finish_meshy_failed(project, placeholder_asset_id, f"{_REFINE_LABELS[kind]}失败: {exc!r}")
        return await self._finish_refine(project, placeholder, state, item)

    async def _finish_refine(
        self,
        project: GameProject,
        placeholder: GameAsset,
        state: dict[str, Any],
        item: dict[str, Any],
    ) -> dict:
        kind = str(state["source"])
        source_name = placeholder.name.removeprefix(f"{_REFINE_LABELS[kind]}中…（来自 ").removesuffix("）")
        if kind == "action_merge":
            source_name = source_name.split(" · ")[0]
        keep = ("engine", "height", "rotate_deg", "ground", "center", "repair", "triangles_before", "reference_asset_ids",
                "meshy_rig", "skeleton", "clip_plan", "capsules", "capsules_model", "period", "level",
                "hand", "seconds", "stride")
        base_params = {key: state[key] for key in keep if key in state}
        stats = {**await self._read_stats(item["path"]), **(item.get("params") or {})}
        suffix = f" {item['suffix']}" if item.get("suffix") else ""
        project = self._store.delete_asset(project.project_id, placeholder.asset_id)
        asset = GameAsset(
            asset_id=f"gasset_{secrets.token_hex(4)}",
            type="model",
            name=f"{source_name} · {_REFINE_LABELS[kind]}{suffix}",
            file_path=item["path"],
            status="ready",
            params={**base_params, **stats, "source": kind},
            source_asset_id=placeholder.source_asset_id,
        )
        project = self._store.append_asset(project.project_id, asset)
        return {"project": project.to_dict(), "status": "success", "asset": asset.to_dict()}

    def _start_refine_job(
        self,
        project: GameProject,
        source: GameAsset,
        kind: str,
        engine: str,
        extra: dict[str, Any],
        work: Any,
    ) -> dict:
        asset_id = f"gasset_{secrets.token_hex(4)}"
        # The job runs in this process, so the placeholder id doubles as its job id.
        placeholder = GameAsset(
            asset_id=asset_id,
            type="model",
            name=f"{_REFINE_LABELS[kind]}中…（来自 {source.name}）",
            status="pending",
            params={"source": kind, "stage": "local", "engine": engine, "job_id": asset_id, **extra},
            source_asset_id=source.asset_id,
        )
        project = self._store.append_asset(project.project_id, placeholder)
        self._refine_jobs[asset_id] = asyncio.create_task(work())
        return {"project": project.to_dict(), "placeholder_asset_id": asset_id, "job_id": asset_id, "engine": engine}

    @staticmethod
    def _refine_output_path(save_dir: str, prefix: str) -> str:
        Path(save_dir).mkdir(parents=True, exist_ok=True)
        return str(Path(save_dir) / f"model_{prefix}_{int(time.time())}_{secrets.token_hex(3)}.glb")

    @staticmethod
    def _pick_stats(output: dict[str, Any]) -> dict[str, Any]:
        keep = ("triangles", "triangles_before", "merged_vertices", "removed_parts", "height")
        return {key: output[key] for key in keep if key in output}

    @staticmethod
    async def _read_stats(path: str) -> dict[str, Any]:
        try:
            stats = await asyncio.to_thread(glb_stats, path)
        except GlbError:
            return {}
        return {key: stats[key] for key in ("triangles", "joints", "clips", "height") if key in stats}

    # ------------------------------------------------------------------
    # 实验室画布（与导演模式 director.lab_canvas.save 同构）
    # ------------------------------------------------------------------
    async def handle_game_lab_canvas_save(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        self._require_project(project_id)
        nodes = params.get("nodes")
        edges = params.get("edges")
        project = self._store.save_lab_canvas(
            project_id,
            nodes if isinstance(nodes, list) else [],
            edges if isinstance(edges, list) else [],
        )
        return {"project": project.to_dict()}

    async def handle_game_lab_chat_send(self, params: dict) -> dict:
        """实验室助手：一条用户消息 + 处理卡片工具循环。

        与导演模式 ``director.edit_chat.send`` 同构（无状态直连模型 + tools/
        tool_calls 循环），区别只在工具集：这里只暴露游戏模式的九张处理卡片，
        生成类能力（角色/世界/视频）不在实验室助手的权限内。
        """
        project = self._require_project(str(params.get("project_id") or "").strip())
        text = str(params.get("text") or "").strip()
        if not text:
            raise GameRpcError("INVALID_PARAMS", "消息不能为空")
        if not (edit_chat_enabled() and edit_chat_configured()):
            raise GameRpcError("NOT_CONFIGURED", "实验室助手未配置，请先在设置中配置「剪辑对话」")

        return await self._lab_chat.run_turn(self, project, text)

    # ------------------------------------------------------------------
    # 代码工作区
    # ------------------------------------------------------------------
    def _resolve_inside_project(self, project: GameProject, relative: str) -> Path:
        root = get_project_dir(project.project_id).resolve()
        target = (root / relative).resolve()
        if root != target and root not in target.parents:
            raise GameRpcError("INVALID_PARAMS", "路径必须位于工程目录内")
        return target

    async def handle_game_files_tree(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        root = get_project_dir(project.project_id)
        entries: list[dict[str, Any]] = []
        if root.is_dir():
            for path in sorted(root.rglob("*")):
                if not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                if path.suffix.lower() not in _EDITABLE_SUFFIXES:
                    continue
                entries.append({
                    "path": relative,
                    "size": path.stat().st_size,
                    "editable": True,
                })
        return {"files": entries}

    async def handle_game_files_read(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        relative = str(params.get("path") or "").strip()
        if not relative:
            raise GameRpcError("INVALID_PARAMS", "缺少 path")
        target = self._resolve_inside_project(project, relative)
        if not target.is_file():
            raise GameRpcError("NOT_FOUND", f"文件不存在: {relative}")
        if target.suffix.lower() not in _EDITABLE_SUFFIXES:
            raise GameRpcError("INVALID_PARAMS", f"不支持编辑该类型文件: {target.suffix}")
        if target.stat().st_size > _MAX_READ_BYTES:
            raise GameRpcError("TOO_LARGE", "文件超过可编辑体积上限")
        return {"path": relative, "content": target.read_text(encoding="utf-8", errors="replace")}

    async def handle_game_files_write(self, params: dict) -> dict:
        project = self._require_project(str(params.get("project_id") or "").strip())
        relative = str(params.get("path") or "").strip()
        content = params.get("content")
        if not relative or not isinstance(content, str):
            raise GameRpcError("INVALID_PARAMS", "缺少 path 或 content")
        target = self._resolve_inside_project(project, relative)
        if target.suffix.lower() not in _EDITABLE_SUFFIXES:
            raise GameRpcError("INVALID_PARAMS", f"不支持编辑该类型文件: {target.suffix}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"path": relative, "bytes": len(content.encode("utf-8"))}

    # ------------------------------------------------------------------
    # 桥接状态
    # ------------------------------------------------------------------
    async def handle_game_bridge_status(self, params: dict) -> dict:
        return {"bridge": await self._bridge.probe(force=bool(params.get("force")))}
