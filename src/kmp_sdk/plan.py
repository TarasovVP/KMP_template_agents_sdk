"""The planner's structured output: what to change, where, and the commit message."""
from dataclasses import dataclass, field

from .reports import ReportError

PLATFORMS = ("android", "ios", "desktop", "web")
_NULLABLE_STRING = {"type": ["string", "null"]}

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "contract_change": {"type": "boolean", "description": "true if the shared contract (public API) changes"},
        "shared_task": {**_NULLABLE_STRING, "description": "task for the shared agent, or null if shared does not change"},
        "platform_tasks": {
            "type": "object",
            "properties": {p: {**_NULLABLE_STRING, "description": f"task for the {p} agent, or null if it needs no edit"}
                           for p in PLATFORMS},
            "required": list(PLATFORMS),
            "additionalProperties": False,
        },
        "commit_message": {"type": "string", "description": "one commit message (subject, optionally a body)"},
        "rationale": {"type": "string", "description": "why this split: what changes where and what is skipped"},
    },
    "required": ["contract_change", "shared_task", "platform_tasks", "commit_message", "rationale"],
    "additionalProperties": False,
}
PLAN_OUTPUT_FORMAT = {"type": "json_schema", "schema": PLAN_SCHEMA}


@dataclass(frozen=True)
class Plan:
    contract_change: bool
    shared_task: str | None
    platform_tasks: dict[str, str | None]
    commit_message: str
    rationale: str

    @classmethod
    def from_data(cls, data) -> "Plan":
        if not isinstance(data, dict):
            raise ReportError(f"plan must be a JSON object, got {type(data).__name__}")
        extra = set(data) - set(PLAN_SCHEMA["properties"])
        missing = [k for k in PLAN_SCHEMA["required"] if k not in data]
        if extra or missing:
            raise ReportError(f"plan fields: unexpected {sorted(extra)}, missing {missing}")
        if not isinstance(data["contract_change"], bool):
            raise ReportError("contract_change must be a boolean")
        tasks = data["platform_tasks"]
        if not isinstance(tasks, dict) or set(tasks) != set(PLATFORMS):
            raise ReportError(f"platform_tasks must have exactly the keys {PLATFORMS}")
        for value in (data["shared_task"], *tasks.values()):
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ReportError("a task must be a non-empty string or null")
        for key in ("commit_message", "rationale"):
            if not isinstance(data[key], str) or not data[key].strip():
                raise ReportError(f"{key} must be a non-empty string")
        if data["contract_change"] != (data["shared_task"] is not None):
            raise ReportError("shared_task must be set exactly when contract_change is true")
        if data["shared_task"] is None and not any(tasks.values()):
            raise ReportError("the plan has no task for any agent")
        return cls(data["contract_change"], data["shared_task"], dict(tasks), data["commit_message"].strip(),
                   data["rationale"])

    def to_dict(self) -> dict:
        return {"contract_change": self.contract_change, "shared_task": self.shared_task,
                "platform_tasks": dict(self.platform_tasks), "commit_message": self.commit_message,
                "rationale": self.rationale}
