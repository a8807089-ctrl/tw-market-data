"""Download the official daily files that a web page may not read by itself.

data/otc-YYYY-MM-DD.csv     TPEx daily closing quotes
data/margin-YYYY-MM-DD.csv  TPEx margin balances (published in the evening)
data/vix-YYYYMM.txt         TAIFEX TAIWAN VIX, daily closing values of the month
data/index.json             names of the files above

Files are stored exactly as published. A day without data (holiday, not yet
published) is skipped and tried again on the next run.
"""
import datetime as dt
import json
import pathlib
import sys
import time
import urllib.parse
import urllib.request

DATA = pathlib.Path(__file__).resolve().parent / "data"
TPEX = "https://www.tpex.org.tw/www/zh-tw/"
VIX = "https://www.taifex.com.tw/file/taifex/Dailydownload/vix/log2data/{}new.txt"
LOOK_BACK = 14  # calendar days in which a missing file is still fetched
KEEP = 70  # calendar days a file is kept
BUDGET = 600  # seconds; what is still missing then waits for the next run


def download(url):
    for attempt in range(3):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; daily-data)"})
            with urllib.request.urlopen(request, timeout=45) as reply:
                return reply.read()
        except OSError:
            if attempt == 2:
                raise
            time.sleep(10)


def tpex(path, day, **extra):
    query = urllib.parse.urlencode({"date": day.strftime("%Y/%m/%d"), **extra, "response": "csv"})
    raw = download(TPEX + path + "?" + query)
    text = raw.decode("cp950", "replace")
    stamp = f"{day.year - 1911}/{day:%m/%d}"
    if "資料日期:" + stamp not in text:
        raise ValueError(f"{path} {day}: unexpected content")
    # A session has hundreds of rows; an empty reply is a holiday or not published yet.
    return raw if text.count("\n") > 300 else None


def main():
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    today = now.date()
    DATA.mkdir(exist_ok=True)
    failed = 0
    jobs = []
    for back in range(LOOK_BACK + 1):  # newest first
        day = today - dt.timedelta(days=back)
        if day.weekday() == 6 or (back == 0 and now.hour < 14):
            continue
        jobs.append((f"otc-{day}.csv", lambda d=day: tpex("afterTrading/otc", d, type="EW")))
        jobs.append((f"margin-{day}.csv", lambda d=day: tpex("margin/balance", d)))
    started = time.monotonic()
    for name, work in jobs:
        if time.monotonic() - started > BUDGET:
            print("out of time")
            break
        if (DATA / name).exists():
            continue
        try:
            raw = work()
            if raw:
                (DATA / name).write_bytes(raw)
            print(name, "saved" if raw else "no data")
        except (OSError, ValueError) as error:
            failed += 1
            print(name, "FAILED", error)
        time.sleep(2)
    # The previous month stays readable for a while after the month ends.
    for day in sorted({today.replace(day=1), (today - dt.timedelta(days=LOOK_BACK)).replace(day=1)}):
        name = f"vix-{day:%Y%m}.txt"
        try:
            raw = download(VIX.format(f"{day:%Y%m}"))
            if "臺指選擇權波動率指數" not in raw.decode("cp950", "replace"):
                raise ValueError("unexpected content")
            (DATA / name).write_bytes(raw)
            print(name, "saved")
        except (OSError, ValueError) as error:
            # The file of a new month appears after its first session.
            print(name, "FAILED", error)
            failed += day.month != today.month or today.day > 7
    oldest = str(today - dt.timedelta(days=KEEP))
    for path in DATA.glob("*-????-??-??.csv"):
        if path.stem[-10:] < oldest:
            path.unlink()
    for path in DATA.glob("vix-??????.txt"):
        if path.stem[-6:] < oldest[:7].replace("-", ""):
            path.unlink()
    names = sorted(p.name for p in DATA.iterdir() if p.suffix in (".csv", ".txt"))
    (DATA / "index.json").write_text(json.dumps({"files": names}, indent=0) + "\n", encoding="utf-8")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
