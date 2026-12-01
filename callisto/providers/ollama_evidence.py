"""Ollama Cloud chat and search adapter for nearby-site evidence."""

from typing import Literal

import httpx2
from pydantic import BaseModel, Field, ValidationError

from callisto.agents.site_evidence import (
    CHOICE_INSTRUCTIONS, MAX_SOURCE_LEADS, VERIFY_INSTRUCTIONS, EvidenceAttempt, EvidenceProviderError,
    EvidenceTask, EvidenceVerdict, SearchResults, SourceLead, TaskChoice, choice_context, choice_tool,
    evidence_query, verify_context,
)

DEFAULT_MODEL = "gpt-oss:20b"
_API = "https://ollama.com/api"


class _Function(BaseModel):
    name: Literal["choose_evidence_task"]
    arguments: TaskChoice


class _ToolCall(BaseModel):
    function: _Function


class _Message(BaseModel):
    role: Literal["assistant"]
    tool_calls: list[_ToolCall] = Field(min_length=1, max_length=1)


class _ChatResponse(BaseModel):
    done: Literal[True]
    message: _Message


class OllamaEvidence:
    def __init__(self, client: httpx2.Client, api_key: str, model: str = DEFAULT_MODEL) -> None:
        self.client = client
        self.api_key = api_key
        self.model = model

    def _request[Response: BaseModel](self, endpoint: str, payload: dict, schema: type[Response]) -> Response:
        try:
            response = self.client.post(
                f"{_API}/{endpoint}", headers={"Authorization": f"Bearer {self.api_key}"}, json=payload,
            )
            response.raise_for_status()
            return schema.model_validate_json(response.content)
        except (httpx2.HTTPError, ValidationError) as exc:
            raise EvidenceProviderError(f"Ollama {endpoint} request failed") from exc

    def choose(self, options: dict[int, EvidenceTask], history: list[EvidenceAttempt]) -> int:
        result = self._request("chat", {
            "model": self.model,
            "stream": False,
            "think": "low",
            "options": {"num_predict": 1024},
            "messages": [
                {"role": "system", "content": CHOICE_INSTRUCTIONS + " Respond with exactly one tool call."},
                {"role": "user", "content": choice_context(options, history, include_evidence=True)},
            ],
            "tools": [choice_tool(options)],
        }, _ChatResponse)
        return result.message.tool_calls[0].function.arguments.task_id

    def search(self, task: EvidenceTask) -> list[SourceLead]:
        result = self._request("web_search", {
            "query": evidence_query(task), "max_results": MAX_SOURCE_LEADS,
        }, SearchResults)
        return result.source_leads()

    def verify(self, task: EvidenceTask, page_texts: dict[str, str]) -> EvidenceVerdict | None:
        try:
            response = self.client.post(
                f"{_API}/chat", headers={"Authorization": f"Bearer {self.api_key}"}, json={
                    "model": self.model,
                    "stream": False,
                    "think": "low",
                    "format": EvidenceVerdict.model_json_schema(),
                    "options": {"num_predict": 512},
                    "messages": [
                        {"role": "system", "content": VERIFY_INSTRUCTIONS},
                        {"role": "user", "content": verify_context(task, page_texts)},
                    ],
                },
            )
            response.raise_for_status()
            payload = response.json()
            return EvidenceVerdict.model_validate_json(payload["message"]["content"])
        except (httpx2.HTTPError, ValidationError, ValueError, KeyError, TypeError):
            return None
