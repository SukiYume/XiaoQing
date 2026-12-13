"""青宠的业务时间、输入检查、展示和规则常量。"""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo


def utc_now() -> datetime:
    """返回不受主机时区影响的无时区 UTC 时间，数据库的时间列都存这种形式。"""
    return datetime.now(UTC).replace(tzinfo=None)


def _business_time(value: datetime | None = None) -> datetime:
    """把时间换算成上海时区；无时区的值（数据库里存的 UTC）按 UTC 解释。"""
    current = value or utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(ZoneInfo("Asia/Shanghai"))


def business_date(value: datetime | None = None) -> str:
    """返回上海业务日期；无时区的值按 UTC 解释。"""
    return _business_time(value).date().isoformat()


def local_time_text(value: datetime | str) -> str:
    """把数据库里的 UTC 时间写成上海时间，给群友看。"""
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    return _business_time(moment).strftime("%Y-%m-%d %H:%M")


def business_week() -> str:
    """返回定时任务使用的 ISO 周键。"""
    return _business_time().strftime("%G-W%V")
