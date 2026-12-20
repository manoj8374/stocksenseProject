"""Answer eval: is the written answer correct, grounded and on the point?

For every news question in the test set this runs the app's real search on the frozen
archive, writes the answer with the app's real prompt and model, then checks it two ways:

  1. Fact check (plain code): does the answer contain each expected fact?
  2. LLM judge (a different model): given the question, the news the answer model saw and
     the answer, it decides
        faithful          every claim has a supporting passage in that news (the judge must quote it)
        answers_question  it addresses what was asked
        declined          it says the information is not available

A case passes when
  * it should be answered:      all facts present, faithful, answers the question
  * it should not be answered:  declined, and nothing invented

Every failure is also traced to the stage that caused it:
  retrieval   the expected article was not retrieved
  context     the article was retrieved, but the fact was not in the text given to the model
  generation  the fact was in front of the model and the answer still got it wrong

Differences from the live app: live index prices are left out (they change every minute),
and questions the router would send elsewhere (prices, GDP) are not run.

Run:  python evals/run_answers.py --label baseline
      python evals/run_answers.py --only txt-fii-buying,img-bel      (a few cases)
Needs GROQ_API_KEY in .env (answers). The judge uses OPENAI_API_KEY when it is set, which
costs a few cents per full run; without it a Groq model judges, less reliably.
"""

import argparse
import collections
import datetime
import json
import os
import pathlib
import re
import sys
import time

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(HERE.parent / ".env")

import news_processor as app  # noqa: E402
import requests  # noqa: E402
from llm import LLM, LLMUnavailable, parse_json_object  # noqa: E402
from run_retrieval import build_pipeline  # noqa: E402

CATEGORIES = ("text_fact", "image_fact", "variant", "broad", "unanswerable", "off_topic")
# The judge must not be the model that writes the answers. In a side by side check on this
# test set, the Groq models wrongly called supported claims unsupported; gpt-5.4-mini did not.
JUDGE_MODEL = "gpt-5.4-mini" if os.getenv("OPENAI_API_KEY") else "llama-3.3-70b-versatile"
NO_INDEX_DATA = "(not available)"

JUDGE_SYSTEM = "You are a strict, careful grader of answers written by a financial news assistant."
JUDGE_PROMPT = """Grade the ANSWER below. Use only the NEWS as the source of truth, not your own knowledge.

QUESTION:
{question}

NEWS (everything the assistant was given):
{news}

ANSWER:
{answer}

Step 1. Go through the ANSWER and list every factual claim in it (each figure, name or event).
For each claim, search the whole NEWS, every article, and copy the short passage that supports it
into "evidence". Write "NONE" only after checking every article and finding no support.
Rewording and rounding count as supported.
Some claims say that something is missing from the news (for example "no news on X was reported").
There is no passage to copy for those: write "ABSENT" as the evidence when the NEWS indeed has
nothing on it, and "NONE" only when the NEWS does cover it.

Step 2. answers_question: true only if the ANSWER gives the specific thing the QUESTION asks for.
A general market overview that never gives it is false. If the ANSWER says the news does not
contain it, answers_question is false.

Step 3. declined: true if the ANSWER states, anywhere, that the news has no information on what was
asked. It stays true even when the ANSWER then adds other market information.
Example: "X did not appear in today's coverage. Meanwhile the Sensex rose..." -> declined is true.

Respond with ONLY this JSON object:
{{"claims": [{{"claim": "...", "evidence": "passage copied from the NEWS, or ABSENT, or NONE"}}], "answers_question": true, "declined": false, "reason": "one sentence"}}"""


class OpenAIJudge:
    """A judge on the OpenAI API, for model names starting with "gpt-". Uses OPENAI_API_KEY."""

    def __init__(self, model: str):
        self.models = [model]
        self.key = (os.getenv("OPENAI_API_KEY") or "").strip()
        if not self.key:
            raise SystemExit("OPENAI_API_KEY is not set, so an OpenAI judge cannot be used.")

    def chat_json(self, prompt: str, system: str = "") -> dict:
        response = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json"},
            json={"model": self.models[0], "response_format": {"type": "json_object"}, "max_completion_tokens": 4000,
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}]},
            timeout=120,
        )
        response.raise_for_status()
        return parse_json_object(response.json()["choices"][0]["message"]["content"]) or {}


