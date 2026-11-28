"""账本：每个范围（``u<QQ号>`` / ``g<群号>``）一个 JSON 文件，人和群的账本走同一段代码。

一本账有五样：

1. ``enabled``：开关。自己设过才有这一项，没有时按配置的 ``default_on``；
2. ``inbox``：各插件递来、还没说的素材，有条数上限，过期的读时去掉；
3. ``claims``：``{编号: {"token": 认领的标识, "until": 租约到期时刻}}``，聊天交给传输之前认领下、正在发的
   素材（在途）。在途的不再给聊天、不被上限挤掉、过了期也留着等结局；报了说出、带着同一个 ``token`` 报了
   放开，或者租约到了，就不再在途；
4. ``spoken``：说过的素材，每条记编号、来源插件、种类、``dedupe_key``、说出的时刻和说出后的结局
   （``engaged`` 有人接、``declined`` 被明确推开，至多一项为真），留 30 天。同一来源再递同一
   ``dedupe_key`` 时据它认出说过，结局的回报也据它找到这一条；
5. ``outcomes``：按 ``outcomes[来源插件][种类]`` 分组的结局统计：说了几次（``spoken``）、有人接了几次
   （``engaged``）、被明确推开几次（``declined``）。

种类（``kind``）是递的插件自己起的名字，这里只当分组键，不认识任何一种。排序只有一条规则：
到期时间临近的排最前，其余按重要度乘以这一组的接话比例。文件用 Core 的原子存储写入，``.bak``
与主文件同一代；主文件缺失、损坏或根不是对象时内容按备份恢复，开关一律按关（``_load``）。一本账的
读、改、写在同一把路径锁里完成。时间都是 Unix 秒。
"""

from __future__ import annotations

import json
import logging
import math
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.atomic_store import AtomicJsonStore, keyed_path_lock
from core.log import LogEvent

from .config import CompanionConfig, valid_scope

log = logging.getLogger(__name__)

# 素材各文字字段的字数上限；前三项不能为空。
TEXT_LIMITS = {"kind": 64, "title": 200, "dedupe_key": 200, "detail": 2000, "source_ref": 500}
REQUIRED    = ("kind", "title", "dedupe_key")

DUE_SOON_SECONDS = 2 * 3600  # 到期时间在这之内（含已经过了的）算临近，排在最前
DAY_SECONDS      = 24 * 3600  # 每个来源每天的条数上限按最近 24 小时算
# 认领的租约：聊天交给传输之前认领，投递有了结局就报回来（说出或放开）。一次投递连同回执通常十几秒内
# 有结局（OneBot 动作的响应默认最多等 15 秒）；结局一直不来（进程中途退出）时素材两分钟后回到收件箱，
# Pendo 的每日简报也最多晚这么久补发模板。
CLAIM_LEASE_SECONDS = 120
# 说出后的两种结局：有人接话、对方明确推开这件事，既是说过的素材上的标记、也是结局统计里的计数。
# 聊天等说出后 3 小时过完，按这期间别人说的话判，一天内报回来的都算。
VERDICTS             = ("engaged", "declined")
VERDICT_WAIT_SECONDS = 24 * 3600
# 说过的素材记多久：来源插件的定时任务会反复递同一件事，这期间再递来的都算重复。
SPOKEN_KEEP_SECONDS = 30 * 24 * 3600
# 接话比例的中性先验：一组还没说过时按 1/2 算，说得越多越接近实际的比例。
PRIOR_ENGAGED = 1
PRIOR_SPOKEN  = 2
# 读不懂的账本文件（写坏、截断）解码时抛出的错误。
_UNREADABLE = (UnicodeDecodeError, json.JSONDecodeError)


class PayloadError(ValueError):
    """服务载荷不合约定：范围写错，或者素材、结局的某个字段不对；说明里写明是哪一项。"""


def ledger_scope(payload: Mapping[str, Any]) -> str:
    """载荷指向的账本范围；不是 ``u<QQ号>`` 或 ``g<群号>`` 时抛出 ``PayloadError``。"""

    scope = payload.get("scope")
    if not valid_scope(scope):
        raise PayloadError("companion scope must be u<QQ> or g<group>")
    return str(scope)


def _store(directory: Path, scope: str) -> AtomicJsonStore:
    return AtomicJsonStore(directory / f"{scope}.json")


def _read_object(store: AtomicJsonStore) -> dict[str, Any] | None:
    """``store`` 这个文件里存的对象；文件不存在、读不懂（写坏、截断）或者根不是对象（如 ``[]``）时为 None。"""

    try:
        stored = store.read(None, raise_on_error=True)
    except _UNREADABLE:
        return None
    return stored if isinstance(stored, dict) else None


