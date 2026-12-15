from __future__ import annotations

import sys
from pathlib import Path

for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import load_config
from app.dedupe import similarity
from app.parser import fetch_page, get_channel_title, parse_page


def main() -> None:
    config = load_config()
    channels = config.seed_channels
    all_posts = []
    for channel in channels:
        html = fetch_page(channel)
        posts = parse_page(html, channel)
        title = get_channel_title(html, channel)
        all_posts.extend(posts)
        print(f"{channel:20} {len(posts):3} posts  {title}")

    print(f"\nTotal: {len(all_posts)} posts\n")
    pairs = []
    for i, a in enumerate(all_posts):
        for b in all_posts[i + 1 :]:
            if a.channel == b.channel:
                continue
            score = similarity(a.text, b.text)
            if score >= 0.30:
                pairs.append((score, a, b))
    pairs.sort(key=lambda item: item[0], reverse=True)
    print(f"Cross-channel pairs >= 0.30: {len(pairs)}")
    for score, a, b in pairs[:15]:
        print(f"\n{score:.3f}  {a.channel}/{a.message_id}  <->  {b.channel}/{b.message_id}")
        print(f"  A: {a.text[:160]}")
        print(f"  B: {b.text[:160]}")


if __name__ == "__main__":
    main()
