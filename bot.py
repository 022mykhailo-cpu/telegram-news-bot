import os
import re
import json
import html
import hashlib
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from collections import Counter

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHANNEL = os.environ["CHANNEL_ID"]
TZ = ZoneInfo("Europe/Kyiv")

FEEDS = [
    ("BBC Україна", "https://feeds.bbci.co.uk/ukrainian/rss.xml"),
    ("Укрінформ", "https://www.ukrinform.ua/rss/block-lastnews"),
    ("Українська правда", "https://www.pravda.com.ua/rss/"),
    ("Суспільне", "https://suspilne.media/rss/news.xml"),
    ("NV", "https://nv.ua/rss/all.xml"),
    ("ТСН", "https://tsn.ua/rss/full.rss"),
    ("Еспресо", "https://espreso.tv/rss"),
    ("УНІАН", "https://rss.unian.net/site/news_ukr.rss"),
]

STATE_FILE = "state.json"
SEEN_FILE = "seen.json"
STATS_FILE = "stats.json"
MAX_SEEN = 5000
MAX_DAILY_ITEMS = 100

CATEGORY_KEYWORDS = {
    "Україна": ["україн", "київ", "зсу", "верховна рада", "кабмін", "область", "громад"],
    "Політика": ["президент", "уряд", "парламент", "вибор", "міністр", "депутат", "санкці"],
    "Економіка": ["економ", "гривн", "інфляц", "бюджет", "подат", "банк", "ринок", "ціни"],
    "Світ": ["сша", "єс", "європ", "нато", "китай", "росі", "британ", "франц", "німеччин"],
    "Технології": ["технолог", "штучн", "інтелект", "ai", "цифров", "смартфон", "кібер", "наук"],
    "Спорт": ["спорт", "футбол", "матч", "олімп", "теніс", "збірна", "чемпіон"],
}
URGENT_KEYWORDS = [
    "терміново", "екстрено", "повітрян", "ракет", "дрон", "атака", "обстріл",
    "вибух", "загиб", "поран", "аварійн", "землетрус", "цунамі",
]


def load_json(path, fallback):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return fallback


def save_json(path, value):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)


def local_now():
    return datetime.now(timezone.utc).astimezone(TZ)