def _load(directory: Path, scope: str) -> dict[str, Any]:
    """一本账文件里存的内容。主文件读得出就是它；主文件和备份都不存在时是一本新账（开关按配置的默认）。

    主文件缺失、读不懂或者根不是对象时，内容按备份恢复（备份也读不出时是空的），开关显式写成关，落盘
    并记一条警告：这时说不清最后设的开关是什么（上一版写入的备份比主文件旧一代），偏向退出，不让旧备份
    或配置的默认把本人关上的账本重新打开。坏的只是这一本，别的账本照常读。读和恢复都在路径锁里，
    ``forget`` 删两个文件的中间不会恢复出一本。
    """

    store = _store(directory, scope)
    with keyed_path_lock(store.path):
        stored = _read_object(store)
        if stored is not None:
            return stored
        if not store.path.exists() and not store.backup_path.exists():
            return {}
        recovered            = _read_object(AtomicJsonStore(store.backup_path)) or {}
        recovered["enabled"] = False
        store.write_with_backup(recovered)
    log.warning(LogEvent("ledger_recovered_off", scope=scope))
    return recovered


def _expired(offer: Mapping[str, Any], now: float) -> bool:
    return offer["expires_at"] is not None and offer["expires_at"] <= now


def read(directory: Path, scope: str, now: float) -> dict[str, Any]:
    """读一本账：``claims`` 里只有租约还没到的，收件箱里是没过期的和在途的素材，超过保留期的说过的记录
    已经去掉；没有这本账时是一本空账。"""

    ledger = _load(directory, scope)
    claims = {
        offer_id: claim
        for offer_id, claim in ledger.get("claims", {}).items()
        if claim["until"] > now
    }
    ledger["claims"] = claims
    ledger["inbox"]  = [
        offer
        for offer in ledger.get("inbox", [])
        if offer["id"] in claims or not _expired(offer, now)
    ]
    ledger["spoken"] = [
        said for said in ledger.get("spoken", []) if said["spoken_at"] > now - SPOKEN_KEEP_SECONDS
    ]
    ledger["outcomes"] = ledger.get("outcomes", {})
    return ledger


def is_on(ledger: Mapping[str, Any], scope: str, cfg: CompanionConfig) -> bool:
    return bool(ledger.get("enabled", scope in cfg.default_on))


def _due_soon(offer: Mapping[str, Any], now: float) -> bool:
    return offer["due_at"] is not None and offer["due_at"] <= now + DUE_SOON_SECONDS


def _weight(ledger: Mapping[str, Any], offer: Mapping[str, Any]) -> float:
    """不临近的素材的排序分：重要度乘以（来源插件, 种类）这一组的接话比例（带中性先验）。

    推开既算说过一次、又算一次推开，所以被明确推开的组比只是没人接的组压得更低。
    """

    group = ledger["outcomes"].get(offer["source"], {}).get(offer["kind"], {})
    heard = group.get("engaged", 0) + PRIOR_ENGAGED
    said  = group.get("spoken", 0) + group.get("declined", 0) + PRIOR_SPOKEN
    return float(offer["importance"] * heard / said)


def ranked(
    ledger: Mapping[str, Any], offers: list[dict[str, Any]], now: float
) -> list[dict[str, Any]]:
    """``offers``（这本账里的素材）排好序：到期时间临近的按到期先后排最前，其余按排序分从高到低；
    同分时先递来的在前。"""

    soon = [offer for offer in offers if _due_soon(offer, now)]
    rest = [offer for offer in offers if not _due_soon(offer, now)]
    return sorted(soon, key=lambda offer: offer["due_at"]) + sorted(
        rest, key=lambda offer: _weight(ledger, offer), reverse=True
    )


