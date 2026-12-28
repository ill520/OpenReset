"""Check verified human maintenance dates, using UTC calendar days."""

import argparse
import calendar
from datetime import date, datetime, timezone


def assess(first, last, today, months=6, days=90):
    if months < 1 or days < 1:
        raise ValueError("维护月数和活跃天数都需要填写正整数")
    if not first <= last <= today:
        raise ValueError("请核对日期，首次维护不能晚于末次，末次不能晚于今天")
    elapsed = (last.year - first.year) * 12 + last.month - first.month
    anniversary_day = min(first.day, calendar.monthrange(last.year, last.month)[1])
    if elapsed - int(last.day < anniversary_day) < months:
        return "维护跨度不足"
    if (today - last).days > days:
        return "近期无有效人工维护"
    return "符合日期条件"


def parse_date(value):
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value:
            raise ValueError
        return parsed
    except ValueError:
        raise argparse.ArgumentTypeError("请填写有效日期，例如 2026-06-01") from None


def positive(value):
    if not value.isdecimal() or len(value) > 9 or int(value) < 1:
        raise argparse.ArgumentTypeError("请填写正整数，例如 6")
    return int(value)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("first", type=parse_date, help="最早有效人工维护日期")
    parser.add_argument("last", type=parse_date, help="最近有效人工维护日期")
    parser.add_argument("--months", type=positive, default=6)
    parser.add_argument("--days", type=positive, default=90)
    args = parser.parse_args()
    try:
        result = assess(args.first, args.last, datetime.now(timezone.utc).date(),
                        args.months, args.days)
    except ValueError as error:
        parser.error(str(error))
    print(result)
    raise SystemExit(0 if result == "符合日期条件" else 1)
