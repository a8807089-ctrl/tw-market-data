"""Download the official daily files that a web page may not read by itself.

data/otc-YYYY-MM-DD.csv     TPEx daily closing quotes
data/margin-YYYY-MM-DD.csv  TPEx margin balances (published in the evening)
data/vix-YYYYMM.txt         TAIFEX TAIWAN VIX, daily closing values of the month
data/insti-YYYY-MM-DD.csv   TPEx net trades of foreign investors and funds, by stock
data/per-YYYY-MM-DD.csv     TPEx P/E, yield and P/B, by stock
data/alert-YYYY-MM-DD.csv   TPEx attention stocks (last 7 days) and disposal periods running on the day
data/revenue-YYYY-MM.csv    monthly revenue growth of all listed and OTC companies
data/income-YYYYQn.csv      EPS and margins of the quarterly reports (cumulative), general industries
data/quarter-YYYYQn.csv     EPS, revenue and gross profit of the quarterly reports (cumulative), all industries
data/index.json             names of the files above
data/news.json              headlines of the last days: title, Taipei time, medium, link; no article text

The files otc, margin, vix, insti and per are stored exactly as published; the
others are extracts of the exchanges' public tables. "fetch.py news" renews the
headlines only. A day without data
(holiday, not yet published) is skipped and tried again on the next run.
"""
import datetime as dt
import functools
import json
import pathlib
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ElementTree
from email.utils import parsedate_to_datetime

