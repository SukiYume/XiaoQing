"""账本：每个范围（``u<QQ号>`` / ``g<群号>``）一个 JSON 文件，人和群的账本走同一段代码。

一本账有四样：

1. ``enabled``：开关。自己设过才有这一项，没有时按配置的 ``default_on``；
2. ``inbox``：各插件递来、还没说的素材，有条数上限。过期的读时移进 ``expired``，在那里再留一天，
   只用来认过期前取走起草、过期后才报说出的编号；
3. ``spoken``：说过的素材，每条记编号、来源插件、种类、``dedupe_key``、说出的时刻和有没有算过
   有人接（``engaged``），留 30 天。同一来源再递同一 ``dedupe_key`` 时据它认出说过，有人接话的
   回报也据它找到这一条；
4. ``outcomes``：按 ``outcomes[来源插件][种类]`` 分组的结局统计：说了几次（``spoken``）、有人接了
   几次（``engaged``）。

种类（``kind``）是递的插件自己起的名字，这里只当分组键，不认识任何一种。排序只有一条规则：
到期时间临近的排最前，其余按重要度乘以这一组的接话比例。文件用 Core 的原子存储写入，``.bak``
与主文件同一代：主文件坏了时恢复出的是最后一次写入的样子，开关也是最后设的；一本账的读、改、写
在同一把路径锁里完成。时间都是 Unix 秒。
"""

from __future__ import annotations

import math
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.atomic_store import AtomicJsonStore, keyed_path_lock

from .config import CompanionConfig, valid_scope

# 素材各文字字段的字数上限；前三项不能为空。
TEXT_LIMITS = {"kind": 64, "title": 200, "dedupe_key": 200, "detail": 2000, "source_ref": 500}
REQUIRED    = ("kind", "title", "dedupe_key")

DUE_SOON_SECONDS = 2 * 3600  # 到期时间在这之内（含已经过了的）算临近，排在最前
DAY_SECONDS      = 24 * 3600  # 每个来源每天的条数上限按最近 24 小时算
# 结局回报等多久，一天内报回来的都算：说出后有人接话（聊天侧按发出后 3 小时内有没有人接话判），
# 以及过期前取走起草、过期后才报的说出。
VERDICT_WAIT_SECONDS = 24 * 3600
# 说过的素材记多久：来源插件的定时任务会反复递同一件事，这期间再递来的都算重复。
SPOKEN_KEEP_SECONDS = 30 * 24 * 3600
# 接话比例的中性先验：一组还没说过时按 1/2 算，说得越多越接近实际的比例。
PRIOR_ENGAGED = 1
PRIOR_SPOKEN  = 2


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


def _expired(offer: Mapping[str, Any], now: float) -> bool:
    return offer["expires_at"] is not None and offer["expires_at"] <= now


