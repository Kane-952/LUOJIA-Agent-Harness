"""Wire contracts shared by the API, policy store and model adapter."""

import hashlib
import json
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Id = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Hash = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Uuid = Annotated[
    str, StringConstraints(pattern=r"(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
]
IntentName = Literal["contact", "deadline", "procedure", "eligibility", "other"]
BASE = {"version": "baseline", "action": None}


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def utc_string(value):
    if not isinstance(value, str) or not value.endswith("Z") or "T" not in value:
        raise ValueError("expected an ISO UTC timestamp")
    return timestamp(datetime.fromisoformat(value[:-1] + "+00:00"))


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=timestamp, allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def require(condition, status, message):
    if not condition:
        raise Problem(status, message)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Actor(Contract):
    user: Id
    departments: list[Id] = Field(min_length=1)
    admin: bool = False

    def authorize(self, department):
        require(department in self.departments, 403, "无此部门权限")


class Ask(Contract):
    department: Id
    session: Id
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1800)]


class Feedback(Contract):
    traceId: Uuid
    eventId: Uuid
    type: Literal["like", "dislike", "correction", "followup", "copy"]
    text: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""


class Label(Contract):
    traceId: Uuid
    expected: list[Hash] = Field(max_length=8)


class MemoryRecord(Contract):
    department: Id
    layer: Literal["semantic", "organization"]
    key: Id
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=700)]
    type: Literal["preference", "glossary", "calendar", "faq"]
    expires: str
    _date = field_validator("expires")(utc_string)


class Clause(Contract):
    number: Short
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=3000)]


class Policy(Contract):
    # Field order is part of the historical manifest and citation digests.
    department: Id
    policy: Id
    version: Id
    previous: Id | None
    title: Short
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    effective: str
    expires: str | None = None
    sourceText: Annotated[str, StringConstraints(min_length=1, max_length=500000)] | None = None
    clauses: list[Clause] = Field(min_length=1, max_length=400)

    @field_validator("effective", "expires")
    @classmethod
    def normalize_date(cls, value):
        return utc_string(value) if value is not None else None

    @model_validator(mode="after")
    def validate_source(self):
        if self.expires and self.expires <= self.effective:
            raise ValueError("失效日期必须晚于生效日期")
        if len({c.number for c in self.clauses}) != len(self.clauses):
            raise ValueError("条款号重复")
        if self.sourceText is not None and any(c.text not in self.sourceText for c in self.clauses):
            raise ValueError("条款必须在原始文本中出现")
        return self


class Action(Contract):
    kind: Literal["Skill", "Hook", "Rule"]
    intent: IntentName
    terms: list[Short] = Field(default_factory=list, max_length=5)
    topK: int = Field(default=5, ge=1, le=12)
    template: Literal["clauses", "steps"] = "clauses"
    calendar: bool = False
    minEvidence: int = Field(default=1, ge=1, le=4)


class Intent(BaseModel):
    intent: IntentName


class Rewrite(BaseModel):
    queries: list[Short] = Field(max_length=4)
    entities: list[Short] = Field(max_length=6)


class Answer(BaseModel):
    citations: list[Hash] = Field(max_length=8)


class Verify(BaseModel):
    supported: bool
    relevant: bool


class Reflect(BaseModel):
    cause: Literal["retrieval", "intent", "generation", "knowledge_gap"]
    action: Action