def _overflow(
    ledger: Mapping[str, Any], members: list[dict[str, Any]], limit: int, now: float
) -> set[str]:
    """一组素材 ``members`` 多出 ``limit`` 的那几条让位，返回它们的编号：从未认领的素材里排在最后的
    依次取，在途的不让位；没多出时为空。"""

    free   = ranked(ledger, [item for item in members if item["id"] not in ledger["claims"]], now)
    excess = len(members) - limit
    return {item["id"] for item in free[max(0, len(free) - excess) :]}


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _offer_record(payload: Mapping[str, Any], now: float) -> dict[str, Any]:
    """把递来的素材整理成收件箱里的一条；字段不合约定时抛出 ``PayloadError``，写明是哪个字段。

    ``source`` 是 Core 写进载荷的调用方插件名。``importance`` 是 [0, 1] 的数，省略时 0.5；
    ``due_at``（事情发生或截止的时刻）和 ``expires_at``（过了就不再说）是 Unix 秒，可以省略。
    """

    record = {"id": secrets.token_hex(6), "source": str(payload["caller"]), "offered_at": now}
    for field, limit in TEXT_LIMITS.items():
        value = payload.get(field, "")
        if not isinstance(value, str) or len(value.strip()) > limit:
            raise PayloadError(
                f"companion offer {field} must be text of at most {limit} characters"
            )
        if field in REQUIRED and not value.strip():
            raise PayloadError(f"companion offer {field} is required")
        record[field] = value.strip()

    importance = payload.get("importance", 0.5)
    if not _is_number(importance) or not 0 <= importance <= 1:
        raise PayloadError("companion offer importance must be a number in [0, 1]")
    record["importance"] = float(importance)

    for field in ("due_at", "expires_at"):
        moment = payload.get(field)
        if moment is not None and not (_is_number(moment) and moment > 0):
            raise PayloadError(f"companion offer {field} must be Unix seconds or null")
        record[field] = None if moment is None else float(moment)
    return record


