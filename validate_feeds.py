import sys
import bot

successes = 0
failures = 0

for source, url in bot.FEEDS:
    try:
        items = bot.parse_feed(source, url)
        if not items:
            raise RuntimeError("feed returned zero parseable items")
        successes += 1
        print(f"FEED OK | {source} | {len(items)} items | {url}")
    except Exception as error:
        failures += 1
        print(f"FEED FAIL | {source} | {type(error).__name__}: {error} | {url}")

print(f"FEED SUMMARY | passed={successes} | failed={failures} | total={len(bot.FEEDS)}")
if successes == 0:
    sys.exit("All RSS feeds failed validation.")
