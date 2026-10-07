"""
Requirement → Prompt Pipeline builder (S1-04)
=============================================

Bu modül LLM çağırmaz ve Master Agent'a dokunmaz. Yalnızca kullanıcının
girdiği proje açıklamasından, ajanlara sırayla gönderilecek prompt'ları üretir:

    1. database-agent    → veri modeli / şema
    2. backend-agent     → API (1. adımın çıktısını kullanır)
    3. frontend-agent    → arayüz (2. adımın API sözleşmesini kullanır)
    4. integration-agent → parçaları birleştirir (1-3 çıktıları)

Önceki adımların çıktıları henüz bilinmediği için prompt'lara yer tutucu
konur:  {{database.output}}, {{backend.output}}, {{frontend.output}}
Master Agent ileride bir adımı çalıştırınca bu yer tutucuları gerçek
çıktıyla değiştirip sonraki ajana gönderir (bkz. fill_placeholders).
"""

from __future__ import annotations

import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Dict, List

# ---------------------------------------------------------------------------
# Sabitler
# ---------------------------------------------------------------------------

NAME_MIN, NAME_MAX = 3, 120
DESCRIPTION_MIN, DESCRIPTION_MAX = 30, 50_000
TECH_MAX = 200
NOTES_MAX = 5_000

PLACEHOLDER_RE = re.compile(r"\{\{(\w+)\.output\}\}")

# Adımların sırası ve bağımlılıkları tek yerde tanımlı
PIPELINE_ORDER = [
    {"stage": "database", "agent": "database-agent", "depends_on": []},
    {"stage": "backend", "agent": "backend-agent", "depends_on": ["database"]},
    {"stage": "frontend", "agent": "frontend-agent", "depends_on": ["backend"]},
    {"stage": "integration", "agent": "integration-agent",
     "depends_on": ["database", "backend", "frontend"]},
]


