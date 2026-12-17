"""Build a personal daily Hebrew news briefing (about 2 minutes) as an MP3 plus an Alexa Flash Briefing feed.

Runs on GitHub Actions. Output goes to docs/ (served by GitHub Pages):
  docs/feed.json            - the Flash Briefing feed Alexa reads
  docs/audio/briefing-*.mp3 - today's recording (older ones are removed)
  docs/script.txt           - the text that was read
"""

import asyncio
import datetime as dt
import difflib
import glob
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

import feedparser

VOICE = os.environ.get("VOICE", "he-IL-HilaNeural")  # female; male alternative: he-IL-AvriNeural
RATE = os.environ.get("RATE", "-4%")  # a touch slower sounds more natural
NIQQUD = os.environ.get("NIQQUD", "1") == "1"
# Hebrew TTS reads roughly 13-14 characters a second, so ~1,450 characters of news + intro/weather ≈ 2 minutes.
MAX_CHARS = int(os.environ.get("MAX_CHARS", "1450"))
TZ = ZoneInfo("Asia/Jerusalem")
DOCS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs")
UA = "Mozilla/5.0 (n12-alexa-briefing)"

WEEKDAYS = ["שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת", "ראשון"]
MONTHS = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי",
          "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"]


def gnews(query: str) -> str:
    """Google News RSS search in Hebrew, last day only."""
    q = urllib.parse.quote(f"{query} when:1d")
    return f"https://news.google.com/rss/search?q={q}&hl=he&gl=IL&ceid=IL:he"


# Sections in reading order. Each: intro phrase, feeds, max items, whether to read a short summary,
# optional keywords a title must contain, optional words that disqualify a title.
SECTIONS = [
    {"intro": "נתחיל עם ביטחון ופוליטיקה.", "max": 3, "desc": True,
     "feeds": ["https://rcs.mako.co.il/rss/news-military.xml",
               "https://rcs.mako.co.il/rss/news-israel.xml"]},
    {"intro": "ובעולם הטכנולוגיה:", "max": 2, "desc": False,
     "feeds": ["https://news.google.com/rss/headlines/section/topic/TECHNOLOGY?hl=he&gl=IL&ceid=IL:he",
               gnews('"בינה מלאכותית" OR הייטק OR סטארטאפ')],
     "must": ["בינה מלאכותית", "AI", "OpenAI", "GPT", "ChatGPT", "אפל", "גוגל", "מטא", "מיקרוסופט",
              "אנבידיה", "אמזון", "טסלה", "סמסונג", "אייפון", "סמארטפון", "הייטק", "סטארט", "סייבר",
              "טכנולוג", "רובוט", "שבב", "צ'יפ", "אפליקצי", "וואטסאפ", "מודל"]},
    {"intro": "במכבי חיפה:", "sport": True, "max": 2, "desc": False,
     "feeds": [gnews('"מכבי חיפה" כדורגל')], "must": ["מכבי חיפה", "הירוקים"],
     "not": ["כדורסל", "יורוליג"]},
    {"intro": "בליגת האלופות:", "sport": True, "max": 2, "desc": False,
     "feeds": [gnews('"ליגת האלופות" כדורגל')], "must": ["ליגת האלופות", "צ'מפיונס"],
     "not": ["כדורסל", "נשים", "FIBA", "פיב\"א", "BCL", "וירטוס", "פרדוביצה", "טנריפה", "מאלגה",
             "חולון", "יורוליג", "יורוקאפ", "כדוריד", "כדורעף"]},
    {"intro": "ובאן בי איי, אצל דני אבדיה:", "sport": True, "max": 1, "desc": False,
     "feeds": [gnews('דני אבדיה')], "must": ["אבדיה"]},
    {"intro": "ובנימה עצובה:", "max": 2, "desc": False,
     "feeds": [gnews('"הלך לעולמו" OR "הלכה לעולמה"')],
     "must": ["הלך לעולמו", "הלכה לעולמה", "נפטר", "נפטרה"],
     # well-known people only: the title must also say who they were
     "must2": ["שחקן", "שחקנית", "זמר", "זמרת", "כוכב", "כוכבת", "אגדת", "מנחה", "סופר", "סופרת",
               "במאי", "השר", "ח\"כ", "ראש הממשלה", "נשיא", "כדורגלן", "מאמן", "אמן", "אמנית",
               "יוצר", "יוצרת", "מלחין", "עיתונאי", "שדרן", "קומיקאי", "רמטכ\"ל", "האלוף", "חתן פרס", "כלת פרס"],
     "not": ["תאונ", "נרצח", "נרצחה", "נדקר", "ירי", "טבע", "נהרג", "נהרגה", "פיגוע"]},
    {"intro": "ולמי שנוסע ברכבת:", "max": 1, "desc": False,
     "feeds": [gnews('"רכבת ישראל" שיבושים OR תקלה OR השבתה')], "must": ["רכבת"]},
]