def clean_text(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    return html.unescape(re.sub(r"\s+", " ", value)).strip()


def child_text(element, names):
    for child in element.iter():
        tag = child.tag.split("}")[-1].lower()
        if tag in names and child.text:
            return child.text.strip()
    return ""


def item_link(element):
    for child in element:
        if child.tag.split("}")[-1].lower() == "link":
            href = child.attrib.get("href")
            if href:
                return href
            if child.text:
                return child.text.strip()
    return ""


def parse_feed(source, url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (compatible; TelegramNewsBot/2.0)"}
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        root = ET.fromstring(response.read(5_000_000))

    entries = root.findall(".//item") or root.findall(".//{*}entry")
    result = []
    for entry in entries:
        title = clean_text(child_text(entry, ["title"]))
        link = item_link(entry)
        description = clean_text(child_text(entry, ["description", "summary", "encoded"]))
        uid = child_text(entry, ["guid", "id"]) or link
        if title and link and uid:
            result.append({
                "id": uid,
                "title": title,
                "description": description[:700],
                "link": link,
                "source": source,
            })
    return result


def tokens(text):
    return set(re.findall(r"[a-zа-яіїєґ0-9]{3,}", (text or "").lower()))


def similarity(left, right):
    a, b = tokens(left), tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def canonical_id(item):
    raw = (item.get("id") or item.get("link") or item["title"]).strip()
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def group_similar(items, threshold=0.68):
    groups = []
    for item in items:
        placed = False
        for group in groups:
            if any(similarity(item["title"], member["title"]) >= threshold for member in group):
                group.append(item)
                placed = True
                break
        if not placed:
            groups.append([item])
    return groups


def classify(item):
    text = (item["title"] + " " + item.get("description", "")).lower()
    for category, words in CATEGORY_KEYWORDS.items():
        if any(word in text for word in words):
            return category
    return "Інше"


def is_urgent(item):
    text = (item["title"] + " " + item.get("description", "")).lower()
    return any(word in text for word in URGENT_KEYWORDS)


def editorial_text(item):
    # Deterministic cleanup/formatting only; no paid or generative AI API is used.
    description = item.get("description", "").strip()
    if not description or description.lower() == item["title"].lower():
        return "Читайте подробиці в матеріалі першоджерела."
    if len(description) > 420:
        description = description[:417].rsplit(" ", 1)[0] + "…"
    return description


def telegram_send(text):
    payload = json.dumps({
        "chat_id": CHANNEL,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=25) as response:
            result = json.loads(response.read())
    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", "replace")
        raise RuntimeError(f"Telegram API HTTP {error.code}: {details[:500]}") from None
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error: {result}")
    return result


def format_news(group):
    item = group[0]
    category = classify(item)
    sources = sorted({member["source"] for member in group})
    urgent = is_urgent(item)
    corroboration = (
        f"Збіг у {len(sources)} джерелах"
        if len(sources) >= 2 else "Одне джерело — потрібне додаткове підтвердження"
    )
    title = html.escape(item["title"])
    body = html.escape(editorial_text(item))
    source_line = ", ".join(html.escape(s) for s in sources[:5])
    label = "🚨 <b>МОЖЛИВО ТЕРМІНОВО</b>\n" if urgent else ""
    return (
        f"{label}<b>{title}</b>\n\n{body}\n\n"
        f"🏷 {html.escape(category)}\n"
        f"🔎 {html.escape(corroboration)}\n"
        f"📰 {source_line}\n\n"
        f'<a href="{html.escape(item["link"], quote=True)}">Читати першоджерело</a>'
    )


def make_digest(items, day):
    if not items:
        return None
    lines = [f"<b>Головні новини дня — {html.escape(day)}</b>"]
    for item in items[:12]:
        lines.append(
            f"• <b>{html.escape(item['title'])}</b> "
            f"({html.escape(item.get('category', 'Інше'))})"
        )
        lines.append(f'<a href="{html.escape(item["link"], quote=True)}">Джерело</a>')
    lines.append("\nАвтоматична добірка за матеріалами RSS-джерел.")
    return "\n".join(lines)


def main():
    now = local_now()
    state = load_json(STATE_FILE, {})
    seen = set(load_json(SEEN_FILE, []))
    seen.update(state.get("seen_ids", []))
    daily = state.get("daily_items", [])
    today = now.date().isoformat()
    if state.get("daily_date") != today:
        daily = []

    all_items = []
    feed_status = {}
    for source, url in FEEDS:
        try:
            found = parse_feed(source, url)
            feed_status[source] = {"ok": True, "items": len(found)}
            all_items.extend(found)
        except Exception as error:
            feed_status[source] = {"ok": False, "error": str(error)[:250]}
            print(f"RSS ERROR | {source} | {error}")

    groups = group_similar(all_items)
    new_groups = []
    duplicate_count = 0
    for group in groups:
        ids = [canonical_id(item) for item in group]
        if all(identifier in seen for identifier in ids):
            duplicate_count += max(0, len(group) - 1)
            continue
        new_groups.append(group)

    published = 0
    category_counts = Counter()
    # Publish one story per run to avoid flooding the channel.
    if new_groups:
        group = new_groups[0]
        telegram_send(format_news(group))
        published = 1
        duplicate_count += max(0, len(group) - 1)
        for item in group:
            seen.add(canonical_id(item))
        representative = group[0]
        category = classify(representative)
        category_counts[category] += 1
        daily.append({
            "title": representative["title"],
            "link": representative["link"],
            "category": category,
        })
        daily = daily[-MAX_DAILY_ITEMS:]

    # One daily digest, checked on every scheduled run in Kyiv local time.
    digest_sent = state.get("digest_date") == today
    if now.hour == 20 and now.minute < 30 and not digest_sent:
        digest = make_digest(daily, today)
        if digest:
            telegram_send(digest)
        state["digest_date"] = today

    state.update({
        "daily_date": today,
        "daily_items": daily,
        "seen_ids": list(seen)[-MAX_SEEN:],
        "last_run": now.isoformat(),
    })
    seen_list = list(seen)[-MAX_SEEN:]
    save_json(SEEN_FILE, seen_list)
    save_json(STATE_FILE, state)

    previous = load_json(STATS_FILE, {})
    run_count = int(previous.get("runs", 0)) + 1
    stats = {
        "runs": run_count,
        "last_run": now.isoformat(),
        "feeds": feed_status,
        "fetched_items": len(all_items),
        "unique_events": len(groups),
        "duplicate_matches": duplicate_count,
        "published_this_run": published,
        "daily_items_collected": len(daily),
        "categories": dict(category_counts),
    }
    save_json(STATS_FILE, stats)

    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