class ValidationError(ValueError):
    """Girdi doğrulama hatası; `errors` alan → mesaj sözlüğü taşır."""

    def __init__(self, errors: Dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


# ---------------------------------------------------------------------------
# Girdi modeli
# ---------------------------------------------------------------------------

@dataclass
class ProjectSpec:
    name: str
    description: str
    database_tech: str = ""
    backend_tech: str = ""
    frontend_tech: str = ""
    notes: str = ""

    @classmethod
    def from_dict(cls, data: dict) -> "ProjectSpec":
        if not isinstance(data, dict):
            raise ValidationError({"body": "JSON nesnesi bekleniyor"})

        def text(key: str) -> str:
            value = data.get(key, "")
            if value is None:
                return ""
            if not isinstance(value, str):
                raise ValidationError({key: "metin olmalı"})
            return value.strip()

        spec = cls(
            name=text("name"),
            description=text("description"),
            database_tech=text("database_tech"),
            backend_tech=text("backend_tech"),
            frontend_tech=text("frontend_tech"),
            notes=text("notes"),
        )
        spec.validate()
        return spec

    def validate(self) -> None:
        errors: Dict[str, str] = {}
        if not (NAME_MIN <= len(self.name) <= NAME_MAX):
            errors["name"] = f"Proje adı {NAME_MIN}-{NAME_MAX} karakter olmalı"
        if len(self.description) < DESCRIPTION_MIN:
            errors["description"] = f"Açıklama en az {DESCRIPTION_MIN} karakter olmalı"
        elif len(self.description) > DESCRIPTION_MAX:
            errors["description"] = f"Açıklama en fazla {DESCRIPTION_MAX} karakter olabilir"
        for key in ("database_tech", "backend_tech", "frontend_tech"):
            if len(getattr(self, key)) > TECH_MAX:
                errors[key] = f"En fazla {TECH_MAX} karakter"
        if len(self.notes) > NOTES_MAX:
            errors["notes"] = f"En fazla {NOTES_MAX} karakter"
        if errors:
            raise ValidationError(errors)


@dataclass
class PromptStep:
    step: int
    stage: str
    agent: str
    depends_on: List[str]
    placeholders: List[str]
    prompt: str
    expected_output: str


@dataclass
class PromptPipeline:
    requirement_id: str
    created_at: str
    project: Dict[str, str]
    steps: List[PromptStep] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Prompt şablonları (LLM'ler İngilizce prompt'la daha tutarlı kod üretir)
# ---------------------------------------------------------------------------

_OUTPUT_RULES = """\
## Output format (strict)
Respond with a single JSON object and nothing else (no markdown fences, no prose):
{
  "summary": "<2-4 sentences describing what you produced>",
  "files": [{"path": "<relative/path>", "content": "<full file content>"}],
  "handoff": <stage-specific object described below>,
  "assumptions": ["<any assumption you had to make>"]
}"""


def _tech_line(label: str, value: str) -> str:
    return f"- {label}: {value if value else 'not specified (choose a simple, widely used option and state it in assumptions)'}"


def _project_context(spec: ProjectSpec) -> str:
    parts = [
        "## Project",
        f"Name: {spec.name}",
        "",
        "### Requirement document",
        '"""',
        spec.description,
        '"""',
        "",
        "### Technology preferences",
        _tech_line("Database", spec.database_tech),
        _tech_line("Backend", spec.backend_tech),
        _tech_line("Frontend", spec.frontend_tech),
    ]
    if spec.notes:
        parts += ["", "### Additional notes", spec.notes]
    return "\n".join(parts)


def _database_prompt(spec: ProjectSpec) -> str:
    return f"""\
You are the DATABASE AGENT in a distributed multi-agent software team.
You are the first agent in the pipeline: the backend and frontend agents will build on your output.

{_project_context(spec)}

## Your task
1. Identify every entity, attribute and relationship implied by the requirement document.
2. Design a normalized relational schema (primary keys, foreign keys, NOT NULL, UNIQUE, CHECK constraints).
3. Write the schema as plain SQL in `db/schema.sql`, plus `db/seed.sql` with a few realistic rows.
4. Do not write application code; that is other agents' job.

{_OUTPUT_RULES}

"handoff" for this stage:
{{
  "entities": [{{"name": "...", "table": "...", "fields": [{{"name": "...", "type": "...", "constraints": "..."}}]}}],
  "relationships": ["<table_a>.<col> -> <table_b>.<col> (1:N)"]
}}"""


def _backend_prompt(spec: ProjectSpec) -> str:
    return f"""\
You are the BACKEND AGENT in a distributed multi-agent software team.
The database agent has already designed the schema; you must use it exactly (do not rename tables or columns).

{_project_context(spec)}

## Output of the database agent
{{{{database.output}}}}

## Your task
1. Implement a REST API that covers every use case in the requirement document.
2. Use the database schema above; put data access in a separate module from the route handlers.
3. Validate input and return proper HTTP status codes and JSON error bodies.
4. Put all configuration (DB path/URL, port) in environment variables with sensible defaults.

{_OUTPUT_RULES}

"handoff" for this stage is the API contract the frontend agent will use:
{{
  "base_url": "/api",
  "endpoints": [{{"method": "GET|POST|PUT|DELETE", "path": "/...", "request_body": {{}}, "response": {{}}, "description": "..."}}],
  "run_command": "<how to start the server>"
}}"""


def _frontend_prompt(spec: ProjectSpec) -> str:
    return f"""\
You are the FRONTEND AGENT in a distributed multi-agent software team.
The backend agent has already defined the API; call only the endpoints in its contract.

{_project_context(spec)}

## Output of the backend agent (API contract in "handoff")
{{{{backend.output}}}}

## Your task
1. Build the user interface for every user-facing feature in the requirement document.
2. Call the API endpoints exactly as defined in the contract (same paths, methods and field names).
3. Show loading and error states; validate forms before sending.
4. Keep the API base URL in a single configurable constant.

{_OUTPUT_RULES}

"handoff" for this stage:
{{
  "pages": [{{"route": "/...", "purpose": "...", "endpoints_used": ["GET /api/..."]}}],
  "run_command": "<how to serve the frontend>"
}}"""


def _integration_prompt(spec: ProjectSpec) -> str:
    return f"""\
You are the INTEGRATION AGENT in a distributed multi-agent software team.
You receive the outputs of the database, backend and frontend agents and must merge them into one working application.

{_project_context(spec)}

## Output of the database agent
{{{{database.output}}}}

## Output of the backend agent
{{{{backend.output}}}}

## Output of the frontend agent
{{{{frontend.output}}}}

## Your task
1. Produce the final project folder structure and place every file from the three agents in it.
2. Check consistency: table/column names used by the backend exist in the schema; endpoints used by the frontend exist in the API contract (path, method, field names).
3. Fix small mismatches yourself (e.g. a renamed field) and list every fix. List problems you cannot fix as conflicts.
4. Add the glue files needed to run the whole system (README.md with setup/run steps, env example, dependency file).

{_OUTPUT_RULES}

"handoff" for this stage:
{{
  "tree": ["<every file path in the final project>"],
  "fixes": ["<what you changed and why>"],
  "conflicts": [{{"between": "backend|frontend|database", "problem": "...", "suggested_owner": "<agent>"}}],
  "run_steps": ["<step 1>", "<step 2>"]
}}"""


_BUILDERS = {
    "database": (_database_prompt, "Şema (db/schema.sql, db/seed.sql) + varlık/ilişki listesi"),
    "backend": (_backend_prompt, "API kodu + endpoint sözleşmesi (frontend bunu kullanır)"),
    "frontend": (_frontend_prompt, "Arayüz kodu + sayfa/endpoint eşleşmesi"),
    "integration": (_integration_prompt, "Birleşik proje ağacı, düzeltmeler, çakışmalar, çalıştırma adımları"),
}


# ---------------------------------------------------------------------------
# Genel API
# ---------------------------------------------------------------------------

def new_requirement_id(now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    return f"req-{now:%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def build_pipeline(spec: ProjectSpec, requirement_id: str | None = None) -> PromptPipeline:
    """Projeyi 4 sıralı prompt'a çevirir. LLM çağırmaz."""
    spec.validate()
    now = datetime.now(timezone.utc)
    pipeline = PromptPipeline(
        requirement_id=requirement_id or new_requirement_id(now),
        created_at=now.isoformat(timespec="seconds"),
        project=asdict(spec),
    )
    for index, item in enumerate(PIPELINE_ORDER, start=1):
        builder, expected = _BUILDERS[item["stage"]]
        prompt = builder(spec)
        pipeline.steps.append(
            PromptStep(
                step=index,
                stage=item["stage"],
                agent=item["agent"],
                depends_on=list(item["depends_on"]),
                placeholders=[f"{{{{{dep}.output}}}}" for dep in item["depends_on"]],
                prompt=prompt,
                expected_output=expected,
            )
        )
    return pipeline


def fill_placeholders(prompt: str, outputs: Dict[str, str]) -> str:
    """Master Agent için yardımcı: {{stage.output}} yer tutucularını gerçek çıktılarla doldurur.

    Eksik bir çıktı varsa KeyError fırlatır; böylece yarım prompt gönderilmez.
    """
    def replace(match: re.Match) -> str:
        stage = match.group(1)
        if stage not in outputs:
            raise KeyError(f"'{stage}' aşamasının çıktısı henüz yok")
        return outputs[stage]

    return PLACEHOLDER_RE.sub(replace, prompt)
