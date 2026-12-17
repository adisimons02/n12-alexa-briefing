"""Build a daily Hebrew N12 news briefing as an MP3 plus an Alexa Flash Briefing feed.

Runs on GitHub Actions. Output goes to docs/ (served by GitHub Pages):
  docs/feed.json            - the Flash Briefing feed Alexa reads
  docs/audio/briefing-*.mp3 - today's recording (older ones are removed)
"""

import asyncio
import datetime as dt
import glob
import html
import json
import os
import re
import sys
from zoneinfo import ZoneInfo

import feedparser

# N12 / mako news feeds, tried in order. Override with the FEED_URLS env var (comma separated).
DEFAULT_FEEDS = [
    "https://rcs.mako.co.il/rss/news-israel.xml",    # בארץ
    "https://rcs.mako.co.il/rss/news-military.xml",  # פוליטי-ביטחוני
    "https://rcs.mako.co.il/rss/news-world.xml",     # בעולם
    "https://rcs.mako.co.il/rss/news-money.xml",     # כלכלה
]
PER_FEED = int(os.environ.get("PER_FEED", "3"))  # cap per section so the mix stays varied
VOICE = os.environ.get("VOICE", "he-IL-AvriNeural")  # or he-IL-HilaNeural (female)
MAX_ITEMS = int(os.environ.get("MAX_ITEMS", "8"))
MAX_DESC_CHARS = 220
TZ = ZoneInfo("Asia/Jerusalem")
DOCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs")

WEEKDAYS = ["שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון"]
MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי",
          "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"]


def clean(text: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text


def first_sentence(text: str, limit: int) -> str:
    text = clean(text)
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
    return cut[: end + 1] if end > 60 else cut.rsplit(" ", 1)[0] + "."


def fetch_items():
    feeds = [u.strip() for u in os.environ.get("FEED_URLS", "").split(",") if u.strip()] or DEFAULT_FEEDS
    now = dt.datetime.now(dt.timezone.utc)
    seen, items = set(), []
    for url in feeds:
        parsed = feedparser.parse(url, agent="Mozilla/5.0 (n12-alexa-briefing)")
        print(f"feed {url}: status={parsed.get('status')} entries={len(parsed.entries)}")
        picked = []
        for e in parsed.entries:
            title = clean(e.get("title", ""))
            if not title or title in seen:
                continue
            ts = e.get("published_parsed") or e.get("updated_parsed")
            when = dt.datetime(*ts[:6], tzinfo=dt.timezone.utc) if ts else None
            if when and now - when > dt.timedelta(hours=24):
                continue  # skip anything older than a day
            seen.add(title)
            picked.append({"title": title, "desc": e.get("summary", ""), "when": when})
        picked.sort(key=lambda i: i["when"] or now, reverse=True)
        items.extend(picked[:PER_FEED])
    # Newest first across all sections.
    items.sort(key=lambda i: i["when"] or now, reverse=True)
    return items[:MAX_ITEMS]


def build_script(items) -> str:
    today = dt.datetime.now(TZ)
    intro = (f"בוקר טוב. זה תדריך החדשות של N12 ליום {WEEKDAYS[today.weekday()]}, "
             f"{today.day} ב{MONTHS[today.month - 1]}.")
    parts = [intro]
    for n, item in enumerate(items, 1):
        line = item["title"].rstrip(".") + "."
        desc = first_sentence(item["desc"], MAX_DESC_CHARS)
        if desc and desc not in item["title"]:
            line += " " + desc + ("" if desc[-1] in ".!?" else ".")
        parts.append(("ובידיעה הבאה: " if n > 1 else "") + line)
    parts.append("זה הכל להבוקר. יום טוב.")
    return "\n\n".join(parts)


async def synthesize(text: str, path: str):
    import edge_tts
    await edge_tts.Communicate(text, VOICE).save(path)


def main():
    items = fetch_items()
    if not items:
        sys.exit("No news items found - check the feed URLs in the log above.")
    script = build_script(items)
    print("----- script -----\n" + script + "\n------------------")
    if os.environ.get("DRY_RUN"):
        return

    os.makedirs(os.path.join(DOCS, "audio"), exist_ok=True)
    now_utc = dt.datetime.now(dt.timezone.utc)
    stamp = now_utc.strftime("%Y%m%d-%H%M")
    name = f"briefing-{stamp}.mp3"
    asyncio.run(synthesize(script, os.path.join(DOCS, "audio", name)))

    # Keep only the newest 3 recordings so the repo stays small.
    for old in sorted(glob.glob(os.path.join(DOCS, "audio", "briefing-*.mp3")))[:-3]:
        os.remove(old)

    base = os.environ["PAGES_BASE"].rstrip("/")
    feed = {
        "uid": f"urn:uuid:n12-briefing-{stamp}",
        "updateDate": now_utc.strftime("%Y-%m-%dT%H:%M:%S.0Z"),
        "titleText": "N12 morning briefing",
        "mainText": "",
        "streamUrl": f"{base}/audio/{name}",
        "redirectionUrl": "https://www.n12.co.il/",
    }
    with open(os.path.join(DOCS, "feed.json"), "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False, indent=2)
    with open(os.path.join(DOCS, "script.txt"), "w", encoding="utf-8") as f:
        f.write(script)
    print("feed:", json.dumps(feed, ensure_ascii=False))


if __name__ == "__main__":
    main()
