"""按会话保管待讲素材、在途认领和已送达记录。写入与恢复使用同一把路径锁。"""

from __future__ import annotations

import json
import logging
import math
import secrets
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from core.sdk.interfaces import OwnerMigration
from core.shared.atomic_store import AtomicJsonStore, keyed_path_lock
from core.shared.log import LogEvent

from .config import CompanionConfig, valid_scope

log = logging.getLogger(__name__)

# 素材各文字字段的字数上限；前三项不能为空。
TEXT_LIMITS = {"kind": 64, "title": 200, "dedupe_key": 200, "detail": 2000, "source_ref": 500}
REQUIRED = ("kind", "title", "dedupe_key")
DEFAULT_IMPORTANCE = 0.5  # 素材没写 importance 时的重要度
# 主题标签：至多几个、每个至多几个字；收下时去掉首尾空白、转成小写、去重。
MAX_TAGS  = 5
TAG_CHARS = 24
# 附带图片（``media``）两项的字数上限：本地图片路径不能为空，说明可以省略。
MEDIA_LIMITS = {"path": 500, "caption": 200}

DUE_SOON_SECONDS = 2 * 3600  # 到期时间在这之内（含已经过了的）算临近，排在最前
DAY_SECONDS      = 24 * 3600  # 每个来源每天的条数上限按最近 24 小时算
# 认领的租约：聊天交给传输之前认领，投递有了结局就报回来（说出或放开）。一次投递连同回执通常十几秒内
# 有结局；结局一直不来（进程中途退出或服务暂不可用）时素材两分钟后回到收件箱。
CLAIM_LEASE_SECONDS = 120
# 说出后的两种结局：有人接话、对方明确推开这件事。聊天等说出后 3 小时过完，按这期间别人说的话判，
# 一天内报回来的都算。
VERDICTS             = ("engaged", "declined")
VERDICT_WAIT_SECONDS = 24 * 3600
# 说过的素材记多久：来源插件的定时任务会反复递同一件事，这期间再递来的都算重复；排序权重也按此窗口滑动。
SPOKEN_KEEP_SECONDS = 30 * 24 * 3600
# 接话比例的中性先验：一组还没说过时按 1/2 算，说得越多越接近实际的比例。
PRIOR_ENGAGED = 1
PRIOR_SPOKEN  = 2
# 读不懂的账本文件（写坏、截断）解码时抛出的错误。
_UNREADABLE = (UnicodeDecodeError, json.JSONDecodeError)


class PayloadError(ValueError):
    """服务载荷不合约定：范围写错，或者素材、结局的某个字段不对；说明里写明是哪一项。"""


def ledger_scope(payload: Mapping[str, Any]) -> str:
    """载荷指向的账本范围；不是 ``私聊范围`` 或 ``群聊范围`` 时抛出 ``PayloadError``。"""

    scope = payload.get("scope")
    if not valid_scope(scope):
        raise PayloadError("companion scope must be private or group")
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
    并记一条警告：偏向退出，不让旧备份或配置的默认把本人关上的账本重新打开。坏的只是这一本，别的账本
    照常读。读和恢复都在路径锁里，``forget`` 删两个文件的中间不会恢复出一本。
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


def _tally(groups: dict[str, dict[str, int]], key: str, item: Mapping[str, Any]) -> None:
    """把说过的一条 ``item`` 计进 ``groups[key]``：说了一次，有结局的再计一次那个结局。"""

    group = groups.setdefault(key, {"spoken": 0, "engaged": 0, "declined": 0})
    group["spoken"] += 1
    for verdict in VERDICTS:
        if item.get(verdict):
            group[verdict] += 1


def summarize_outcomes(spoken: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, int]]]:
    """按 ``(来源插件, 种类)`` 从近 30 天说过的素材聚合结局统计，随时间窗口自然衰减。"""

    outcomes: dict[str, dict[str, dict[str, int]]] = {}
    for item in spoken:
        _tally(outcomes.setdefault(str(item["source"]), {}), str(item["kind"]), item)
    return outcomes


