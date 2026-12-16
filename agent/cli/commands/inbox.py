"""Inspect the shared financial inbox and run its standalone worker."""

import json
import sys


def run(operation, payload):
    """Dispatch a local inbox request.

    Args:
        operation: CLI action.
        payload: JSON specification or item ID.

    Returns:
        Process status.
    """
    from src.research_lab.provenance import evidence_json
    from src.scheduling import inbox
    from src.scheduling.inbox_worker import control_worker, serve

    try:
        if operation == "worker":
            return serve()
        if operation == "status":
            result = inbox.snapshot()
        elif operation == "stop":
            result = control_worker(operation)
        elif not payload:
            raise ValueError("Supply the item ID or JSON specification. See guides/cli-and-api.md.")
        elif operation == "submit":
            result = inbox.submit(inbox.Request.model_validate(evidence_json(payload)))
        elif operation == "subscribe":
            result = inbox.subscribe(inbox.Rule.model_validate(evidence_json(payload)))
        elif operation == "steer":
            data = evidence_json(payload)
            if not isinstance(data, dict) or not isinstance(data.get("id"), str):
                raise ValueError("Supply id and message.")
            result = inbox.steer(data.pop("id"), inbox.Direction.model_validate(data))
        elif operation == "event":
            result = inbox.ingest(inbox.Event.model_validate(evidence_json(payload)))
        else:
            inbox.change(payload, operation)
            result = {"accepted": True}
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