def clean(text: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = text.replace("•", ".").replace("|", ",")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+\.", ".", text)
    # Hebrew sports scores are written "0:2" for a 2-0 result; say it the way people do.
    text = re.sub(r"\b(\d{1,2}):(\d{1,2})\b", lambda m: f"{m.group(2)} ל-{m.group(1)}", text)
    return text


def strip_source(title: str, url: str) -> str:
    # Google News titles end with " - <source>" (sometimes " - <section> - <source>").
    if "news.google.com" in url:
        for _ in range(2):
            head, sep, tail = title.rpartition(" - ")
            if sep and len(tail) <= 25:
                title = head
    return title.strip()


def short_desc(text: str, limit: int = 120) -> str:
    text = clean(text)
    m = re.match(r"(.{15,}?[.!?])(\s|$)", text)
    sent = m.group(1) if m else text
    if len(sent) > limit:
        sent = sent[:limit].rsplit(" ", 1)[0]
    sent = sent.strip()
    if sent and sent[-1] not in ".!?":
        sent += "."
    return sent


def similar(a: str, b: str) -> bool:
    return difflib.SequenceMatcher(None, a, b).ratio() > 0.55


def fetch_section(sec, now, taken):
    items = []
    for rank, url in enumerate(sec["feeds"]):
        parsed = feedparser.parse(url, agent=UA)
        print(f"[{sec['intro']}] {url[:90]} status={parsed.get('status')} entries={len(parsed.entries)}")
        for e in parsed.entries:
            title = strip_source(clean(e.get("title", "")), url)
            if not title:
                continue
            ts = e.get("published_parsed") or e.get("updated_parsed")
            when = dt.datetime(*ts[:6], tzinfo=dt.timezone.utc) if ts else None
            if when and now - when > dt.timedelta(hours=24):
                continue
            if sec.get("must") and not any(k in title for k in sec["must"]):
                continue
            if sec.get("must2") and not any(k in title for k in sec["must2"]):
                continue
            if any(k in title for k in sec.get("not", [])):
                continue
            if any(similar(title, t) for t in taken) or any(similar(title, i["title"]) for i in items):
                continue
            desc = short_desc(e.get("summary", "")) if sec.get("desc") and "news.google.com" not in url else ""
            items.append({"title": title, "desc": desc, "when": when, "rank": rank})
    # Earlier feeds in the list win (e.g. politics/security before general Israel news), then newest first.
    items.sort(key=lambda i: (i["rank"], -(i["when"] or now).timestamp()))
    items = items[: sec["max"]]
    taken.extend(i["title"] for i in items)
    return items


WEATHER_CODES = [((0,), "יהיה בהיר"), ((1, 2), "יהיה מעונן חלקית"), ((3,), "יהיה מעונן"), ((45, 48), "יהיה ערפל"),
                 (tuple(range(51, 68)), "צפוי גשם"), (tuple(range(71, 78)), "צפוי שלג"),
                 (tuple(range(80, 83)), "צפויים ממטרים"), ((95, 96, 99), "צפויות סופות רעמים")]


def weather() -> str:
    url = ("https://api.open-meteo.com/v1/forecast?latitude=31.25&longitude=34.79"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weathercode"
           "&timezone=Asia%2FJerusalem&forecast_days=1")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=20) as r:
            d = json.load(r)["daily"]
        tmax, tmin = round(d["temperature_2m_max"][0]), round(d["temperature_2m_min"][0])
        rain, code = d["precipitation_probability_max"][0] or 0, d["weathercode"][0]
        sky = next((w for codes, w in WEATHER_CODES if code in codes), "")
        line = "ומזג האוויר בבאר שבע."
        if sky:
            line += f" היום {sky}."
        line += f" הטמפרטורות בין {tmin} ל-{tmax} מעלות."
        if rain >= 30:
            line += f" יש סיכוי של {rain} אחוז לגשם. כדאי לקחת מטריה."
        return line
    except Exception as exc:  # weather is a nice-to-have
        print("weather failed:", exc)
        return ""


