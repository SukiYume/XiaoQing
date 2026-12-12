"""/life watch 的后台任务、原会话回送与可查询结果；与自动上网共享单飞锁。

按至多 300 秒一段顺序读，每段由 ``VideoReader.summarize`` 把前文摘要和这一段的证据合成滚动摘要，逐段保存
同一条经历和任务记录（取消、重启后能查到已读的部分）。读完后再整理一次（``watching.digest_watch``，材料是
最后一段的证据加滚动摘要）：她第一人称的感受、想讲给朋友的那句话、触动她的一刻、学到的说法和视频里人物的
说话方式，经 ``watching.commit`` 写进同一条经历。

``all`` 是管理员要她从头看到尾：不占任何一份每日预算（调用另记在当天统计的 ``watch.forced_calls``），某一段没读完整
也接着往下读，一段什么都没取到才停。经历的视频信息里记着读到哪了（``next``）和前文摘要；停下以后再发一次
``/life watch <链接> all``，从那里接着读进同一条经历（``开始秒 all`` 从指定的位置另读一条）。
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import replace
from typing import Any, Literal

from core.sdk.address import channel_name, format_scope, owner_scope, scoped_owner
from core.sdk.delivery import CommandOutcome, DeliverySegments
from core.sdk.plugin_base import build_action, segments
from core.shared.log import LogEvent

from . import memory_bridge, watching
from . import threads as thread_ops
from .activity import SessionDeps
from .config import REASONING_ROUTE, LifeConfig, route_configured
from .lifecycle import prune_episodes
from .planner import Decision
from .sources.base import SourceError, SourceItem
from .sources.subtitle import format_at
from .sources.video import MAX_FRAMES, MAX_WINDOW, VideoRequest, parse_request, resolve
from .stats import DAY, day_key
from .stores import FORCED, OWN_CALLS, LifeStore, calls_today, new_id, video_job_scopes
from .video import (
    WATCH_KEEP,
    VideoReader,
    coverage,
    error_text,
    evidence_text,
    merge_spans,
    seen_text,
)

log     = logging.getLogger(__name__)
_STATUS = "/life watch status"


def _reply(
    text: str, state: Literal["completed", "accepted", "error", "incomplete"] = "completed"
) -> DeliverySegments:
    return DeliverySegments(
        segments(text),
        outcome=CommandOutcome(
            state=state, result_text=text, next_command=_STATUS if state == "accepted" else ""
        ),
    )


def _span(part: dict[str, Any]) -> tuple[float, float]:
    """一段读取记录覆盖的（起, 止）秒。"""

    return part["windows"][0]["start"], part["windows"][-1]["end"]


def _has_content(info: dict[str, Any]) -> bool:
    """这份读取记录取到了东西：字幕、画面描述和语音转写至少有一样。"""

    return bool(info["captions"] or info["frames"] or info["audio"])


class WatchJob:
    """持有一个请求的进度和最终文本；磁盘或消息发送失败时仍可在当前进程查询。"""

    def __init__(
        self, key: str, request: VideoRequest, at: float, cfg: LifeConfig, deps: SessionDeps
    ) -> None:
        self.request                        = request
        self.forced                         = request.end is None  # all：读到结尾，不占每日预算
        self.cfg                            = cfg
        self.deps                           = deps
        self.task: asyncio.Task[Any] | None = None
        self.forgotten                      = False  # 发起它的范围被忘掉了，之后不再保存
        self.part_progress                  = ""
        self.earlier: dict[str, Any] | None = None  # 接着读的那条经历，见 ``_unfinished``
        self.record: dict[str, Any]         = {
            "id"       : new_id("v"),
            "key"      : key,
            "at"       : at,
            "status"   : "running",
            "progress" : "准备读取视频",
            "text"     : "",
            "delivered": False,
        }

    def progress(self, value: str) -> None:
        self.record["progress"] = self.part_progress + value

    async def save(self, store: LifeStore, episode: dict[str, Any] | None = None) -> None:
        def apply(s: LifeStore) -> None:
            if self.forgotten:
                return
            jobs = [r for r in s.state.get("video_jobs", []) if r.get("key") != self.record["key"]]
            s.state["video_jobs"] = (jobs + [dict(self.record)])[-12:]
            if episode:
                # 每段更新同一条经历，取消和重启后可保留最近一次已完成的整理。
                s.episodes[:] = [e for e in s.episodes if e["id"] != episode["id"]] + [episode]
                prune_episodes(
                    s.episodes,
                    self.record["at"],
                    self.cfg,
                    thread_ops.protected_episode_ids(s.threads),
                )

        await store.mutate(apply)

    def _aggregate(
        self, item: SourceItem, parts: list[dict[str, Any]], target_end: float
    ) -> dict[str, Any]:
        """把各段的读取记录并成一份：覆盖范围按连续区间合并，完整性看每一段和是否读到目标终点。

        接着上次读时第一份是上次的汇总（``_read``），它记下的各段（``parts``）照原样接上。
        """

        spans = [{"start": s, "end": e} for s, e in map(_span, parts)]
        rows  = [
            row
            for span, p in zip(spans, parts, strict=True)
            for row in p.get("parts", [{**span, "complete": p["complete"]}])
        ]
        info: dict[str, Any] = {
            "duration"       : float(item.duration_s),
            "windows"        : [{"start": s, "end": e} for s, e in merge_spans(spans)],
            "requested_end"  : target_end,
            "caption_partial": any(p["caption_partial"] for p in parts),
            "frames"         : [row for p in parts for row in p["frames"]],
            "frames_wanted"  : sum(p["frames_wanted"] for p in parts),
            "audio"          : [row for p in parts for row in p["audio"]],
            "captions"       : list(
                {
                    (row["start"], row["end"], row["text"]): row
                    for p in parts
                    for row in p["captions"]
                }.values()
            ),
            "notes"   : list(dict.fromkeys(note for p in parts for note in p["notes"]))[:16],
            "parts"   : rows,
            "complete": _span(parts[-1])[1] >= target_end and all(r["complete"] for r in rows),
        }
        info["seen"]     = seen_text(info)
        info["coverage"] = coverage(info)
        return info

    def _went_on(self, part: dict[str, Any]) -> bool:
        """读完这一段接着往下读：这段读完整了；强制看完时取到了东西就往下，缺的照实记在覆盖范围里。"""

        return bool(part["complete"]) or self.forced and _has_content(part)

    async def _checkpoint(
        self,
        store: LifeStore,
        item: SourceItem,
        parts: list[dict[str, Any]],
        summary: str,
        target_end: float,
        running: bool,
    ) -> dict[str, Any]:
        """聚合时间证据和分段完成情况，保存可恢复查询的结果与续看命令；返回聚合后的读取记录。

        强制看完时读到哪了（``next``）和前文摘要记进经历的视频信息，再发一次 ``all`` 从这里接着读。
        """

        info                = self._aggregate(item, parts, target_end)
        self.record["text"] = f"《{item.title}》\n{item.url}\n\n{summary}\n\n{info['coverage']}"
        last_start, last_end = _span(parts[-1])
        ahead = last_end if self._went_on(parts[-1]) else last_start
        if self.forced:
            info.update(full=True, next=ahead, summary=summary)
            if ahead < target_end:
                self.record["text"] += (
                    f"\n继续阅读：/life watch {item.url} all（从 {format_at(ahead)} 接着读）"
                )
        elif not info["complete"] or last_end < item.duration_s:
            end   = min(ahead + MAX_WINDOW, item.duration_s) if parts[-1]["complete"] else last_end
            label = "继续阅读" if parts[-1]["complete"] else "重试本段"
            self.record["text"] += f"\n{label}：/life watch {item.url} {ahead:g} {end:g}"
        self.record["status"] = (
            "running" if running else ("completed" if info["complete"] else "incomplete")
        )
        episode = self._episode(replace(item, video=info), summary) if _has_content(info) else None
        await self.save(store, episode)
        return info

    async def _feel(
        self, reader: VideoReader, part: SourceItem, info: dict[str, Any], summary: str
    ) -> None:
        """读完后整理一次她自己的感受与学到的东西（和读视频占同一份预算），写进同一条经历，并附在结果文字
        后面；整理失败只记一句。"""

        store = reader.store
        day   = day_key(self.deps.now())
        result, reason = await watching.digest_watch(
            store, self.cfg, self.deps, part, day, summary, counter=reader.counter
        )
        if result is None:
            self.record["text"] += f"\n她自己的整理没成：{reason}"
            return
        span = (
            float(self.record["at"]),
            max(float(self.record["at"]), self.deps.now().timestamp()),
        )
        await watching.commit(
            store,
            self.cfg,
            replace(part, video=info),
            result,
            Decision(watching.VIDEO_WATCH, "manual"),
            span,
            day,
            self.record["id"],
        )
        self.record["text"] += f"\n\n她的感受：{result.looked.reaction}"
        if (felt := result.resonance) is not None:
            self.record["text"] += f"\n让她{felt.emotion}的：「{felt.quote}」{felt.why}"

    async def _read(self, reader: VideoReader, item: SourceItem) -> None:
        """按至多五分钟顺序阅读，前文只通过摘要进入下一段模型请求；读完再整理一次她的感受。

        区间读取占她自己的每日预算，预算用完或某段没读完整就停。``all`` 不占预算，某段没读完整也往下读；
        一段什么都没取到就停在这一段开头，这一段不算读过。接着上次读（``self.earlier``）时从上次停下的
        地方开始，上次的汇总当第一段，前文摘要接着用。
        """

        target_end = (
            min(self.request.end, item.duration_s)
            if self.request.end is not None
            else item.duration_s
        )
        origin, start, summary = self.request.start, self.request.start, ""
        parts: list[dict[str, Any]] = []
        if self.earlier is not None:
            seen = self.earlier["video"]
            origin, start, summary = seen["windows"][0]["start"], seen["next"], seen["summary"]
            parts = [seen]
        count                = math.ceil((target_end - origin) / MAX_WINDOW)
        part                 = item  # 这次读到的最后一段；一段还没读时是解析出的条目
        info: dict[str, Any] = {}
        limit                = self.cfg.max_llm_calls_per_day - WATCH_KEEP
        while start < target_end:
            used = calls_today(reader.store.state, OWN_CALLS, day_key(reader.now()))
            if not self.forced and used >= limit:
                if not parts:
                    raise SourceError("bili_video", "budget")
                parts[-1]["notes"].append(error_text(SourceError("bili_video", "budget")))
                info = await self._checkpoint(reader.store, part, parts, summary, target_end, False)
                break
            end                = min(start + MAX_WINDOW, target_end)
            index              = math.floor((start - origin) / MAX_WINDOW) + 1
            self.part_progress = f"第 {index}/{count} 段 {format_at(start)}–{format_at(end)}："
            read = await reader.read(item, [(start, end)], frames=MAX_FRAMES)
            if self.forced and parts and not _has_content(read.video):
                # 停在这一段开头；为什么没取到并进上一段的读取提示
                parts[-1] = {**parts[-1], "notes": [*parts[-1]["notes"], *read.video["notes"]]}
                info = await self._checkpoint(reader.store, part, parts, summary, target_end, False)
                break
            part     = read
            previous = {"start": origin, "end": start, "summary": summary} if parts else None
            try:
                summary = await reader.summarize(part, previous)
            except Exception as exc:
                note    = "内容整理：" + error_text(exc)
                summary = (
                    (f"已读前文：{summary[:1200]}\n" if summary else "")
                    + note
                    + "\n"
                    + evidence_text(part.video)[:1200]
                )
                part.video["notes"].append(note)
                part.video["complete"] = False
            parts.append(part.video)
            more = end < target_end and self._went_on(part.video)
            info = await self._checkpoint(reader.store, part, parts, summary, target_end, more)
            if not more:
                break
            start = end
        # 这次读到了新的内容才整理感受；接着读的第一段就没取到时，那条经历留着上次的感受
        if part is not item and _has_content(info):
            await self._feel(reader, part, info, summary)
            await self.save(reader.store)

    def _unfinished(self, store: LifeStore, item: SourceItem) -> dict[str, Any] | None:
        """这几天强制看同一个分 P、还没看到结尾的那条经历（最近一次）；没有、看完了或太久了返回 None。"""

        latest = next(
            (
                e
                for e in reversed(store.episodes)
                if e["item_id"] == item.item_id and (e.get("video") or {}).get("full")
            ),
            None,
        )
        if latest is None or self.record["at"] - float(latest["at"]) > watching.REUSE_DAYS * DAY:
            return None
        return latest if latest["video"]["next"] < item.duration_s - 1 else None

    async def run(
        self, context: Any, runtime: Any, user_id: int | str, group_id: int | str | None
    ) -> None:
        cfg    = self.cfg
        reader = VideoReader(
            context,
            runtime.store,
            cfg,
            self.deps.fetch,
            self.deps.now,
            self.progress,
            keep    = WATCH_KEEP,
            counter = FORCED if self.forced else OWN_CALLS,
        )
        try:
            await self.save(runtime.store)
            item         = await resolve(self.deps.fetch, self.request, cfg.blocked_keywords)
            self.earlier = self._unfinished(runtime.store, item) if self.request.resume else None
            if self.earlier is not None:
                self.record["id"] = self.earlier["id"]  # 接着读进同一条经历
            await self._read(reader, item)
            await memory_bridge.publish(
                context, runtime.store, cfg, runtime.clock(context).timestamp(), settled=False
            )
        except asyncio.CancelledError:
            if self.record["status"] == "running":
                self.record["status"] = "cancelled"
                self.record["text"]   = "本次视频阅读已取消。\n" + self.record["text"]
            try:
                await self.save(runtime.store)
            except Exception:
                log.exception("video.cancel_save_failed")
            raise
        except Exception as exc:
            self.record["status"] = "error"
            note                  = str(exc) if isinstance(exc, ValueError) else error_text(exc)
            self.record["text"]   = note + "\n" + self.record["text"]
            log.warning(LogEvent("video.failed", error_type=type(exc).__name__))
            try:
                await self.save(runtime.store)
            except Exception:
                self.record["text"] += "\n结果保存失败，当前进程内可用 /life watch status 查询。"
                log.exception("video.save_failed")
        if runtime.closing:
            return
        try:
            action = build_action(
                segments(self.record["text"]),
                user_id,
                group_id,
                getattr(context, "current_channel_id", None),
            )
            if action:
                async with asyncio.timeout(20):
                    self.record["delivered"] = await context.send_action(action) is True
            await self.save(runtime.store)
        except Exception:
            log.warning("video.delivery_failed")

    def _episode(self, item: SourceItem, summary: str) -> dict[str, Any]:
        """读到一半时先存的经历：讲了什么、看了多少，她的感受等读完整理后补上；接着上次读时先留着上次的感受。"""

        if self.earlier is not None:
            return {**self.earlier, "at": self.record["at"], "video": item.video}
        return {
            "id"              : self.record["id"],
            "at"              : self.record["at"],
            "item_id"         : item.item_id,
            "source"          : item.source,
            "title"           : item.title,
            "url"             : item.url,
            "uploader"        : item.uploader,
            "duration_s"      : item.duration_s,
            "gist"            : summary[:160],
            "reaction"        : "",
            "activity"        : watching.VIDEO_WATCH,
            "depth"           : "watched",
            "video"           : item.video,
            "tags"            : list(item.tags),
            "topics"          : [],
            "term_keys"       : [],
            "thread_id"       : "",
            "feeling"         : "meh",
            "share"           : False,
            "highlight"       : "",
            "highlight_from"  : "",
            "subtitle_partial": item.subtitle_partial,
            "auto"            : False,
        }


async def command(
    context: Any,
    runtime: Any,
    cfg: LifeConfig,
    rest: str,
    user_id: int | str | None,
    group_id: int | str | None,
    deps: SessionDeps,
) -> DeliverySegments:
    try:
        if user_id is None:
            return _reply("看视频命令需要发起人的用户 ID。", "error")
        actor = owner_scope(scoped_owner(channel_name(), user_id))
        scope = format_scope(channel_name(), "group", group_id) if group_id is not None else actor
        key   = f"{scope}/{actor}"
        job   = runtime.watch_job
        same  = job is not None and job.record["key"] == key
        sub   = rest.strip().lower()
        if sub in ("status", "状态"):
            record = (
                job.record
                if same
                else next(
                    (
                        r
                        for r in reversed(runtime.store.state.get("video_jobs", []))
                        if r.get("key") == key
                    ),
                    None,
                )
            )
            if not record:
                return _reply("当前会话还没有你发起的视频阅读记录。")
            if record["status"] == "running":
                if same and runtime.running:
                    return _reply("正在看视频：" + record["progress"], "accepted")
                return _reply("上次视频阅读已随进程退出而中断。\n" + record["text"], "incomplete")
            return _reply(
                record["text"],
                "incomplete"
                if record["status"] in ("incomplete", "cancelled")
                else record["status"],
            )
        if sub in ("cancel", "取消"):
            if same and runtime.running and job.record["status"] == "running":
                runtime.task.cancel()
                await asyncio.gather(runtime.task, return_exceptions=True)
                if job.record["status"] == "running":
                    job.record.update(status="cancelled", text="本次视频阅读已取消。")
                    await job.save(runtime.store)
                return _reply("本次视频阅读已取消。")
            return _reply("当前会话没有你正在进行的视频阅读。")
        request = parse_request(rest)
        if not cfg.enabled:
            return _reply("请先开启 config.plugins.xiaoqing_life.enabled。", "error")
        if not route_configured(context, REASONING_ROUTE):
            return _reply("请先配置 xiaoqing_life 的 reasoning 模型路由。", "error")
        if runtime.closing or runtime.running:
            return _reply("当前上网任务正在运行，完成后可再次提交视频链接。", "incomplete")
        # 登记在首个 await 之前完成，定时任务和并发命令会看到同一个占用状态。
        runtime.watch_job = WatchJob(key, request, runtime.clock(context).timestamp(), cfg, deps)
        runtime.task = runtime.watch_job.task = runtime.spawn(
            runtime.watch_job.run(context, runtime, user_id, group_id)
        )
        whole = "（读到结尾，不占她每天的上网预算）" if request.end is None else ""
        return _reply(
            f"已开始读取视频{whole}，完成后会在本会话回复。可用 /life watch status 查看进度，"
            "/life watch cancel 取消。",
            "accepted",
        )
    except ValueError as exc:
        return _reply(str(exc), "error")


async def forget(runtime: Any, scope: str) -> None:
    """忘掉一个范围：停下这个范围发起的视频阅读，不发结果，删掉它的任务记录，主文件和备份都重写。"""

    job = runtime.watch_job
    if job is not None and video_job_scopes(job.record["key"])[0] == scope:
        job.forgotten     = True
        runtime.watch_job = None
        if job.task is not None and not job.task.done():
            job.task.cancel()
            await asyncio.wait({job.task})

    def apply(s: LifeStore) -> None:
        jobs                  = s.state.get("video_jobs", [])
        s.state["video_jobs"] = [r for r in jobs if video_job_scopes(r["key"])[0] != scope]

    await runtime.store.mutate(apply, rewrite="state")