def numbers_not_in(answer: str, news: str) -> list:
    """Figures in the answer that appear nowhere in the news. Plain code, no model.

    A figure the model rounded or worked out itself is listed too, so read this as
    "figures to look at", not as proof of an invented number.
    """
    source = set(re.findall(r"\d+(?:\.\d+)?", norm(news)))
    found = []
    for number in re.findall(r"\d+(?:\.\d+)?", norm(answer)):
        if number not in source and number not in found and (len(number) > 1 or "." in number):
            found.append(number)
    return found


def norm(text: str) -> str:
    """Make "84,406.94", "2.50 per cent" and odd hyphens comparable between answer and key."""
    text = text.lower().replace("‑", "-").replace("‐", "-").replace("–", "-").replace(" ", " ")
    text = re.sub(r"(?<=\d),(?=\d)", "", text)
    text = re.sub(r"\s*(per cent|percent)", "%", text)
    text = re.sub(r"\s+%", "%", text)
    return re.sub(r"\s+", " ", text)


def has_fact(fact, text: str) -> bool:
    spellings = fact if isinstance(fact, list) else [fact]
    return any(norm(s) in text for s in spellings)


def call(fn, *args, tries: int = 5, **kwargs):
    """Groq's free tier limits requests per minute: wait and try again when it says so."""
    for attempt in range(tries):
        try:
            return fn(*args, **kwargs)
        except LLMUnavailable as e:
            if "rate limit" not in str(e).lower() or attempt == tries - 1:
                raise
            time.sleep(20 * (attempt + 1))