def read(directory: Path, scope: str, now: float) -> dict[str, Any]:
    """读一本账：收件箱里只有没过期的素材，超过保留期的说过的记录已经去掉；没有这本账时是一本空账。

    过期不到 ``VERDICT_WAIT_SECONDS`` 的素材在 ``expired`` 里，只有 ``report_outcome`` 用它。
    """

    ledger: dict[str, Any] = _store(directory, scope).read({})
    held                   = [*ledger.get("inbox", []), *ledger.get("expired", [])]
    ledger["inbox"]        = [offer for offer in held if not _expired(offer, now)]
    ledger["expired"]      = [
        offer
        for offer in held
        if _expired(offer, now) and offer["expires_at"] > now - VERDICT_WAIT_SECONDS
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
    """不临近的素材的排序分：重要度乘以（来源插件, 种类）这一组的接话比例（带中性先验）。"""

    group = ledger["outcomes"].get(offer["source"], {}).get(offer["kind"], {})
    ratio = (group.get("engaged", 0) + PRIOR_ENGAGED) / (group.get("spoken", 0) + PRIOR_SPOKEN)
    return float(offer["importance"] * ratio)


def ranked(ledger: Mapping[str, Any], now: float) -> list[dict[str, Any]]:
    """收件箱排好序：到期时间临近的按到期先后排最前，其余按排序分从高到低；同分时先递来的在前。"""

    soon = [offer for offer in ledger["inbox"] if _due_soon(offer, now)]
    rest = [offer for offer in ledger["inbox"] if not _due_soon(offer, now)]
    return sorted(soon, key=lambda offer: offer["due_at"]) + sorted(
        rest, key=lambda offer: _weight(ledger, offer), reverse=True
    )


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

    收下时返回 ``{"accepted": True, "id": 编号}``；没收时 ``accepted`` 为假，``reason`` 是 ``off``
    （账本关着）、``duplicate``（同一来源的同一 ``dedupe_key`` 还在收件箱里或者 30 天内说过，``id``
    是那一条）、``expired``（递来时已经过期）、``daily_limit``（这个来源最近 24 小时递的、还没说的
    已经到上限）或 ``inbox_full``（收件箱满了，这一条排在最后）。收件箱满了而新的一条不排在最后时，
    最后的那条让位。

    重复先于过期判断：过期的素材读时已经离开收件箱，来源在过期之后把同一件事再递一次，回
    ``duplicate`` 就是说过了，回 ``expired`` 就是没说。
    """

    scope  = ledger_scope(payload)
    record = _offer_record(payload, now)
    store  = _store(directory, scope)
    with keyed_path_lock(store.path):
        ledger = read(directory, scope, now)
        if not is_on(ledger, scope, cfg):
            return {"accepted": False, "reason": "off"}
        for item in [*ledger["inbox"], *ledger["spoken"]]:
            if (item["source"], item["dedupe_key"]) == (record["source"], record["dedupe_key"]):
                return {"accepted": False, "reason": "duplicate", "id": item["id"]}
        if _expired(record, now):
            return {"accepted": False, "reason": "expired"}
        same   = [item for item in ledger["inbox"] if item["source"] == record["source"]]
        recent = sum(1 for item in same if item["offered_at"] > now - DAY_SECONDS)
        if recent >= cfg.max_offers_per_source_per_day:
            return {"accepted": False, "reason": "daily_limit"}

        ledger["inbox"].append(record)
        kept            = {item["id"] for item in ranked(ledger, now)[: cfg.max_inbox_offers]}
        ledger["inbox"] = [item for item in ledger["inbox"] if item["id"] in kept]
        if record["id"] not in kept:
            return {"accepted": False, "reason": "inbox_full"}
        store.write_with_backup(ledger)
    return {"accepted": True, "id": record["id"]}


def material(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """一本账排好序的素材和开关：``{"enabled": 开没开, "offers": [素材, ...]}``；关着时没有素材。

    每条素材原样带着收下时的字段，``id`` 用来回报结局。
    """

    scope  = ledger_scope(payload)
    ledger = read(directory, scope, now)
    on     = is_on(ledger, scope, cfg)
    return {"enabled": on, "offers": ranked(ledger, now) if on else []}


def view(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """一本账给它的主人看的样子：``{"scope", "enabled", "default", "offers", "outcomes"}``。

    ``default`` 为真表示自己没设过开关、按配置的默认；``offers`` 是排好序的收件箱（关着时也列出
    之前收下的），``outcomes`` 是 ``{来源插件: {种类: {"spoken", "engaged"}}}``。
    """

    scope  = ledger_scope(payload)
    ledger = read(directory, scope, now)
    return {
        "scope"   : scope,
        "enabled" : is_on(ledger, scope, cfg),
        "default" : "enabled" not in ledger,
        "offers"  : ranked(ledger, now),
        "outcomes": ledger["outcomes"],
    }


def _offer_ids(payload: Mapping[str, Any], field: str) -> set[str]:
    ids = payload.get(field, [])
    if not isinstance(ids, list) or not all(isinstance(offer_id, str) for offer_id in ids):
        raise PayloadError(f"companion report {field} must be a list of offer ids")
    return set(ids)


def _count(ledger: dict[str, Any], item: Mapping[str, Any], outcome: str) -> None:
    """（来源插件, 种类）这一组的 ``outcome``（``spoken`` 或 ``engaged``）计数加一，没有这一组时新建。"""

    group = (
        ledger["outcomes"]
        .setdefault(item["source"], {})
        .setdefault(item["kind"], {"spoken": 0, "engaged": 0})
    )
    group[outcome] += 1


def report_outcome(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """记下结局：``spoken`` 是这次说了的素材编号，``engaged`` 是说了之后有人接话的素材编号。

    说了的离开收件箱、记进说过的素材，所在组的 ``spoken`` 加一；过期不到一天的也认，聊天在过期前
    取走起草、过期后才确认发出的照样记上。说出后一天内报来有人接话时 ``engaged`` 加一。重复报、
    报不认识的编号都不计。账本关着时不统计。返回 ``{"enabled", "spoken", "engaged"}``，后两项是
    这次实际计入的条数。
    """

    scope   = ledger_scope(payload)
    spoken  = _offer_ids(payload, "spoken")
    engaged = _offer_ids(payload, "engaged")
    store   = _store(directory, scope)
    with keyed_path_lock(store.path):
        ledger = read(directory, scope, now)
        if not is_on(ledger, scope, cfg):
            return {"enabled": False, "spoken": 0, "engaged": 0}

        # 说了的（在收件箱里，或过期不到一天）：从原处移走，记进说过的素材，所在组计一次说过
        said = [item for item in [*ledger["inbox"], *ledger["expired"]] if item["id"] in spoken]
        for held in ("inbox", "expired"):
            ledger[held] = [item for item in ledger[held] if item["id"] not in spoken]
        for item in said:
            kept = {key: item[key] for key in ("id", "source", "kind", "dedupe_key")}
            ledger["spoken"].append({**kept, "spoken_at": now, "engaged": False})
            _count(ledger, item, "spoken")

        # 有人接话的：一天内说过、还没算过的，标上算过，所在组计一次有人接
        heard = [
            item
            for item in ledger["spoken"]
            if item["id"] in engaged
            and not item["engaged"]
            and item["spoken_at"] > now - VERDICT_WAIT_SECONDS
        ]
        for item in heard:
            item["engaged"] = True
            _count(ledger, item, "engaged")

        if said or heard:
            store.write_with_backup(ledger)
    return {"enabled": True, "spoken": len(said), "engaged": len(heard)}


def enabled_scopes(
    directory: Path,
    cfg: CompanionConfig,
    payload: Mapping[str, Any],
    now: float,
) -> dict[str, Any]:
    """开着的账本：``{"scopes": [范围, ...]}``，按范围排序。

    自己设开的，加上配置里默认开、自己没设关的；聊天据此决定私聊主动联系谁、哪些群有素材。
    """

    del payload, now
    scopes = {path.stem for path in directory.glob("*.json")} | cfg.default_on
    on     = [
        scope
        for scope in scopes
        if valid_scope(scope) and is_on(_store(directory, scope).read({}), scope, cfg)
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
