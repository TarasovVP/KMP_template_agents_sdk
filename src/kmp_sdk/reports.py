"""Run reports: the structured report of an agent, and its validation."""
import json
from dataclasses import dataclass, field

STATUSES = ("done", "blocked")


class ReportError(ValueError):
    """The agent did not produce a valid report."""


# Sent to the SDK as output_format; the Claude Code CLI makes the model answer with this shape.
REPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": list(STATUSES),
                   "description": "done: the task is complete and verified; blocked: it is not (say why in notes)"},
        "summary": {"type": "string", "description": "what was done, in a few sentences"},
        "files_changed": {"type": "array", "items": {"type": "string"},
                          "description": "paths of the files you changed, relative to your project directory"},
        "notes": {"type": "array", "items": {"type": "string"},
                  "description": "verification results, risks, and anything not done with who should do it"},
    },
    "required": ["status", "summary", "files_changed", "notes"],
    "additionalProperties": False,
}
OUTPUT_FORMAT = {"type": "json_schema", "schema": REPORT_SCHEMA}


@dataclass(frozen=True)
class AgentReport:
    status: str
    summary: str
    files_changed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @classmethod
    def from_data(cls, data) -> "AgentReport":
        """Validate a decoded JSON value against REPORT_SCHEMA; raise ReportError if it does not fit."""
        if not isinstance(data, dict):
            raise ReportError(f"report must be a JSON object, got {type(data).__name__}")
        extra = set(data) - set(REPORT_SCHEMA["properties"])
        if extra:
            raise ReportError(f"unexpected report fields: {sorted(extra)}")
        missing = [key for key in REPORT_SCHEMA["required"] if key not in data]
        if missing:
            raise ReportError(f"missing report fields: {missing}")
        if data["status"] not in STATUSES:
            raise ReportError(f"status must be one of {STATUSES}, got {data['status']!r}")
        if not isinstance(data["summary"], str) or not data["summary"].strip():
            raise ReportError("summary must be a non-empty string")
        for key in ("files_changed", "notes"):
            value = data[key]
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ReportError(f"{key} must be a list of strings")
        return cls(data["status"], data["summary"], list(data["files_changed"]), list(data["notes"]))

    @classmethod
    def from_json(cls, text: str) -> "AgentReport":
        try:
            data = json.loads(text)
        except (TypeError, json.JSONDecodeError) as error:
            raise ReportError(f"report is not valid JSON: {error}") from error
        return cls.from_data(data)

    def to_dict(self) -> dict:
        return {"status": self.status, "summary": self.summary,
                "files_changed": list(self.files_changed), "notes": list(self.notes)}
