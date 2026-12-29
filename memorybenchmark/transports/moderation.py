"""Identify the affected stage of a blocked Responses stream without its content."""

STAGES = ("prompt", "generation", "tool_call", "tool_response", "commentary")


def _has_block(checks):
    if not isinstance(checks, dict):
        return False
    for check in checks.values():
        outputs = check.get("outputs") if isinstance(check, dict) else None
        if isinstance(outputs, list) and any(
            isinstance(row, dict) and row.get("is_blocked") is True for row in outputs
        ):
            return True
    return False


class ResponseModeration:
    """Keep only stage names, scoped to a single response in one physical attempt."""

    def __init__(self):
        self._response_id = None
        self._blocked = set()

    def observe(self, event):
        kind = event.get("type")
        if kind == "response.created":
            response = event.get("response")
            self._response_id = (
                response.get("id") if isinstance(response, dict) else None
            )
            self._blocked.clear()
        elif (
            kind == "response.metadata"
            and isinstance(self._response_id, str)
            and self._response_id
            and event.get("response_id") == self._response_id
        ):
            metadata = event.get("metadata")
            if not isinstance(metadata, dict):
                return
            checks = metadata.get("openai_chatgpt_moderation_metadata")
            if isinstance(checks, dict):
                self._blocked.update(s for s in STAGES if _has_block(checks.get(s)))

    def failure_fields(self, event):
        error = event.get("error")
        if (
            self._blocked
            and event.get("type") == "error"
            and event.get("response_id", self._response_id) == self._response_id
            and isinstance(error, dict)
            and error.get("code") == "invalid_request_error"
            and error.get("message") == "Request blocked."
        ):
            return {"provider_blocked_stages": sorted(self._blocked)}
        return {}
