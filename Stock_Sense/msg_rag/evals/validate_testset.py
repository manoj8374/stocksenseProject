"""Check a test set against its frozen archive, before any eval is run on it.

A test set is only useful if its expected answers are really in the data. This script
proves that, with no network and no model:

  * every case has a unique id, a known category and known router categories
  * every article and image name points at something that exists in the archive
  * every expected fact is actually written in one of the expected articles
    (for image cases: in the data read from one of the expected images)
  * "unanswerable" cases really are unanswerable: their subject is absent from the archive

Run:  python evals/validate_testset.py [evals/testset_2026-12-09.json]
"""

import collections
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).parent
ROUTES = {"stock_price", "stock_news", "market_news", "commodity", "crypto", "gdp", "general", "none"}
CATEGORIES = {"text_fact", "image_fact", "broad", "routed_elsewhere", "off_topic", "unanswerable", "variant"}
# Subject words that must not occur anywhere in the archive, per unanswerable case.
ABSENT = {"una-suzlon": ["suzlon"], "una-monsoon": ["monsoon"], "una-lic-results": ["lic", "life insurance corp"]}


def norm(text: str) -> str:
    """Lower case, with the odd hyphens and spaces news sites use made plain."""
    text = text.replace("‑", "-").replace("‐", "-").replace("–", "-").replace(" ", " ")
    return re.sub(r"\s+", " ", text).lower()


def load(path: pathlib.Path):
    testset = json.loads(path.read_text(encoding="utf-8"))
    rows = json.loads((path.parent / testset["archive"]).read_text(encoding="utf-8"))
    article_text, image_text = collections.defaultdict(str), {}
    for row in rows:
        if row.get("type") == "image":
            data = " ".join(f"{p['label']} {p['value']}" for p in row.get("data_points", []))
            image_text[row["image_sha1"]] = norm(f"{row.get('image_description', '')} {data}")
        else:
            article_text[row["link"]] += " " + norm(row.get("chunk", ""))
    return testset, article_text, image_text


def validate(path: pathlib.Path) -> list:
    testset, article_text, image_text = load(path)
    problems = []
    for name, links in testset["articles"].items():
        problems += [f"articles.{name}: not in archive: {link}" for link in links if link not in article_text]
    for name, hashes in testset["images"].items():
        problems += [f"images.{name}: not in archive: {sha}" for sha in hashes if sha not in image_text]
    everything = " ".join(article_text.values()) + " " + " ".join(image_text.values())

    seen = set()
    for case in testset["cases"]:
        cid = case["id"]
        bad = lambda message: problems.append(f"{cid}: {message}")
        if cid in seen:
            bad("duplicate id")
        seen.add(cid)
        if case["category"] not in CATEGORIES:
            bad(f"unknown category {case['category']}")
        if not case["expected_route"] or set(case["expected_route"]) - ROUTES:
            bad(f"unknown route in {case['expected_route']}")
        articles, images = case["expected_articles"] or [], case["expected_images"] or []
        for name in articles:
            if name not in testset["articles"]:
                bad(f"unknown article name {name}")
        for name in images:
            if name not in testset["images"]:
                bad(f"unknown image name {name}")
        if case["expected_facts"] and not articles:
            bad("has expected facts but no expected article to find them in")
        if not case["should_answer"] and case["expected_facts"]:
            bad("should not be answered, yet lists expected facts")

        # Where may the facts come from? Image cases: the image data. Others: the article text.
        if images:
            sources = [image_text.get(sha, "") for name in images for sha in testset["images"].get(name, [])]
        else:
            sources = [article_text.get(link, "") for name in articles for link in testset["articles"].get(name, [])]
        for fact in case["expected_facts"]:
            spellings = fact if isinstance(fact, list) else [fact]
            if not any(norm(s) in source for s in spellings for source in sources):
                bad(f"fact {fact!r} is not in any expected {'image' if images else 'article'}")

        for word in ABSENT.get(cid, []):
            if re.search(rf"\b{re.escape(word)}\b", everything):  # whole word, so "lic" does not match "public"
                bad(f"meant to be unanswerable, but the archive mentions {word!r}")
    return problems


if __name__ == "__main__":
    target = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "testset_2026-12-09.json"
    testset, article_text, image_text = load(target)
    found = validate(target)
    counts = collections.Counter(case["category"] for case in testset["cases"])
    print(f"{target.name}: {len(testset['cases'])} cases for {testset['date']} "
          f"({len(article_text)} articles, {len(image_text)} images in the archive)")
    for category, count in sorted(counts.items()):
        print(f"  {category:<18} {count}")
    used = {name for case in testset["cases"] for name in case["expected_articles"] or []}
    unused = sorted(set(testset["articles"]) - used)
    if unused:
        print(f"  articles no case points at: {', '.join(unused)}")
    if found:
        print(f"\n{len(found)} problem(s):")
        for line in found:
            print("  -", line)
        sys.exit(1)
    print("\nAll expected answers are present in the archive.")
