"""聊天媒体的视觉分析流水线。

媒体字节和服务商输出都视为不可信：解码前限制读取量，只有通过语义校验的描述才会提交。
主分析逐个视觉模型调用，每个模型最多语义重试一次，仍不合格或传输失败就换下一个模型；
表情后台精炼和梗背景这两个辅助调用只请求一次视觉 route，传输错误的降级交给 core。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
from dataclasses import replace
from typing import Any

from core.sdk.ai import AIConfigError
from core.shared.log import LogEvent

from ..constants import MEDIA_SUMMARY_MAX_CHARS
from ..llm.gateway import (
    LLMError,
    chat_completions_raw_with_profile,
    extract_response_content,
    extract_response_finish_reason,
    parse_first_json_object,
)
from ..media_registry import quality_score
from ..message_parts import clip_text
from ..task_scheduler import spawn_bg_task
from .loading import (
    read_file_bounded,
    render_animation_contact_sheet,
    run_media_blocking,
    safe_source_name,
)
from .markers import (
    build_marker,
    can_use_raw_media_description,
    fallback_kind,
    is_generic_media_label,
    is_low_quality_rendered_media,
    normalize_emotion_tags,
    split_visible_text,
)
from .models import MediaAnalysisDraft, MediaPayloadTooLarge, RenderedMedia, ResolvedMedia
from .render_cache import write_render_cache_entry

log = logging.getLogger(__name__)

# 文字为主的截图要逐句转写，输出预算按一千字上下的转写留足；被截断的输出整份作废重试。
# 提示词里给转写定的篇幅，低于摘要上限，留出画面描述的位置。
_VISIBLE_TEXT_PROMPT_CHARS  = 800
_MEDIA_SEMANTIC_RETRY_LIMIT = 1
_VISION_REFUSAL_RE          = re.compile(
    r"(?:无法|不能|没法|未能|暂时无法)(?:查看|读取|识别|访问|打开|看到)|"
    r"(?:看不到|没看到|图片缺失|图像缺失|未提供图片|没有提供图片|图片打不开)"
)

# 服务商直接支持的静态格式原样发送；其他静态格式转成 PNG 并限制尺寸，发送前核对载荷大小。
_PASSTHROUGH_IMAGE_MIMES = frozenset({"image/jpeg", "image/png", "image/webp"})
_TRANSCODE_MAX_SIDE      = 2048
_MAX_PREPARED_BYTES      = 8 * 1024 * 1024


def vision_models(context) -> list[str]:
    """按 Core 视觉路由的顺序返回能识图的模型名。"""

    ai_service = context.capabilities.ai
    if ai_service is None:
        return []
    try:
        models = ai_service.list_models("vision", required_modalities=("text", "image"))
    except AIConfigError:
        return []
    return [item.name for item in models]


def _vision_secrets(context, pinned_model: str | None) -> dict[str, Any]:
    """网关用的调用上下文；``pinned_model`` 为空时由 core 按 route 顺序降级。"""

    return {"_ai": context.capabilities.ai, "_route": "vision", "_pinned_model": pinned_model}


def _prepare_media_for_llm(resolved: ResolvedMedia, *, max_bytes: int) -> tuple[str, int]:
    """读取缓存文件并规范化成服务商能收的图，返回 data URL 和送去识图的帧数。

    静态 JPEG/PNG/WebP 原样发送（转成 PNG 会把小体积 JPEG 放大十几倍）；动图取首中末三帧
    拼成联系表；其余静态图转成 PNG。
    """

    payload = read_file_bounded(resolved.cached_path, max_bytes=max_bytes)
    mime_type   = resolved.mime_type
    frame_count = 1
    if resolved.is_animated:
        payload, frame_count = render_animation_contact_sheet(payload)
        mime_type = "image/png"
    elif mime_type not in _PASSTHROUGH_IMAGE_MIMES:
        from PIL import Image

        with Image.open(io.BytesIO(payload)) as image:
            if image.mode not in {"RGB", "RGBA"}:
                image = image.convert("RGBA")
            if max(image.size) > _TRANSCODE_MAX_SIDE:
                image.thumbnail((_TRANSCODE_MAX_SIDE, _TRANSCODE_MAX_SIDE))
            buffer = io.BytesIO()
            image.save(buffer, format="PNG", optimize=True)
        payload   = buffer.getvalue()
        mime_type = "image/png"
    if len(payload) > _MAX_PREPARED_BYTES:
        raise ValueError("prepared media payload exceeds the request budget")
    return f"data:{mime_type};base64,{base64.b64encode(payload).decode('ascii')}", frame_count


def _extract_first_text_value(data: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = str(data.get(key, "") or "").strip()
        if value:
            return value
    return ""


def _summary_line(value: str) -> str:
    # 摘要放进单行的 [图片：…] 标记：换行压成空格，方括号换成全角，免得提前收尾。
    text = re.sub(r"\s+", " ", str(value or "").strip())
    return text.replace("[", "［").replace("]", "］")


def _merge_visible_text(description: str, visible_text: str) -> str:
    desc = _summary_line(description)
    text = _summary_line(visible_text)
    if not text or re.sub(r"\s+", "", text) in re.sub(r"\s+", "", desc):
        return clip_text(desc, MEDIA_SUMMARY_MAX_CHARS)
    desc   = clip_text(desc, MEDIA_SUMMARY_MAX_CHARS // 3).rstrip("。.，,；;、 ")
    prefix = f"{desc}，文字内容是“" if desc else "文字内容是“"
    return f"{prefix}{clip_text(text, MEDIA_SUMMARY_MAX_CHARS - len(prefix) - 1)}”"


async def _call_media_llm(
    *,
    runtime,
    secrets: dict[str, Any],
    messages: list[dict[str, Any]],
    max_tokens: int | None = None,
) -> tuple[str, str, str]:
    """发起一次视觉请求，返回文本、结束原因和实际命中的模型名。"""

    llm = runtime.cfg.llm_config("vision")
    response_data, profile = await chat_completions_raw_with_profile(
        secrets             = secrets,
        route               = "vision",
        required_modalities = ("text", "image"),
        messages            = messages,
        max_tokens          = max_tokens or llm.max_tokens,
        temperature         = llm.temperature,
        top_p               = llm.top_p,
        **llm.request_controls(),
    )
    return (
        extract_response_content(response_data),
        extract_response_finish_reason(response_data),
        profile,
    )


def _parse_detail_analysis_output(
    output: str, *, resolved: ResolvedMedia, prefer_emoji: bool
) -> MediaAnalysisDraft:
    """规范化不可信服务商文本，不把畸形 JSON 当作有效事实。"""

    parsed      = parse_first_json_object(output)
    parsed_json = parsed is not None
    data        = parsed or {}
    kind        = str(data.get("kind", "") or "").strip().lower()
    if kind not in {"image", "emoji"}:
        kind = fallback_kind(
            resolved.source_name,
            width        = resolved.width,
            height       = resolved.height,
            segment_type = resolved.segment_type,
        )
    if prefer_emoji:
        kind = "emoji"

    description = _extract_first_text_value(
        data, "detailed_description", "detail_description", "detail", "description", "summary"
    )
    visible_text = _extract_first_text_value(
        data, "visible_text", "ocr_text", "text", "caption_text"
    )
    if not description:
        raw_output = output.strip().strip("`")
        if can_use_raw_media_description(raw_output):
            description = raw_output
    description  = _merge_visible_text(description, visible_text)
    emotion_tags = normalize_emotion_tags(
        data.get("emotion_tags") or data.get("emotions") or data.get("tone_tags")
    )
    if kind == "emoji" and not emotion_tags:
        emotion_tags = normalize_emotion_tags(description or visible_text)
    return MediaAnalysisDraft(
        kind         = kind,
        description  = description.strip(),
        visible_text = visible_text.strip(),
        emotion_tags = emotion_tags,
        raw_output   = output.strip(),
        parsed_json  = parsed_json,
    )


def _finalize_media_analysis(
    *, detail: MediaAnalysisDraft, refined: MediaAnalysisDraft | None, resolved: ResolvedMedia
) -> tuple[RenderedMedia, bool, str]:
    """构造确定性渲染结果，并报告是否使用了来源降级。"""

    kind                  = detail.kind
    used_summary_fallback = False
    if kind == "emoji":
        # 优先取不泛化的描述，精炼结果排在原始描述前；都泛化时仍用有内容的那条。
        descriptions = [d for d in (refined and refined.description, detail.description) if d]
        description  = next((d for d in descriptions if not is_generic_media_label(d)), "")
        description  = description or next(iter(descriptions), "")
        if not description:
            description           = safe_source_name(resolved.source_name) or "一张表情包"
            used_summary_fallback = True
        emotion_tags = (
            refined.emotion_tags if refined and refined.emotion_tags else detail.emotion_tags
        )
        if not emotion_tags:
            emotion_tags = normalize_emotion_tags(description or detail.visible_text)
    else:
        description = detail.description
        if not description:
            description           = safe_source_name(resolved.source_name) or "一张图片"
            used_summary_fallback = True
        emotion_tags = ()

    rendered = RenderedMedia(
        media_hash   = resolved.media_hash,
        kind         = kind,
        description  = description,
        emotion_tags = emotion_tags,
        marker       = build_marker(kind, description, emotion_tags),
        cached_path  = resolved.cached_path,
    )
    quality = (
        "generic"
        if is_low_quality_rendered_media(
            rendered, summary_hint=resolved.source_name, resolved=resolved
        )
        else "detailed"
    )
    return rendered, used_summary_fallback, quality


def _semantic_retry_reason(
    *,
    detail: MediaAnalysisDraft,
    rendered: RenderedMedia,
    used_summary_fallback: bool,
    resolved: ResolvedMedia,
    finish_reason: str = "",
) -> str:
    """返回稳定的重试代码，优先反映截断和解析完整性问题；通过校验时返回空串。"""

    if finish_reason.lower() == "length":
        return "length_truncated"
    if not detail.parsed_json:
        return "invalid_json"
    if used_summary_fallback:
        return "summary_fallback"
    # 拒答只看模型自己的描述；图上转写的文字本身可能就写着“无法访问”。
    scene, _text = split_visible_text(rendered.description)
    if _VISION_REFUSAL_RE.search(scene):
        return "vision_refusal"
    if is_generic_media_label(rendered.description):
        return "generic_description"
    if is_low_quality_rendered_media(
        rendered, summary_hint=resolved.source_name, resolved=resolved
    ):
        return "low_quality_render"
    return ""


async def _refine_emoji_analysis_with_llm(
    draft: MediaAnalysisDraft, *, resolved: ResolvedMedia, context, runtime
) -> tuple[MediaAnalysisDraft, str]:
    """压缩已验证的表情草稿，同时保留可见文字；返回新草稿和实际命中的模型名。"""

    prompt = (
        "你要把表情包的详细描述压缩成适合聊天使用的短标签 JSON。"
        "只输出 JSON，不要额外解释。"
        '格式: {"description":"...","emotion_tags":["..."]}。'
        "description 用简短中文保留最有辨识度且能从输入直接支持的主体、动作、表情或可见文字。"
        "不能只复述媒介类型，也不能补写输入中没有的梗义、评价或意图。"
        "emotion_tags 放 1 到 4 个能由可见表情或动作支持的情绪、语气标签；不确定就少写。"
    )
    detail_block = {
        "detailed_description": draft.description,
        "visible_text"        : draft.visible_text,
        "emotion_tags"        : list(draft.emotion_tags),
        "source_hint"         : resolved.source_name,
    }
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "你是表情包标签提炼器，只输出 JSON。"},
        {
            "role"   : "user",
            "content": prompt + "\n输入数据：" + json.dumps(detail_block, ensure_ascii=False),
        },
    ]
    output, _finish, profile = await _call_media_llm(
        runtime=runtime, secrets=_vision_secrets(context, None), messages=messages
    )
    data        = parse_first_json_object(output) or {}
    description = _extract_first_text_value(data, "description", "label", "summary")
    if not description:
        raw_output = output.strip().strip("`")
        if can_use_raw_media_description(raw_output):
            description = raw_output
    emotion_tags = normalize_emotion_tags(data.get("emotion_tags") or data.get("emotions"))
    refined      = MediaAnalysisDraft(
        kind         = "emoji",
        description  = description.strip(),
        visible_text = draft.visible_text,
        emotion_tags = emotion_tags or draft.emotion_tags,
        raw_output   = output.strip(),
    )
    return refined, profile


def _rendered_quality(rendered: RenderedMedia) -> float:
    return quality_score(
        {
            "kind"        : rendered.kind,
            "description" : rendered.description,
            "marker"      : rendered.marker,
            "emotion_tags": rendered.emotion_tags,
            "file_path"   : str(rendered.cached_path or ""),
        }
    )


async def _refine_committed_emoji(
    rendered: RenderedMedia, resolved: ResolvedMedia, *, context, runtime, timeout: float
) -> None:
    """后台重新分析已提交的表情；只有语义可信且质量明显提升时才覆盖同一哈希的缓存。"""

    media_hash = resolved.media_hash[:12]
    detail     = MediaAnalysisDraft(
        kind         = "emoji",
        description  = rendered.description,
        visible_text = "",
        emotion_tags = rendered.emotion_tags,
        parsed_json  = True,
    )
    try:
        refined, profile = await asyncio.wait_for(
            _refine_emoji_analysis_with_llm(
                detail, resolved=resolved, context=context, runtime=runtime
            ),
            timeout=timeout,
        )
    except TimeoutError:
        log.warning(
            LogEvent(
                "media.analyze.refine.background.timeout",
                media_hash      = media_hash,
                timeout_seconds = round(timeout, 3),
            )
        )
        return
    except Exception as exc:
        log.warning(
            LogEvent("media.analyze.refine.background.fail", media_hash=media_hash, error=exc)
        )
        return

    refined_rendered, used_summary_fallback, quality = _finalize_media_analysis(
        detail=detail, refined=refined, resolved=resolved
    )
    semantic_reason = _semantic_retry_reason(
        detail                = detail,
        rendered              = refined_rendered,
        used_summary_fallback = used_summary_fallback,
        resolved              = resolved,
    )
    if semantic_reason:
        log.warning(
            LogEvent(
                "media.analyze.refine.background.skip",
                media_hash  = media_hash,
                reason_code = semantic_reason,
                description = refined_rendered.description,
            )
        )
        return
    if _rendered_quality(refined_rendered) <= _rendered_quality(rendered) + 0.05:
        log.info(
            LogEvent(
                "media.analyze.refine.background.skip",
                media_hash  = media_hash,
                reason_code = "quality_not_improved",
                quality     = quality,
            )
        )
        return

    await run_media_blocking(
        write_render_cache_entry,
        context.data_dir,
        resolved,
        refined_rendered,
        source  = "llm",
        quality = quality,
    )
    log.info(
        LogEvent(
            "media.analyze.refine.background.ok",
            media_hash   = media_hash,
            provider     = profile,
            description  = refined_rendered.description,
            emotion_tags = "，".join(refined_rendered.emotion_tags),
            marker       = refined_rendered.marker,
            quality      = quality,
        )
    )


def schedule_background_emoji_refine(
    rendered: RenderedMedia, resolved: ResolvedMedia, *, context, runtime
) -> None:
    """在媒体哈希隔离下异步优化已经提交的表情分析。

    当前轮次始终以前台输出为准；延迟结果只能在质量提升时更新同一哈希的缓存条目。
    """

    cfg = runtime.cfg.media
    if not cfg.enable_emoji_refine_background:
        return
    log.info(LogEvent("media.analyze.refine.background.spawn", media_hash=resolved.media_hash[:12]))
    spawn_bg_task(
        context,
        _refine_committed_emoji(
            rendered,
            resolved,
            context = context,
            runtime = runtime,
            timeout = float(cfg.emoji_refine_timeout_seconds),
        ),
        name=f"media_refine:{resolved.media_hash[:12]}",
    )


def _build_media_analysis_prompt(frame_count: int, *, prefer_emoji: bool) -> str:
    """构造稳定的视觉提示词，并包含来源特定指引。"""

    prompt = (
        "这张图片是聊天里有人发的，请把它分析成 JSON，只输出 JSON，不要额外解释。"
        '格式: {"kind":"image|emoji","description":"...","visible_text":"...","emotion_tags":["..."]}。'
        "聊天这边看不到原图，之后的回复和追问只能依据这份结果：图上看得清的信息不要省略，看不清的不要编。\n"
        "description 用一两句话写清这是什么图（照片、聊天截图、网页或文档截图、海报、表格、表情包等），"
        "以及画面主体、动作、场景和布局；画里的东西认得出就直接写名称，认不准时再写颜色、形状这些外观。"
        "只记录画面中可以直接观察或清晰读取的信息，"
        "不要把审美评价、幽默效果、文化含义、人物动机或聊天意图写成可见事实；"
        "也不能只复述媒介类型或文件格式。图上的文字写进 visible_text，description 不再抄一遍。\n"
        "visible_text 按阅读顺序转写图上看得清的文字。"
        "通知、公告、文档、表格、海报这类以文字为主的图逐句转写正文，"
        "标题、日期、时间、地点、人名、金额和其他数字、要求、联系方式、网址、落款照原样保留，不改写、不概括；"
        "聊天截图保留每条发言的发言人和内容；照片保留招牌、标签上的文字；"
        "网页和应用的界面元素（导航栏、面包屑、按钮、字号切换、浏览量、页码、状态栏）不转写。"
        f"文字超过 {_VISIBLE_TEXT_PROMPT_CHARS} 字时先删套话和重复内容，上面这些关键信息不能删。"
        "个别字看不清时在原位置写〔看不清〕，其余照常转写；图上没有文字时 visible_text 填空字符串。\n"
        "kind 根据图片在聊天中的实际形式选择 image 或 emoji，不根据你是否理解其含义来选择。"
        "emotion_tags 只放 0 到 4 个能由可见表情、姿态或文字语气直接支持的简短标签。"
    )
    if prefer_emoji:
        prompt += (
            " 这张图来自表情包库，请优先按聊天表情包理解，并尽量提炼出适合聊天使用的情绪标签。"
        )
    if frame_count > 1:
        prompt += (
            f" 这张图是从同一个动画表情里抽取的 {frame_count} 帧拼图，不是多个人物。"
            " 如果看到相似角色重复出现，要理解成同一角色在不同帧里的动作或表情变化。"
        )
    return prompt


async def _build_media_messages(
    resolved: ResolvedMedia, *, media, prefer_emoji: bool
) -> list[dict[str, Any]] | None:
    """在调用服务商前加载、限制、规范化并编码媒体；超过字节上限时返回 None。"""

    try:
        data_url, frame_count = await run_media_blocking(
            _prepare_media_for_llm, resolved, max_bytes=media.max_analyze_bytes
        )
    except MediaPayloadTooLarge as exc:
        log.warning(
            LogEvent(
                "media.analyze.skip",
                reason_code = "media_too_large",
                bytes       = exc.size,
                limit       = exc.limit,
                media_hash  = resolved.media_hash[:12],
            )
        )
        return None
    return [
        {"role": "system", "content": "你是聊天图片解析器，只输出 JSON。"},
        {
            "role"   : "user",
            "content": [
                {
                    "type": "text",
                    "text": _build_media_analysis_prompt(frame_count, prefer_emoji=prefer_emoji),
                },
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        },
    ]


async def analyze_media_with_llm(
    resolved: ResolvedMedia, *, context, runtime, prefer_emoji: bool
) -> RenderedMedia | None:
    """逐个视觉模型分析一个媒体；最后一个模型的传输错误直接抛出，语义不合格返回 None。"""

    models     = vision_models(context)
    media_hash = resolved.media_hash[:12]
    if not models:
        log.info(
            LogEvent(
                "media.analyze.skip",
                reason_code  = "vision_not_configured",
                media_hash   = media_hash,
                segment_type = resolved.segment_type,
            )
        )
        return None
    messages = await _build_media_messages(
        resolved, media=runtime.cfg.media, prefer_emoji=prefer_emoji
    )
    if messages is None:
        return None

    base_max_tokens = runtime.cfg.llm_config("vision").max_tokens
    reason          = ""
    for index, model in enumerate(models):
        if index:
            log.warning(
                LogEvent(
                    "media.analyze.provider_fallback",
                    from_provider = models[index - 1],
                    to_provider   = model,
                    reason_code   = reason or "request_failed",
                )
            )
        has_fallback_provider = index + 1 < len(models)
        for attempt in range(1, _MEDIA_SEMANTIC_RETRY_LIMIT + 2):
            # 上一次因输出被截断而失败时，把输出预算翻倍。
            max_tokens = base_max_tokens
            if reason.endswith("length_truncated"):
                max_tokens *= 2
            log.info(
                LogEvent(
                    "media.analyze.start",
                    provider         = model,
                    max_tokens       = max_tokens,
                    media_hash       = media_hash,
                    segment_type     = resolved.segment_type,
                    prefer_emoji     = prefer_emoji,
                    semantic_attempt = attempt,
                )
            )
            try:
                text, finish_reason, profile = await _call_media_llm(
                    runtime    = runtime,
                    secrets    = _vision_secrets(context, model),
                    messages   = messages,
                    max_tokens = max_tokens,
                )
            except (LLMError, TimeoutError) as exc:
                if not has_fallback_provider:
                    raise
                reason = (
                    "timeout"
                    if isinstance(exc, TimeoutError)
                    else str(exc).split(":", 1)[0].strip() or "llm_error"
                )
                break

            detail = _parse_detail_analysis_output(
                text, resolved=resolved, prefer_emoji=prefer_emoji
            )
            log.info(
                LogEvent(
                    "media.analyze.detail.ok",
                    provider           = profile,
                    finish_reason_code = finish_reason,
                    media_hash         = media_hash,
                    kind               = detail.kind,
                    description        = detail.description,
                    visible_text       = detail.visible_text,
                    emotion_tags       = "，".join(detail.emotion_tags),
                    parsed_json        = detail.parsed_json,
                    raw_output         = detail.raw_output,
                )
            )
            rendered, used_summary_fallback, quality = _finalize_media_analysis(
                detail=detail, refined=None, resolved=resolved
            )
            reason = _semantic_retry_reason(
                detail                = detail,
                rendered              = rendered,
                used_summary_fallback = used_summary_fallback,
                resolved              = resolved,
                finish_reason         = finish_reason,
            )
            if not reason:
                cultural_hint = await _extract_cultural_hint(
                    rendered, detail, resolved=resolved, context=context, runtime=runtime
                )
                if cultural_hint:
                    rendered = replace(rendered, cultural_hint=cultural_hint)
                log.info(
                    LogEvent(
                        "media.analyze.ok",
                        provider              = profile,
                        media_hash            = media_hash,
                        kind                  = rendered.kind,
                        description           = rendered.description,
                        used_summary_fallback = used_summary_fallback,
                        marker                = rendered.marker,
                        cultural_hint         = cultural_hint,
                        quality               = quality,
                    )
                )
                return rendered

            will_retry = attempt <= _MEDIA_SEMANTIC_RETRY_LIMIT
            fields     = {
                "provider"            : profile,
                "media_hash"          : media_hash,
                "reason_code"         : reason,
                "semantic_attempt"    : attempt,
                "semantic_retry_limit": _MEDIA_SEMANTIC_RETRY_LIMIT,
            }
            log.warning(
                LogEvent(
                    "media.analyze.semantic.invalid",
                    **fields,
                    description = rendered.description,
                    quality     = quality,
                )
            )
            if will_retry:
                log.warning(LogEvent("media.analyze.provider_retry", **fields))
        else:
            if not has_fallback_provider:
                return None
            reason = f"semantic_{reason}"
    return None


async def _extract_cultural_hint(
    rendered: RenderedMedia,
    detail: MediaAnalysisDraft,
    *,
    resolved: ResolvedMedia,
    context,
    runtime,
) -> str:
    """表情带文字时，在独立超时内请求一句简短的梗背景；没有或不确定时返回空串。"""

    visible_text = detail.visible_text.strip()
    description  = rendered.description.strip()
    if not (
        runtime.cfg.media.enable_meme_cultural_hint
        and rendered.kind == "emoji"
        and (visible_text or "“" in description or '"' in description)
    ):
        return ""

    timeout = max(1.0, runtime.cfg.media.meme_cultural_hint_timeout_seconds)
    payload = {
        "description" : description,
        "visible_text": visible_text,
        "emotion_tags": list(rendered.emotion_tags),
    }
    prompt = (
        "下面是一张聊天媒体的客观描述和可见文字。"
        "只有这些证据足以唯一识别一个稳定的文化引用时，才用一句不超过 24 字的中文说明其来源或常见用法。"
        "证据不足、存在多个可能解释或只是普通画面时，hint 必须为空；不要根据相似印象补全。"
        '只输出 JSON：{"hint":"..."}。\n输入：' + json.dumps(payload, ensure_ascii=False)
    )
    messages = [
        {"role": "system", "content": "你是中文网络梗解读器，只输出 JSON。"},
        {"role": "user", "content": prompt},
    ]

    try:
        output, _finish, profile = await asyncio.wait_for(
            _call_media_llm(
                runtime=runtime, secrets=_vision_secrets(context, None), messages=messages
            ),
            timeout=timeout,
        )
    except TimeoutError:
        log.warning(
            LogEvent(
                "media.cultural_hint.timeout",
                media_hash      = resolved.media_hash[:12],
                timeout_seconds = round(timeout, 3),
            )
        )
        return ""
    except Exception as exc:
        log.warning(
            LogEvent("media.cultural_hint.fail", media_hash=resolved.media_hash[:12], error=exc)
        )
        return ""

    data = parse_first_json_object(output) or {}
    hint = str(data.get("hint", "") or "").strip()
    if not hint:
        return ""
    hint           = clip_text(hint, 60)
    refusal_tokens = ("不知道", "不确定", "无法", "无内容", "无梗", "需要更多")
    if any(token in hint for token in refusal_tokens):
        return ""
    log.info(
        LogEvent(
            "media.cultural_hint.ok",
            provider   = profile,
            media_hash = resolved.media_hash[:12],
            hint       = hint,
        )
    )
    return hint