TAIPEI = dt.timezone(dt.timedelta(hours=8))
DATA = pathlib.Path(__file__).resolve().parent / "data"
TPEX = "https://www.tpex.org.tw/www/zh-tw/"
OPEN = {"TWSE": "https://openapi.twse.com.tw/v1/opendata/t187ap{}", "TPEX": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap{}"}
VIX = "https://www.taifex.com.tw/file/taifex/Dailydownload/vix/log2data/{}new.txt"
NEWS = "https://tw.stock.yahoo.com/rss?category={}"
FEEDS = {"tw": "tw-market", "world": "intl-markets"}
NEWS_DAYS = 5  # calendar days a headline is kept, so that a long weekend is covered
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
    if raw[:1] == b"{":  # some tables answer a day without data with an empty JSON object
        return None
    text = raw.decode("cp950", "replace")
    stamps = f"資料日期:{day.year - 1911}/{day:%m/%d}", f"{day.year - 1911}年{day:%m}月{day:%d}日"
    if not any(x in text for x in stamps):
        raise ValueError(f"{path} {day}: unexpected content")
    # A session has hundreds of rows; an empty reply is a holiday or not published yet.
    return raw if text.count("\n") > 300 else None


def iso(text):
    return [f"{int(y) + 1911}-{m}-{d}" for y, m, d in re.findall(r"(\d{3})/(\d\d)/(\d\d)", str(text))]


def table(path, first, last):
    query = urllib.parse.urlencode({"startDate": first.strftime("%Y/%m/%d"), "endDate": last.strftime("%Y/%m/%d"), "response": "json"})
    found = json.loads(download(TPEX + path + "?" + query))["tables"][0]
    if len(found["data"]) != found.get("totalCount", len(found["data"])):
        raise ValueError(f"{path}: incomplete")
    return found["fields"], found["data"]


def alerts(day):
    """Ordinary shares only: kind, code, first day, last day."""
    out = []
    fields, rows = table("bulletin/attention", day - dt.timedelta(days=6), day)
    code, when = fields.index("證券代號"), fields.index("公告日期")
    for row in rows:
        if re.fullmatch(r"[1-9]\d{3}", str(row[code]).strip()):
            out.append(("注意", str(row[code]).strip(), iso(row[when])[0], iso(row[when])[0]))
    time.sleep(2)
    fields, rows = table("bulletin/disposal", day - dt.timedelta(days=60), day)
    code, when = fields.index("證券代號"), fields.index("處置起訖時間")
    for row in rows:
        period = iso(row[when])
        if re.fullmatch(r"[1-9]\d{3}", str(row[code]).strip()) and len(period) == 2 and period[0] <= str(day) <= period[1]:
            out.append(("處置", str(row[code]).strip(), *period))
    return ("類別,代號,起日,迄日\n" + "".join(",".join(x) + "\n" for x in sorted(set(out)))).encode("utf-8")


def number(text):
    try:
        return float(str(text).replace(",", ""))
    except ValueError:
        return None


@functools.cache
def company_rows(number_of_table):
    """Rows of both markets from the open data, or an error: half a table would mislead."""
    out = []
    for market, suffix in (("TWSE", "L"), ("TPEX", "O")):
        rows = json.loads(download(OPEN[market].format(number_of_table.format(suffix))))
        if len(rows) < 700:
            raise ValueError(f"{market} {number_of_table}: {len(rows)} rows")
        out += rows
        time.sleep(2)
    return out


def write_groups(kind, header, groups):
    for name, rows in groups.items():
        # Early filers of the next period come first; their file grows until all have reported.
        lines = [",".join([code] + ["" if x is None else f"{x:.4f}".rstrip("0").rstrip(".") for x in values]) for code, values in sorted(rows.items())]
        (DATA / f"{kind}-{name}.csv").write_text(header + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
        print(kind, name, len(rows))


def revenue():
    groups = {}
    for r in company_rows("05_{}"):
        month = str(r["資料年月"])
        values = [number(r[k]) for k in ("營業收入-去年同月增減(%)", "營業收入-上月比較增減(%)", "累計營業收入-前期比較增減(%)")]
        groups.setdefault(f"{int(month[:-2]) + 1911}-{month[-2:]}", {})[r["公司代號"]] = values
    write_groups("revenue", "代號,年增率,月增率,累計年增率", groups)


def income():
    groups = {}
    for r in company_rows("06_{}_ci"):
        first = lambda *names: next(r[k] for n in names for k in r if k.startswith(n))
        sales = number(r["營業收入"])
        if not sales or sales <= 0:
            continue
        ratio = lambda x: None if number(x) is None else number(x) / sales * 100
        values = [number(first("基本每股盈餘")), ratio(first("營業利益")), ratio(first("本期淨利")), ratio(first("營業毛利（毛損）淨額"))]
        groups.setdefault(f"{int(first('年度', 'Year')) + 1911}Q{first('季別', 'Season')}", {})[first("公司代號", "SecuritiesCompanyCode")] = values
    write_groups("income", "代號,每股盈餘,營業利益率,稅後純益率,毛利率", groups)


def quarter():
    """The amounts themselves: a single quarter is the difference of two reports."""
    rows = list(company_rows("06_{}_ci"))
    for kind in ("basi", "bd", "fh", "ins", "mim"):  # banks, brokers, holdings, insurers, others: no gross profit
        for market, suffix in (("TWSE", "L"), ("TPEX", "O")):
            rows += json.loads(download(OPEN[market].format(f"06_{suffix}_{kind}")))
            time.sleep(2)
    groups = {}
    for r in rows:
        first = lambda *names: next((r[k] for n in names for k in r if k.startswith(n)), None)
        code, year, season = first("公司代號", "SecuritiesCompanyCode"), first("年度", "Year"), first("季別", "Season")
        if code and year and season:  # an empty table holds one row of blanks
            values = [number(first("基本每股盈餘")), number(first("營業收入")), number(first("營業毛利（毛損）淨額"))]
            groups.setdefault(f"{int(year) + 1911}Q{season}", {})[code] = values
    write_groups("quarter", "代號,每股盈餘,營業收入,營業毛利", groups)


def headlines(area, feed):
    """The feed names no medium of its own except for the news agency, which opens its reports with its name."""
    found = []
    for item in ElementTree.fromstring(download(NEWS.format(feed))).iter("item"):
        title, link = " ".join((item.findtext("title") or "").split()), (item.findtext("link") or "").strip()
        if not title or not link.startswith("https://") or "美股特報》" in title:  # automatic lists of moving US stocks
            continue
        at = parsedate_to_datetime(item.findtext("pubDate")).astimezone(TAIPEI)
        source = "中央社" if re.match(r"\s*[（(]中央社", item.findtext("description") or "") else "Yahoo 股市"
        found.append({"area": area, "at": f"{at:%Y-%m-%d %H:%M}", "title": title, "source": source, "url": link})
    if not found:
        raise ValueError(f"{feed}: no headlines")
    return found


def news(now):
    """A feed that fails keeps its older headlines; "read" tells when each feed was last read."""
    path = DATA / "news.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"read": {}, "items": []}
    items, read, failed = [], dict(old["read"]), 0
    for area, feed in FEEDS.items():
        try:
            items += headlines(area, feed)
            read[area] = f"{now:%Y-%m-%d %H:%M}"
            print("news", area, "saved")
        except (OSError, ValueError, TypeError, ElementTree.ParseError) as error:
            failed += 1
            print("news", area, "FAILED", error)
    first, once = str(now.date() - dt.timedelta(days=NEWS_DAYS)), {}
    for item in items + old["items"]:
        if item["at"] >= first:
            once.setdefault((item["area"], item["url"]), item)
    kept = sorted(once.values(), key=lambda x: (x["at"], x["url"]), reverse=True)
    lines = ",\n".join(json.dumps(x, ensure_ascii=False) for x in kept)
    path.write_text(f'{{"read": {json.dumps(read)}, "items": [\n{lines}\n]}}\n', encoding="utf-8")
    return failed


def expected(today):
    """Files every company must have reported for by now."""
    months = today.year * 12 + today.month - 1 - (1 if today.day > 11 else 2)
    due = [(f"{today.year}-11-16", f"{today.year}Q3"), (f"{today.year}-08-16", f"{today.year}Q2"), (f"{today.year}-05-17", f"{today.year}Q1"),
           (f"{today.year}-04-02", f"{today.year - 1}Q4"), ("", f"{today.year - 1}Q3")]
    latest = next(q for d, q in due if d <= str(today))
    return {"revenue": f"revenue-{months // 12}-{months % 12 + 1:02d}.csv", "income": f"income-{latest}.csv", "quarter": f"quarter-{latest}.csv"}


def main():
    now = dt.datetime.now(TAIPEI)
    today = now.date()
    DATA.mkdir(exist_ok=True)
    failed = news(now)
    if sys.argv[1:] == ["news"]:
        return 1 if failed else 0
    jobs = []
    for back in range(LOOK_BACK + 1):  # newest first
        day = today - dt.timedelta(days=back)
        if day.weekday() == 6 or (back == 0 and now.hour < 14):
            continue
        jobs.append((f"otc-{day}.csv", lambda d=day: tpex("afterTrading/otc", d, type="EW")))
        jobs.append((f"margin-{day}.csv", lambda d=day: tpex("margin/balance", d)))
        jobs.append((f"insti-{day}.csv", lambda d=day: tpex("insti/dailyTrade", d, type="Daily", sect="EW")))
        jobs.append((f"per-{day}.csv", lambda d=day: tpex("afterTrading/peQryDate", d)))
        # The day's notices are complete in the evening; a day without quotes was no session.
        if back or now.hour >= 21:
            jobs.append((f"alert-{day}.csv", lambda d=day: alerts(d) if (DATA / f"otc-{d}.csv").exists() else None))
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
        except (OSError, ValueError, LookupError) as error:
            failed += 1
            print(name, "FAILED", error)
        time.sleep(2)
    for kind, work in (("revenue", revenue), ("income", income), ("quarter", quarter)):
        needed = DATA / expected(today)[kind]
        if needed.exists() and now.hour < 21:
            continue
        try:
            work()
        except (OSError, ValueError, KeyError, StopIteration) as error:
            print(kind, "FAILED", repr(error))
        failed += not needed.exists()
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
