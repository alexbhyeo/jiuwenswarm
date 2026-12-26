# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""Meshy cards: image, image to 3D, rig, animation library, text/video to motion.

The first four cover a whole character with Meshy alone (a project can stay on
one provider): ``text-to-image`` / ``image-to-image`` redraws a character,
``image-to-3d`` builds a textured, posed model, ``rigging`` adds a Mixamo
skeleton and ``animations`` applies up to 10 library actions in one GLB.

The motion cards are described below.

Meshy's ``text-to-motion`` and ``video-to-motion`` endpoints return a motion
clip only, with no character (text gives FBX/BVH, video gives a GLB
armature). The lab can only preview GLB characters, so both cards put the
motion on the character connected to them, in three Meshy tasks:

1. ``POST /rigging`` with the character GLB as a data URI (Meshy rigs bipeds
   on a Mixamo skeleton; the rig can be reused for 3 days, see
   ``RIG_REUSE_MARGIN_MS``);
2. ``POST /text-to-motion`` or ``POST /video-to-motion``, submitted at the
   same time as the rig because neither needs the other;
3. ``POST /animations`` with ``rig_task_id`` and ``motion_task_id`` once both
   have succeeded, whose ``animation_glb_url`` is the animated character.

Every task is read through ``GET /tasks/{id}``. This module only talks to
Meshy; which stage a card is at lives on its placeholder asset in
``game_manager`` so polling survives a server restart.
"""

from __future__ import annotations

import base64
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from jiuwenswarm.agents.harness.common.tools.ssl_config import get_requests_verify

_API_BASE_DEFAULT = "https://api.meshy.ai/openapi/v2"
TRANSIENT_HTTP_ERRORS = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)
FINAL_STATUSES = ("SUCCEEDED", "FAILED", "CANCELED")

# Limits from the Meshy docs (text-to-motion, video-to-motion, rigging).
PROMPT_MAX_CHARS = 400
DURATION_MIN = 2.0
DURATION_MAX = 10.0
DURATION_STEP = 0.5
MOTION_MODES = ("prime", "swift")
DEFAULT_MOTION_MODE = "prime"
DEFAULT_DURATION = 4.0
VIDEO_SUFFIXES = {".mp4": "video/mp4", ".mov": "video/quicktime", ".avi": "video/x-msvideo"}
VIDEO_MAX_BYTES = 200_000_000
# Meshy takes a GLB data URI of up to 100 MB for rigging.
RIG_MODEL_MAX_BYTES = 100_000_000
# Reuse a character's Meshy rig only while it has at least this long left.
RIG_REUSE_MARGIN_MS = 60 * 60 * 1000
SKELETON = "mixamo"

# Image cards (text-to-image / image-to-image).
IMAGE_MODELS = ("nano-banana-2", "nano-banana", "nano-banana-pro", "gpt-image-2")
DEFAULT_IMAGE_MODEL = "nano-banana-2"
IMAGE_ASPECT_RATIOS = ("1:1", "3:4", "4:3", "9:16", "16:9")
IMAGE_SUFFIXES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
IMAGE_MAX_BYTES = 20_000_000
MAX_REFERENCE_IMAGES = 5
# Image to 3D.
POSE_MODES = ("a-pose", "t-pose")
TO_3D_MODEL = "latest"
TEXTURE_MODEL = "meshy-7"
POLYCOUNT_MIN = 1_000
POLYCOUNT_MAX = 300_000
DEFAULT_POLYCOUNT = 30_000
# Rigging and the animation library.
RIG_TYPES = ("biped", "quadruped")
MAX_ACTIONS = 10
LIBRARY_CACHE_SECONDS = 3600


def meshy_enabled() -> bool:
    """Whether the settings page's Meshy switch is on."""
    return str(os.environ.get("MESHY_ENABLED", "")).strip().lower() in ("1", "true", "yes", "on")


def meshy_configured() -> bool:
    """Meshy motion cards are usable: switch on and a key present."""
    return bool(meshy_enabled() and os.environ.get("MESHY_API_KEY", "").strip())


def api_base() -> str:
    return (os.environ.get("MESHY_API_BASE", "").strip() or _API_BASE_DEFAULT).rstrip("/")


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {os.environ.get('MESHY_API_KEY', '').strip()}"}


