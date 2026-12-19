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


TITLE_STOPWORDS = {
    "але", "або", "для", "від", "після", "перед", "через", "щодо",
    "цей", "ця", "це", "так", "що", "як", "вже", "ще", "про",
    "the", "and", "for", "with", "from", "this", "that",
}


def title_tokens(title):
    return tokens(title) - TITLE_STOPWORDS


def title_matches_history(title, history, threshold=0.80):
    current = title_tokens(title)
    if len(current) < 3:
        return False
    for old_title in history:
        previous = title_tokens(old_title)
        shared = len(current & previous)
        if shared >= 3 and shared / min(len(current), len(previous)) >= threshold:
            return True
    return False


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


def select_new_groups(groups, seen_ids, seen_titles=None):
    """Skip events already seen by stable ID or by a similar headline from history."""
    seen_titles = seen_titles or []
    new_groups = []
    duplicate_matches = 0
    for group in groups:
        ids = [canonical_id(item) for item in group]
        repeated_title = any(
            title_matches_history(item["title"], seen_titles)
            for item in group
        )
        if any(identifier in seen_ids for identifier in ids) or repeated_title:
            seen_ids.update(ids)
            duplicate_matches += max(1, len(group) - 1)
            continue
        new_groups.append(group)
    return new_groups, duplicate_matches


def telegram_text_units(value):
    # Telegram measures message length in UTF-16 code units.
    return len(value.encode("utf-16-le")) // 2


def format_news(group):
    item = group[0]
    category = classify(item)
    sources = sorted({member["source"] for member in group})
    urgent = is_urgent(item)
    corroboration = (
        f"Збіг у {len(sources)} джерелах"
        if len(sources) >= 2 else "Одне джерело — потрібне додаткове підтвердження"
    )
    title_raw = item["title"][:180]
    body_raw = editorial_text(item)[:550]
    source_line = ", ".join(html.escape(s[:45]) for s in sources[:3])
    link_raw = item["link"][:900]
    label = "🚨 <b>МОЖЛИВО ТЕРМІНОВО</b>\n" if urgent else ""
    def build():
        return (
            f"{label}<b>{html.escape(title_raw)}</b>\n\n{html.escape(body_raw)}\n\n"
            f"🏷 {html.escape(category)}\n"
            f"🔎 {html.escape(corroboration)}\n"
            f"📰 {source_line}\n\n"
            f'<a href="{html.escape(link_raw, quote=True)}">Читати першоджерело</a>'
        )
    message = build()
    while telegram_text_units(message) > 3900 and body_raw:
        body_raw = body_raw[:max(0, len(body_raw) - 100)]
        message = build()
    while telegram_text_units(message) > 3900 and title_raw:
        title_raw = title_raw[:max(0, len(title_raw) - 30)]
        message = build()
    while telegram_text_units(message) > 3900 and link_raw:
        link_raw = link_raw[:max(0, len(link_raw) - 100)]
        message = build()
    if telegram_text_units(message) > 3900:
        raise ValueError("News message exceeds Telegram's safe length limit")
    return message


def make_digest(items, day):
    if not items:
        return None
    lines = [f"<b>Головні новини дня — {html.escape(day)}</b>"]
    for item in items[:12]:
        title = html.escape(item["title"][:180])
        category = html.escape(item.get("category", "Інше")[:40])
        link = html.escape(item["link"][:500], quote=True)
        addition = [
            f"• <b>{title}</b> ({category})",
            f'<a href="{link}">Джерело</a>',
        ]
        if telegram_text_units("\n".join(lines + addition + ["Автоматична добірка за матеріалами RSS-джерел."])) > 3900:
            break
        lines.extend(addition)
    lines.append("\nАвтоматична добірка за матеріалами RSS-джерел.")
    return "\n".join(lines)


def main():
    now = local_now()
    state = load_json(STATE_FILE, {})
    # Keep insertion order so trimming preserves the most recently seen IDs.
    seen_order = list(dict.fromkeys(load_json(SEEN_FILE, []) + state.get("seen_ids", [])))
    seen = set(seen_order)
    # Keep headline history because RSS GUIDs/URLs often change when an old story is republished.
    seen_titles = list(dict.fromkeys(state.get("seen_titles", [])))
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
    new_groups, duplicate_count = select_new_groups(groups, seen, seen_titles)
    # Preserve recently encountered IDs in a deterministic order.
    for group in groups:
        for item in group:
            identifier = canonical_id(item)
            if identifier in seen and identifier not in seen_order:
                seen_order.append(identifier)

    published = 0
    category_counts = Counter()
    # Publish one story per run to avoid flooding the channel.
    if new_groups:
        group = new_groups[0]
        telegram_send(format_news(group))
        published = 1
        duplicate_count += max(0, len(group) - 1)
        for item in group:
            identifier = canonical_id(item)
            seen.add(identifier)
            if identifier not in seen_order:
                seen_order.append(identifier)
            title = item.get("title", "").strip()
            if title and title not in seen_titles:
                seen_titles.append(title)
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
    if now.hour >= 20 and not digest_sent:
        digest = make_digest(daily, today)
        if digest:
            try:
                telegram_send(digest)
            except Exception as error:
                # Keep the date unset so the next scheduled run can retry.
                print(f"DIGEST ERROR | {error}")
            else:
                state["digest_date"] = today

    state.update({
        "daily_date": today,
        "daily_items": daily,
        "seen_ids": seen_order[-MAX_SEEN:],
        "seen_titles": seen_titles[-MAX_SEEN:],
        "last_run": now.isoformat(),
    })
    seen_list = seen_order[-MAX_SEEN:]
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
