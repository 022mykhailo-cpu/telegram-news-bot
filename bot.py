import os
import json
import re
import html
import urllib.request
import urllib.error
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from difflib import SequenceMatcher
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHANNEL = os.getenv("CHANNEL_ID", "")

# Only feeds that passed the previous runtime validation are enabled.
FEEDS = [
    ("BBC Україна", "https://feeds.bbci.co.uk/ukrainian/rss.xml"),
    ("Укрінформ", "https://www.ukrinform.ua/rss/block-lastnews"),
    ("Українська правда", "https://www.pravda.com.ua/rss/"),
    ("NV", "https://nv.ua/rss/all.xml"),
    ("ТСН", "https://tsn.ua/rss/full.rss"),
    ("УНІАН", "https://rss.unian.net/site/news_ukr.rss"),
]

SEEN_FILE = "seen.json"
STATE_FILE = "state.json"
MAX_SEEN = 5000
MAX_TITLES = 1500
USER_AGENT = "Mozilla/5.0 (compatible; TelegramNewsBot/2.1)"


def load_json(path, fallback):
    try:
        with open(path, "r", encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError):
        return fallback


def save_json(path, value):
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(value, file, ensure_ascii=False, indent=2)
    os.replace(temporary, path)


def clean_text(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    return html.unescape(re.sub(r"\\s+", " ", value)).strip()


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
                return href.strip()
            if child.text:
                return child.text.strip()
    return ""


def normalize_url(value):
    if not value:
        return ""
    try:
        parts = urlsplit(value.strip())
        if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
            return value.strip()
        query = [
            (key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_")
            and key.lower() not in {"fbclid", "gclid", "yclid", "ref", "ref_src"}
        ]
        path = parts.path.rstrip("/") or "/"
        return urlunsplit((
            parts.scheme.lower(), parts.netloc.lower(), path,
            urlencode(sorted(query)), ""
        ))
    except ValueError:
        return value.strip()


def parse_date(value):
    if not value:
        return 0.0
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (TypeError, ValueError, OverflowError):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except (TypeError, ValueError, OverflowError):
            return 0.0


def parse_feed(source, url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=25) as response:
        payload = response.read(5_000_000)
    root = ET.fromstring(payload)
    entries = root.findall(".//item")
    if not entries:
        entries = root.findall(".//{*}entry")

    result = []
    for entry in entries:
        title = clean_text(child_text(entry, ["title"]))
        link = item_link(entry)
        description = clean_text(child_text(entry, ["description", "summary", "encoded"]))
        uid = child_text(entry, ["guid", "id"]) or link
        published = child_text(entry, ["pubdate", "published", "updated", "date"])
        if title and link and uid:
            result.append({
                "id": uid.strip(),
                "title": title,
                "description": description[:700],
                "link": link,
                "normalized_link": normalize_url(link),
                "source": source,
                "published": parse_date(published),
            })
    return result


def item_aliases(item):
    aliases = []
    for value in (item.get("id"), item.get("link"), item.get("normalized_link")):
        if value:
            aliases.append(value.strip())
    normalized = normalize_url(item.get("link", ""))
    if normalized:
        aliases.append(normalized)
    return list(dict.fromkeys(aliases))


def title_tokens(title):
    ignored = {
        "але", "або", "для", "від", "після", "перед", "через", "щодо",
        "цей", "ця", "це", "так", "що", "як", "вже", "ще", "про",
        "the", "and", "for", "with", "from", "this", "that",
    }
    return set(re.findall(r"[a-zа-яіїєґ0-9]{3,}", (title or "").lower())) - ignored


def title_similarity(left, right):
    a, b = title_tokens(left), title_tokens(right)
    if not a or not b:
        return 0.0
    overlap = len(a & b) / min(len(a), len(b))
    sequence = SequenceMatcher(None, " ".join(sorted(a)), " ".join(sorted(b))).ratio()
    return max(overlap, sequence)


def same_story(left, right, threshold=0.78):
    a, b = title_tokens(left), title_tokens(right)
    if len(a) < 3 or len(b) < 3:
        return False
    return title_similarity(left, right) >= threshold


def group_similar(items):
    groups = []
    for item in items:
        for group in groups:
            if any(same_story(item["title"], member["title"]) for member in group):
                group.append(item)
                break
        else:
            groups.append([item])
    for group in groups:
        group.sort(key=lambda item: item.get("published", 0), reverse=True)
    return groups


def is_old_title(title, history):
    current = title_tokens(title)
    if len(current) < 4:
        return False
    for old_title in history:
        previous = title_tokens(old_title)
        if len(previous) < 4:
            continue
        if len(current & previous) / min(len(current), len(previous)) >= 0.92:
            return True
    return False


def filter_new_groups(groups, seen, title_history):
    candidates = []
    duplicate_groups = []
    for group in groups:
        aliases = [alias for item in group for alias in item_aliases(item)]
        already_seen = any(alias in seen for alias in aliases)
        already_published_title = any(
            is_old_title(item["title"], title_history) for item in group
        )
        if already_seen or already_published_title:
            duplicate_groups.append(group)
        else:
            candidates.append(group)
    return candidates, duplicate_groups


def format_news(group):
    item = group[0]
    title = html.escape(item["title"][:220])
    description = item.get("description", "").strip()
    if not description or description.lower() == item["title"].lower():
        description = "Читайте подробиці в матеріалі першоджерела."
    description = html.escape(description[:650])
    link = html.escape(item["link"], quote=True)
    sources = sorted({member["source"] for member in group})
    source_line = ", ".join(html.escape(source) for source in sources[:4])
    return (
        f"<b>{title}</b>\n\n{description}\n\n"
        f"📰 {source_line}\n\n"
        f'<a href="{link}">Читати першоджерело</a>'
    )


def send_news(message):
    if not TOKEN or not CHANNEL:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN or CHANNEL_ID")
    payload = json.dumps({
        "chat_id": CHANNEL,
        "text": message,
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


def main():
    print("Telegram News Bot started")
    old_seen = load_json(SEEN_FILE, [])
    if not isinstance(old_seen, list):
        old_seen = []
    state = load_json(STATE_FILE, {})
    if not isinstance(state, dict):
        state = {}

    # Keep legacy RSS GUIDs/URLs intact so migration cannot repost old stories.
    seen_order = list(dict.fromkeys(
        [str(value) for value in old_seen if value]
        + [str(value) for value in state.get("seen_ids", []) if value]
    ))
    seen = set(seen_order)
    title_history = list(dict.fromkeys(
        [str(value) for value in state.get("seen_titles", []) if value]
    ))

    all_items = []
    for source, url in FEEDS:
        try:
            items = parse_feed(source, url)
            print(f"RSS OK | {source} | {len(items)} items")
            all_items.extend(items)
        except Exception as error:
            print(f"RSS ERROR | {source} | {str(error)[:250]}")

    if not all_items:
        print("No RSS items retrieved; state left unchanged.")
        return

    groups = group_similar(all_items)
    candidates, duplicate_groups = filter_new_groups(groups, seen, title_history)
    duplicate_count = len(duplicate_groups)

    # Learn alternate IDs/URLs for stories already published in earlier runs.
    for duplicate_group in duplicate_groups:
        for item in duplicate_group:
            for alias in item_aliases(item):
                if alias not in seen:
                    seen_order.append(alias)
                    seen.add(alias)

    candidates.sort(
        key=lambda group: max((item.get("published", 0) for item in group), default=0),
        reverse=True,
    )
    print(f"Fetched: {len(all_items)} | grouped stories: {len(groups)}")
    print(f"New stories: {len(candidates)} | duplicates skipped: {duplicate_count}")

    if not candidates:
        seen_order = seen_order[-MAX_SEEN:]
        state.update({
            "seen_ids": seen_order,
            "seen_titles": title_history[-MAX_TITLES:],
            "last_run": datetime.now(timezone.utc).isoformat(),
        })
        save_json(SEEN_FILE, seen_order)
        save_json(STATE_FILE, state)
        print("No new stories.")
        return

    # One post per 10-minute run prevents flooding the Telegram channel.
    group = candidates[0]
    result = send_news(format_news(group))

    # Only mark a story as published after Telegram confirms success.
    for item in group:
        for alias in item_aliases(item):
            if alias not in seen:
                seen_order.append(alias)
                seen.add(alias)
        title = item["title"].strip()
        if title and title not in title_history:
            title_history.append(title)

    seen_order = seen_order[-MAX_SEEN:]
    title_history = title_history[-MAX_TITLES:]
    save_json(SEEN_FILE, seen_order)
    state.update({
        "seen_ids": seen_order,
        "seen_titles": title_history,
        "last_run": datetime.now(timezone.utc).isoformat(),
        "last_message_id": result.get("result", {}).get("message_id"),
    })
    save_json(STATE_FILE, state)
    print(f"Published: {group[0]['title']}")
    print(f"Sources in group: {len({item['source'] for item in group})}")


if __name__ == "__main__":
    main()