def build_script() -> str:
    now = dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(TZ)
    taken, sections = [], []
    for sec in SECTIONS:
        try:
            items = fetch_section(sec, now, taken)
        except Exception as exc:
            print(f"[{sec['intro']}] failed: {exc}")
            items = []
        if items:
            sections.append((sec["intro"], items, sec.get("sport", False)))

    def render(with_desc=True, limit=None):
        out, sport_started = [], False
        for intro, items, sport in sections:
            if sport and not sport_started:
                intro, sport_started = "ועכשיו לספורט. " + intro, True
            its = items[:limit] if limit else items
            lines = []
            for i in its:
                s = i["title"].rstrip(".")
                s += "" if s[-1:] in "?!" else "."
                if with_desc and i["desc"] and i["desc"] not in i["title"]:
                    s += " " + i["desc"]
                lines.append(s)
            out.append(f"{intro} " + " ".join(lines))
        return out

    # Shrink until it fits about two minutes: drop summaries, then keep fewer items per section.
    for opts in [dict(), dict(with_desc=False), dict(with_desc=False, limit=2), dict(with_desc=False, limit=1)]:
        body = render(**opts)
        if sum(len(b) for b in body) <= MAX_CHARS:
            break
    while body and sum(len(b) for b in body) > MAX_CHARS:
        body.pop()  # last resort: drop the lowest-priority section

    intro = f"בוקר טוב! הנה מה שחשוב לדעת היום. יום {WEEKDAYS[today.weekday()]} ה-{today.day} ב{MONTHS[today.month - 1]}."
    parts = [intro] + body
    w = weather()
    if w:
        parts.append(w)
    parts.append("זהו להבוקר. שיהיה לך יום מעולה!")
    return "\n\n".join(parts)


def speechify(text: str) -> str:
    """Make the text easier to say: short sentences instead of commas/colons/dashes, no quote marks."""
    out = []
    for para in text.split("\n\n"):
        p = re.sub(r'(?<![\u05D0-\u05EA])"|"(?![\u05D0-\u05EA])', "", para)  # keep gershayim (או"ם), drop quotes
        p = p.replace("״", "").replace("“", "").replace("”", "")
        p = re.sub(r"\s*[,:;]\s+", ". ", p)       # comma/colon -> full stop
        p = re.sub(r"\s+[-–—]\s+", ". ", p)        # " - " -> full stop
        p = re.sub(r"([.!?])\s*\.", r"\1", p)     # no doubled punctuation
        p = re.sub(r"\.{2,}", ".", p)
        p = re.sub(r"\s{2,}", " ", p).strip()
        out.append(p)
    return "\n\n".join(out)


def add_niqqud(text: str) -> str:
    """Vocalize the Hebrew with Dicta's open model so the voice pronounces words correctly."""
    try:
        from transformers import AutoModel, AutoTokenizer
        name = "dicta-il/dictabert-large-char-menaked"
        tok = AutoTokenizer.from_pretrained(name)
        model = AutoModel.from_pretrained(name, trust_remote_code=True)
        model.eval()
        out_paras = []
        for para in text.split("\n\n"):
            sents = [x for x in re.split(r"(?<=[.!?:])\s+", para) if x.strip()]
            done = model.predict(sents, tok)
            out_paras.append(" ".join(d if isinstance(d, str) else str(d) for d in done))
        result = "\n\n".join(out_paras)
        # sanity check: keep the plain text if something looks off
        if len(re.sub(r"[\u0591-\u05C7]", "", result)) < 0.8 * len(text):
            raise ValueError("niqqud output too short")
        return result
    except Exception as exc:
        print("niqqud failed, using plain text:", exc)
        return text


async def synthesize(text: str, path: str):
    import edge_tts
    await edge_tts.Communicate(text, VOICE, rate=RATE).save(path)


def main():
    script = build_script()
    print("----- script -----\n" + script + f"\n------------------ ({len(script)} chars)")
    if len(script) < 120:
        sys.exit("Almost nothing found - check the feed log above.")
    if os.environ.get("DRY_RUN"):
        return

    os.makedirs(os.path.join(DOCS, "audio"), exist_ok=True)
    now_utc = dt.datetime.now(dt.timezone.utc)
    stamp = now_utc.strftime("%Y%m%d-%H%M")
    name = f"briefing-{stamp}.mp3"
    spoken = speechify(script)
    spoken = add_niqqud(spoken) if NIQQUD else spoken
    print("----- spoken (with niqqud) -----\n" + spoken)
    asyncio.run(synthesize(spoken, os.path.join(DOCS, "audio", name)))

    for old in sorted(glob.glob(os.path.join(DOCS, "audio", "briefing-*.mp3")))[:-3]:
        os.remove(old)

    base = os.environ["PAGES_BASE"].rstrip("/")
    feed = {
        "uid": f"urn:uuid:n12-briefing-{stamp}",
        "updateDate": now_utc.strftime("%Y-%m-%dT%H:%M:%S.0Z"),
        "titleText": "Morning briefing",
        "mainText": "",
        "streamUrl": f"{base}/audio/{name}",
        "redirectionUrl": "https://www.n12.co.il/",
    }
    with open(os.path.join(DOCS, "feed.json"), "w", encoding="utf-8") as f:
        json.dump(feed, f, ensure_ascii=False, indent=2)
    with open(os.path.join(DOCS, "script.txt"), "w", encoding="utf-8") as f:
        f.write(script)
    with open(os.path.join(DOCS, "script-niqqud.txt"), "w", encoding="utf-8") as f:
        f.write(spoken)
    print("feed:", json.dumps(feed, ensure_ascii=False))


if __name__ == "__main__":
    main()
