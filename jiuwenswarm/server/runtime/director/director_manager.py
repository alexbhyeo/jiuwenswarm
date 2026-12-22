# Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

"""DirectorManager - 导演模式 RPC 处理器.

无状态请求，在 interface.py 的 _handle_skills_request 同级挂载（在
_ensure_adapter 之前，见 interface.py 的"无状态请求"分派链），composer 的
"生成"直接调用 generate_video._func / generate_visual._func，不经过完整的
Agent/会话/LLM 工具调用回合 —— 这两个 @tool 函数的参数已经由前端表单完全
确定，走一次 LLM 回合只会增加延迟与不确定性，没有任何收益。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
from pathlib import Path
from typing import Any

from jiuwenswarm.agents.harness.common.tools.audio_gen_tools import (
    audio_gen_configured,
    audio_gen_enabled,
    generate_audio,
)
from jiuwenswarm.agents.harness.common.tools.multimodal_config import (
    apply_video_model_config_from_yaml,
)
from jiuwenswarm.agents.harness.common.tools.video_tools import video_understanding
from jiuwenswarm.common.config import get_config, get_mcp_server_config
from jiuwenswarm.common.mcp_config import call_mcp_tool
from jiuwenswarm.agents.harness.common.tools.video_gen_tools import (
    check_video_status,
    generate_video,
    upscale_video,
    video_gen_configured,
    video_gen_enabled,
    video_upscale_supported,
)
from jiuwenswarm.agents.harness.common.tools.visual_gen_tools import (
    generate_visual,
    visual_gen_configured,
    visual_gen_enabled,
)
from jiuwenswarm.agents.harness.common.tools.edit_chat_tools import (
    build_multimodal_user_message,
    call_edit_chat_completion,
    edit_chat_configured,
    edit_chat_enabled,
)
from jiuwenswarm.server.runtime.director.director_clip_compose import (
    ComposeError,
    compose_timeline,
    is_image_file,
    parse_tracks as compose_parse_tracks,
    probe_media,
    resolve_ffmpeg,
)
from jiuwenswarm.server.runtime.director.director_frame_extract import extract_frame
from jiuwenswarm.server.runtime.director.director_video_trim import (
    TrimError,
    parse_trim_spec,
    trim_video,
)
from jiuwenswarm.server.runtime.director.director_transcribe import (
    TranscribeError,
    transcribe_audio,
    transcribe_configured,
    transcribe_enabled,
)
from jiuwenswarm.server.runtime.director.director_skills import (
    get_assistant_skill_config,
    load_assistant_skill,
    load_skill_sections,
    resolve_default_skill_name,
    set_assistant_skill_config,
)
from jiuwenswarm.server.runtime.director.director_team import (
    TeamUnavailableError,
    DirectorTeamOrchestrator,
    resolve_run_scope,
)
from jiuwenswarm.server.runtime.director.director_cloud_url import (
    delete_public_object as _delete_public_object,
)
from jiuwenswarm.server.runtime.director.director_cloud_url import (
    publish_asset as _publish_asset,
)
from jiuwenswarm.server.runtime.director.director_store import (
    DirectorAsset,
    DirectorProject,
    DirectorStore,
    EditChatMessage,
    get_project_assets_dir,
    get_project_dir,
)

logger = logging.getLogger(__name__)

# 图音生视频 = 一次 reference-to-video 调用：参考图 + 参考音频一起作为多模态
# 参考送进 generate_video，模型按参考音频做口型同步。它既不是纯 video 模式
# （那种是把图当首/尾帧），也不是"video 加一个可选输入"——连线语义不同，所以
# 走线上单独一个模式名，与 video2audio 的待遇一致。
_MODE_IMAGE_AUDIO2VIDEO = "image_audio2video"
# Reference stills one video request may carry (MiniMax-H3 and Seedance 2 limit).
_MAX_VIDEO_REFERENCE_IMAGES = 9

# 视频生视频 = 一次 reference-to-video 调用，参考的是**源片本身**：模型按提示词
# 重绘画面，保留源片的主体与运动。与图音生视频一样有自己独立的连线语义（源片
# 走 video1 端口 / 视频链接），所以走线上单独一个模式名。
_MODE_VIDEO2VIDEO = "video2video"

# 视频连视频 = 从片段一的最后一帧、片段二的第一帧各抓一张静态图，按
# FLF2V（首帧+尾帧生视频）送给 generate_video，生成一段能直接拼接在两段
# 素材之间的过渡桥接片。复用的是"图生视频"卡片本来就在用的首尾帧接口，
# 区别只在首尾帧不是用户挑的图片，而是从两段视频素材自动抓出来的——所以
# 连线语义（两路视频端口）与 image2video 不同，走线上单独一个模式名。
_MODE_VIDEO_BRIDGE = "video_bridge"

# Upgrade to 2K: the provider regenerates a finished 768P clip from its own task
# record, so the input is a clip this app generated and there is no prompt.
_MODE_VIDEO_UPSCALE = "video_upscale"
_UPSCALE_RESOLUTION = "2K"
# Generated clips are saved as video_<provider task id>.mp4 (_download_video).
_RE_VIDEO_TASK_ID = re.compile(r"^video_(\d+)$")

# Audio to lyrics: a speech-to-text call that yields a timestamped transcript
# (JSON), not media. It is the input of the later song-MV step.
_MODE_AUDIO2TRANSCRIPT = "audio2transcript"
_ASSET_TYPE_TRANSCRIPT = "transcript"

# Motion reference to video: reference stills (who and what), one reference clip
# whose movement the result follows (e.g. a dance), and optionally a song cut for
# lip-sync, in one reference-to-video call. MiniMax-H3 only.
_MODE_MOTION_REF2VIDEO = "motion_ref2video"
# MiniMax-H3 takes reference clips of 2 to 15 seconds.
_MOTION_REFERENCE_SECONDS = (2.0, 15.0)

# Trim video: a local ffmpeg cut (and optional crop) of a video asset, no model.
_MODE_VIDEO_TRIM = "video_trim"

_SUPPORTED_MODES = (
    "video",
    "image",
    "audio",
    "video2audio",
    "character",
    _MODE_IMAGE_AUDIO2VIDEO,
    _MODE_VIDEO2VIDEO,
    _MODE_VIDEO_BRIDGE,
    _MODE_VIDEO_UPSCALE,
    _MODE_AUDIO2TRANSCRIPT,
    _MODE_MOTION_REF2VIDEO,
    _MODE_VIDEO_TRIM,
)

# 两种"任务还在跑"的文案都要能取回 job_id：generate_video 自己在预算内没等到
# 完成时返回 "Video job {id} submitted and still {status} after {elapsed}s"，
# 而它让调用方改用的 check_video_status 在还没完成时返回
# "Video job {id} is still {status}." —— 两个都带 job_id，但句式不同。
# 只认前者会让 _execute_generate_shot_video 的复查循环在第一圈之后丢掉
# job_id（解析成没有 job_id 的 pending），于是"接着轮询到真正完成"变成
# "只多查一次就放弃"：真实生成普遍超过 generate_video 自带的 ~120s 预算，
# 结果是视频每次都停在"仍在生成中"，永远不落成素材。
_RE_STILL_RUNNING_JOB_ID = re.compile(r"^Video job (\S+) (?:submitted and still|is still)")
_RE_SAVED_TO = re.compile(r"Saved to:\s*(.+)")

# 视频生音频的第一步：让视频理解模型把画面写成“可直接朗读”的解说文案。
# 明确要求只输出旁白正文，避免把标题/分镜/时间码/markdown 一起念出来。
_NARRATION_PROMPT = (
    "观看这段视频，为它写一段中文解说旁白：内容贴合画面，语气自然连贯，"
    "长度适合这段视频的时长。只输出旁白正文本身，不要标题、分镜说明、"
    "时间码、markdown 标记或任何解释性文字。"
)


def _video_understanding_configured() -> bool:
    """视频理解是否可用——视频生音频的第一步要用它写解说文案，视频连视频
    用它分析两段源片衔接处的画面内容（见 _describe_clip_edge）。

    与 ``video_tools.video_understanding`` 自己的取配置顺序保持一致：先把
    config.yaml 的 models.video 映射进环境变量，再看 key/base 是否齐全；
    不先做这一步，就会在“config.yaml 里配了、.env 里没写”时误报未配置。

    同时要求设置页里的「视频理解」开关（VIDEO_ENABLED）是打开的——key/base
    齐全但开关关着，应该被当作"用户主动关掉了"，不应该悄悄继续调用。关掉后
    依赖它的两个功能分别优雅降级：视频生音频会明确报未配置；视频连视频
    （_describe_clip_edge）只是拿不到 VLM 背景描述，仍然用用户填的过渡
    提示词 + 两段素材各自的原始生成提示词正常生成，不会因此失败。
    """
    try:
        apply_video_model_config_from_yaml(get_config())
    except Exception:  # noqa: BLE001 - 读配置失败按“未配置”处理，由上层给出明确提示
        logger.warning("[DirectorManager] video model config refresh failed", exc_info=True)
    enabled = str(os.environ.get("VIDEO_ENABLED", "")).strip().lower() in ("1", "true", "yes", "on")
    return bool(
        enabled
        and os.environ.get("VIDEO_API_KEY", "").strip()
        and os.environ.get("VIDEO_API_BASE", "").strip()
    )

_EDIT_CHAT_SYSTEM_PROMPT = (
    "你是「导演模式 · 剪辑」里的视频创作助手，帮用户把一个故事构想变成可以"
    "实际生成的分镜方案。用户可能会在对话里给你一段故事描述，并附上参考图片"
    "（角色/道具/场景的参照）。收到这样的创作请求时，按下面的流程工作：\n\n"
    "1. **故事板脚本**：先给出一份结构化的故事板脚本，包含画面比例"
    "（aspect ratio，没有特别要求时用 16:9）、画面风格、预估总时长、"
    "主要角色/道具列表（每个给出简短的外观/性格描述）、场景列表（每个给出"
    "简短的氛围/环境描述）。\n"
    "2. **生成设计图**：脚本定下来之后，为每一个主要角色/道具、以及每一个"
    "场景，调用 generate_design_image 工具真正生成一张设计图——角色/道具用"
    "kind=\"character\"，场景用 kind=\"scene\"。生成时用简洁、有辨识度的名称"
    "（如 \"Boss Orange\"、\"Mysterious Briefcase\"、\"Rainy Dark Alley\"），"
    "之后所有分镜描述里都要用 \"@名称\" 引用这些已经生成的设计图，而不是重新"
    "描述一遍外观——@名称 会被解析成真正的参考图片，保持角色/场景在不同镜头"
    "间的一致性。如果用户提供了参考图片，生成同一个角色/场景时把这些参考图片"
    "的内容体现在 description 里，帮助保持相似度。**先检查已有的东西，不要"
    "重复生成**：用户这一轮附带的参考图片、「本项目已有素材」清单里的角色/"
    "道具/场景、以及用户在文字里用 @名称 点到的素材都算已经有了，直接引用它们"
    "就好；用户说「@名字 是主角」时那个名字指的就是附件/已有素材本身，不要再"
    "照着它画一张。只有确实没有的角色/道具/场景才需要生成。\n"
    "3. **分镜列表（Shot List）**：为每个场景写出具体的分镜，每个分镜包含"
    "画面描述（Visual Description，用 @名称 引用出场的角色/道具）、"
    "音效描述（Sound Effects Description），如果有台词也一并给出。\n\n"
    "分镜列表定下来之后，如果用户要求「生成分镜关键帧」或类似的下一步，"
    "为每个分镜调用 generate_design_image（kind=\"scene\"）生成一张关键帧"
    "画面——描述里综合这个分镜的画面描述，并用 @名称 引用画面中出现的"
    "角色/道具/场景设计图，保持视觉一致性；给关键帧起名时体现是第几场第几镜"
    "（如 \"Scene1 Shot1-1 Frame\"），方便后续引用。\n\n"
    "如果用户要求「用这些关键帧生成视频」或类似的下一步，为每个分镜调用"
    "generate_shot_video：first_frame_name 填这个分镜关键帧的名称，"
    "description 填这个镜头里发生的动作/运镜，duration_seconds 用分镜列表里"
    "该镜头的时长；如果分镜有明确的首尾两帧（比如同一分镜前后有两张关键帧），"
    "也可以填 last_frame_name 让生成的视频从首帧过渡到尾帧。\n\n"
    "完成每一步后，向用户确认结果是否满意，是否需要调整，或者可以继续"
    "下一步（脚本 → 设计图 → 分镜列表 → 分镜关键帧 → 分镜视频）。你现在能够"
    "真实生成角色/道具/场景设计图、分镜关键帧、以及基于关键帧的视频片段，"
    "但仍然不能执行真正的剪辑合成操作——无法把生成的多段视频剪切、拼接、"
    "配上完整音轨并导出成一条成片。如果用户要求你直接完成剪辑合成或保存"
    "最终成片，明确说明这一点，然后继续给出具体、可执行的建议，供用户自己"
    "在时间线上把生成好的这些视频片段拼起来。"
)

# 剪辑助手的基础说明：优先读**当前默认技能**的正文（出厂是
# director-edit-assistant，可以在「技能」下拉里切换成 ads-codirector 等候选技能，
# 见 director_skills.resolve_default_skill_name）——用户可以在「技能」面板里查看/
# 编辑它，改完下一轮就生效。技能不存在或读不出来时回退到 _EDIT_CHAT_SYSTEM_PROMPT
# ——所以删掉技能也不会把助手搞坏。用户在这一轮勾选的其它技能，追加在基础说明之后
# 作为额外工作流；勾了当前默认技能本身则跳过（同一份说明不重复注入）。
def _build_asset_context(
    project: DirectorProject, attached_asset_ids: list[str] | None = None
) -> str:
    """把"本项目已有哪些可引用素材"和"这一轮附了哪几张图"告诉模型.

    没有这一段时模型看不见用户的素材库，即使参考图已经作为素材存在（用户还
    在文字里用 ``@名字`` 指了它），它也会照着流程再 ``generate_design_image``
    生成一张同名的——于是项目里出现两条同名素材，「@名字」按 ``updated_at``
    解析到新生成的那条，用户后面怎么替换画布都改不动它。这里把清单和附件
    对应关系显式给出来，把"复用"变成模型看得见的事实，而不是靠它猜。
    """
    usable = [
        asset
        for asset in project.assets
        if asset.name and asset.status == "ready" and asset.type in ("image", "character")
    ]
    attached = [a for a in (attached_asset_ids or []) if a]
    if not usable and not attached:
        return ""
    lines = [
        "## 本项目已有素材（「@名称」可直接引用，**不要重新生成**）",
        "",
    ]
    if usable:
        for asset in sorted(usable, key=lambda a: (a.name or "").lower()):
            kind = "角色/道具" if asset.type == "character" else "图片"
            lines.append(f"- @{asset.name}（{kind}）")
    else:
        lines.append("- （暂无已命名素材）")
    if attached:
        by_id = {asset.asset_id: asset for asset in project.assets}
        lines.extend(["", "## 这一轮用户附带的参考图片"])
        for index, asset_id in enumerate(attached, start=1):
            asset = by_id.get(asset_id)
            if asset is None:
                continue
            label = f"@{asset.name}" if asset.name else "未命名素材"
            lines.append(f"{index}. {label} —— 就是附件里的第 {index} 张图片")
        lines.extend(
            [
                "",
                "附件里的图片本身就是素材：用户说「@某个名字 是主角」时，指的就是这张"
                "附件（或项目里已有的同名素材）。直接在下一次生成里用 `@名称` 引用它，"
                "**不要**再调用 generate_design_image 为它生成一张新图；只有项目里确实"
                "没有、附件里也没有的角色/道具/场景，才需要生成。",
            ]
        )
    return "\n".join(lines)


def _build_edit_chat_system_prompt(skill_names: list[str]) -> str:
    default_name = resolve_default_skill_name()
    assistant = load_assistant_skill()
    if assistant is None:
        # 技能没装/被删/读不出来——回退到内置说明，助手照样能用。
        logger.warning(
            "[director] 未找到剪辑助手技能 %s，系统提示词回退到内置说明（%d 字）",
            default_name,
            len(_EDIT_CHAT_SYSTEM_PROMPT),
        )
        base = _EDIT_CHAT_SYSTEM_PROMPT
    else:
        path, body = assistant
        logger.info("[director] 剪辑助手系统提示词取自技能 %s（%d 字）", path, len(body))
        base = body
    sections = load_skill_sections(skill_names, skip={default_name})
    if not sections:
        return base
    parts = [
        base,
        "\n\n---\n\n## 用户为这一轮选中的技能\n\n"
        "用户从「技能」里勾选了下面这些技能，这一轮请把它们当作额外的工作流要求"
        "遵循；与本助手自身流程冲突时，以能真正落地的那一个为准，并向用户说明你"
        "采用的是哪一个。",
    ]
    for section in sections:
        header = f"### 技能：{section['name']}"
        if section["description"]:
            header += f"\n（{section['description']}）"
        parts.append(f"{header}\n\n{section['body']}")
    return "\n\n".join(parts)


# generate_design_image：让模型在对话过程中真正生成一张角色/道具设计图或
# 场景设计图（走 generate_visual，落成该项目的真实素材），而不是只在文字里
# 描述"应该有一张这样的图"。这是本工具唯一开放给对话模型的能力，刻意不
# 暴露文件系统/网络访问等更大的工具面——保持这是一个范围明确的"设计图生成
# 助手"，而不是完整 Agent。
_EDIT_CHAT_TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "generate_design_image",
            "description": (
                "生成一张角色/道具设计图或场景设计图，真实调用图片生成模型并保存为"
                "该项目的素材。生成后可以在后续对话或分镜描述里用 @名称 引用这张图"
                "作为参考，保持角色/场景在不同镜头间的一致性。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": ["character", "scene"],
                        "description": "character：角色或道具设计图；scene：场景设计图",
                    },
                    "name": {
                        "type": "string",
                        "description": "这张设计图的名称，简洁且有辨识度，之后用 @名称 引用，例如 Boss Orange 或 Mysterious Briefcase",
                    },
                    "description": {
                        "type": "string",
                        "description": (
                            "详细的视觉描述，用于生成图片。可以用 @名称 引用之前已经生成"
                            "的角色/道具/场景设计图作为参考，帮助保持一致性。"
                        ),
                    },
                    "aspect_ratio": {
                        "type": "string",
                        "description": "画面比例，例如 16:9、9:16、1:1；不确定时用 16:9",
                    },
                },
                "required": ["kind", "name", "description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_shot_video",
            "description": (
                "把一张已经生成的分镜关键帧真实转成一段视频片段（调用视频生成模型），"
                "保存为该项目的素材。生成后可以用 @名称 引用这段视频。默认生成**有声**"
                "片段（画面与人声/环境音同一次生成，天然同步）；只有用户明确说这一段"
                "要静音时，才把 generate_audio 设为 false。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "这段视频片段的名称，之后用 @名称 引用，建议体现是第几场第几镜",
                    },
                    "first_frame_name": {
                        "type": "string",
                        "description": "作为视频首帧的已生成分镜关键帧/设计图名称（不带 @ 符号）",
                    },
                    "last_frame_name": {
                        "type": "string",
                        "description": "可选：作为视频尾帧的已生成分镜关键帧名称，用于生成从首帧过渡到尾帧的视频；不提供则只用首帧生成运动视频",
                    },
                    "description": {
                        "type": "string",
                        "description": "这个镜头里发生的动作/运镜描述，用于指导视频生成",
                    },
                    "duration_seconds": {
                        "type": "integer",
                        "description": (
                            "视频时长（秒），可选 4-15，跟分镜列表里这一镜的时长保持一致，"
                            "不确定时用 5。超出 4-15 会被服务商夹到边界值。"
                        ),
                    },
                    "generate_audio": {
                        "type": "boolean",
                        "description": (
                            "这一段是否要有声音，默认 true（有声片段）。打开时由视频模型在"
                            "生成画面的同时生成人声/台词/环境音，口型和声音是同一次生成"
                            "出来的，因此天然同步——想让画面里的人开口说话就把要说的台词"
                            "写进 description。只有用户明确要求这一段静音/不要声音时，才"
                            "设为 false。"
                        ),
                    },
                },
                "required": ["name", "first_frame_name", "description"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_video_bridge",
            "description": (
                "在两段已经生成的镜头视频之间生成一段 FLF2V 过渡衔接视频：自动"
                "抓取片段一的最后一帧与片段二的第一帧作为首尾帧，真实调用视频"
                "生成模型，保存为该项目的素材。只有在用户明确同意之后才调用——"
                "相邻两镜的视频都生成完成后，先用一句话问用户要不要在它们之间"
                "生成过渡衔接视频，用户确认了再调用这个工具，不要未经确认就自动"
                "生成。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "这段过渡视频的名称，之后用 @名称 引用，建议体现衔接的是哪两镜，例如 Scene1 Shot1-1→1-2 过渡",
                    },
                    "clip1_name": {
                        "type": "string",
                        "description": "过渡起点：前一镜已生成的镜头视频名称（不带 @ 符号），取它的最后一帧",
                    },
                    "clip2_name": {
                        "type": "string",
                        "description": "过渡终点：后一镜已生成的镜头视频名称（不带 @ 符号），取它的第一帧",
                    },
                    "description": {
                        "type": "string",
                        "description": "这段过渡应该怎么运镜/衔接，例如画面如何从一个场景自然过渡到下一个场景；不提供则使用通用的平滑过渡提示词",
                    },
                    "duration_seconds": {
                        "type": "integer",
                        "description": (
                            "过渡视频时长（秒），可选 4-15，不确定时用 5。"
                            "超出 4-15 会被服务商夹到边界值。"
                        ),
                    },
                    "generate_audio": {
                        "type": "boolean",
                        "description": (
                            "过渡片段是否要有声音，默认 true（与两段镜头视频一致，避免拼接"
                            "时出现一段突兀的静音）。只有用户明确要求过渡段静音时才设为 "
                            "false。"
                        ),
                    },
                },
                "required": ["name", "clip1_name", "clip2_name"],
            },
        },
    },
]
_EDIT_CHAT_MAX_TOOL_ITERATIONS = 6
# 「基础技能」为这个技能时，剪辑助手改走 Co-Director **多智能体团队**
# （见 director_team）：团队成员各带独立上下文、由代码按固定流水线调度，而不是
# 一个模型自导自演。其余情况（出厂默认 director-edit-assistant）仍是单智能体。
TEAM_BASE_SKILL_NAME = "ads-codirector"

# 团队一轮最多提交 8 条镜头视频（分镜上限），把它们串起来排队的上限大致就是
# "每条 5 分钟 × 条数"；这里给一个按批量的确定性预算，而不是拍一个巨大的常数。
_TEAM_VIDEO_BATCH_LIMIT = 8


def _team_video_poll_attempts(_asset_count: int = 0) -> int:
    """团队路径里单条视频的轮询预算（尝试次数，每次间隔
    ``_EDIT_CHAT_VIDEO_POLL_INTERVAL_S``）。

    单智能体路径一轮只出一条视频，默认 30 次（5 分钟）够用；团队并发提交整批、
    供应商串行出片，排在后面的那几条会把预算全花在排队上。按"最坏情况排在最后
    一位"给预算：整批上限 × 单条预算。
    """
    return _EDIT_CHAT_VIDEO_POLL_MAX_ATTEMPTS * _TEAM_VIDEO_BATCH_LIMIT
# generate_video 自身的内部轮询预算只有 ~120s（见 video_gen_tools 模块
# docstring），真实生成经常需要更久——generate_shot_video 在工具调用内部
# 自己接着轮询到真正完成为止，而不是把一个 status=pending 的半成品素材扔
# 给模型：剪辑对话没有实验室画布那样的后台轮询 UI，这里不等到底，用户在
# 对话里就永远看不到这段视频到底成没成。
_EDIT_CHAT_VIDEO_POLL_INTERVAL_S = 10
_EDIT_CHAT_VIDEO_POLL_MAX_ATTEMPTS = 30  # 30 * 10s = 5 分钟，叠加 generate_video 自身的 ~120s 预算
# "角色" composer 的输入约定是 "名称: 描述"（如 "美妆博主: 一位..."），
# 冒号支持全角/半角。识别出来的名称直接作为素材的 name，与图片素材命名后
# 可用 "@名称" 引用的机制保持一致；识别不出格式时整段文本仍按描述处理。
_RE_CHARACTER_NAME = re.compile(r"^\s*([^:：\n]{1,40})[:：]\s*(.+)$", re.DOTALL)

# "图片参考"（imageRef）处理卡片/generate_design_image 的多参考图合成一次
# 最多接受几张参考图——generate_visual 本身不限制数量，这里设一个实用上限
# 避免请求体/prompt 里 @引用过多，托底供应商侧的负载与耐心。
_MAX_IMAGE_REFERENCES = 4


class DirectorRpcError(Exception):
    """Director RPC 稳定业务错误（带 code，供前端/网关透传）.

    与 skill_manager.SkillRpcError 完全同构，供 interface.py 的错误处理
    走同一条 `code = getattr(exc, "code", None)` 透传路径。
    """

    code: str
    message: str

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


# 「自动」画面比例：图生视频 / 视频连视频默认跟随输入素材的比例（与实验室卡片
# labMediaRatio.nearestAspectRatio 同一套候选与取法）。固定 16:9 时，竖屏首帧
# 会被服务商按请求比例裁切，成片变成横屏、主体被切掉一半。
_AUTO_ASPECT_RATIOS = ("16:9", "9:16", "1:1", "4:3")
_DEFAULT_ASPECT_RATIO = "16:9"


def nearest_aspect_ratio(width: int, height: int) -> str | None:
    """Closest supported ratio to ``width:height`` by log distance; None for bad sizes."""
    if width <= 0 or height <= 0:
        return None
    import math

    actual = math.log(width / height)
    return min(
        _AUTO_ASPECT_RATIOS,
        key=lambda r: abs(math.log(int(r.split(":")[0]) / int(r.split(":")[1])) - actual),
    )


async def _input_aspect_ratio(file_path: str | None) -> str:
    """The 「自动」ratio for an input image or video; 16:9 when it cannot be read."""
    if not file_path:
        return _DEFAULT_ASPECT_RATIO
    size: tuple[int, int] | None = None
    try:
        if is_image_file(file_path):
            from PIL import Image

            with Image.open(file_path) as img:
                size = img.size
        else:
            size = (await probe_media(resolve_ffmpeg(), file_path)).size
    except (OSError, ValueError, ComposeError) as exc:
        logger.info("[director] 无法读取素材尺寸，比例按 16:9: %s (%s)", file_path, exc)
    ratio = nearest_aspect_ratio(*size) if size else None
    return ratio or _DEFAULT_ASPECT_RATIO


def _parse_generation_result(result_str: str) -> dict[str, Any]:
    """解析 generate_video / check_video_status / generate_visual 的自然语言返回.

    这三个工具都返回提示性字符串而非结构化 JSON（其函数签名/返回约定本次
    明确排除在改造范围之外），因此这里做的是必要的字符串解析，而非结构化
    协议解析 —— 三种结果形态：
    - "[ERROR]: ..." 前缀 → 失败
    - "Video job {job_id} submitted and still ..."（generate_video 预算用尽）
      或 "Video job {job_id} is still ..."（check_video_status 还没完成）
      → 视频任务仍在生成中，**都要把 job_id 带出来**，复查循环才能接着轮询
    - 含 "Saved to: {path}" → 生成完成（视频/图片共用同一 _download_video
      文案；图片多路径以 ", " 拼接，这里取第一张）
    """
    if result_str.startswith("[ERROR]:"):
        return {"status": "failed", "error": result_str}

    still_running = _RE_STILL_RUNNING_JOB_ID.match(result_str)
    if still_running:
        return {"status": "pending", "job_id": still_running.group(1)}

    saved_to = _RE_SAVED_TO.search(result_str)
    if saved_to:
        raw_path = saved_to.group(1).strip()
        first_path = raw_path.split(", ")[0].strip()
        return {"status": "ready", "file_path": first_path}

    # 既不是错误、还在生成中，也不是"已保存"——例如 check_video_status 的
    # "Video job {id} is still {status}." 分支：仍视为进行中，而非失败。
    return {"status": "pending"}


def _parse_character_prompt(prompt: str) -> tuple[str | None, str]:
    """从 "名称: 描述" 格式里拆出角色名称，用作素材的 name。

    识别不出该格式（没有冒号，或冒号前/后为空）时返回 (None, prompt)，
    整段文本原样作为生成描述——不强制用户遵守格式。
    """
    match = _RE_CHARACTER_NAME.match(prompt)
    if not match:
        return None, prompt
    name = match.group(1).strip()
    description = match.group(2).strip()
    if not name or not description:
        return None, prompt
    return name, description


class DirectorManager:
    """导演模式的项目/生成 RPC 处理器（进程内单例，见 interface.py 构造点）."""

    def __init__(self) -> None:
        self._store = DirectorStore()
        # 不是用来保护 director_state.json 的——DirectorStore 的
        # _load/_save（含 append_asset 等）全程没有一个 await，在 asyncio
        # 单线程协作调度下天然不会被另一个协程打断，本来就不需要这把锁
        # （见 director_store 模块 docstring）。这把锁目前只用来串行化
        # 剪辑助手 一轮对话里可能连续发起的多次工具调用/模型请求（见
        # handle_director_edit_chat_send 及其调用的
        # _execute_generate_design_image / _execute_generate_shot_video）
        # ——那些调用之间本身就该按模型给的顺序一个接一个跑，用锁保证顺序
        # 更省事。handle_director_generate 里对 generate_visual/
        # generate_video 的调用不再用这把锁：那是"打给生成服务商的这次
        # 请求要不要排队"的效率决定，不是正确性要求，去掉锁能让 实验室
        # 一张处理卡片同时开的多份输出真正并发跑起来，而不是排队等最慢的。
        self._lock = asyncio.Lock()

    async def handle_director_projects_list(self, params: dict) -> dict:
        projects = self._store.list_projects()
        return {
            "projects": [p.to_dict() for p in projects],
            "asset_counts": self._store.asset_counts(),
        }

    async def handle_director_projects_get(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        if not project_id:
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id")
        project = self._store.get_project(project_id)
        if project is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")
        return {"project": project.to_dict()}

    async def handle_director_projects_rename(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        name = str(params.get("name") or "").strip()
        if not project_id:
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id")
        if not name:
            raise DirectorRpcError("INVALID_PARAMS", "项目名称不能为空")
        if self._store.get_project(project_id) is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")
        project = self._store.rename_project(project_id, name)
        return {"project": project.to_dict()}

    async def handle_director_projects_delete(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        if not project_id:
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id")
        if self._store.get_project(project_id) is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")

        doomed = self._store.get_project(project_id)
        cloud_keys = [
            str((asset.params or {}).get("cloud_object_key") or "")
            for asset in (doomed.assets if doomed else [])
        ]
        self._store.delete_project(project_id)
        for key in cloud_keys:
            if key:
                await asyncio.to_thread(_delete_public_object, key)

        # 尽力删除整个项目目录（素材文件等）；失败只记日志，不影响已经生效
        # 的元数据删除——跟 handle_director_asset_delete 对单个素材文件的
        # 处理是同一个原则，用户在 UI 上看到的"已删除"以 director_state.json
        # 为准。
        try:
            project_dir = get_project_dir(project_id)
            if project_dir.exists():
                shutil.rmtree(project_dir, ignore_errors=True)
        except OSError:
            logger.exception("[DirectorManager] 删除项目目录失败: %s", project_id)

        return {
            "projects": [p.to_dict() for p in self._store.list_projects()],
            "asset_counts": self._store.asset_counts(),
        }

    def _resolve_at_references(
        self, project: DirectorProject, prompt: str, max_refs: int
    ) -> tuple[str, list[str]]:
        """解析提示词中最多 max_refs 个 "@名称" 引用为已命名图片/角色素材的路径.

        跨类别：无论当前是图片还是视频生成模式，@ 引用总是从该项目"素材 ·
        图片"和"素材 · 角色"分类里找已命名、已就绪的图片（视频素材不可作为
        引用源；角色素材本质上就是一张人物参考图，和普通图片素材同等对待
        ——见 handle_director_generate 里 "角色"素材生成时的注释）。按出现
        顺序取前 max_refs 个命中，命中的 token 从提示词里移除（其余文本原样
        发给模型）。image 模式下 max_refs=_MAX_IMAGE_REFERENCES，结果整体
        作为 generate_visual 的 reference_image_paths（一张或多张参考图的
        多图合成）；video 模式下 max_refs=2，调用方把结果按顺序映射为
        first_frame_path（首帧）/ last_frame_path（尾帧）——generate_video
        最多只接受这两张。未命中任何素材时原样返回 (prompt, [])。

        "@名称" 的边界按项目里已存在的素材名称本身来定，不能假设 @引用后面
        一定跟着空白再结束——中文文本里 "@名称" 后面通常紧跟着别的字/标点、
        没有空格分隔（比如模型自己写的"把@道具名放在@场景名的台面上"），
        原来那种按 \\S+ 切 token 的正则会把 "@道具名放在@场景名的台面上"
        整段当成一个查无此素材的 token：一个引用都匹配不上，还顺带把紧跟
        在后面的第二个 "@场景名" 也吞没在同一个 token 里，永远扫描不到。
        这里改成直接用项目里已有的素材名称构造一个 "@(名称1|名称2|...)"
        的联合正则，名称按长度降序排列，保证像 "Fox"/"FoxPickB" 这样互为
        前缀的两个名称在同一位置上优先命中更长的那个。
        """
        names = {a.name for a in project.assets if a.name}
        if not names:
            return (prompt, [])
        pattern = re.compile("@(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + ")")

        resolved: list[str] = []
        cleaned = prompt
        offset = 0
        for match in pattern.finditer(prompt):
            if len(resolved) >= max_refs:
                break
            asset = self._store.find_asset_by_name(project.project_id, match.group(1))
            if not (asset and asset.type in ("image", "character") and asset.status == "ready" and asset.file_path):
                continue
            resolved.append(asset.file_path)
            start, end = match.start() - offset, match.end() - offset
            cleaned = cleaned[:start] + cleaned[end:]
            offset += match.end() - match.start()
        cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
        return (cleaned or prompt, resolved) if resolved else (prompt, [])

    def _resolve_asset_path(self, project: DirectorProject, asset_id: str) -> str | None:
        """按 asset_id 直接取一张就绪图片/角色素材的路径（不经过 "@名称" 文本解析）.

        供 实验室 节点画布使用——节点间的连线本身就是显式引用，不需要（也不该）
        把连线再编码成提示词里的 "@名称" 文本。角色素材本质上就是一张人物
        参考图，和普通图片素材同等对待。
        """
        if not asset_id:
            return None
        asset = next((a for a in project.assets if a.asset_id == asset_id), None)
        if asset and asset.type in ("image", "character") and asset.status == "ready" and asset.file_path:
            return asset.file_path
        return None

    def _resolve_video_asset(self, project: DirectorProject, asset_id: str) -> DirectorAsset | None:
        """按 asset_id 取一段就绪视频素材本身——视频连视频既要用它的本地
        路径（抓首尾帧），也要用它的原始生成提示词（拼接过渡提示词的背景
        信息，见 _compose_video_bridge_prompt），所以返回整个素材对象而不是
        只返回路径。"""
        if not asset_id:
            return None
        asset = next((a for a in project.assets if a.asset_id == asset_id), None)
        if asset and asset.type == "video" and asset.status == "ready" and asset.file_path:
            return asset
        return None

    def _resolve_video_asset_path(self, project: DirectorProject, asset_id: str) -> str | None:
        """按 asset_id 取一段就绪视频素材的本地路径，与 _resolve_asset_path
        同构，只是素材类型换成 video。"""
        asset = self._resolve_video_asset(project, asset_id)
        return asset.file_path if asset else None

    async def _run_motion_ref2video(  # pylint: disable=huawei-too-many-arguments
        self,
        project: DirectorProject,
        prompt: str,
        reference_asset_ids: list[str],
        motion_asset_id: str,
        audio_asset_id: str,
        params: dict,
        *,
        aspect_ratio: str,
        resolution: str,
        save_dir: str,
    ) -> tuple[str, dict, str]:
        """动作参考生视频: stills say who and what, the reference clip says how they move.

        Returns the generate_video result, the params to store and the prompt used.
        """
        if not (video_gen_enabled() and video_gen_configured()):
            raise DirectorRpcError("NOT_CONFIGURED", "视频生成未配置，请先在设置中配置「视频处理」")
        if not prompt:
            raise DirectorRpcError("INVALID_PARAMS", "动作参考生视频需要填写提示词，说明谁在什么地方做参考视频里的动作")
        image_paths = [
            asset.file_path
            for asset_id in reference_asset_ids
            for asset in project.assets
            if asset.asset_id == asset_id
            and asset.type in ("image", "character")
            and asset.status == "ready"
            and asset.file_path
        ]
        if not image_paths:
            raise DirectorRpcError("INVALID_PARAMS", "动作参考生视频需要先连接至少一张参考图片（人物、服装或场景）")
        if len(image_paths) > _MAX_VIDEO_REFERENCE_IMAGES:
            raise DirectorRpcError(
                "INVALID_PARAMS", f"动作参考生视频最多连接 {_MAX_VIDEO_REFERENCE_IMAGES} 张参考图片"
            )
        motion = self._resolve_video_asset(project, motion_asset_id)
        if motion is None:
            raise DirectorRpcError("INVALID_PARAMS", "动作参考生视频需要先连接一段已就绪的动作参考视频")
        try:
            seconds = (await probe_media(resolve_ffmpeg(), motion.file_path)).duration
        except ComposeError:
            seconds = None
        low, high = _MOTION_REFERENCE_SECONDS
        if seconds is not None and not low <= seconds <= high + 0.5:
            raise DirectorRpcError(
                "INVALID_PARAMS",
                f"动作参考视频要在 {low:.0f} 到 {high:.0f} 秒之间（现在是 {seconds:.1f} 秒），可以先用「视频剪裁」卡片剪一段",
            )
        audio = None
        if audio_asset_id:
            audio = next(
                (
                    a
                    for a in project.assets
                    if a.asset_id == audio_asset_id and a.type == "audio" and a.status == "ready" and a.file_path
                ),
                None,
            )
            if audio is None:
                raise DirectorRpcError("INVALID_PARAMS", "连接的参考音频还没有就绪")
        duration_seconds = int(params.get("duration_seconds") or 5)
        # The song goes under the picture later, so the default is a silent clip.
        generate_audio_flag = bool(params.get("generate_audio") or False)
        gen_params = {
            "aspect_ratio": aspect_ratio,
            "resolution": resolution,
            "duration_seconds": duration_seconds,
            "generate_audio": generate_audio_flag,
            "reference_image_path": image_paths[0],
            "reference_image_paths": image_paths,
            "input_video_asset_id": motion.asset_id,
            "input_video_path": motion.file_path,
            "input_audio_asset_id": audio.asset_id if audio else None,
            "input_audio_path": audio.file_path if audio else None,
        }
        result = await generate_video._func(
            prompt=prompt,
            aspect_ratio=aspect_ratio,
            resolution=resolution,
            duration_seconds=duration_seconds,
            reference_image_path=image_paths[0],
            reference_image_paths=image_paths[1:] or None,
            reference_audio_path=audio.file_path if audio else None,
            reference_video_paths=[motion.file_path],
            generate_audio=generate_audio_flag,
            save_dir=save_dir,
        )
        return result, gen_params, prompt

    # 图音生视频的参考音频若走云存储连接器（见下面 _upload_audio_to_cloud_storage），
    # 用这个固定名字去查「我的扩展」里是否已连接——目前只接 Azure 存储这一种
    # 云存储连接器，不是任意 MCP 都能当"云存储"用。
    _CLOUD_STORAGE_MCP_NAME = "azure-blob-storage"
    _CLOUD_STORAGE_AUDIO_PREFIX = "audio"

    async def _upload_audio_to_cloud_storage(self, audio_asset: DirectorAsset) -> str | None:
        """若云存储连接器（azure-blob-storage）已连接，把一个就绪音频素材上传到
        它的 audio/ 目录，返回公网 HTTPS 直链；未连接、素材文件不存在、或
        上传失败时一律返回 None——调用方据此回退到本地文件路径（走
        generate_video 自己的 base64 内联编码，受 _MAX_REFERENCE_AUDIO_BYTES
        体积上限限制）。

        云存储在这里是"有就用，没有就按老路子走"的可选路径，不是图音生视频
        的硬依赖——没连云存储、或上传这一步本身失败/超时，都不应该让生成
        直接报错，只是拿不到体积豁免/直链而已。

        走 call_mcp_tool（优先复用 mcp.connect 时就建立好的常驻连接，连接
        没缓存住才退回临时连接）而不是每次都另起一个临时连接——图音生视频
        每次生成都要调这一下，常驻连接能省掉一次进程起停的固定开销；
        call_mcp_tool 自带超时兜底，上传本身卡住也不会把整张卡的生成时间
        拖到没有上限。
        """
        entry = get_mcp_server_config(self._CLOUD_STORAGE_MCP_NAME)
        if entry is None:
            return None
        if not audio_asset.file_path or not os.path.isfile(audio_asset.file_path):
            return None
        # 素材在本地磁盘上的文件名本身就是全局唯一的（TTS 产物是
        # audio_<timestamp>_<8位hex>.ext，上传素材是 upload_<16位hex>.ext，
        # 见 audio_gen_tools.generate_audio / director_multipart_http），
        # 不需要再拿 asset_id 加前缀防重名——直接存成 audio/<原文件名>。
        blob_name = f"{self._CLOUD_STORAGE_AUDIO_PREFIX}/{os.path.basename(audio_asset.file_path)}"
        try:
            result = await call_mcp_tool(
                entry,
                "upload_file",
                {"local_path": audio_asset.file_path, "blob_name": blob_name},
                timeout_s=20.0,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "[director] cloud storage upload for audio asset '%s' failed: %s",
                audio_asset.asset_id, exc,
            )
            return None
        if isinstance(result, str) and result.strip().lower().startswith(("http://", "https://")):
            return result.strip()
        logger.warning(
            "[director] cloud storage upload for audio asset '%s' returned an unexpected "
            "result instead of a URL: %r", audio_asset.asset_id, result,
        )
        return None

    async def _describe_clip_edge(self, clip_path: str, edge_label: str) -> str:
        """用视频理解（VLM）描述一段视频开头/结尾部分的画面内容，供视频连视频
        拼接过渡提示词时参考。edge_label 是中文方位词（"结尾"/"开头"），直接
        拼进提问文本里。

        视频理解未配置、或这次分析失败，都返回空字符串——调用方把它当作
        "这段信息拿不到"处理：FLF2V 本身不依赖这段描述（它只是让过渡提示词
        更贴合两段源片的实际内容），这一步失败不应该让整个视频连视频生成
        跟着失败。
        """
        if not _video_understanding_configured():
            return ""
        query = (
            f"仔细观看这段视频的{edge_label}部分（最后/最初几秒），用一到两句"
            "中文描述画面内容：主体是谁/是什么、正在做什么动作、镜头运动方向、"
            "构图与光线氛围。只输出描述本身，不要标题、时间码或任何解释性文字。"
        )
        try:
            result = (
                await video_understanding._func({"query": query, "video_path": clip_path}) or ""
            )
        except Exception:  # noqa: BLE001 - 这一步是锦上添花，不能让异常中断主流程
            logger.warning("[director] video_bridge VLM 分析%s失败", edge_label, exc_info=True)
            return ""
        result = result.strip()
        if not result or result.startswith("[ERROR]:"):
            return ""
        return result

    @staticmethod
    def _compose_video_bridge_prompt(
        base_prompt: str,
        *,
        clip1_source_prompt: str,
        clip2_source_prompt: str,
        clip1_description: str,
        clip2_description: str,
    ) -> str:
        """把 FLF2V 过渡提示词（base_prompt，用户填写或卡片默认文案）与两段
        源片各自的背景信息拼成最终提示词：视频理解对结尾/开头画面的描述，
        以及这两段素材当初各自是用什么提示词生成出来的（asset.prompt）。

        FLF2V 只拿到两张静态首尾帧，不知道"结尾正在发生什么动作"或"这个
        场景原本是什么"——这段背景信息补上这一块，让生成的过渡更贴合两段
        原片的实际内容，而不是单纯按两张静态图去猜。四段信息任意一段拿不到
        就跳过，不强求齐全；全部拿不到时原样返回 base_prompt。
        """
        clip1_bits = [
            bit
            for bit in (
                f"原片场景/生成描述: {clip1_source_prompt}" if clip1_source_prompt else "",
                f"结尾画面内容: {clip1_description}" if clip1_description else "",
            )
            if bit
        ]
        clip2_bits = [
            bit
            for bit in (
                f"原片场景/生成描述: {clip2_source_prompt}" if clip2_source_prompt else "",
                f"开头画面内容: {clip2_description}" if clip2_description else "",
            )
            if bit
        ]
        context_lines = [
            *(["片段一（衔接处为结尾）—— " + "；".join(clip1_bits)] if clip1_bits else []),
            *(["片段二（衔接处为开头）—— " + "；".join(clip2_bits)] if clip2_bits else []),
        ]
        if not context_lines:
            return base_prompt
        context_block = "\n".join(context_lines)
        return (
            f"{base_prompt}\n\n"
            "以下是两段源片各自的背景信息（由视频理解分析画面 + 原始生成提示词"
            "得到），帮助让过渡的主体、动作和场景衔接更准确：\n"
            f"{context_block}"
        )

    async def _run_video_bridge_flf2v(
        self,
        *,
        clip1_asset: DirectorAsset,
        clip2_asset: DirectorAsset,
        prompt: str,
        aspect_ratio: str,
        resolution: str,
        duration_seconds: int,
        generate_audio: bool,
        save_dir: str,
    ) -> tuple[str, dict[str, Any]]:
        """核心 FLF2V 桥接调用：抓片段一的最后一帧 + 片段二的第一帧，用视频
        理解（VLM）分析这两处衔接画面、结合两段素材各自的原始生成提示词，
        把 base prompt 拼成更贴合实际内容的过渡提示词（见
        _describe_clip_edge / _compose_video_bridge_prompt），再连同首尾帧
        一起送给 generate_video。

        实验室画布的 video_bridge RPC 分支（见上面 handle_director_generate）
        与剪辑助手的 generate_video_bridge 工具（见下面
        _execute_generate_video_bridge）共用这一个实现——两条入口只是
        clip1_asset/clip2_asset 的来源不同（前者是连线的 asset_id 解析出的
        素材，后者是 @名称/工具参数解析出的素材），FLF2V 调用本身完全一致，
        不应该维护两份。抓帧失败统一抛 DirectorRpcError("GENERATION_FAILED",
        ...)，调用方不需要分别处理 ComposeError。
        """
        clip1_path = str(clip1_asset.file_path)
        clip2_path = str(clip2_asset.file_path)
        with tempfile.TemporaryDirectory(prefix="video_bridge_") as tmp_dir:
            try:
                last_frame_png = await extract_frame(
                    clip1_path, Path(tmp_dir) / "clip1_last.png", position="last"
                )
                first_frame_png = await extract_frame(
                    clip2_path, Path(tmp_dir) / "clip2_first.png", position="first"
                )
            except ComposeError as exc:
                raise DirectorRpcError("GENERATION_FAILED", exc.message) from exc

            clip1_description, clip2_description = await asyncio.gather(
                self._describe_clip_edge(clip1_path, "结尾"),
                self._describe_clip_edge(clip2_path, "开头"),
            )
            effective_prompt = self._compose_video_bridge_prompt(
                prompt,
                clip1_source_prompt=clip1_asset.prompt,
                clip2_source_prompt=clip2_asset.prompt,
                clip1_description=clip1_description,
                clip2_description=clip2_description,
            )

            # 两段源片路径记进 params：供前端 buildFlowFromChat 把它们还原成
            # 两条依赖连线（video1/video2 端口），与 input_video_path 的
            # 还原套路相同，只是这里是两段而不是一段。VLM 描述与实际送给
            # 模型的 effective_prompt 也记进去，方便事后追溯这次过渡是基于
            # 什么背景信息生成的。
            gen_params: dict[str, Any] = {
                "aspect_ratio": aspect_ratio,
                "resolution": resolution,
                "duration_seconds": duration_seconds,
                "generate_audio": generate_audio,
                "bridge_clip1_path": clip1_path,
                "bridge_clip2_path": clip2_path,
                "bridge_clip1_description": clip1_description,
                "bridge_clip2_description": clip2_description,
                "bridge_effective_prompt": effective_prompt,
            }
            result_str = await generate_video._func(
                prompt=effective_prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                duration_seconds=duration_seconds,
                first_frame_path=str(last_frame_png),
                last_frame_path=str(first_frame_png),
                generate_audio=generate_audio,
                save_dir=save_dir,
            )
            return result_str, gen_params

    async def handle_director_projects_create(self, params: dict) -> dict:
        name = str(params.get("name") or "").strip()
        if not name:
            raise DirectorRpcError("INVALID_PARAMS", "项目名称不能为空")
        project = self._store.create_project(name)
        return {"project": project.to_dict(), "asset_counts": self._store.asset_counts()}

    async def handle_director_generate(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        mode = str(params.get("mode") or "").strip()
        prompt = str(params.get("prompt") or "").strip()
        first_frame_asset_id = str(params.get("first_frame_asset_id") or "").strip()
        last_frame_asset_id = str(params.get("last_frame_asset_id") or "").strip()
        raw_reference_asset_ids = params.get("reference_asset_ids")
        reference_asset_ids = (
            [str(x).strip() for x in raw_reference_asset_ids if str(x).strip()]
            if isinstance(raw_reference_asset_ids, list)
            else []
        )
        input_video_asset_id = str(params.get("input_video_asset_id") or "").strip()
        input_video_url = str(params.get("input_video_url") or "").strip()
        input_audio_asset_id = str(params.get("input_audio_asset_id") or "").strip()
        input_audio_url = str(params.get("input_audio_url") or "").strip()
        # 仅 video_bridge（视频连视频）使用：要桥接的两段视频素材。
        clip1_asset_id = str(params.get("clip1_asset_id") or "").strip()
        clip2_asset_id = str(params.get("clip2_asset_id") or "").strip()
        # 显式连线本身就是一次完整的请求——视频生音频只连了一路视频、没写
        # 任何文案时同样如此（解说文案由视频理解自己写出来），所以输入视频
        # 也要算进“有显式引用”，不能被下面的空提示词校验拦住。图音生视频
        # 同理：连上音频（或填了音频链接）就是一次完整的请求。视频连视频
        # 连了两段素材同理，但它的提示词是过渡描述，始终必填（下面单独校验），
        # 不靠这个开关放行空提示词。
        has_explicit_reference = bool(
            first_frame_asset_id
            or last_frame_asset_id
            or reference_asset_ids
            or input_video_asset_id
            or input_audio_asset_id
            or input_audio_url
            or clip1_asset_id
            or clip2_asset_id
        )

        if not project_id:
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id")
        if not prompt and not has_explicit_reference:
            raise DirectorRpcError("INVALID_PARAMS", "提示词不能为空")
        if mode not in _SUPPORTED_MODES:
            raise DirectorRpcError(
                "NOT_SUPPORTED", f"暂不支持的生成类型: {mode or '(空)'}（即将推出）"
            )
        # 只带了输入视频、没把 mode 写成 video2audio 的调用方，语义上仍然是要
        # 视频生音频（两步链路）——不能就此滑进纯 TTS 分支，把空提示词当朗读
        # 文本丢给 generate_audio（实测报 "[ERROR]: text is required."）。有输入
        # 视频就是链路模式，这里统一归一到 video2audio，下游只认一个模式名。
        if mode == "audio" and input_video_asset_id:
            mode = "video2audio"
        project = self._store.get_project(project_id)
        if project is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")

        # "角色"素材本质上是一张人物参考图（同样调用 generate_visual），
        # 只是从 "名称: 描述" 里拆出名称直接作为素材命名，不需要用户生成后
        # 再手动重命名一遍。
        character_name: str | None = None
        if mode == "character":
            character_name, prompt = _parse_character_prompt(prompt)

        aspect_ratio = str(params.get("aspect_ratio") or "16:9")
        # 「自动」：图生视频 / 视频连视频按输入素材（首帧图 / 片段一）的真实比例出片，
        # 由下面各分支在拿到输入路径后改写 aspect_ratio。
        aspect_ratio_auto = bool(params.get("aspect_ratio_auto"))
        resolution = str(
            params.get("resolution")
            or (
                "720p"
                if mode in ("video", _MODE_IMAGE_AUDIO2VIDEO, _MODE_VIDEO2VIDEO, _MODE_VIDEO_BRIDGE, _MODE_MOTION_REF2VIDEO)
                else "512"
            )
        )
        save_dir = str(get_project_assets_dir(project_id))

        if mode == "video":
            if not (video_gen_enabled() and video_gen_configured()):
                raise DirectorRpcError("NOT_CONFIGURED", "视频生成未配置，请先在设置中配置「视频处理」")
            duration_seconds = int(params.get("duration_seconds") or 15)
            # 这个局部布尔量不能叫 generate_audio：整个函数作用域里 audio 模式还要
            # 调用同名的 generate_audio 工具函数，而局部赋值会让该名字在整个函数
            # 内变成局部变量，导致调用点 UnboundLocalError。
            generate_audio_flag = bool(params.get("generate_audio") or False)
            # 实验室节点画布：连线本身就是显式引用，直接按 asset_id 取路径；
            # 未提供时回退到 composer 的 "@名称" 文本解析（最多 2 个 @引用：
            # 第 1 个当首帧，第 2 个当尾帧），两条路径互斥、不叠加。
            first_frame_path = self._resolve_asset_path(project, first_frame_asset_id)
            last_frame_path = self._resolve_asset_path(project, last_frame_asset_id)
            if first_frame_path or last_frame_path:
                cleaned_prompt = prompt or "Generate a video based on the provided reference image(s)."
            else:
                cleaned_prompt, ref_paths = self._resolve_at_references(project, prompt, max_refs=2)
                first_frame_path = ref_paths[0] if len(ref_paths) > 0 else None
                last_frame_path = ref_paths[1] if len(ref_paths) > 1 else None
            if aspect_ratio_auto and first_frame_path:
                aspect_ratio = await _input_aspect_ratio(first_frame_path)
            gen_params: dict[str, Any] = {
                "aspect_ratio": aspect_ratio,
                "resolution": resolution,
                "duration_seconds": duration_seconds,
                "generate_audio": generate_audio_flag,
            }
            if first_frame_path:
                gen_params["first_frame_path"] = first_frame_path
            if last_frame_path:
                gen_params["last_frame_path"] = last_frame_path
            # 这里故意不拿 self._lock：它序列化的是"打给生成服务商的这次
            # 请求"本身，不是 director_state.json 的读改写——后者
            # （DirectorStore._load/_save，见下面 append_asset）全程没有一个
            # await，在 asyncio 单线程协作调度下本来就不可能被另一个协程的
            # 同类调用打断，天然互斥，不靠这把锁保护。锁如果继续包住这次
            # await，效果只是白白把多个并发的 director.generate 请求（比如
            # 实验室 一张处理卡片同时开了几份输出）在生成服务商那一步强行
            # 排成队——串行等最慢的是效率问题，不是正确性问题，去掉锁才能
            # 真正让它们并发跑起来。
            result_str = await generate_video._func(
                prompt=cleaned_prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                duration_seconds=duration_seconds,
                first_frame_path=first_frame_path,
                last_frame_path=last_frame_path,
                generate_audio=generate_audio_flag,
                save_dir=save_dir,
            )
        elif mode == _MODE_VIDEO_UPSCALE:
            if not (video_gen_enabled() and video_gen_configured()):
                raise DirectorRpcError("NOT_CONFIGURED", "视频生成未配置，请先在设置中配置「视频处理」")
            if not video_upscale_supported():
                raise DirectorRpcError("UPSCALE_NOT_SUPPORTED", "only MiniMax can upgrade a clip to 2K")
            source = self._resolve_video_asset(project, input_video_asset_id)
            if source is None:
                raise DirectorRpcError("UPSCALE_NO_INPUT", "connect a ready video asset first")
            # Refused here because the provider would bill or reject a second pass.
            if str((source.params or {}).get("resolution") or "").upper() == _UPSCALE_RESOLUTION:
                raise DirectorRpcError("UPSCALE_ALREADY_2K", "this clip is already 2K")
            task_id = _RE_VIDEO_TASK_ID.match(Path(source.file_path).stem)
            if task_id is None:
                raise DirectorRpcError("UPSCALE_NOT_GENERATED", "only clips generated by MiniMax can be upgraded")
            # input_video_path restores the edge in buildFlowFromChat; upscaled
            # tells this card apart from 视频生视频, which records the same path.
            gen_params = {
                **{k: v for k, v in (source.params or {}).items() if k in ("aspect_ratio", "duration_seconds")},
                "resolution": _UPSCALE_RESOLUTION,
                "input_video_path": source.file_path,
                "upscaled": True,
            }
            prompt = source.prompt
            character_name = f"{source.name}_2K" if source.name else None
            result_str = await upscale_video(task_id.group(1), save_dir)
        elif mode == _MODE_VIDEO2VIDEO:
            # 视频生视频 = 一次 reference-to-video 调用，参考的是**源片本身**：
            # 模型按提示词重绘画面，保留源片的主体与运动。源片有两条来路——
            # 卡片上填的公网 HTTPS 直链，或端口连进来的视频素材；填了链接就以
            # 链接为准（卡片上也会显示当前用的是哪一路），与图音生视频的
            # 音频链接完全同构。
            if not (video_gen_enabled() and video_gen_configured()):
                raise DirectorRpcError("NOT_CONFIGURED", "视频生成未配置，请先在设置中配置「视频处理」")
            # 提示词就是"要改成什么样"的全部说明，这张卡片没有它就没有生成目标
            # （不能像文生视频那样回落到一句默认提示词）。
            if not prompt:
                raise DirectorRpcError("INVALID_PARAMS", "视频生视频需要填写提示词，说明要把这段视频改成什么样")
            if input_video_url:
                if not input_video_url.lower().startswith("https://"):
                    raise DirectorRpcError(
                        "INVALID_PARAMS",
                        "视频链接必须是 https 开头的可公网访问地址（生成接口只接受 HTTPS 直链）",
                    )
                source_video_path = input_video_url
            else:
                # 连进来的本地素材目前送不出去：参考视频由服务商自己去抓，只认
                # HTTPS 直链，本地文件（以及 data: URI）一律被拒。在能明确说明
                # 原因的地方就明确说，好过让用户对着服务商那句
                # "Only HTTPS URLs are allowed" 猜是哪一步出了问题。
                wired_asset = next(
                    (
                        asset
                        for asset in project.assets
                        if asset.asset_id == input_video_asset_id
                        and asset.type == "video"
                        and asset.status == "ready"
                        and asset.file_path
                    ),
                    None,
                )
                if wired_asset is None:
                    raise DirectorRpcError(
                        "INVALID_PARAMS", "视频生视频需要先连接一个已就绪的视频素材，或填写视频链接"
                    )
                # 连的是本地素材：服务商只认 HTTPS 直链，先把素材传进对象存储
                # 换成预签名链接；对象存储没配/上传失败才回落到报错。
                published = await asyncio.to_thread(
                    _publish_asset, wired_asset.file_path, wired_asset.asset_id,
                )
                if published:
                    source_video_path, cloud_object_key = published
                    self._store.update_asset(
                        project_id, wired_asset.asset_id,
                        params={**(wired_asset.params or {}), "cloud_object_key": cloud_object_key},
                    )
                else:
                    source_label = (
                        wired_asset.name or wired_asset.prompt or Path(str(wired_asset.file_path)).name
                    )
                    raise DirectorRpcError(
                        "INVALID_PARAMS",
                        f"视频生视频需要公网 HTTPS 的视频链接，本地素材「{source_label}」也换不到直链"
                        "（未配置对象存储或上传失败）。请把这段视频放到可公网访问的地址，"
                        "再把链接填到卡片的「视频链接」里。",
                    )
            duration_seconds = int(params.get("duration_seconds") or 15)
            # 成片是否带音轨由卡片上的选项决定；没带这个字段（旧画布数据、或别的
            # 调用方）时按"有声音"处理——这张卡片的输入是一段带音轨的源片，重绘
            # 画面不该顺手把源片的声音抹掉。
            raw_generate_audio = params.get("generate_audio")
            generate_audio_flag = True if raw_generate_audio is None else bool(raw_generate_audio)
            # 源片路径记进 params：既供事后追溯"这段成片是从哪条源片改出来的"，
            # 也供前端 buildFlowFromChat 还原输入（链接还原成卡片上的输入框，
            # 本地素材还原成一条依赖连线，与 input_video_path 同一套路子）。
            gen_params = {
                "aspect_ratio": aspect_ratio,
                "resolution": resolution,
                "duration_seconds": duration_seconds,
                "generate_audio": generate_audio_flag,
                "input_video_path": source_video_path,
            }
            result_str = await generate_video._func(
                prompt=prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                duration_seconds=duration_seconds,
                reference_video_path=source_video_path,
                generate_audio=generate_audio_flag,
                save_dir=save_dir,
            )
        elif mode == _MODE_VIDEO_BRIDGE:
            # 视频连视频：从片段一的最后一帧、片段二的第一帧各抓一张静态图，
            # 按 FLF2V 送给 generate_video，复用的是"图生视频"卡片本来就在用
            # 的首尾帧接口——区别只在首尾帧是自动抓出来的，不是用户挑的图片。
            if not (video_gen_enabled() and video_gen_configured()):
                raise DirectorRpcError("NOT_CONFIGURED", "视频生成未配置，请先在设置中配置「视频处理」")
            clip1_asset_obj = self._resolve_video_asset(project, clip1_asset_id)
            clip2_asset_obj = self._resolve_video_asset(project, clip2_asset_id)
            if not clip1_asset_obj or not clip2_asset_obj:
                raise DirectorRpcError(
                    "INVALID_PARAMS", "视频连视频需要先连接两段已就绪的视频素材（片段一 + 片段二）"
                )
            # 过渡提示词是模型的方向依据——FLF2V 只给了首尾两张静态图，没有
            # 提示词时模型无从得知该怎么从第一张动到第二张；_run_video_bridge_flf2v
            # 会在此基础上再用视频理解 + 两段素材各自的原始生成提示词补上背景
            # 信息，但这个起点本身仍然必填。
            if not prompt:
                raise DirectorRpcError(
                    "INVALID_PARAMS", "视频连视频需要填写过渡提示词，说明两段素材之间应该如何衔接"
                )
            duration_seconds = int(params.get("duration_seconds") or 15)
            generate_audio_flag = bool(params.get("generate_audio") or False)
            if aspect_ratio_auto:
                aspect_ratio = await _input_aspect_ratio(clip1_asset_obj.file_path)
            result_str, gen_params = await self._run_video_bridge_flf2v(
                clip1_asset=clip1_asset_obj,
                clip2_asset=clip2_asset_obj,
                prompt=prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                duration_seconds=duration_seconds,
                generate_audio=generate_audio_flag,
                save_dir=save_dir,
            )
        elif mode == _MODE_IMAGE_AUDIO2VIDEO:
            # 图音生视频 = 一次 reference-to-video 调用：参考图 + 参考音频
            # 一起作为多模态参考交给模型，模型按参考音频做口型同步。参考图
            # 用的是 image1 端口（连线显式给出 asset_id），不进首帧槽位——
            # OpenRouter 对同时带 frame_images 和 input_references 的请求按
            # "纯图生视频" 处理并丢弃 input_references，那样参考音频就白连了。
            if not (video_gen_enabled() and video_gen_configured()):
                raise DirectorRpcError("NOT_CONFIGURED", "视频生成未配置，请先在设置中配置「视频处理」")
            reference_image_paths = [
                asset.file_path
                for asset_id in reference_asset_ids
                for asset in project.assets
                if asset.asset_id == asset_id
                and asset.type in ("image", "character")
                and asset.status == "ready"
                and asset.file_path
            ]
            if not reference_image_paths:
                raise DirectorRpcError("INVALID_PARAMS", "图音生视频需要先连接一个已就绪的参考图片")
            if len(reference_image_paths) > _MAX_VIDEO_REFERENCE_IMAGES:
                raise DirectorRpcError(
                    "INVALID_PARAMS", f"图音生视频最多连接 {_MAX_VIDEO_REFERENCE_IMAGES} 张参考图片"
                )
            reference_image_path = reference_image_paths[0]
            # 参考音频有两条来路：连一路音频素材，或者直接在卡片上填公网
            # HTTPS 直链（有些音频本来就在对象存储里，没必要先上传成素材再
            # 连线）。填了链接就以链接为准——卡片上也会显示当前用的是哪一路。
            input_audio_url = str(params.get("input_audio_url") or "").strip()
            audio_asset: DirectorAsset | None = None
            if input_audio_url:
                if not input_audio_url.lower().startswith(("http://", "https://")):
                    raise DirectorRpcError(
                        "INVALID_PARAMS", "音频链接必须是 http(s) 开头的可公网访问地址"
                    )
                reference_audio_path = input_audio_url
            else:
                audio_asset = next(
                    (
                        asset
                        for asset in project.assets
                        if asset.asset_id == input_audio_asset_id
                        and asset.type == "audio"
                        and asset.status == "ready"
                        and asset.file_path
                    ),
                    None,
                )
                if audio_asset is None:
                    raise DirectorRpcError(
                        "INVALID_PARAMS", "图音生视频需要先连接一个已就绪的音频素材，或填写音频链接"
                    )
                reference_audio_path = str(audio_asset.file_path)
                # 连的是素材（不是手填链接）时，云存储连上了就顺手把这段音频
                # 传上去换一条公网直链：既绕开 generate_video 内联 base64 的
                # 体积上限，也省得用户自己再去抄链接。没连云存储/上传失败就
                # 原样走本地文件路径，不影响生成——见
                # _upload_audio_to_cloud_storage 的取舍说明。
                # 先试进程内配置好的对象存储（OBS/MinIO 或腾讯云 COS）：
                # 服务商只认 HTTPS 直链，本地路径会被直接拒掉。
                published = await asyncio.to_thread(
                    _publish_asset, audio_asset.file_path, audio_asset.asset_id,
                )
                if published:
                    reference_audio_path, cloud_object_key = published
                    self._store.update_asset(
                        project_id, audio_asset.asset_id,
                        params={**(audio_asset.params or {}), "cloud_object_key": cloud_object_key},
                    )
                else:
                    # 没配对象存储时才退回云存储连接器（azure-blob-storage）。
                    cloud_audio_url = await self._upload_audio_to_cloud_storage(audio_asset)
                    if cloud_audio_url:
                        reference_audio_path = cloud_audio_url
            duration_seconds = int(params.get("duration_seconds") or 15)
            # 成片是否带音轨由卡片上的选项决定；没带这个字段（旧画布数据、
            # 或别的调用方）时按"有声音"处理——这张卡片的输入就是一段音频，
            # 默认给它配上音轨最符合预期。
            raw_generate_audio = params.get("generate_audio")
            generate_audio_flag = True if raw_generate_audio is None else bool(raw_generate_audio)
            # 两条参考路径都记进 params：文案与音频是一一对应的，事后想换
            # 参考图/音频重新生成时不必再翻素材；reference_image_path 与
            # input_audio_path 同时供前端 buildFlowFromChat 还原依赖连线用
            # （与 first_frame_path / input_video_path 同一套路子，填链接时
            # 没有可还原的素材连线，只记原始链接）。
            gen_params = {
                "aspect_ratio": aspect_ratio,
                "resolution": resolution,
                "duration_seconds": duration_seconds,
                "generate_audio": generate_audio_flag,
                "reference_image_path": reference_image_path,
                "reference_image_paths": reference_image_paths,
                "input_audio_asset_id": audio_asset.asset_id if audio_asset else None,
                "input_audio_path": reference_audio_path,
            }
            cleaned_prompt = prompt or "Generate a video that lip-syncs to the provided audio reference."
            result_str = await generate_video._func(
                prompt=cleaned_prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                duration_seconds=duration_seconds,
                reference_image_path=reference_image_path,
                # Only native backends take several stills, so a single one keeps
                # using the field every backend understands.
                reference_image_paths=reference_image_paths[1:] or None,
                reference_audio_path=reference_audio_path,
                # 参考音频既是口型同步的依据，也要出现在成片音轨里；不要求
                # 音频输出时服务商返回的是一段无声视频（实测 Seedance 2.0
                # Fast + 参考音频 + generate_audio=false）。关掉就等于要一段
                # 只有画面的成片。
                generate_audio=generate_audio_flag,
                save_dir=save_dir,
            )
        elif mode == "audio":
            if not (audio_gen_enabled() and audio_gen_configured()):
                raise DirectorRpcError("NOT_CONFIGURED", "语音生成未配置，请先在设置中配置「语音生成」")
            # TTS 是纯文本→音频调用，没有参考图槽位，因此 composer 的
            # "@名称" 引用解析在这里不适用——提示词原样作为朗读文本。
            # 这一点对正文里的尖括号标记（<short pause> / <laugh> 等）同样重要：
            # 它们是"即时效果"，必须原样出现在朗读文本里才会生效，任何清洗
            # （截断、转义、去标记）都会让效果消失，或者被一字不差地读出来。
            voice = str(params.get("voice") or "").strip()
            style = str(params.get("style") or "").strip()
            gen_params: dict[str, Any] = {}
            if voice:
                gen_params["voice"] = voice
            # 风格也记进 params：它与文案一样是这次产物的输入，重摆画布/事后
            # 追溯时要能还原用户当时选的是哪一档。
            if style:
                gen_params["style"] = style
            result_str = await generate_audio._func(
                text=prompt,
                voice=voice,
                style=style,
                save_dir=save_dir,
            )
        elif mode == "video2audio":
            # 视频生音频 = 串两步现有能力：视频理解写解说文案 → TTS 配音。
            # 两步各有自己的配置槽位，缺哪个就明确说缺哪个，而不是丢一个
            # 笼统的失败。
            if not (audio_gen_enabled() and audio_gen_configured()):
                raise DirectorRpcError("NOT_CONFIGURED", "语音生成未配置，请先在设置中配置「语音生成」")
            if not _video_understanding_configured():
                raise DirectorRpcError(
                    "NOT_CONFIGURED",
                    "视频理解未配置，请先在设置中配置「视频理解」（视频生音频需要它来写解说文案）",
                )
            video_asset = next(
                (
                    a
                    for a in project.assets
                    if a.asset_id == input_video_asset_id
                    and a.type == "video"
                    and a.status == "ready"
                    and a.file_path
                ),
                None,
            )
            if video_asset is None:
                raise DirectorRpcError("INVALID_PARAMS", "视频生音频需要先连接一个已就绪的视频素材")
            # 文本节点里写的额外要求（比如“活泼一点、适合短视频”）拼进解说
            # 提示词；没连文本节点就是纯自动解说。
            narration_prompt = (
                f"{_NARRATION_PROMPT}\n\n用户对这段解说的额外要求：{prompt}"
                if prompt
                else _NARRATION_PROMPT
            )
            script = (
                await video_understanding._func(
                    {"query": narration_prompt, "video_path": video_asset.file_path}
                )
                or ""
            ).strip()
            if not script or script.startswith("[ERROR]:"):
                raise DirectorRpcError("GENERATION_FAILED", script or "视频理解没有返回解说文案")
            voice = str(params.get("voice") or "").strip()
            style = str(params.get("style") or "").strip()
            # 把生成的解说文案一并存进 params：文案与音频是一一对应的，
            # 事后想改文案重新配音时不必再理解一遍视频。input_video_path 同时
            # 供前端 buildFlowFromChat 还原依赖连线用（与 first_frame_path /
            # reference_image_paths 同一套路子）。
            gen_params = {
                "script": script,
                "input_video_asset_id": video_asset.asset_id,
                "input_video_path": video_asset.file_path,
            }
            if voice:
                gen_params["voice"] = voice
            if style:
                gen_params["style"] = style
            # 资产 prompt 字段的回退值（见下方 prompt or cleaned_prompt）：用户
            # 没写额外要求时，展示生成出来的解说文案比展示空字符串有用。
            cleaned_prompt = script
            result_str = await generate_audio._func(
                text=script, voice=voice, style=style, save_dir=save_dir
            )
        elif mode == _MODE_MOTION_REF2VIDEO:
            result_str, gen_params, cleaned_prompt = await self._run_motion_ref2video(
                project, prompt, reference_asset_ids, input_video_asset_id, input_audio_asset_id, params,
                aspect_ratio=aspect_ratio, resolution=resolution, save_dir=save_dir,
            )
        elif mode == _MODE_VIDEO_TRIM:
            source = self._resolve_video_asset(project, input_video_asset_id)
            if source is None:
                raise DirectorRpcError("INVALID_PARAMS", "视频剪裁需要先连接一个已就绪的视频素材")
            try:
                spec = parse_trim_spec(
                    params.get("trim_start", 0), params.get("trim_end"), params.get("crop") or "",
                    params.get("keep_audio", False),
                )
                trimmed = await trim_video(source.file_path, save_dir, spec)
            except TrimError as exc:
                raise DirectorRpcError("INVALID_PARAMS", f"视频剪裁失败：{exc}") from exc
            gen_params = {
                "input_video_asset_id": source.asset_id,
                "input_video_path": source.file_path,
                "trim_start": spec.start,
                "trim_end": spec.end,
                "crop": ":".join(map(str, spec.crop)) if spec.crop else "",
                "keep_audio": spec.keep_audio,
            }
            cleaned_prompt = f"{source.name or Path(source.file_path).stem} {spec.start:g}-{spec.end:g}s"
            result_str = f"Saved to: {trimmed}"
        elif mode == _MODE_AUDIO2TRANSCRIPT:
            if not (transcribe_enabled() and transcribe_configured()):
                raise DirectorRpcError("TRANSCRIBE_NOT_CONFIGURED", "audio transcription is not configured")
            source_audio = next(
                (
                    a
                    for a in project.assets
                    if a.asset_id == input_audio_asset_id
                    and a.type == "audio"
                    and a.status == "ready"
                    and a.file_path
                ),
                None,
            )
            if source_audio is None:
                raise DirectorRpcError("TRANSCRIBE_NO_INPUT", "connect a ready audio asset first")
            try:
                transcript_path, transcript = await transcribe_audio(
                    source_audio.file_path, save_dir, lyrics=prompt,
                )
            except TranscribeError as exc:
                raise DirectorRpcError(exc.code, exc.message) from exc
            # input_audio_path lets the MV step pair the lyrics with their song.
            gen_params = {
                "input_audio_asset_id": source_audio.asset_id,
                "input_audio_path": source_audio.file_path,
                "language": transcript["language"],
                "duration": transcript["duration"],
                "corrected": transcript["corrected"],
            }
            # ``prompt`` held the optional lyrics; show the result instead.
            prompt = transcript["text"]
            character_name = f"{source_audio.name or Path(source_audio.file_path).stem}_transcript"
            result_str = f"Saved to: {transcript_path}"
        else:
            if not (visual_gen_enabled() and visual_gen_configured()):
                raise DirectorRpcError("NOT_CONFIGURED", "图片生成未配置，请先在设置中配置「图片处理」")
            # 实验室节点画布："图片参考" 处理卡片的 image1 端口可以接多条
            # 连线（多参考图合成），每条连线都是一个显式的 asset_id；未提供
            # 时回退到 composer 的 "@名称" 文本解析（最多
            # _MAX_IMAGE_REFERENCES 个 @引用），两条路径互斥、不叠加。
            reference_image_paths = [
                path
                for path in (self._resolve_asset_path(project, aid) for aid in reference_asset_ids)
                if path
            ]
            if reference_image_paths:
                cleaned_prompt = prompt or "Generate an image based on the provided reference image(s)."
            else:
                cleaned_prompt, reference_image_paths = self._resolve_at_references(
                    project, prompt, max_refs=_MAX_IMAGE_REFERENCES
                )
            gen_params = {"aspect_ratio": aspect_ratio, "resolution": resolution}
            if reference_image_paths:
                gen_params["reference_image_paths"] = reference_image_paths
            # 同上：不拿锁，让多个并发的图片生成请求真正并发打到服务商，而
            # 不是在这里排队串行。
            result_str = await generate_visual._func(
                prompt=cleaned_prompt,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                reference_image_paths=reference_image_paths or None,
                save_dir=save_dir,
            )

        parsed = _parse_generation_result(result_str)
        if parsed["status"] == "failed":
            raise DirectorRpcError("GENERATION_FAILED", parsed.get("error") or result_str)

        # video2audio 的产物是一段语音：mode 说的是"怎么生成的"，asset.type
        # 说的是"生成出来的是什么"。前端按 video/image/audio/character 四类
        # 分栏展示，asset_counts 也只统计这四类，所以必须归到 audio。
        # image_audio2video（图音生视频）同理，产物是一段视频。
        if mode == "video2audio":
            asset_type = "audio"
        elif mode == _MODE_IMAGE_AUDIO2VIDEO:
            asset_type = "video"
        elif mode == _MODE_VIDEO2VIDEO:
            # 视频生视频的产物当然还是视频——前端按 video/image/audio/character
            # 四类分栏展示，直接拿 mode 当 type 会漏出一类没人认识的素材。
            asset_type = "video"
        elif mode in (_MODE_VIDEO_UPSCALE, _MODE_MOTION_REF2VIDEO, _MODE_VIDEO_TRIM):
            asset_type = "video"
        elif mode == _MODE_VIDEO_BRIDGE:
            # 视频连视频的产物同样是视频——两段源片是输入，桥接片才是产物。
            asset_type = "video"
        elif mode == _MODE_AUDIO2TRANSCRIPT:
            asset_type = _ASSET_TYPE_TRANSCRIPT
        else:
            asset_type = mode
        asset = DirectorAsset(
            asset_id=f"asset_{secrets.token_hex(4)}",
            type=asset_type,
            status=parsed["status"],
            prompt=prompt or cleaned_prompt,
            params=gen_params,
            file_path=parsed.get("file_path"),
            job_id=parsed.get("job_id"),
            name=character_name,
        )
        project = self._store.append_asset(project_id, asset)
        return {
            "project": project.to_dict(),
            "asset_id": asset.asset_id,
            "asset_counts": self._store.asset_counts(),
        }

    async def handle_director_generate_check_status(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        asset_id = str(params.get("asset_id") or "").strip()
        job_id = str(params.get("job_id") or "").strip()
        if not (project_id and asset_id and job_id):
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id / asset_id / job_id")

        project = self._store.get_project(project_id)
        if project is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")

        save_dir = str(get_project_assets_dir(project_id))
        async with self._lock:
            result_str = await check_video_status._func(job_id=job_id, save_dir=save_dir)

        parsed = _parse_generation_result(result_str)
        if parsed["status"] == "failed":
            project = self._store.update_asset(
                project_id, asset_id, status="failed", error=parsed.get("error") or result_str
            )
        elif parsed["status"] == "ready":
            project = self._store.update_asset(
                project_id, asset_id, status="ready", file_path=parsed.get("file_path")
            )
        # "pending"：任务仍在进行，asset 状态保持不变，仅原样返回给前端继续轮询。

        return {
            "project": project.to_dict(),
            "asset_id": asset_id,
            "status": parsed["status"],
            "asset_counts": self._store.asset_counts(),
        }

    def _bind_mentioned_names_to_attachments(
        self,
        project: DirectorProject,
        text: str,
        attached_asset_ids: list[str],
    ) -> DirectorProject:
        """把用户在这条消息里新点名的 ``@名称`` 绑到本轮附件上.

        典型输入：「@full 是主角。帮我制作一个 15 秒的视频」。附件是那张主角图。
        ``full`` 在项目里还不存在，模型于是没有可引用的东西，只能再画一张同名的
        ——项目里就有了两条 ``full``，「@名称」按最新一条解析，后续全都指向新画的
        那张，用户在画布上替换也改不回来。

        这里按"用户点名 + 附件"把名字补上：只处理项目里不存在的名字，按出现顺序
        与附件一一对应；已有名字、以及没有对应附件的名字都不动。返回刷新后的
        project（有绑定发生时才重新读盘）。
        """
        if not text or not attached_asset_ids:
            return project
        known = {a.name.strip().lower() for a in project.assets if a.name}
        candidates: list[str] = []
        for match in re.finditer(r"@([^\s@，。、；：！？,.;:!?）)」』\"']+)", text):
            name = match.group(1).strip()
            if not name or name.lower() in known or name in candidates:
                continue
            candidates.append(name)
        # 只在"没有歧义"时猜：一张附件 + 一个项目里还不存在的名字。多个附件
        # 或多个新名字时，"哪个名字配哪张图"没有可靠依据，宁可留给模型自己
        # 在文字里澄清，也不要猜错把角色图和场景张冠李戴。
        if len(candidates) != 1 or len(attached_asset_ids) != 1:
            return project

        name = candidates[0]
        asset_id = attached_asset_ids[0]
        asset = next((a for a in project.assets if a.asset_id == asset_id), None)
        if asset is None or asset.type not in ("image", "character"):
            return project
        # 上传的素材默认用文件名当名字（"heroA.png" → "heroA"），那只是文件名，
        # 不是用户给这个角色起的名字。用户在文字里明确用 @名字 指它时，以文字的
        # 名字为准；原来的名字记进 params，方便追溯（文件本身不动）。
        prior = asset.name
        try:
            current = self._store.bind_asset_name(project.project_id, name, asset_id)
            if prior and prior != name:
                current = self._store.update_asset(
                    project.project_id, asset_id, params={**(asset.params or {}), "prior_name": prior}
                )
            logger.info(
                "[director] 剪辑助手：把附件 %s 绑定为用户点名的 @%s（原名 %r，项目 %s）",
                asset_id,
                name,
                prior,
                project.project_id,
            )
            return current
        except (KeyError, ValueError):
            logger.warning("[director] 剪辑助手：绑定 @%s 到附件失败，已跳过", name)
            return project

    async def handle_director_asset_bind_name(self, params: dict) -> dict:
        """让「@名称」明确指向某一条素材（画布「替换」后由前端调用）.

        画布上的「替换」只改节点自己的镜像字段（assetId/filePath/name），素材库
        里的记录没动——所以 ``@名称`` 仍然解析到原来那条生成出来的素材。这里把
        名字收敛到"卡片当前显示的那条素材"上：目标素材拿到这个名字，其它同名
        素材清掉名字（文件都保留），于是画布、下游处理卡片（按 assetId 解析）
        和剪辑助手的 ``@名称`` 指向同一条素材。
        """
        project_id = str(params.get("project_id") or "").strip()
        asset_id = str(params.get("asset_id") or "").strip()
        name = str(params.get("name") or "").strip()
        if not (project_id and asset_id and name):
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id / asset_id / name")

        project = self._store.get_project(project_id)
        if project is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")
        if not any(a.asset_id == asset_id for a in project.assets):
            raise DirectorRpcError("ASSET_NOT_FOUND", f"未找到素材: {asset_id}")

        project = self._store.bind_asset_name(project_id, name, asset_id)
        return {"project": project.to_dict()}

    async def handle_director_asset_rename(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        asset_id = str(params.get("asset_id") or "").strip()
        # 空字符串合法——用于清除自定义名称，回退展示 prompt。
        name = str(params.get("name") or "").strip()
        if not (project_id and asset_id):
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id / asset_id")

        project = self._store.get_project(project_id)
        if project is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")
        if not any(a.asset_id == asset_id for a in project.assets):
            raise DirectorRpcError("ASSET_NOT_FOUND", f"未找到素材: {asset_id}")

        project = self._store.update_asset(project_id, asset_id, name=name or None)
        return {"project": project.to_dict()}

    async def handle_director_asset_delete(self, params: dict) -> dict:
        project_id = str(params.get("project_id") or "").strip()
        asset_id = str(params.get("asset_id") or "").strip()
        if not (project_id and asset_id):
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id / asset_id")

        project = self._store.get_project(project_id)
        if project is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")
        asset = next((a for a in project.assets if a.asset_id == asset_id), None)
        if asset is None:
            raise DirectorRpcError("ASSET_NOT_FOUND", f"未找到素材: {asset_id}")

        cloud_object_key = str((asset.params or {}).get("cloud_object_key") or "")
        project = self._store.delete_asset(project_id, asset_id)

        # 生成路径把本地素材换成过公网直链时会在对象存储里留一份拷贝；素材被
        # 删掉后那份拷贝没有引用者了，一并清掉（尽力而为，失败只记日志）。
        if cloud_object_key:
            await asyncio.to_thread(_delete_public_object, cloud_object_key)

        # 尽力删除磁盘文件；失败只记日志，不影响已经生效的元数据删除
        # （用户在 UI 上看到的"已删除"以 director_state.json 为准）。
        if asset.file_path:
            try:
                Path(asset.file_path).unlink(missing_ok=True)
            except OSError:
                logger.exception("[DirectorManager] 删除素材文件失败: %s", asset.file_path)

        return {"project": project.to_dict(), "asset_counts": self._store.asset_counts()}

    async def _execute_edit_chat_tool_call(
        self,
        project: DirectorProject,
        tool_call: dict[str, Any],
        poll_max_attempts: int | None = None,
    ) -> tuple[str, str | None]:
        """执行模型发起的一次工具调用（generate_design_image 或
        generate_shot_video），按 function.name 分派.

        返回 (给模型看的结果文本, 生成成功时的 asset_id 或 None)——结果文本
        作为 role=tool 消息喂回模型，让它知道生成是否成功、该用什么名称
        继续引用；asset_id 收集起来挂到这一轮助手消息的 image_asset_ids 上，
        前端就能在对话里直接展示这张刚生成的图/视频（ChatMessageBubble 已经
        按 image_asset_ids 渲染缩略图，视频缩略图不需要额外的前端改动——
        见下方 generate_shot_video 的返回处理，asset_id 一样会被收集）。
        """
        function = tool_call.get("function") or {}
        function_name = function.get("name")

        try:
            args = json.loads(function.get("arguments") or "{}")
        except (json.JSONDecodeError, TypeError):
            return "工具参数不是合法的 JSON，生成失败。", None

        if function_name == "generate_design_image":
            return await self._execute_generate_design_image(project, args)
        if function_name == "generate_shot_video":
            return await self._execute_generate_shot_video(
                project, args, poll_max_attempts=poll_max_attempts
            )
        if function_name == "generate_video_bridge":
            return await self._execute_generate_video_bridge(
                project, args, poll_max_attempts=poll_max_attempts
            )
        return f"未知工具: {function_name}", None

    async def _execute_generate_design_image(
        self, project: DirectorProject, args: dict[str, Any]
    ) -> tuple[str, str | None]:
        kind = str(args.get("kind") or "").strip()
        design_name = str(args.get("name") or "").strip()
        description = str(args.get("description") or "").strip()
        aspect_ratio = str(args.get("aspect_ratio") or "16:9").strip() or "16:9"

        if kind not in ("character", "scene"):
            return "kind 必须是 character 或 scene。", None
        if not design_name or not description:
            return "缺少 name 或 description，生成失败。", None
        # 同名素材已经存在时**不生成**：项目里出现两条同名素材会让「@名称」
        # 变成"谁后写的算谁的"（find_asset_by_name 取 updated_at 最新那条），
        # 用户之后在画布上替换、或助手后续引用都会指向错的那一条。把这件事
        # 明确回给模型，让它改成复用已有素材——真正生成一次再被覆盖掉的钱
        # 与时间都省了。
        existing = self._store.find_asset_by_name(project.project_id, design_name)
        if existing is not None:
            return (
                f"素材「{design_name}」已经存在（{existing.type}，状态 {existing.status}），"
                f"这一张不会再生成。请直接在后续描述里用 @{design_name} 引用它；"
                f"如果确实需要一张全新的图，换一个名字（例如「{design_name} v2」）再调用。",
                None,
            )
        if not (visual_gen_enabled() and visual_gen_configured()):
            return "图片生成未配置，请先在设置中配置「图片处理」，暂时无法生成设计图。", None

        # description 里的 "@已有设计图名称" 解析成真正的参考图路径（可以有
        # 多个，比如同时 @一个道具和一个场景做合成）——和 composer/实验室
        # 画布同一套 "@名称" 引用机制（见 _resolve_at_references），保持
        # 角色/场景在不同镜头间的视觉一致性。
        cleaned_prompt, reference_image_paths = self._resolve_at_references(
            project, description, max_refs=_MAX_IMAGE_REFERENCES
        )
        save_dir = str(get_project_assets_dir(project.project_id))

        async with self._lock:
            result_str = await generate_visual._func(
                prompt=cleaned_prompt,
                aspect_ratio=aspect_ratio,
                resolution="512",
                reference_image_paths=reference_image_paths or None,
                save_dir=save_dir,
            )

        parsed = _parse_generation_result(result_str)
        if parsed["status"] == "failed":
            return f"生成失败：{parsed.get('error') or result_str}", None

        gen_params: dict[str, Any] = {"aspect_ratio": aspect_ratio, "resolution": "512"}
        if reference_image_paths:
            gen_params["reference_image_paths"] = reference_image_paths
        asset = DirectorAsset(
            asset_id=f"asset_{secrets.token_hex(4)}",
            type="character" if kind == "character" else "image",
            status=parsed["status"],
            prompt=description,
            params=gen_params,
            file_path=parsed.get("file_path"),
            job_id=parsed.get("job_id"),
            name=design_name,
        )
        self._store.append_asset(project.project_id, asset)

        kind_label = "角色/道具" if kind == "character" else "场景"
        return f"已生成并保存「{design_name}」（{kind_label}设计图）。后续可以用 @{design_name} 引用这张图。", asset.asset_id

    async def _execute_generate_shot_video(
        self,
        project: DirectorProject,
        args: dict[str, Any],
        poll_max_attempts: int | None = None,
    ) -> tuple[str, str | None]:
        video_name = str(args.get("name") or "").strip()
        first_frame_name = str(args.get("first_frame_name") or "").strip()
        last_frame_name = str(args.get("last_frame_name") or "").strip()
        description = str(args.get("description") or "").strip()
        try:
            duration_seconds = int(args.get("duration_seconds") or 5)
        except (TypeError, ValueError):
            duration_seconds = 5
        # 「这一段要不要有声音」缺省是**有声**：画面与人声/环境音由同一次生成产出，
        # 口型天然同步。只有用户明确说这一段要静音时才关掉（generate_audio=false）。
        # 参考音频驱动的口型同步仍然走不通——OpenRouter 只接受 HTTPS 的音频引用
        # （本地 TTS 文件只能编成 data: URI，实测被 400 拒绝），所以这里走的是
        # "视频模型在生成画面的同时生成声音"，不需要外挂音轨。
        raw_generate_audio = args.get("generate_audio")
        generate_audio_flag = True if raw_generate_audio is None else bool(raw_generate_audio)

        if not video_name or not first_frame_name:
            return "缺少 name 或 first_frame_name，生成失败。", None
        if not (video_gen_enabled() and video_gen_configured()):
            return "视频生成未配置，请先在设置中配置「视频处理」，暂时无法生成视频。", None

        first_frame_asset = self._store.find_asset_by_name(project.project_id, first_frame_name)
        if not (
            first_frame_asset
            and first_frame_asset.type in ("image", "character")
            and first_frame_asset.status == "ready"
            and first_frame_asset.file_path
        ):
            return (
                f"找不到名为「{first_frame_name}」的已生成分镜关键帧，"
                "请先用 generate_design_image 生成这一帧，或检查名称拼写。",
                None,
            )
        first_frame_path = first_frame_asset.file_path

        last_frame_path = None
        if last_frame_name:
            last_frame_asset = self._store.find_asset_by_name(project.project_id, last_frame_name)
            if (
                last_frame_asset
                and last_frame_asset.type in ("image", "character")
                and last_frame_asset.status == "ready"
                and last_frame_asset.file_path
            ):
                last_frame_path = last_frame_asset.file_path

        save_dir = str(get_project_assets_dir(project.project_id))
        prompt = description or "Generate a video based on the provided reference image(s)."
        # 图生视频默认「自动」：跟随首帧图的比例。
        aspect_ratio = await _input_aspect_ratio(first_frame_path)
        async with self._lock:
            result_str = await generate_video._func(
                prompt=prompt,
                aspect_ratio=aspect_ratio,
                resolution="720p",
                duration_seconds=duration_seconds,
                first_frame_path=first_frame_path,
                last_frame_path=last_frame_path,
                generate_audio=generate_audio_flag,
                save_dir=save_dir,
            )
        parsed = _parse_generation_result(result_str)

        # generate_video 自身的内部轮询预算只有 ~120s，真实生成经常需要
        # 更久——这里接着轮询到真正完成为止（成功或失败），而不是把一个
        # status=pending 的半成品素材扔给模型：剪辑对话没有实验室画布那样
        # 的后台轮询 UI，这里不等到底，用户在对话里就永远看不到这段视频
        # 到底成没成。
        # 轮询预算按"尝试次数"计，而这其中包括了在 self._lock 前排队的等待时间。
        # 单智能体路径一轮只提交一条视频，5 分钟够用；Co-Director 团队会并发提交
        # 整场次（见 director_team.stage_generate_assets），供应商又是串行出片，
        # 排在后面的那几条会把预算全花在排队上、还没真正生成完就被判超时——
        # 所以团队调用方按"这一批有多少条"把预算放大（poll_max_attempts）。
        max_attempts = poll_max_attempts or _EDIT_CHAT_VIDEO_POLL_MAX_ATTEMPTS
        attempts = 0
        while parsed["status"] == "pending" and parsed.get("job_id") and attempts < max_attempts:
            await asyncio.sleep(_EDIT_CHAT_VIDEO_POLL_INTERVAL_S)
            async with self._lock:
                result_str = await check_video_status._func(job_id=parsed["job_id"], save_dir=save_dir)
            parsed = _parse_generation_result(result_str)
            attempts += 1

        if parsed["status"] == "failed":
            return f"视频生成失败：{parsed.get('error') or result_str}", None
        if parsed["status"] == "pending":
            return (
                f"视频「{video_name}」仍在生成中，超出了等待时间——可以稍后在素材面板里查看，"
                "或者告诉我重新生成。",
                None,
            )

        gen_params: dict[str, Any] = {
            "aspect_ratio": aspect_ratio,
            "resolution": "720p",
            "duration_seconds": duration_seconds,
            "generate_audio": generate_audio_flag,
            "first_frame_path": first_frame_path,
        }
        if last_frame_path:
            gen_params["last_frame_path"] = last_frame_path
        asset = DirectorAsset(
            asset_id=f"asset_{secrets.token_hex(4)}",
            type="video",
            status=parsed["status"],
            prompt=description,
            params=gen_params,
            file_path=parsed.get("file_path"),
            job_id=parsed.get("job_id"),
            name=video_name,
        )
        self._store.append_asset(project.project_id, asset)
        return f"已生成视频「{video_name}」。后续可以用 @{video_name} 引用这段视频。", asset.asset_id

    async def _execute_generate_video_bridge(
        self,
        project: DirectorProject,
        args: dict[str, Any],
        poll_max_attempts: int | None = None,
    ) -> tuple[str, str | None]:
        """剪辑助手版「视频连视频」：按名称取两段已生成的镜头视频，用
        _run_video_bridge_flf2v 生成衔接它们的 FLF2V 过渡视频。

        与 _execute_generate_shot_video 同构（素材按名称解析、同样的轮询到底
        逻辑、同样把结果落成一条新素材），区别只在于参考不是关键帧图片，而是
        片段一/片段二两段已生成的视频素材本身。
        """
        bridge_name = str(args.get("name") or "").strip()
        clip1_name = str(args.get("clip1_name") or "").strip()
        clip2_name = str(args.get("clip2_name") or "").strip()
        description = str(args.get("description") or "").strip()
        try:
            duration_seconds = int(args.get("duration_seconds") or 5)
        except (TypeError, ValueError):
            duration_seconds = 5
        # 与 _execute_generate_shot_video 同一个默认：过渡片段默认**有声**。两段
        # 镜头视频都有声音时，中间夹一段静音的过渡，成片里会出现一段突兀的无声
        # 空隙；只有用户明确要求过渡段静音时才关掉。
        raw_generate_audio = args.get("generate_audio")
        generate_audio_flag = True if raw_generate_audio is None else bool(raw_generate_audio)

        if not bridge_name or not clip1_name or not clip2_name:
            return "缺少 name、clip1_name 或 clip2_name，生成失败。", None
        if not (video_gen_enabled() and video_gen_configured()):
            return "视频生成未配置，请先在设置中配置「视频处理」，暂时无法生成过渡视频。", None

        clip1_asset = self._store.find_asset_by_name(project.project_id, clip1_name)
        if not (
            clip1_asset
            and clip1_asset.type == "video"
            and clip1_asset.status == "ready"
            and clip1_asset.file_path
        ):
            return (
                f"找不到名为「{clip1_name}」的已生成镜头视频，"
                "请先用 generate_shot_video 生成它，或检查名称拼写。",
                None,
            )
        clip2_asset = self._store.find_asset_by_name(project.project_id, clip2_name)
        if not (
            clip2_asset
            and clip2_asset.type == "video"
            and clip2_asset.status == "ready"
            and clip2_asset.file_path
        ):
            return (
                f"找不到名为「{clip2_name}」的已生成镜头视频，"
                "请先用 generate_shot_video 生成它，或检查名称拼写。",
                None,
            )

        save_dir = str(get_project_assets_dir(project.project_id))
        # 没给 description 时回退到通用的平滑过渡提示词——FLF2V 只拿到两张
        # 静态首尾帧，没有提示词模型无从得知该怎么从第一张动到第二张，不能
        # 像纯文生视频那样留空。
        prompt = description or (
            "Generate a seamless cinematic transition that bridges two video clips. "
            "Create continuous, natural motion that connects the start and end frames, "
            "matching the source clips' visual style and motion continuity."
        )
        # 视频连视频默认「自动」：跟随片段一的比例。
        aspect_ratio = await _input_aspect_ratio(clip1_asset.file_path)
        async with self._lock:
            try:
                result_str, gen_params = await self._run_video_bridge_flf2v(
                    clip1_asset=clip1_asset,
                    clip2_asset=clip2_asset,
                    prompt=prompt,
                    aspect_ratio=aspect_ratio,
                    resolution="720p",
                    duration_seconds=duration_seconds,
                    generate_audio=generate_audio_flag,
                    save_dir=save_dir,
                )
            except DirectorRpcError as exc:
                return f"视频连视频失败：{exc.message}", None
        parsed = _parse_generation_result(result_str)

        # 与 _execute_generate_shot_video 同样的理由：generate_video 自身的
        # 内部轮询预算只有 ~120s，这里接着轮询到真正完成为止，不把一个
        # status=pending 的半成品素材扔给模型。
        max_attempts = poll_max_attempts or _EDIT_CHAT_VIDEO_POLL_MAX_ATTEMPTS
        attempts = 0
        while parsed["status"] == "pending" and parsed.get("job_id") and attempts < max_attempts:
            await asyncio.sleep(_EDIT_CHAT_VIDEO_POLL_INTERVAL_S)
            async with self._lock:
                result_str = await check_video_status._func(job_id=parsed["job_id"], save_dir=save_dir)
            parsed = _parse_generation_result(result_str)
            attempts += 1

        if parsed["status"] == "failed":
            return f"过渡视频生成失败：{parsed.get('error') or result_str}", None
        if parsed["status"] == "pending":
            return (
                f"过渡视频「{bridge_name}」仍在生成中，超出了等待时间——可以稍后在素材面板里查看，"
                "或者告诉我重新生成。",
                None,
            )

        asset = DirectorAsset(
            asset_id=f"asset_{secrets.token_hex(4)}",
            type="video",
            status=parsed["status"],
            prompt=prompt,
            params=gen_params,
            file_path=parsed.get("file_path"),
            job_id=parsed.get("job_id"),
            name=bridge_name,
        )
        self._store.append_asset(project.project_id, asset)
        return (
            f"已生成过渡视频「{bridge_name}」，衔接「{clip1_name}」与「{clip2_name}」。"
            f"后续可以用 @{bridge_name} 引用这段视频。",
            asset.asset_id,
        )

    async def _handle_team_edit_chat_turn(self, project: DirectorProject, text: str) -> dict:
        """用 Co-Director **多智能体团队**跑这一轮（基础技能是 ads-codirector 时）。

        这一轮的用户消息先落盘（与单智能体路径一致：模型调用失败输入也不丢），
        然后按 ``director_team`` 的流水线调度团队，最后把团队报表作为助手消息追加。

        团队运行失败时**不**把整轮判死：回退到单智能体路径，用户至少还能拿到一个
        回复——团队包缺失/损坏不应该让剪辑助手整个不可用。
        """
        project_id = project.project_id
        user_message = EditChatMessage(role="user", content=text)
        project = self._store.append_edit_chat_messages(project_id, [user_message])

        available_assets = [
            {"name": asset.name, "semantic_role": asset.type}
            for asset in project.assets
            if asset.name and asset.status == "ready"
        ]
        scope = resolve_run_scope(text)

        def resolve_assets(asset_ids: list[str]) -> list[dict[str, str]]:
            """asset_id → {id, name, type, path}。

            团队报表与验证器都需要**名称**：只给 ID 的话验证器会判定"没有素材"，
            分数直接失真（见 director_team.resolve_generated）。
            """
            current = self._store.get_project(project_id)
            if current is None:
                return []
            wanted = set(asset_ids)
            return [
                {
                    "id": asset.asset_id,
                    "name": asset.name or asset.asset_id,
                    "type": asset.type,
                    "path": asset.file_path or "",
                }
                for asset in current.assets
                if asset.asset_id in wanted
            ]

        async def run_tool(tool_call: dict[str, Any], poll_max_attempts: int | None = None) -> tuple[str, str | None]:
            """团队成员的生成工具：与单智能体走同一个实现，产出同一套素材。

            每次都从 store 重新读一份 project（而不是用闭包里那份可能已经过期的
            快照），并发成员才能看到彼此刚生成的素材——``@名称`` 引用靠的就是这个。
            """
            current = self._store.get_project(project_id) or project
            return await self._execute_edit_chat_tool_call(
                current, tool_call, poll_max_attempts=poll_max_attempts
            )

        try:
            orchestrator = DirectorTeamOrchestrator(
                project_id=project_id,
                project_name=project.name,
                complete=call_edit_chat_completion,
                run_tool=run_tool,
                available_assets=available_assets,
                resolve_assets=resolve_assets,
                # 团队会并发提交整批镜头视频，而供应商串行出片：轮询预算必须覆盖
                # "排队等待 + 真正生成"，否则排在后面的场次会被误判超时。
                video_poll_attempts=_team_video_poll_attempts(len(project.assets)),
            )
            result = await orchestrator.run(text, scope, global_style=text)
        except TeamUnavailableError as exc:
            logger.warning("[director] 团队不可用，回退单智能体: %s", exc)
            return await self._run_single_agent_edit_chat_turn(project, text)

        assistant_message = EditChatMessage(
            role="assistant", content=result.report, image_asset_ids=result.asset_ids
        )
        project = self._store.append_edit_chat_messages(project_id, [assistant_message])
        payload = {"project": project.to_dict(), "team_run": result.to_dict()}
        return payload

    async def handle_director_edit_chat_send(self, params: dict) -> dict:
        """剪辑 tab 创作助手：发一条用户消息，让模型规划故事板/分镜，并在
        需要时真正调用 generate_design_image 生成角色/场景设计图.

        与 handle_director_generate 同样是无状态直连调用，不经过完整的
        Agent/会话；但这里允许模型在一轮回复里发起若干次工具调用（OpenAI
        兼容的 tools/tool_calls 协议）——每次工具调用都会真实生成一张设计图
        并落成该项目的素材，调用结果（成功/失败 + 名称）作为 role=tool 消息
        喂回模型，模型据此决定要不要接着用这张图继续规划分镜，直到给出一段
        不再包含工具调用的最终回复，或达到 _EDIT_CHAT_MAX_TOOL_ITERATIONS
        次迭代上限（避免模型陷入不停调用工具的死循环）。

        没有单独的"取历史"RPC：project.to_dict() 已经带上
        edit_chat_messages，现有的 director.projects.get/list 打开项目时
        就能拿到完整对话历史，不需要再开一个端点。
        """
        project_id = str(params.get("project_id") or "").strip()
        text = str(params.get("text") or "").strip()
        raw_image_ids = params.get("image_asset_ids")
        image_asset_ids = [str(x) for x in raw_image_ids if str(x)] if isinstance(raw_image_ids, list) else []
        # 用户在剪辑助手里勾选的已安装技能（名字即技能目录名）；读不到的直接
        # 跳过，不因为一个过期的名字把整轮对话判失败。
        raw_skill_names = params.get("skill_names")
        skill_names = [str(x) for x in raw_skill_names if str(x).strip()] if isinstance(raw_skill_names, list) else []

        if not project_id:
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id")
        if not text:
            raise DirectorRpcError("INVALID_PARAMS", "消息不能为空")
        if not (edit_chat_enabled() and edit_chat_configured()):
            raise DirectorRpcError("NOT_CONFIGURED", "剪辑对话未配置，请先在设置中配置「剪辑对话」")

        project = self._store.get_project(project_id)
        if project is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")

        # 「@新名字 是主角」+ 附件图片：把用户点名、但项目里还不存在的名字绑到
        # 附件上。不这么做的话模型只能在"重新生成一张"和"这个 @名字 引用不到
        # 任何东西"之间选，而这正是用户抱怨"我把主角图给它了它却又画了一张"
        # 的来源。只绑用户真的写出来的新名字，已有名字一律不动。
        project = self._bind_mentioned_names_to_attachments(project, text, image_asset_ids)

        image_paths = [
            path
            for path in (self._resolve_asset_path(project, asset_id) for asset_id in image_asset_ids)
            if path
        ]

        # 基础技能决定执行路径：ads-codirector → 真正的多智能体团队；其余
        # （出厂默认 director-edit-assistant）→ 原来的单智能体工具循环。两条路径
        # 的产出都落成同一种项目素材，用户侧看到的差别是"这一轮回复里有没有团队追踪"。
        if resolve_default_skill_name() == TEAM_BASE_SKILL_NAME:
            return await self._handle_team_edit_chat_turn(project, text)  # noqa: RET504

        # 这一轮开始前的历史（不含这一轮用户消息本身）——用户这一轮的文本
        # 连同参考图片，作为一条多模态消息单独构造并追加在后面；单智能体路径
        # 自己负责落盘用户消息、拼系统提示词、跑工具循环。
        return await self._run_single_agent_edit_chat_turn(
            project,
            text,
            image_asset_ids=image_asset_ids,
            image_paths=image_paths,
            skill_names=skill_names,
        )

    async def _run_single_agent_edit_chat_turn(
        self,
        project: DirectorProject,
        text: str,
        *,
        image_asset_ids: list[str] | None = None,
        image_paths: list[str] | None = None,
        skill_names: list[str] | None = None,
    ) -> dict:
        """单智能体路径：一个模型带着历史对话自己走完流程（出厂默认行为）。

        也是团队路径的兜底——团队包缺失/损坏时，用户至少还能拿到一个回复，
        不会因为一个坏掉的团队定义让剪辑助手整个不可用。
        """
        project_id = project.project_id
        image_asset_ids = list(image_asset_ids or [])
        image_paths = list(image_paths or [])
        skill_names = list(skill_names or [])

        # 这一轮开始前的历史（不含这一轮用户消息本身）——用户这一轮的文本
        # 连同参考图片，作为一条多模态消息单独构造并追加在后面。
        history_messages = [{"role": m.role, "content": m.content} for m in project.edit_chat_messages]

        # 用户这一轮先单独落盘，即使随后的模型调用失败，输入也不会丢——
        # 用户不用重新打一遍字，重试时历史里已经有这条消息了。
        user_message = EditChatMessage(role="user", content=text, image_asset_ids=image_asset_ids)
        project = self._store.append_edit_chat_messages(project_id, [user_message])

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _build_edit_chat_system_prompt(skill_names)},
            *history_messages,
            build_multimodal_user_message(text, image_paths),
        ]

        # 把"项目里已有哪些可引用素材 / 这一轮附了哪几张图"塞进对话最前面
        # （紧跟在基础说明之后，历史之前）：模型据此复用 @名称 而不是重新
        # 生成同名素材——见 _build_asset_context 的说明。
        asset_context = _build_asset_context(project, image_asset_ids)
        if asset_context:
            messages.insert(1, {"role": "system", "content": asset_context})

        generated_asset_ids: list[str] = []
        final_text = ""
        for _ in range(_EDIT_CHAT_MAX_TOOL_ITERATIONS):
            async with self._lock:
                assistant_msg = await call_edit_chat_completion(messages, tools=_EDIT_CHAT_TOOLS_SCHEMA)

            content = str(assistant_msg.get("content") or "")
            if content.startswith("[ERROR]:"):
                raise DirectorRpcError("GENERATION_FAILED", content)

            tool_calls = assistant_msg.get("tool_calls")
            if not tool_calls:
                final_text = content
                break

            messages.append({"role": "assistant", "content": content, "tool_calls": tool_calls})
            for tool_call in tool_calls:
                result_text, asset_id = await self._execute_edit_chat_tool_call(project, tool_call)
                if asset_id:
                    generated_asset_ids.append(asset_id)
                    # 同一轮里后面的工具调用（比如生成场景时引用刚生成的角色）
                    # 要能通过 "@名称" 找到这张刚生成的图，刷新本地这份
                    # project 快照，而不是继续用回合开始时的旧素材列表。
                    refreshed = self._store.get_project(project.project_id)
                    if refreshed is not None:
                        project = refreshed
                messages.append(
                    {"role": "tool", "tool_call_id": tool_call.get("id"), "content": result_text}
                )
        else:
            final_text = (
                final_text
                or "这一轮已经生成了不少设计图，先在这里停一下——可以告诉我这些设计图是否满意，或者继续说说下一步想做什么。"
            )

        assistant_message = EditChatMessage(role="assistant", content=final_text, image_asset_ids=generated_asset_ids)
        project = self._store.append_edit_chat_messages(project_id, [assistant_message])

        return {"project": project.to_dict()}

    async def handle_director_lab_canvas_save(self, params: dict) -> dict:
        """实验室节点画布持久化：切换 tab 会整个卸载 LabCanvas（React 组件
        状态随之清空），之前画布节点/连线只存在 useNodesState 的内存里，一
        离开 实验室 tab 就丢——这里把前端 debounce 后发来的完整节点/连线
        快照整体落盘到该项目，下次打开 实验室 tab 时从 project.lab_nodes/
        lab_edges 里原样恢复。
        """
        project_id = str(params.get("project_id") or "").strip()
        raw_nodes = params.get("nodes")
        raw_edges = params.get("edges")

        if not project_id:
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id")
        if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
            raise DirectorRpcError("INVALID_PARAMS", "nodes/edges 必须是数组")

        nodes = [item for item in raw_nodes if isinstance(item, dict)]
        edges = [item for item in raw_edges if isinstance(item, dict)]

        try:
            project = self._store.save_lab_canvas(project_id, nodes, edges)
        except KeyError:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}") from None

        return {"project": project.to_dict()}

    async def handle_director_clip_compose(self, params: dict) -> dict:
        """「剪辑」时间线 → 一条成片素材（素材 · 视频）。

        用户在剪辑标签页里把素材摆到若干条轨道上（可裁剪、分割、留空隙、上下
        叠轨），点「保存到项目」时把整条时间线交给 ``director_clip_compose``
        渲染成一条 mp4，再作为一个普通视频素材落进项目——之后它就和其他生成
        出来的片段一样可以被 `@名称` 引用、拖回时间线、继续剪。

        前端只负责把 ``tracks``（轨道数组的数组）如实地送过来，遮挡关系（上层
        轨道胜出）与空隙（黑场）都由服务端决定，这样"预览看到的"和"导出得到
        的"用的是同一套规则，不会各算各的。时长不单独传——成片长度就是时间线
        上最晚结束的那个片段，渲染计划自己算出来。
        """
        project_id = str(params.get("project_id") or "").strip()
        if not project_id:
            raise DirectorRpcError("INVALID_PARAMS", "缺少 project_id")

        project = self._store.get_project(project_id)
        if project is None:
            raise DirectorRpcError("PROJECT_NOT_FOUND", f"未找到项目: {project_id}")

        try:
            tracks = compose_parse_tracks(params.get("tracks"))
            out_path, plan, canvas = await compose_timeline(
                tracks, get_project_assets_dir(project_id)
            )
        except ComposeError as exc:
            raise DirectorRpcError(exc.code, exc.message) from None

        asset = DirectorAsset(
            asset_id=f"asset_{secrets.token_hex(4)}",
            type="video",
            status="ready",
            prompt="",
            params={
                "source": "timeline",
                "duration_seconds": round(plan.duration, 3),
                "segment_count": len(plan.visuals),
                "audio_source_count": len(plan.audios),
                "width": canvas[0],
                "height": canvas[1],
            },
            file_path=str(out_path),
            name=str(params.get("name") or "").strip() or "剪辑成片",
        )
        project = self._store.append_asset(project_id, asset)
        return {"project": project.to_dict(), "asset_id": asset.asset_id}

    async def handle_director_edit_chat_skill_get(self, params: dict) -> dict:
        """剪辑助手的**默认（基础）技能**状态：当前生效的是哪一个 + 可切换的候选。

        默认技能不是"这一轮勾选"，而是助手自身的说明来源——它决定每一轮的系统
        提示词，所以读写都走这一对接口。candidates 里带上 available，读不到正文的
        技能不能切换（切过去只会掉回内置常量说明）。
        """
        return get_assistant_skill_config()

    async def handle_director_edit_chat_skill_set(self, params: dict) -> dict:
        """切换剪辑助手的默认技能，返回切换后的状态。"""
        name = str(params.get("name") or "").strip()
        if not name:
            raise DirectorRpcError("INVALID_PARAMS", "缺少 name")
        try:
            return set_assistant_skill_config(name)
        except ValueError as exc:
            raise DirectorRpcError("INVALID_PARAMS", str(exc)) from None