def offer(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """收一条素材。

    收下时返回 ``{"accepted": True, "id": 编号}``；没收时 ``accepted`` 为假，``reason`` 是 ``duplicate``
    （同一来源的同一 ``dedupe_key`` 30 天内说过、此刻在途，或者账本开着时还在收件箱里；``id`` 是那一条，
    ``in_flight`` 是它此刻在不在途）、``off``（账本关着）、``expired``（递来时已经过期）、``daily_limit``
    （这个来源最近 24 小时递的、还没说的已经到上限）或 ``inbox_full``（收件箱满了）。

    两种上限是同一条规则：一组素材连同新的这条多出上限时，组里排在最后的未认领素材让位，让位的是新的
    这条就回这个上限的 ``reason``。先看这个来源最近 24 小时递来的，再看整个收件箱。

    重复先于开关和过期判断：说过的、在途的不论开关都回 ``duplicate``，她已经说了或者正在说；收件箱里
    等着的那条关着时不会说，关着时回 ``off``。过期的素材读时已经离开收件箱，来源在过期之后把同一件事再递
    一次，回 ``duplicate`` 就是说过了（或者还在途），回 ``off`` 或 ``expired`` 就是没说。
    """

    scope  = ledger_scope(payload)
    record = _offer_record(payload, now)
    store  = _store(directory, scope)
    with keyed_path_lock(store.path):
        ledger = read(directory, scope, now)
        on     = is_on(ledger, scope, cfg)
        unsaid = [item for item in ledger["inbox"] if on or item["id"] in ledger["claims"]]
        for item in [*unsaid, *ledger["spoken"]]:
            if (item["source"], item["dedupe_key"]) == (record["source"], record["dedupe_key"]):
                in_flight = item["id"] in ledger["claims"]
                return {
                    "accepted" : False,
                    "reason"   : "duplicate",
                    "id"       : item["id"],
                    "in_flight": in_flight,
                }
        if not on:
            return {"accepted": False, "reason": "off"}
        if _expired(record, now):
            return {"accepted": False, "reason": "expired"}

        # 先是这个来源最近 24 小时递来的条数，再是整个收件箱
        inbox  = [*ledger["inbox"], record]
        recent = now - DAY_SECONDS
        same   = [
            item
            for item in inbox
            if item["source"] == record["source"] and item["offered_at"] > recent
        ]
        leaving = _overflow(ledger, same, cfg.max_offers_per_source_per_day, now)
        if record["id"] in leaving:
            return {"accepted": False, "reason": "daily_limit"}
        inbox   = [item for item in inbox if item["id"] not in leaving]
        leaving = _overflow(ledger, inbox, cfg.max_inbox_offers, now)
        if record["id"] in leaving:
            return {"accepted": False, "reason": "inbox_full"}

        ledger["inbox"] = [item for item in inbox if item["id"] not in leaving]
        store.write_with_backup(ledger)
    return {"accepted": True, "id": record["id"]}


def retract(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """来源撤回自己递的、还没认领的一条：``{"scope", "dedupe_key"}``，返回 ``{"retracted": 条数}``。

    只撤调用方（Core 写进 ``caller``）自己递的；在途的正在发，不撤。不论账本开着没有。
    """

    del cfg
    scope = ledger_scope(payload)
    key   = payload.get("dedupe_key")
    if not isinstance(key, str) or not key.strip():
        raise PayloadError("companion retract dedupe_key is required")
    mine  = (str(payload["caller"]), key.strip())
    store = _store(directory, scope)
    with keyed_path_lock(store.path):
        ledger = read(directory, scope, now)
        kept   = [
            item
            for item in ledger["inbox"]
            if (item["source"], item["dedupe_key"]) != mine or item["id"] in ledger["claims"]
        ]
        retracted = len(ledger["inbox"]) - len(kept)
        if retracted:
            ledger["inbox"] = kept
            store.write_with_backup(ledger)
    return {"retracted": retracted}


def material(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """一本账排好序的素材和开关：``{"enabled": 开没开, "offers": [素材, ...]}``；关着时没有素材，
    在途的不给。每条素材原样带着收下时的字段，``id`` 用来认领和回报结局。"""

    scope   = ledger_scope(payload)
    ledger  = read(directory, scope, now)
    on      = is_on(ledger, scope, cfg)
    waiting = [item for item in ledger["inbox"] if item["id"] not in ledger["claims"]]
    return {"enabled": on, "offers": ranked(ledger, waiting, now) if on else []}


def claim(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """聊天把一条消息交给传输之前，认领它要说的素材：``{"scope", "ids": [编号, ...]}``，返回
    ``{"enabled": 开没开, "claimed": [获准的编号, 按请求的顺序], "token": 这次认领的标识}``。

    账本此刻开着时，收件箱里此刻没过期、也没被认领着的那几条获准，在途 ``CLAIM_LEASE_SECONDS``。没获准的
    素材不该跟着这条消息说出去。每次调用一个新的 ``token``，记在这次获准的每一条上；一条也没获准时为空串。
    投递失败报放开时带上它，只放开此刻仍归这次认领的（``report_outcome``）。
    """

    scope = ledger_scope(payload)
    ids   = _offer_ids(payload, "ids")
    store = _store(directory, scope)
    with keyed_path_lock(store.path):
        ledger = read(directory, scope, now)
        if not is_on(ledger, scope, cfg):
            return {"enabled": False, "claimed": [], "token": ""}
        free = {
            item["id"]
            for item in ledger["inbox"]
            if item["id"] not in ledger["claims"] and not _expired(item, now)
        }
        claimed = [offer_id for offer_id in ids if offer_id in free]
        token   = secrets.token_hex(8) if claimed else ""
        if claimed:
            until = now + CLAIM_LEASE_SECONDS
            ledger["claims"].update(
                {offer_id: {"token": token, "until": until} for offer_id in claimed}
            )
            store.write_with_backup(ledger)
    return {"enabled": True, "claimed": claimed, "token": token}


def view(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """一本账给它的主人看的样子：``{"scope", "enabled", "default", "offers", "outcomes"}``。

    ``default`` 为真表示自己没设过开关、按配置的默认；``offers`` 是排好序的收件箱（关着时也列出
    之前收下的，在途的也在内），``outcomes`` 是 ``{来源插件: {种类: {"spoken", "engaged", "declined"}}}``。
    """

    scope  = ledger_scope(payload)
    ledger = read(directory, scope, now)
    return {
        "scope"   : scope,
        "enabled" : is_on(ledger, scope, cfg),
        "default" : "enabled" not in ledger,
        "offers"  : ranked(ledger, ledger["inbox"], now),
        "outcomes": ledger["outcomes"],
    }


def _offer_ids(payload: Mapping[str, Any], field: str) -> list[str]:
    """载荷里 ``field`` 这一项的素材编号，去重、保持原来的顺序；省略时为空。"""

    ids = payload.get(field, [])
    if not isinstance(ids, list) or not all(isinstance(offer_id, str) for offer_id in ids):
        raise PayloadError(f"companion {field} must be a list of offer ids")
    return list(dict.fromkeys(ids))


def _count(ledger: dict[str, Any], item: Mapping[str, Any], outcome: str) -> None:
    """（来源插件, 种类）这一组的 ``outcome``（``spoken``、``engaged`` 或 ``declined``）计数加一，
    没有这一组时新建；组里缺这一项（5.6.0 开发期间写下的组没有 ``declined``）时从 0 加起。"""

    group = (
        ledger["outcomes"]
        .setdefault(item["source"], {})
        .setdefault(item["kind"], {"spoken": 0, "engaged": 0, "declined": 0})
    )
    group[outcome] = group.get(outcome, 0) + 1


def report_outcome(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """记下说了的素材和说了之后的结局，不论账本开着没有：话已经说出去了。

    载荷里四项是素材编号的列表，``token`` 是认领时拿到的标识，都可以省略：

    - ``spoken``：这次说了的。还在收件箱里的（在途的过了期也算）离开收件箱和认领，记进说过的素材，
      所在组的 ``spoken`` 加一。话已经说出去了，不看是谁认领的；
    - ``engaged`` / ``declined``：说出后一天内有人接话 / 对方明确推开这件事。每条说过的素材只记一个结局，
      所在组对应的计数加一；
    - ``released``：投递失败或结果未知。此刻仍归 ``token`` 这次认领的立刻放开，素材回到收件箱（那时已经
      过期的按过期去掉）；租约到了之后别的发送者重新认领下的不动，不带 ``token`` 的放开不了任何一条。

    重复报、报不认识的编号都不计。返回 ``{"enabled", "spoken", "engaged", "declined", "released"}``：
    ``enabled`` 是此刻的开关，其余是这次实际计入的条数。
    """

    scope    = ledger_scope(payload)
    spoken   = _offer_ids(payload, "spoken")
    verdicts = {verdict: _offer_ids(payload, verdict) for verdict in VERDICTS}
    released = _offer_ids(payload, "released")
    token    = payload.get("token")
    if token is not None and not isinstance(token, str):
        raise PayloadError("companion token must be text")
    store = _store(directory, scope)
    with keyed_path_lock(store.path):
        ledger = read(directory, scope, now)

        # 说了的：离开收件箱和认领，记进说过的素材，所在组计一次说过
        said            = [item for item in ledger["inbox"] if item["id"] in spoken]
        ledger["inbox"] = [item for item in ledger["inbox"] if item["id"] not in spoken]
        for item in said:
            ledger["claims"].pop(item["id"], None)
            kept = {key: item[key] for key in ("id", "source", "kind", "dedupe_key")}
            ledger["spoken"].append({**kept, "spoken_at": now, **dict.fromkeys(VERDICTS, False)})
            _count(ledger, item, "spoken")

        # 说了之后的结局：一天内说过、还没有结局的记上，所在组计一次；说过的记录里缺的结局（5.6.0 开发
        # 期间写下的没有 declined）按没有
        counted = dict.fromkeys(VERDICTS, 0)
        waiting = [
            item
            for item in ledger["spoken"]
            if item["spoken_at"] > now - VERDICT_WAIT_SECONDS
            and not any(item.get(name, False) for name in VERDICTS)
        ]
        for item in waiting:
            verdict = next((name for name, ids in verdicts.items() if item["id"] in ids), None)
            if verdict is not None:
                item[verdict] = True
                _count(ledger, item, verdict)
                counted[verdict] += 1

        # 放开的：此刻仍归这次认领的不再在途，回到收件箱
        freed = [
            offer_id
            for offer_id in released
            if offer_id in ledger["claims"] and ledger["claims"][offer_id]["token"] == token
        ]
        for offer_id in freed:
            del ledger["claims"][offer_id]

        if said or freed or any(counted.values()):
            store.write_with_backup(ledger)
    return {
        "enabled" : is_on(ledger, scope, cfg),
        "spoken"  : len(said),
        "released": len(freed),
        **counted,
    }


def enabled_scopes(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """开着的账本：``{"scopes": [范围, ...]}``，按范围排序。

    自己设开的，加上配置里默认开、自己没设关的；主文件缺失或损坏的按 ``_load`` 恢复为关。聊天据此决定
    私聊主动联系谁、哪些群有素材。
    """

    del payload, now
    scopes = {path.stem for path in directory.glob("*.json")} | cfg.default_on
    on     = [
        scope
        for scope in scopes
        if valid_scope(scope) and is_on(_load(directory, scope), scope, cfg)
    ]
    return {"scopes": sorted(on)}


def switch(directory: Path, scope: str, on: bool, now: float) -> None:
    """自己设开关：之后这本账按它，不再看配置的默认。"""

    store = _store(directory, scope)
    with keyed_path_lock(store.path):
        ledger            = read(directory, scope, now)
        ledger["enabled"] = on
        store.write_with_backup(ledger)


def forget(directory: Path, scope: str) -> None:
    """删掉一本账（主文件和备份）；范围不是 ``u<QQ号>`` 或 ``g<群号>`` 时抛出 ``PayloadError``。"""

    store = _store(directory, ledger_scope({"scope": scope}))
    with keyed_path_lock(store.path):
        store.path.unlink(missing_ok=True)
        store.backup_path.unlink(missing_ok=True)
