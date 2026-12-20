"""Retrieval eval: does search find the right article for each test question?

Loads the frozen archive into an in-memory Qdrant, then runs the app's real search code
(NewsPipeline.search) on every test case that names expected articles. No cloud, no LLM.

Scores, per category and overall:
  recall@k   share of questions where an expected article is in the top k results
  MRR        mean of 1/rank of the first expected article (1.0 = always first, 0 = never found)
  precision  share of the returned articles that are expected ones (meaningful for "broad" cases)
Off-topic cases pass when search returns nothing.

Run:   python evals/run_retrieval.py --label baseline
Try:   python evals/run_retrieval.py --text-min 0.3 --label text-cap-0.30
Each run is saved under evals/results/ so two runs can be compared later.
"""

import argparse
import collections
import datetime
import json
import logging
import pathlib
import sys
import uuid

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
logging.disable(logging.WARNING)

import news_processor as app  # noqa: E402
from qdrant_client import QdrantClient  # noqa: E402
from qdrant_client.models import PointStruct  # noqa: E402

KS = (1, 3, 8)


def build_pipeline(rows: list) -> app.NewsPipeline:
    """The app's pipeline, pointed at an in-memory copy of the frozen archive.

    Each chunk is embedded again from its text. The model is deterministic, so the vectors
    are the same ones the live database holds.
    """
    embedder = app.EmbeddingModel()
    handler = app.QdrantHandler(None, "", "eval", client=QdrantClient(":memory:"))
    vectors = embedder.get_embeddings([row["chunk"] for row in rows])
    handler.upsert_points([
        PointStruct(id=row.get("id") or str(uuid.uuid4()), vector=[float(x) for x in vector],
                    payload={k: v for k, v in row.items() if k != "id"})
        for row, vector in zip(rows, vectors)
    ])
    pipeline = app.NewsPipeline.__new__(app.NewsPipeline)  # search needs only these two parts
    pipeline.embedder, pipeline.qdrant = embedder, handler
    return pipeline


def score_case(case: dict, results: list, articles: dict) -> dict:
    relevant = {link for name in case["expected_articles"] for link in articles[name]}
    found = [r["link"] for r in results]
    out = {"id": case["id"], "category": case["category"], "question": case["question"],
           "returned": len(found), "top": [(r["title"][:60], r["score"]) for r in results[:3]]}
    if not relevant:  # off topic: the right result is nothing
        out["passed"] = not found
        return out
    rank = next((i + 1 for i, link in enumerate(found) if link in relevant), None)
    out["rank"] = rank
    out["reciprocal_rank"] = 1 / rank if rank else 0.0
    out["precision"] = sum(link in relevant for link in found) / len(found) if found else 0.0
    for k in KS:
        out[f"hit@{k}"] = bool(rank and rank <= k)
    out["passed"] = out[f"hit@{KS[-1]}"]
    return out


def summarise(rows: list) -> dict:
    ranked = [r for r in rows if "rank" in r]
    negatives = [r for r in rows if "rank" not in r]
    summary = {"cases": len(rows)}
    if ranked:
        for k in KS:
            summary[f"recall@{k}"] = sum(r[f"hit@{k}"] for r in ranked) / len(ranked)
        summary["mrr"] = sum(r["reciprocal_rank"] for r in ranked) / len(ranked)
        summary["precision"] = sum(r["precision"] for r in ranked) / len(ranked)
    if negatives:
        summary["returned_nothing"] = sum(r["passed"] for r in negatives) / len(negatives)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--testset", default=str(HERE / "testset_2026-12-09.json"))
    parser.add_argument("--label", default="run", help="name for this run, used in the results file")
    parser.add_argument("--limit", type=int, default=8, help="articles requested per question (the app uses 8)")
    parser.add_argument("--text-min", type=float, help="override TEXT_SCORE_MIN")
    parser.add_argument("--image-min", type=float, help="override IMAGE_SCORE_MIN")
    args = parser.parse_args()
    if args.text_min is not None:
        app.TEXT_SCORE_MIN = args.text_min
    if args.image_min is not None:
        app.IMAGE_SCORE_MIN = args.image_min

    path = pathlib.Path(args.testset)
    testset = json.loads(path.read_text(encoding="utf-8"))
    archive = json.loads((path.parent / testset["archive"]).read_text(encoding="utf-8"))
    pipeline = build_pipeline(archive)

    rows = []
    for case in testset["cases"]:
        if case["expected_articles"] is None:
            continue  # retrieval is not scored for this case
        results = pipeline.search(case["question"], date=testset["date"], limit=args.limit)
        rows.append(score_case(case, results, testset["articles"]))

    config = {"label": args.label, "limit": args.limit, "text_score_min": app.TEXT_SCORE_MIN,
              "image_score_min": app.IMAGE_SCORE_MIN, "embedding_model": pipeline.embedder.model_name,
              "testset": path.name, "chunks": len(archive)}
    by_category = collections.defaultdict(list)
    for row in rows:
        by_category[row["category"]].append(row)
    summary = {name: summarise(group) for name, group in sorted(by_category.items())}
    summary["ALL"] = summarise(rows)

    print(f"Retrieval eval '{args.label}': {len(rows)} cases, top {args.limit} articles, "
          f"text cap {app.TEXT_SCORE_MIN}, image cap {app.IMAGE_SCORE_MIN}\n")
    pct = lambda s, key: f"{s[key] * 100:5.0f}%" if key in s else "     -"
    print(f"{'category':<14}{'cases':>6}" + "".join(f"{'recall@' + str(k):>10}" for k in KS) + f"{'MRR':>8}{'precision':>11}{'nothing':>9}")
    for name, s in summary.items():
        mrr = f"{s['mrr']:8.2f}" if "mrr" in s else "       -"
        print(f"{name:<14}{s['cases']:>6}" + "".join(f"{pct(s, f'recall@{k}'):>10}" for k in KS)
              + mrr + f"{pct(s, 'precision'):>11}{pct(s, 'returned_nothing'):>9}")

    failed = [r for r in rows if not r["passed"]]
    low = [r for r in rows if r["passed"] and r.get("rank", 1) > 3]
    print(f"\nFailed ({len(failed)}):")
    for r in failed:
        print(f"  {r['id']:<24} {r['question'][:60]}")
        print(f"      returned {r['returned']} articles; top: " + "; ".join(f"{t} ({s})" for t, s in r["top"][:2]))
    print(f"\nFound, but below rank 3 ({len(low)}):")
    for r in low:
        print(f"  {r['id']:<24} rank {r['rank']}   {r['question'][:60]}")

    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out = out_dir / f"retrieval_{stamp}_{args.label}.json"
    out.write_text(json.dumps({"config": config, "summary": summary, "cases": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved {out.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
