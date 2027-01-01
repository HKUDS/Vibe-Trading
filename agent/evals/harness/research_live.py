"""Opt-in live comparison of isolated model roles on public synthetic questions."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from time import monotonic

import yaml

from .research_arms import ARMS, BUDGET, CASES, evaluate, fingerprint, packet

PROMPTS = {
    "lead": 'Make the final independent decision. Return only JSON {"answer": value}. Advice may be wrong.',
    "financial": "Independently analyze facts, dates, entity and evidence. Give your proposed answer and a short justification.",
    "valuation": "Independently check calculations and decision criteria. Give a proposed answer and a short justification.",
    "reviewer": "Critique these two analyses for contradictions and unsupported assumptions. Recommend an answer.",
}


def run_cell(client, model, rates, path, key, arm):
    """Record a single tool-free role comparison, retaining partial usage on error.

    Args:
        client: OpenAI-compatible chat client with retries disabled.
        model: Requested model ID.
        rates: Estimated CNY prices per million tokens.
        path: Empty output directory for this question and arm.
        key: Public question ID.
        arm: One of the three fixed role configurations.
    """
    started = monotonic()
    task = json.dumps(packet(key))
    log = []

    def call(role, context=""):
        deadline = BUDGET["seconds"] - (monotonic() - started)
        if deadline <= 1:
            raise TimeoutError
        instruction = PROMPTS[role]
        r = client.chat.completions.create(
            model=model,
            messages=[
                dict(role="system", content=instruction + " Be concise, under 60 words."),
                dict(role="user", content=task + context),
            ],
            max_tokens=512,
            temperature=0,
            extra_body={"thinking": {"type": "disabled"}},
            timeout=min(65, deadline - 1),
        )
        u = r.usage
        h = getattr(u.prompt_tokens_details, "cached_tokens", 0) or 0
        price = (
            float(rates["input"]) * (u.prompt_tokens - h)
            + h * float(rates["cache_read"])
            + u.completion_tokens * float(rates["output"])
        ) / 1e6
        content = r.choices[0].message.content or ""
        log.append(
            dict(
                role=role,
                model=r.model,
                answer=content,
                input=u.prompt_tokens,
                cached=h,
                output=u.completion_tokens,
                cny=price,
            )
        )
        if r.model != model or not 0 <= h <= u.prompt_tokens or sum(i["cny"] for i in log) > 1:
            raise ValueError("model, usage or budget mismatch")
        return content

    try:
        notes = ""
        if arm != "single":
            with ThreadPoolExecutor(2) as pool:
                notes = "\nAdvisor notes:\n" + "\n".join(pool.map(call, ["financial", "valuation"]))
            if arm == "team":
                notes += "\nReview: " + call("reviewer", notes)
        out = call("lead", notes)
        answer = json.loads(out.strip().removeprefix("```json").removesuffix("```"))
        if not isinstance(answer, dict) or "answer" not in answer:
            raise ValueError("invalid answer")
        receipt = dict(
            task_sha256=fingerprint(key),
            model=model,
            roles=ARMS[arm],
            seconds=round(monotonic() - started, 3),
            tokens=sum(i["input"] + i["output"] for i in log),
            cny=round(sum(i["cny"] for i in log), 9),
            estimate=True,
        )
        (path / "answer.json").write_text(json.dumps(answer, allow_nan=False))
        (path / "receipt.json").write_text(json.dumps(receipt))
    finally:
        (path / "calls.json").write_text(json.dumps(log))


def main():
    """Run explicitly requested synthetic model calls and export project receipts."""
    from openai import OpenAI

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--live", action="store_true", required=True, help="Send up to 96 billed requests")
    args = parser.parse_args()
    model = os.environ["LANGCHAIN_MODEL_NAME"]
    rates = yaml.safe_load(Path(__file__).with_name("research_prices.yaml").read_text())[model]
    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"], base_url=os.environ["OPENAI_BASE_URL"], max_retries=0)
    root = args.directory
    root.mkdir(parents=True, exist_ok=False)

    def record(pair):
        key, arm = pair
        path = root / key / arm
        path.mkdir(parents=True)
        try:
            run_cell(client, model, rates, path, key, arm)
        except Exception as error:
            (path / "failure.txt").write_text(type(error).__name__)
            return key, arm, {}
        return key, arm, {k: json.loads((path / (k + ".json")).read_text()) for k in ("answer", "receipt")}

    results = {}
    with ThreadPoolExecutor(2) as pool:
        for key, arm, cell in pool.map(record, [(k, a) for k in CASES for a in ARMS]):
            results.setdefault(key, {})[arm] = cell
    (root / "import.json").write_text(json.dumps(dict(schema="desk-comparison/v1", input=results)))
    print(json.dumps(evaluate(root), indent=2))


if __name__ == "__main__":
    main()
