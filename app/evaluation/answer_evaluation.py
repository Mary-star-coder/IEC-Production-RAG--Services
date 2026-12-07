
def evaluate_answer(
    answer,
    retrieved_chunks,
    citations,
    abstained,
    answer_source=None,
    web_sources=None,
):
    """
    Check answer structure and source availability.

    These checks do not prove semantic faithfulness; generation uses a
    separate grounded prompt and citations identify the supplied sources.
    """

    if abstained:
        checks = {
            "abstention_message_present": bool(answer.strip()),
            "citations_empty": len(citations) == 0,
        }

        return {
            "passed": all(checks.values()),
            "checks": checks,
            "evaluation_type": "abstention_handling",
        }

    web_sources = web_sources or []
    source_texts = [
        chunk.get("text", "").strip()
        for chunk in retrieved_chunks
    ]
    citations_present = (
        len(web_sources) > 0
        if answer_source == "web"
        else len(citations) > 0
    )

    checks = {
        "answer_not_empty": bool(answer.strip()),
        "citations_present": citations_present,
        "retrieved_sources_present": (
            bool(web_sources) if answer_source == "web" else bool(source_texts)
        ),
    }

    return {
        "passed": all(checks.values()),
        "checks": checks,
        "evaluation_type": "answer_completeness",
    }
