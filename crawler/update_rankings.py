"""Catch up missing monthly rankings, refresh the previous month, then aggregate."""
import argparse
import logging
import time

from aggregator import main as aggregate
from crawl_fanza import crawl_month, parse_month
from storage import read_month_payload, sync_seed_data, update_lock

log = logging.getLogger("update")


def months_between(start, end):
    year, month, _ = parse_month(start)
    _, _, end = parse_month(end)
    while f"{year:04d}-{month:02d}" <= end:
        yield f"{year:04d}-{month:02d}"
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def update(month=None, start_month="2026-01", skip_covers=False, attempts=3):
    _, _, latest = parse_month(None)
    if month:
        _, _, month = parse_month(month)
        if month > latest:
            raise ValueError("自动更新仅支持已结束的月份")
    _, _, start_month = parse_month(start_month)
    if start_month > latest:
        raise ValueError("起始月份不能晚于上个月")
    targets = [month] if month else list(months_between(start_month, latest))
    failed = []
    with update_lock():
        sync_seed_data()
        # Newest first: a historical gap must not delay the newest ranking.
        for target in reversed(targets):
            cached = read_month_payload(target, repair=True)
            if not month and target != latest and cached and cached.get("complete_month"):
                continue
            for attempt in range(1, attempts + 1):
                try:
                    crawl_month(target, skip_covers=skip_covers)
                    break
                except Exception as error:
                    log.error("%s attempt %s/%s: %s", target, attempt, attempts, error)
                    if attempt == attempts:
                        failed.append(target)
                    else:
                        time.sleep(5 * attempt)
        # Preserve successful months even when another month failed.
        aggregate()
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", help="只重抓指定月份；默认补齐 2026-01 起的缺月并刷新上个月")
    parser.add_argument("--start-month", default="2026-01")
    parser.add_argument("--skip-covers", action="store_true")
    args = parser.parse_args()
    failed = update(args.month, args.start_month, args.skip_covers)
    if failed:
        raise SystemExit("采集失败月份: " + ", ".join(failed))


if __name__ == "__main__":
    main()
