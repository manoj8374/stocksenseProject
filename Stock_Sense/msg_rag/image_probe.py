"""Try the image finder on real articles and show what it keeps and rejects.

    python image_probe.py                 # today's news articles (needs the .env keys)
    python image_probe.py URL [URL ...]   # specific article pages
    python image_probe.py --save DIR ...  # also save the kept images into DIR
"""
import argparse
import sys
from pathlib import Path

from images import select_images
from news_processor import fetch_article

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def todays_urls(limit: int):
    import apis

    if not apis.news_pipeline:
        sys.exit("News archive is not configured; pass article URLs instead.")
    return [a["link"] for a in apis.news_pipeline.fetch_articles()[:limit]]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("urls", nargs="*")
    parser.add_argument("--save", metavar="DIR", help="folder to save kept images into")
    parser.add_argument("--limit", type=int, default=12, help="articles to probe when no URLs are given")
    args = parser.parse_args()

    urls = args.urls or todays_urls(args.limit)
    save_dir = Path(args.save) if args.save else None
    if save_dir:
        save_dir.mkdir(parents=True, exist_ok=True)

    totals = {"articles": 0, "unreadable": 0, "candidates": 0, "kept": 0}
    for number, url in enumerate(urls, 1):
        article = fetch_article(url)
        totals["articles"] += 1
        print(f"\n[{number}] {url}")
        if not article["text"]:
            totals["unreadable"] += 1
            print("    page could not be read")
            continue
        kept, rejected = select_images(article["images"], referer=url)
        totals["candidates"] += len(article["images"])
        totals["kept"] += len(kept)
        print(f"    {len(article['images'])} candidates, {len(kept)} kept")
        for index, image in enumerate(kept, 1):
            hint = (image["caption"] or image["alt"])[:70]
            print(f"    KEEP  score {image['score']:.2f}  {image['width']}x{image['height']}  "
                  f"colours {image['colours']:>3}  {image['origin']:<7} {hint!r}")
            print(f"          {image['url'][:140]}")
            if save_dir:
                extension = {"image/png": "png", "image/webp": "webp"}.get(image["content_type"], "jpg")
                name = f"a{number:02d}_{index}_score{int(image['score'] * 100):03d}.{extension}"
                (save_dir / name).write_bytes(image["data"])
        for image in rejected:
            score = f"score {image['score']:.2f}  " if "score" in image else ""
            print(f"    drop  {score}{image['reason']}: {image['url'][:110]}")

    print(f"\n{totals['articles']} articles ({totals['unreadable']} unreadable), "
          f"{totals['candidates']} image candidates, {totals['kept']} kept")


if __name__ == "__main__":
    main()
