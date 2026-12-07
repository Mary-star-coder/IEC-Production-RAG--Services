"""Measure web-search routing and agent latency on labeled golden questions."""

import argparse
import json
import statistics
import time
from pathlib import Path

import httpx


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATASET_PATH = PROJECT_ROOT / "app" / "evaluation" / "golden_dataset.json"


def evaluate(
    api_url: str,
    token: str,
    document_ids: list[str] | None,
) -> dict:
    with DATASET_PATH.open(encoding="utf-8") as dataset_file:
        dataset = json.load(dataset_file)
    questions = [
        item for item in dataset if "expected_web_search" in item
    ]
    if len(questions) < 12:
        raise ValueError("The golden dataset must include 12 agentic questions.")

    results = []
    with httpx.Client(
        base_url=api_url.rstrip("/"),
        headers={"Authorization": f"Bearer {token}"},
        timeout=120.0,
    ) as client:
        for item in questions:
            started_at = time.perf_counter()
            response = client.post(
                "/api/questions/ask",
                json={
                    "question": item["question"],
                    "top_k": 5,
                    "document_ids": document_ids,
                },
            )
            request_latency_ms = (time.perf_counter() - started_at) * 1000
            response.raise_for_status()
            answer = response.json()
            results.append({
                "id": item["id"],
                "question": item["question"],
                "expected_web_search": item["expected_web_search"],
                "expected_answer_source": item["expected_answer_source"],
                "web_search_performed": answer["web_search_performed"],
                "answer_source": answer["answer_source"],
                "agent_latency_ms": answer["agent_latency_ms"],
                "web_search_latency_ms": answer["web_search_latency_ms"],
                "request_latency_ms": round(request_latency_ms, 2),
                "cache_hit": answer["cache_hit"],
            })

    uncached = [result for result in results if not result["cache_hit"]]
    fresh_routed = [
        result
        for result in uncached
        if result["expected_web_search"] is not None
    ]
    route_correct = sum(
        result["web_search_performed"] == result["expected_web_search"]
        for result in fresh_routed
    )
    source_correct = sum(
        result["answer_source"] == result["expected_answer_source"]
        for result in uncached
    )
    fresh_doc_answers = [
        result["agent_latency_ms"]
        for result in uncached
        if not result["web_search_performed"]
    ]
    fresh_search_answers = [
        result["agent_latency_ms"]
        for result in uncached
        if result["web_search_performed"]
    ]
    fresh_search_latencies = [
        result["web_search_latency_ms"]
        for result in uncached
        if result["web_search_performed"]
    ]

    def average(values: list[float]) -> float | None:
        return round(statistics.mean(values), 2) if values else None

    extra_latency = None
    if fresh_doc_answers and fresh_search_answers:
        extra_latency = round(
            statistics.mean(fresh_search_answers)
            - statistics.mean(fresh_doc_answers),
            2,
        )

    return {
        "question_count": len(results),
        "uncached_question_count": len(uncached),
        "cached_question_count": len(results) - len(uncached),
        "routing_accuracy": (
            round(route_correct / len(fresh_routed), 4)
            if fresh_routed
            else None
        ),
        "routing_correct": route_correct,
        "routing_evaluated": len(fresh_routed),
        "answer_source_accuracy": (
            round(source_correct / len(uncached), 4) if uncached else None
        ),
        "answer_source_correct": source_correct,
        "answer_source_evaluated": len(uncached),
        "mean_document_agent_latency_ms": average(fresh_doc_answers),
        "mean_search_agent_latency_ms": average(fresh_search_answers),
        "estimated_extra_search_latency_ms": extra_latency,
        "mean_web_search_request_latency_ms": average(fresh_search_latencies),
        "cases": results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", required=True, help="Base URL of the FastAPI service.")
    parser.add_argument("--token", required=True, help="Supabase access token.")
    parser.add_argument(
        "--document-id",
        action="append",
        dest="document_ids",
        help="Limit retrieval to a document ID; repeat for multiple documents.",
    )
    args = parser.parse_args()
    print(json.dumps(
        evaluate(args.api_url, args.token, args.document_ids),
        indent=2,
    ))


if __name__ == "__main__":
    main()