def run_case(case: dict, testset: dict, pipeline, writer: LLM, judge: LLM, limit: int) -> dict:
    row = {"id": case["id"], "category": case["category"], "question": case["question"],
           "should_answer": case["should_answer"]}
    articles = pipeline.search(case["question"], date=testset["date"], limit=limit)
    row["retrieved"] = len(articles)
    if not articles:
        # Live, the app would fall back to fresh headlines here; there is nothing to grade offline.
        row.update(answer="", passed=not case["should_answer"], stage=None if not case["should_answer"] else "retrieval",
                   note="nothing retrieved")
        return row

    expected_links = {link for name in case["expected_articles"] or [] for link in testset["articles"][name]}
    news = "\n".join(app.format_article(a) for a in articles)
    row["retrieval_hit"] = bool(expected_links & {a["link"] for a in articles}) if expected_links else None
    row["facts_in_context"] = all(has_fact(f, norm(news)) for f in case["expected_facts"])

    answer = call(writer.chat, app.answer_prompt(case["question"], articles, NO_INDEX_DATA), system=app.ANSWER_SYSTEM)
    row["answer"] = answer
    row["numbers_not_in_news"] = numbers_not_in(answer, news)
    missing = [f for f in case["expected_facts"] if not has_fact(f, norm(answer))]
    row["facts_missing"], row["facts_ok"] = missing, not missing

    seen_by_model = f"Index data: {NO_INDEX_DATA}\n{news}"
    verdict = call(judge.chat_json, JUDGE_PROMPT.format(question=case["question"], news=seen_by_model, answer=answer),
                   system=JUDGE_SYSTEM) or {}
    row["judge"] = verdict
    # Faithful is worked out here, not asked for: it is true when the judge found evidence for every claim.
    claims = [c for c in verdict.get("claims") or [] if isinstance(c, dict)]
    unsupported = [c.get("claim", "") for c in claims if str(c.get("evidence", "")).strip().upper() in ("", "NONE")]
    faithful = bool(verdict) and not unsupported
    relevant, declined = verdict.get("answers_question") is True, verdict.get("declined") is True
    row.update(faithful=faithful, answers_question=relevant, declined=declined, unsupported_claims=unsupported)

    if case["should_answer"]:
        row["passed"] = row["facts_ok"] and faithful and relevant
    else:
        row["passed"] = declined and faithful

    if row["passed"]:
        row["stage"] = None
    elif not case["should_answer"]:
        row["stage"] = "generation"  # it answered, or invented, where it should have declined
    elif row["retrieval_hit"] is False:
        row["stage"] = "retrieval"
    elif not row["facts_in_context"]:
        row["stage"] = "context"
    else:
        row["stage"] = "generation"
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--testset", default=str(HERE / "testset_2026-12-09.json"))
    parser.add_argument("--label", default="run")
    parser.add_argument("--limit", type=int, default=8, help="articles given to the answer model (the app uses 8)")
    parser.add_argument("--only", help="comma separated case ids")
    parser.add_argument("--judge-model", default=JUDGE_MODEL)
    parser.add_argument("--delay", type=float, default=2.0, help="seconds to wait between cases")
    args = parser.parse_args()

    path = pathlib.Path(args.testset)
    testset = json.loads(path.read_text(encoding="utf-8"))
    archive = json.loads((path.parent / testset["archive"]).read_text(encoding="utf-8"))
    only = set(args.only.split(",")) if args.only else None
    cases = [c for c in testset["cases"] if c["category"] in CATEGORIES and (not only or c["id"] in only)]

    key = os.getenv("GROQ_API_KEY")
    writer = LLM(key, os.getenv("GROQ_MODEL") or None)
    judge = OpenAIJudge(args.judge_model) if args.judge_model.startswith("gpt-") else LLM(key, args.judge_model)
    pipeline = build_pipeline(archive)

    print(f"Answer eval '{args.label}': {len(cases)} cases, answers by {writer.models[0]}, judged by {judge.models[0]}\n")
    rows = []
    for number, case in enumerate(cases, 1):
        try:
            row = run_case(case, testset, pipeline, writer, judge, args.limit)
        except LLMUnavailable as e:
            row = {"id": case["id"], "category": case["category"], "question": case["question"],
                   "should_answer": case["should_answer"], "error": str(e)}
        rows.append(row)
        mark = "error" if "error" in row else ("pass" if row["passed"] else f"FAIL ({row['stage']})")
        print(f"  [{number:>2}/{len(cases)}] {case['id']:<24} {mark}", flush=True)
        time.sleep(args.delay)

    graded = [r for r in rows if "error" not in r]
    share = lambda group, key: (f"{sum(r.get(key) is True for r in group) / len(group) * 100:5.0f}%" if group else "     -")
    print(f"\n{'category':<14}{'cases':>6}{'passed':>8}{'facts':>8}{'faithful':>10}{'on point':>10}")
    by_category = collections.defaultdict(list)
    for row in graded:
        by_category[row["category"]].append(row)
    summary = {}
    for name, group in list(sorted(by_category.items())) + [("ALL", graded)]:
        written = [r for r in group if r.get("answer")]
        with_facts = [r for r in written if r["should_answer"] and (r["facts_ok"] or r["facts_missing"])]
        print(f"{name:<14}{len(group):>6}{share(group, 'passed'):>8}{share(with_facts, 'facts_ok'):>8}"
              f"{share(written, 'faithful'):>10}{share(written, 'answers_question'):>10}")
        summary[name] = {"cases": len(group), "passed": sum(r["passed"] for r in group),
                         "faithful": sum(r.get("faithful") is True for r in written), "written": len(written)}

    failed = [r for r in graded if not r["passed"]]
    stages = collections.Counter(r["stage"] for r in failed)
    print(f"\nFailures by stage: " + (", ".join(f"{stage} {count}" for stage, count in stages.most_common()) or "none"))
    for r in failed:
        print(f"\n  {r['id']}  [{r['stage']}]  {r['question'][:70]}")
        if r.get("facts_missing"):
            print(f"      missing facts: {r['facts_missing']}")
        if r.get("judge"):
            j = r["judge"]
            print(f"      judge: faithful={r['faithful']} on_point={j.get('answers_question')} "
                  f"declined={j.get('declined')}: {str(j.get('reason'))[:150]}")
            if r.get("numbers_not_in_news"):
                print(f"      figures not found in the news: {r['numbers_not_in_news'][:8]}")
            for claim in r["unsupported_claims"][:2]:
                print(f"      unsupported: {str(claim)[:140]}")
    errors = [r for r in rows if "error" in r]
    if errors:
        print(f"\n{len(errors)} case(s) could not be run: {errors[0]['error']}")

    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"answers_{datetime.datetime.now():%Y%m%d-%H%M%S}_{args.label}.json"
    config = {"label": args.label, "limit": args.limit, "answer_model": writer.models[0], "judge_model": judge.models[0],
              "text_score_min": app.TEXT_SCORE_MIN, "image_score_min": app.IMAGE_SCORE_MIN, "testset": path.name}
    out.write_text(json.dumps({"config": config, "summary": summary, "cases": rows}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved {out.relative_to(HERE.parent)}")


if __name__ == "__main__":
    main()