def summarize_tag_outcomes(spoken: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """按标签从近 30 天说过的素材聚合结局统计：一条带几个标签就计进几组，没有标签的不计。"""

    tag_outcomes: dict[str, dict[str, int]] = {}
    for item in spoken:
        for tag in item.get("tags") or ():
            _tally(tag_outcomes, str(tag), item)
    return tag_outcomes


def read(directory: Path, scope: str, now: float) -> dict[str, Any]:
    """读一本账：``claims`` 里只有租约还没到的，收件箱里是没过期的和在途的素材，超过保留期的说过的记录
    已经去掉，``outcomes`` 和 ``tag_outcomes`` 由保留期内的 ``spoken`` 实时聚合；没有这本账时是一本空账。"""

    ledger = _load(directory, scope)
    claims = {
        offer_id: claim
        for offer_id, claim in ledger.get("claims", {}).items()
        if isinstance(claim, Mapping) and claim.get("until") is not None and claim["until"] > now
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
    ledger["outcomes"]     = summarize_outcomes(ledger["spoken"])
    ledger["tag_outcomes"] = summarize_tag_outcomes(ledger["spoken"])
    return ledger


def _save(store: AtomicJsonStore, ledger: Mapping[str, Any]) -> None:
    """只落盘持久化字段（不把派生统计 ``outcomes`` 和 ``tag_outcomes`` 写回磁盘）。"""

    persisted: dict[str, Any] = {
        "inbox" : ledger["inbox"],
        "claims": ledger["claims"],
        "spoken": ledger["spoken"],
    }
    if "enabled" in ledger:
        persisted["enabled"] = ledger["enabled"]
    store.write_with_backup(persisted)


def is_on(ledger: Mapping[str, Any], scope: str, cfg: CompanionConfig) -> bool:
    return bool(ledger.get("enabled", scope in cfg.default_on))


def _rate(group: Mapping[str, int]) -> float:
    """一组结局统计的接话比例（带中性先验）：``(有人接 + 1) / (说过 + 推开 + 2)``，没说过时是 1/2。

    推开既算说过一次、又算一次推开，所以被明确推开的组比只是没人接的组压得更低。
    """

    heard = group.get("engaged", 0) + PRIOR_ENGAGED
    said  = group.get("spoken", 0) + group.get("declined", 0) + PRIOR_SPOKEN
    return heard / said


def _weight(ledger: Mapping[str, Any], offer: Mapping[str, Any]) -> float:
    """不临近的素材的排序分：重要度 × （来源插件, 种类）这一组近 30 天的接话比例 × 标签因子。

    标签因子是素材的标签里近 30 天说过的那些各自接话比例的均值乘以 2：中性比例 1/2 对应 1。没有近 30 天的标签记录时取 1。
    """

    group      = ledger["outcomes"].get(offer["source"], {}).get(offer["kind"], {})
    tag_groups = ledger["tag_outcomes"]
    seen       = [tag_groups[tag] for tag in offer.get("tags") or () if tag in tag_groups]
    tag_factor = 2 * sum(map(_rate, seen)) / len(seen) if seen else 1.0
    return float(offer["importance"] * _rate(group) * tag_factor)


def ranked(
    ledger: Mapping[str, Any], offers: list[dict[str, Any]], now: float
) -> list[dict[str, Any]]:
    """``offers``（这本账里的素材）排好序：到期时间临近的按到期先后排最前，其余按排序分从高到低；
    同分时先递来的在前。"""

    def priority(offer: Mapping[str, Any]) -> tuple[int, float]:
        due = offer["due_at"]
        if due is not None and due <= now + DUE_SOON_SECONDS:
            return 0, due
        return 1, -_weight(ledger, offer)

    return sorted(offers, key=priority)


def _overflow(
    ledger: Mapping[str, Any], members: list[dict[str, Any]], limit: int, now: float
) -> set[str]:
    """一组素材 ``members`` 多出 ``limit`` 的那几条让位，返回它们的编号：从未认领的素材里排在最后的
    依次取，在途的不让位；没多出时为空。"""

    excess = len(members) - limit
    if excess <= 0:
        return set()
    free = ranked(ledger, [item for item in members if item["id"] not in ledger["claims"]], now)
    return {item["id"] for item in free[max(0, len(free) - excess) :]}


def _is_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def _text(fields: Mapping[str, Any], field: str, limit: int, required: bool, label: str) -> str:
    """``fields[field]`` 去掉首尾空白的文字，省略时为空串；不是文字、超过 ``limit`` 字或必填却为空时抛出
    ``PayloadError``，说明里用 ``label`` 指明是哪一项。"""

    value = fields.get(field, "")
    if not isinstance(value, str) or len(value.strip()) > limit:
        raise PayloadError(f"companion offer {label} must be text of at most {limit} characters")
    if required and not value.strip():
        raise PayloadError(f"companion offer {label} is required")
    return value.strip()


def _offer_record(payload: Mapping[str, Any], now: float) -> dict[str, Any]:
    """把递来的素材整理成收件箱里的一条；字段不合约定时抛出 ``PayloadError``，写明是哪个字段。

    ``source`` 是 Core 写进载荷的调用方插件名。``importance`` 是 [0, 1] 的数，省略时
    ``DEFAULT_IMPORTANCE``；``due_at``（事情发生或截止的时刻）和 ``expires_at``（过了就不再说）是 Unix 秒，
    可以省略。``tags`` 是主题标签的列表，省略时为空；``media`` 是 ``{"path": 本地图片路径, "caption": 说明}``，
    省略时为 None。
    """

    record = {"id": secrets.token_hex(6), "source": str(payload["caller"]), "offered_at": now}
    for field, limit in TEXT_LIMITS.items():
        record[field] = _text(payload, field, limit, field in REQUIRED, field)

    tags = payload.get("tags", [])
    if not isinstance(tags, list) or not all(
        isinstance(tag, str) and 0 < len(tag.strip()) <= TAG_CHARS for tag in tags
    ):
        raise PayloadError(
            f"companion offer tags must be a list of nonempty text of at most {TAG_CHARS} characters"
        )
    cleaned = list(dict.fromkeys(tag.strip().lower() for tag in tags))
    if len(cleaned) > MAX_TAGS:
        raise PayloadError(f"companion offer tags must have at most {MAX_TAGS} entries")
    record["tags"] = cleaned

    media = payload.get("media")
    if media is None:
        record["media"] = None
    elif isinstance(media, Mapping):
        record["media"] = {
            field: _text(media, field, limit, field == "path", f"media {field}")
            for field, limit in MEDIA_LIMITS.items()
        }
    else:
        raise PayloadError("companion offer media must be an object or null")

    importance = payload.get("importance", DEFAULT_IMPORTANCE)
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
    directory: Path, cfg: CompanionConfig, payload: Mapping[str, Any], now: float
) -> dict[str, Any]:
    """收一条素材。

    收下时返回 ``{"accepted": True, "id": 编号}``；没收时 ``accepted`` 为假，``reason`` 是 ``duplicate``
    （同一来源的同一 ``dedupe_key`` 30 天内说过、此刻在途，或者账本开着时还在收件箱里；``id`` 是那一条，
    ``in_flight`` 是它此刻在不在途）、``off``（账本关着）、``expired``（递来时已经过期）、``daily_limit``
    （这个来源最近 24 小时递的条数已到上限）或 ``inbox_full``（收件箱满了）。

    重复先于开关和过期判断：说过的、在途的不论开关都回 ``duplicate``，关着时不写盘。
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
                return {
                    "accepted" : False,
                    "reason"   : "duplicate",
                    "id"       : item["id"],
                    "in_flight": item["id"] in ledger["claims"],
                }
        if not on:
            return {"accepted": False, "reason": "off"}
        if _expired(record, now):
            return {"accepted": False, "reason": "expired"}

        # 先看这个来源最近 24 小时递来的总条数（含已说出的），再看整个收件箱上限
        inbox  = [*ledger["inbox"], record]
        recent = now - DAY_SECONDS
        same   = [
            item
            for item in inbox
            if item["source"] == record["source"] and item["offered_at"] > recent
        ]
        spoken_recent = sum(
            1
            for item in ledger["spoken"]
            if item["source"] == record["source"]
            and float(item.get("offered_at", item["spoken_at"])) > recent
        )
        remaining_daily = max(0, cfg.max_offers_per_source_per_day - spoken_recent)
        leaving         = _overflow(ledger, same, remaining_daily, now)
        if record["id"] in leaving:
            return {"accepted": False, "reason": "daily_limit"}
        inbox   = [item for item in inbox if item["id"] not in leaving]
        leaving = _overflow(ledger, inbox, cfg.max_inbox_offers, now)
        if record["id"] in leaving:
            return {"accepted": False, "reason": "inbox_full"}

        ledger["inbox"] = [item for item in inbox if item["id"] not in leaving]
        _save(store, ledger)
    return {"accepted": True, "id": record["id"]}


def retract(
    directory: Path, cfg: CompanionConfig, payload: Mapping[str, Any], now: float
) -> dict[str, Any]:
    """按范围、来源和去重键撤回尚未认领的素材，返回撤掉的条数。"""

    del cfg
    scope = ledger_scope(payload)
    key   = payload.get("dedupe_key")
    if not isinstance(key, str) or not key.strip():
        raise PayloadError("companion retract dedupe_key is required")
    mine  = (str(payload["caller"]), key.strip())
    store = _store(directory, scope)
    with keyed_path_lock(store.path):
        ledger    = read(directory, scope, now)
        kept      = []
        retracted = 0
        for item in ledger["inbox"]:
            if (item["source"], item["dedupe_key"]) == mine and item["id"] not in ledger["claims"]:
                retracted += 1
            else:
                kept.append(item)
        if retracted:
            ledger["inbox"] = kept
            _save(store, ledger)
    return {"retracted": retracted}


def material(
    directory: Path, cfg: CompanionConfig, payload: Mapping[str, Any], now: float
) -> dict[str, Any]:
    """一本账排好序的素材和开关：``{"enabled": 开没开, "offers": [素材, ...]}``；关着时没有素材，
    在途的不给。每条素材原样带着收下时的字段，``id`` 用来认领和回报结局。"""

    scope   = ledger_scope(payload)
    ledger  = read(directory, scope, now)
    on      = is_on(ledger, scope, cfg)
    waiting = [item for item in ledger["inbox"] if item["id"] not in ledger["claims"]]
    return {"enabled": on, "offers": ranked(ledger, waiting, now) if on else []}


def claim(
    directory: Path, cfg: CompanionConfig, payload: Mapping[str, Any], now: float
) -> dict[str, Any]:
    """聊天把一条消息交给传输之前，认领它要说的素材：``{"scope", "ids": [编号, ...]}``，返回
    ``{"enabled": 开没开, "claimed": [获准的编号, 按请求的顺序], "token": 这次认领的标识}``。

    账本开启且素材可用时登记认领，统一使用 ``CLAIM_LEASE_SECONDS`` 短租约。
    投递失败报放开时带上 ``token``，只放开此刻仍归这次认领的（``report_outcome``）。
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
        claimed         = [offer_id for offer_id in ids if offer_id in free]
        requested_token = payload.get("token")
        if requested_token is not None and not (
            isinstance(requested_token, str) and requested_token
        ):
            raise PayloadError("companion claim token must be nonempty text")
        token = (requested_token or secrets.token_hex(8)) if claimed else ""
        if claimed:
            until = now + CLAIM_LEASE_SECONDS
            for offer_id in claimed:
                ledger["claims"][offer_id] = {"token": token, "until": until}
            _save(store, ledger)
    return {"enabled": True, "claimed": claimed, "token": token}


def view(
    directory: Path, cfg: CompanionConfig, payload: Mapping[str, Any], now: float
) -> dict[str, Any]:
    """一本账给它的主人看的样子：``{"scope", "enabled", "default", "offers", "outcomes", "tag_outcomes"}``。

    ``default`` 为真表示自己没设过开关、按配置的默认；``offers`` 是排好序的收件箱（关着时也列出
    之前收下的，在途的也在内），``outcomes`` 是近 30 天的 ``{来源插件: {种类: {"spoken", "engaged", "declined"}}}``，
    ``tag_outcomes`` 是近 30 天的 ``{标签: {"spoken", "engaged", "declined"}}``。
    """

    scope  = ledger_scope(payload)
    ledger = read(directory, scope, now)
    return {
        "scope"       : scope,
        "enabled"     : is_on(ledger, scope, cfg),
        "default"     : "enabled" not in ledger,
        "offers"      : ranked(ledger, ledger["inbox"], now),
        "outcomes"    : ledger["outcomes"],
        "tag_outcomes": ledger["tag_outcomes"],
    }


def _offer_ids(payload: Mapping[str, Any], field: str) -> list[str]:
    """载荷里 ``field`` 这一项的素材编号，去重、保持原来的顺序；省略时为空。"""

    ids = payload.get(field, [])
    if not isinstance(ids, list) or not all(isinstance(offer_id, str) for offer_id in ids):
        raise PayloadError(f"companion {field} must be a list of offer ids")
    return list(dict.fromkeys(ids))


def report_outcome(
    directory: Path, cfg: CompanionConfig, payload: Mapping[str, Any], now: float
) -> dict[str, Any]:
    """记下说了的素材和说了之后的结局，不论账本开着没有：话已经说出去了。

    载荷里四项是素材编号的列表，``token`` 是认领时拿到的标识，都可以省略：

    - ``spoken``：这次说了的。还在收件箱里的（在途的过了期也算）离开收件箱和认领，记进说过的素材；
    - ``engaged`` / ``declined``：说出后一天内有人接话 / 对方明确推开这件事。每条说过的素材只记一个结局；
    - ``released``：投递失败。此刻仍归 ``token`` 这次认领的立刻放开，素材回到收件箱（过期的在读时去掉）；
      不带 ``token`` 或已归别的发送者的不动。

    重复报、报不认识的编号都不计。返回 ``{"enabled", "spoken", "engaged", "declined", "released"}``。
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

        # 说了的：离开收件箱和认领，记进说过的素材
        said            = [item for item in ledger["inbox"] if item["id"] in spoken]
        ledger["inbox"] = [item for item in ledger["inbox"] if item["id"] not in spoken]
        for item in said:
            ledger["claims"].pop(item["id"], None)
            kept = {key: item[key] for key in ("id", "source", "kind", "dedupe_key", "offered_at")}
            ledger["spoken"].append(
                {
                    **kept,
                    "tags"     : item.get("tags", []),
                    "spoken_at": now,
                    **dict.fromkeys(VERDICTS, False),
                }
            )

        # 按素材记录结局，同一条只计一次
        counted = dict.fromkeys(VERDICTS, 0)
        waiting = [
            item
            for item in ledger["spoken"]
            if item["spoken_at"] > now - VERDICT_WAIT_SECONDS
            and not any(item.get(name) for name in VERDICTS)
        ]
        for item in waiting:
            verdict = next((name for name, ids in verdicts.items() if item["id"] in ids), None)
            if verdict is not None:
                item[verdict] = True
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
            _save(store, ledger)
    return {
        "enabled" : is_on(ledger, scope, cfg),
        "spoken"  : len(said),
        "released": len(freed),
        **counted,
    }


def enabled_scopes(
    directory: Path, cfg: CompanionConfig, payload: Mapping[str, Any], now: float
) -> dict[str, Any]:
    """开着的账本：``{"scopes": [范围, ...]}``，按范围排序。

    自己设开的，加上配置里默认开、自己没设关的；主文件缺失或损坏的按 ``_load`` 恢复为关。
    """

    del payload, now
    scopes = {path.stem for path in directory.glob("*.json")} | cfg.default_on
    on     = []
    for scope in sorted(filter(valid_scope, scopes)):
        try:
            if is_on(_load(directory, scope), scope, cfg):
                on.append(scope)
        except (OSError, ValueError) as exc:
            log.warning(LogEvent("ledger.scope_unavailable", scope=scope, error=exc))
    return {"scopes": on}


def switch(directory: Path, scope: str, on: bool, now: float) -> None:
    """自己设开关：之后这本账按它，不再看配置的默认。"""

    store = _store(directory, scope)
    with keyed_path_lock(store.path):
        ledger            = read(directory, scope, now)
        ledger["enabled"] = on
        _save(store, ledger)


def forget(directory: Path, scope: str) -> None:
    """删掉一本账（主文件和备份）；范围不是 ``私聊范围`` 或 ``群聊范围`` 时抛出 ``PayloadError``。"""

    store = _store(directory, ledger_scope({"scope": scope}))
    with keyed_path_lock(store.path):
        store.path.unlink(missing_ok=True)
        store.backup_path.unlink(missing_ok=True)


def migrate_owner(directory: Path, migration: OwnerMigration) -> int:
    source = _store(directory, migration.source_scope)
    target = _store(directory, migration.target_scope)
    for store in (source, target):
        migration.locks.enter_context(keyed_path_lock(store.path))
    if not source.path.exists() and not source.backup_path.exists():
        return 0
    old   = _load(directory, migration.source_scope)
    count = len(old.get("inbox", [])) + len(old.get("spoken", [])) + int("enabled" in old)
    if migration.merge:
        main = _load(directory, migration.target_scope)
        for key in ("inbox", "spoken"):
            main[key] = list(
                {row["id"]: row for row in [*old.get(key, []), *main.get(key, [])]}.values()
            )
        main["claims"] = {**old.get("claims", {}), **main.get("claims", {})}
        if "enabled" in old:
            main.setdefault("enabled", old["enabled"])
        migration.json(target.path, main, backup=True)
        migration.stage(source.path, None)
        migration.stage(source.backup_path, None)
    return count