class GameItemMeshyError(Exception):
    """Meshy card failure with a code, the same shape as the other lab cards."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class MeshyTask:
    """One read of ``GET /tasks/{id}``.

    ``status`` is ``pending`` (queued, running, or a transient network error),
    ``success`` or ``failed``.
    """

    status: str
    output: dict[str, Any] = field(default_factory=dict)
    expires_at: int | None = None
    error: str | None = None


def check_duration(value: Any) -> float:
    """Validate a text-to-motion duration: 2 to 10 seconds in 0.5 s steps.

    Raises:
        GameItemMeshyError: The value is not such a number.
    """
    try:
        duration = float(value)
    except (TypeError, ValueError) as exc:
        raise GameItemMeshyError("INVALID_PARAMS", f"动作时长必须是数字: {value!r}") from exc
    if isinstance(value, bool) or not DURATION_MIN <= duration <= DURATION_MAX:
        raise GameItemMeshyError("INVALID_PARAMS", f"动作时长需在 {DURATION_MIN:g} 到 {DURATION_MAX:g} 秒之间")
    if abs(duration / DURATION_STEP - round(duration / DURATION_STEP)) > 1e-9:
        raise GameItemMeshyError("INVALID_PARAMS", f"动作时长需是 {DURATION_STEP:g} 秒的整数倍")
    return duration


def _error_message(resp: httpx.Response) -> str:
    try:
        payload = resp.json()
    except ValueError:
        return f"HTTP {resp.status_code}"
    if isinstance(payload, dict):
        message = str(payload.get("message") or payload.get("code") or "").strip()
        if message:
            return f"HTTP {resp.status_code}: {message}"
    return f"HTTP {resp.status_code}"


def check_action_ids(value: Any) -> list[int]:
    """Validate library action ids: 1 to 10 distinct non-negative integers.

    Raises:
        GameItemMeshyError: The list is empty, too long, repeats or has non-integers.
    """
    if not isinstance(value, list) or not value:
        raise GameItemMeshyError("INVALID_PARAMS", "请至少选一个动作")
    ids: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int) or item < 0:
            raise GameItemMeshyError("INVALID_PARAMS", f"动作 id 必须是非负整数: {item!r}")
        ids.append(item)
    if len(ids) > MAX_ACTIONS:
        raise GameItemMeshyError("INVALID_PARAMS", f"一次最多 {MAX_ACTIONS} 个动作")
    if len(set(ids)) != len(ids):
        raise GameItemMeshyError("INVALID_PARAMS", "动作不能重复")
    return ids


def _image_data_uri(image_path: str) -> str:
    path = Path(image_path)
    if not path.is_file():
        raise GameItemMeshyError("INVALID_PARAMS", f"图片不存在: {image_path}")
    mime = IMAGE_SUFFIXES.get(path.suffix.lower())
    if mime is None:
        raise GameItemMeshyError("INVALID_PARAMS", "Meshy 只接受 png、jpg、webp 图片")
    if path.stat().st_size > IMAGE_MAX_BYTES:
        raise GameItemMeshyError("INVALID_PARAMS", "图片超过 20 MB")
    return _data_uri(path, mime)


def _data_uri(path: Path, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


class GameItemMeshy:
    """Meshy REST calls for the Meshy lab cards."""

    def __init__(self) -> None:
        self._library: list[dict[str, Any]] = []
        self._library_at = 0.0

    async def submit_image(
        self,
        prompt: str,
        reference_paths: list[str],
        *,
        ai_model: str = DEFAULT_IMAGE_MODEL,
        aspect_ratio: str = "1:1",
        pose_mode: str = "",
    ) -> str:
        """Text to image, or image to image when reference images are given."""
        text = (prompt or "").strip()
        if not text:
            raise GameItemMeshyError("INVALID_PARAMS", "请填写画面描述")
        if ai_model not in IMAGE_MODELS:
            raise GameItemMeshyError("INVALID_PARAMS", f"不支持的生图模型 {ai_model}；可选：{', '.join(IMAGE_MODELS)}")
        if aspect_ratio not in IMAGE_ASPECT_RATIOS:
            raise GameItemMeshyError("INVALID_PARAMS", f"不支持的画面比例 {aspect_ratio}")
        if pose_mode and pose_mode not in POSE_MODES:
            raise GameItemMeshyError("INVALID_PARAMS", f"不支持的姿势 {pose_mode}")
        if len(reference_paths) > MAX_REFERENCE_IMAGES:
            raise GameItemMeshyError("INVALID_PARAMS", f"参考图最多 {MAX_REFERENCE_IMAGES} 张")
        body: dict[str, Any] = {"prompt": text, "ai_model": ai_model, "aspect_ratio": aspect_ratio}
        if reference_paths:
            body["reference_image_urls"] = [_image_data_uri(path) for path in reference_paths]
            return await self._create("/image-to-image", body, "图生图")
        if pose_mode:
            body["pose_mode"] = pose_mode
        return await self._create("/text-to-image", body, "文生图")

    async def submit_image_to_3d(
        self,
        image_path: str,
        *,
        pose_mode: str = "a-pose",
        target_polycount: int = DEFAULT_POLYCOUNT,
        texture: bool = True,
    ) -> str:
        """Build a textured, remeshed model from one image."""
        if pose_mode and pose_mode not in POSE_MODES:
            raise GameItemMeshyError("INVALID_PARAMS", f"不支持的姿势 {pose_mode}")
        if isinstance(target_polycount, bool) or not isinstance(target_polycount, int):
            raise GameItemMeshyError("INVALID_PARAMS", "面数必须是整数")
        if not POLYCOUNT_MIN <= target_polycount <= POLYCOUNT_MAX:
            raise GameItemMeshyError("INVALID_PARAMS", f"面数需在 {POLYCOUNT_MIN} 到 {POLYCOUNT_MAX} 之间")
        body: dict[str, Any] = {
            "image_url": _image_data_uri(image_path),
            "ai_model": TO_3D_MODEL,
            "should_remesh": True,
            "topology": "triangle",
            "target_polycount": target_polycount,
            "should_texture": bool(texture),
            "target_formats": ["glb"],
        }
        if texture:
            body["texture_model"] = TEXTURE_MODEL
        if pose_mode:
            body["pose_mode"] = pose_mode
        return await self._create("/image-to-3d", body, "图转 3D")

    async def submit_rig_from_task(self, input_task_id: str, *, rig_type: str = "biped") -> str:
        """Rig the model of an earlier Meshy task (no upload needed)."""
        if rig_type not in RIG_TYPES:
            raise GameItemMeshyError("INVALID_PARAMS", f"不支持的骨架类型 {rig_type}")
        body = {"input_task_id": input_task_id, "animation_type": rig_type}
        return await self._create("/rigging", body, "绑定角色")

    async def animation_library(self) -> list[dict[str, Any]]:
        """Meshy's animation library (free to read), cached for an hour."""
        now = time.time()
        if self._library and now - self._library_at < LIBRARY_CACHE_SECONDS:
            return self._library
        if not meshy_configured():
            raise GameItemMeshyError("NOT_CONFIGURED", "Meshy 未配置，请先在设置中配置「Meshy 动作」。")
        try:
            async with httpx.AsyncClient(timeout=60, verify=get_requests_verify()) as client:
                resp = await client.get(f"{api_base()}/animations/library", headers=_headers())
        except httpx.HTTPError as exc:
            raise GameItemMeshyError("UNREACHABLE", f"读取 Meshy 动作库失败: {exc!r}") from exc
        if resp.status_code != 200:
            raise GameItemMeshyError("SUBMIT_FAILED", f"读取 Meshy 动作库失败: {_error_message(resp)}")
        data = resp.json()
        items = data if isinstance(data, list) else data.get("data") or []
        keep = ("action_id", "name", "category", "sub_category", "preview_url", "rig_type")
        self._library = [{key: item.get(key) for key in keep} for item in items if isinstance(item, dict)]
        self._library_at = now
        return self._library

    async def submit_rig(self, model_path: str, *, rig_type: str = "biped") -> str:
        """Upload a character GLB to Meshy rigging; returns the rig task id."""
        if rig_type not in RIG_TYPES:
            raise GameItemMeshyError("INVALID_PARAMS", f"不支持的骨架类型 {rig_type}")
        path = Path(model_path)
        if not path.is_file():
            raise GameItemMeshyError("INVALID_PARAMS", f"角色模型不存在: {model_path}")
        if path.suffix.lower() != ".glb":
            raise GameItemMeshyError("INVALID_PARAMS", "Meshy 绑定只接受 glb 模型")
        if path.stat().st_size > RIG_MODEL_MAX_BYTES:
            raise GameItemMeshyError("INVALID_PARAMS", "角色模型超过 100 MB，Meshy 无法绑定")
        body = {"model_url": _data_uri(path, "model/gltf-binary"), "animation_type": rig_type}
        return await self._create("/rigging", body, "绑定角色")

    async def submit_text_to_motion(self, prompt: str, duration: float, mode: str) -> str:
        text = (prompt or "").strip()
        if not text:
            raise GameItemMeshyError("INVALID_PARAMS", "请填写动作描述")
        if len(text) > PROMPT_MAX_CHARS:
            raise GameItemMeshyError("INVALID_PARAMS", f"动作描述不能超过 {PROMPT_MAX_CHARS} 个字符")
        if mode not in MOTION_MODES:
            raise GameItemMeshyError("INVALID_PARAMS", f"不支持的动作模式 {mode}；可选：{', '.join(MOTION_MODES)}")
        body = {"prompt": text, "duration": check_duration(duration), "mode": mode}
        return await self._create("/text-to-motion", body, "文字转动作")

    async def submit_video_to_motion(self, video_path: str) -> str:
        path = Path(video_path)
        if not path.is_file():
            raise GameItemMeshyError("INVALID_PARAMS", f"视频不存在: {video_path}")
        mime = VIDEO_SUFFIXES.get(path.suffix.lower())
        if mime is None:
            raise GameItemMeshyError("INVALID_PARAMS", "视频转动作只接受 mp4、mov、avi 视频")
        if path.stat().st_size > VIDEO_MAX_BYTES:
            raise GameItemMeshyError("INVALID_PARAMS", "视频超过 200 MB")
        return await self._create("/video-to-motion", {"video_url": _data_uri(path, mime)}, "视频转动作")

    async def submit_animation(
        self,
        rig_task_id: str,
        motion_task_id: str = "",
        *,
        action_ids: list[int] | None = None,
    ) -> str:
        """Apply a motion clip, or up to 10 library actions (one GLB, every clip)."""
        body: dict[str, Any] = {"rig_task_id": rig_task_id}
        if action_ids:
            body["action_ids"] = check_action_ids(action_ids)
        elif motion_task_id:
            body["motion_task_id"] = motion_task_id
        else:
            raise GameItemMeshyError("INVALID_PARAMS", "缺少要套用的动作")
        return await self._create("/animations", body, "套用动作")

    async def get_task(self, task_id: str) -> MeshyTask:
        try:
            async with httpx.AsyncClient(timeout=60, verify=get_requests_verify()) as client:
                resp = await client.get(f"{api_base()}/tasks/{task_id}", headers=_headers())
        except TRANSIENT_HTTP_ERRORS as exc:
            return MeshyTask(status="pending", error=f"轮询暂时失败，稍后重试: {exc!r}")
        except httpx.HTTPError as exc:
            return MeshyTask(status="failed", error=f"查询 Meshy 任务失败: {exc!r}")
        if resp.status_code == 429 or resp.status_code >= 500:
            return MeshyTask(status="pending", error=_error_message(resp))
        if resp.status_code != 200:
            return MeshyTask(status="failed", error=f"查询 Meshy 任务失败: {_error_message(resp)}")
        data = resp.json() if resp.content else {}
        status = str(data.get("status") or "").upper()
        expires_at = data.get("expires_at")
        if status not in FINAL_STATUSES:
            return MeshyTask(status="pending")
        if status != "SUCCEEDED":
            task_error = data.get("task_error") or {}
            detail = str(task_error.get("message") or task_error.get("code") or status)
            return MeshyTask(status="failed", error=f"Meshy 任务未成功: {detail}")
        return MeshyTask(
            status="success",
            output=data.get("output") or {},
            expires_at=int(expires_at) if isinstance(expires_at, (int, float)) else None,
        )

    async def download_model(self, url: str, save_dir: str, *, prefix: str, suffix: str = ".glb") -> str:
        """Download a result file (GLB, or PNG for image cards) into the project's asset folder."""
        try:
            async with httpx.AsyncClient(timeout=300, verify=get_requests_verify()) as client:
                resp = await client.get(url)
        except httpx.HTTPError as exc:
            raise GameItemMeshyError("DOWNLOAD_FAILED", f"下载 Meshy 模型失败: {exc!r}") from exc
        if resp.status_code != 200 or not resp.content:
            raise GameItemMeshyError("DOWNLOAD_FAILED", f"下载 Meshy 模型失败: HTTP {resp.status_code}")
        out_dir = Path(save_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / f"{prefix}_{int(time.time())}_{secrets.token_hex(3)}{suffix}"
        dest.write_bytes(resp.content)
        return str(dest)

    async def _create(self, path: str, body: dict[str, Any], label: str) -> str:
        if not meshy_configured():
            raise GameItemMeshyError("NOT_CONFIGURED", "Meshy 未配置，请先在设置中配置「Meshy 动作」。")
        try:
            # Bodies carry whole files as data URIs, so give the upload time.
            async with httpx.AsyncClient(timeout=300, verify=get_requests_verify()) as client:
                resp = await client.post(f"{api_base()}{path}", headers=_headers(), json=body)
        except TRANSIENT_HTTP_ERRORS as exc:
            raise GameItemMeshyError("UNREACHABLE", f"连接 Meshy 失败: {exc!r}") from exc
        except httpx.HTTPError as exc:
            raise GameItemMeshyError("SUBMIT_FAILED", f"提交 Meshy {label}任务失败: {exc!r}") from exc
        if resp.status_code not in (200, 201, 202):
            raise GameItemMeshyError("SUBMIT_FAILED", f"提交 Meshy {label}任务失败: {_error_message(resp)}")
        data = resp.json() if resp.content else {}
        task_id = str(data.get("id") or data.get("result") or "")
        if not task_id:
            raise GameItemMeshyError("SUBMIT_FAILED", f"Meshy {label}任务没有返回任务 id: {str(data)[:300]}")
        return task_id
