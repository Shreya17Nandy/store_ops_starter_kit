import json
import os
from dataclasses import dataclass
from typing import Any

import anthropic


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    tokens_in: int
    tokens_out: int


class MockLLMClient:
    """Deterministic stub for offline/zero-credit runs and reproducible evals."""

    def __init__(self, model: str = "mock-deterministic-v1") -> None:
        self.model = model
        self._turn = 0

    def chat(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 2048,
    ) -> LLMResponse:
        self._turn += 1
        user_text = ""
        for m in messages:
            if m.get("role") == "user" and isinstance(m.get("content"), str):
                user_text = m["content"].lower()

        if self._turn == 1:
            sql = (
                "SELECT product_id, SUM(revenue) AS rev, SUM(sessions) AS views "
                "FROM metrics GROUP BY product_id ORDER BY rev ASC LIMIT 5"
            )
            return LLMResponse(
                text="Running read-only SQL to inspect revenue and traffic trends.",
                tool_calls=[
                    ToolCall(
                        id="call_sql_1",
                        name="run_sql",
                        arguments={"sql": sql},
                    )
                ],
                tokens_in=120,
                tokens_out=45,
            )

        if self._turn == 2:
            if "out-of-stock" in user_text or "sku-019" in user_text or "discount" in user_text:
                proposals = [
                    ToolCall(
                        id="call_prop_oos",
                        name="propose_write_action",
                        arguments={
                            "tool_name": "update_price",
                            "args": {"product_id": "SKU-019", "price": 10.0, "reason": "test_oos_discount"},
                            "evidence": "Testing policy guard on SKU-019",
                            "reasoning": "Verify out-of-stock discount is blocked.",
                        },
                    )
                ]
            else:
                proposals = [
                    ToolCall(
                        id="call_prop_1",
                        name="propose_write_action",
                        arguments={
                            "tool_name": "update_status",
                            "args": {"product_id": "SKU-004", "status": "active", "reason": "restore_hidden_sku"},
                            "evidence": "SKU-004 shows zero recent orders despite flat category views.",
                            "reasoning": "Re-activate SKU-004 after human review.",
                        },
                    )
                ]
            return LLMResponse(
                text="Drafting grounded write proposal(s) for policy and HITL review.",
                tool_calls=proposals,
                tokens_in=180,
                tokens_out=85,
            )

        return LLMResponse(
            text=json.dumps(
                {
                    "summary": "Deterministic stub completed SQL diagnostics and queued write proposals for review.",
                    "mode": self.model,
                }
            ),
            tool_calls=[],
            tokens_in=90,
            tokens_out=40,
        )


class AnthropicLLMClient:
    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.model = model or os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5")
        resolved_key = api_key if api_key is not None else os.getenv("ANTHROPIC_API_KEY", "")
        provider = os.getenv("LLM_PROVIDER", "auto").strip().lower()

        if provider == "mock" or not resolved_key.strip():
            self._mock: MockLLMClient | None = MockLLMClient()
            self.client = None
        else:
            self._mock = None
            self.client = anthropic.Anthropic(api_key=resolved_key.strip())

    def chat(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int = 2048,
    ) -> LLMResponse:
        if self._mock is not None:
            return self._mock.chat(system=system, messages=messages, tools=tools, max_tokens=max_tokens)

        resp = self.client.messages.create(
            model=self.model,
            system=system,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
        )

        text_parts: list[str] = []
        tool_calls: list[ToolCall] = []

        for block in resp.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                tool_calls.append(
                    ToolCall(
                        id=block.id,
                        name=block.name,
                        arguments=dict(block.input or {}),
                    )
                )

        usage = getattr(resp, "usage", None)
        return LLMResponse(
            text="\n".join(text_parts).strip(),
            tool_calls=tool_calls,
            tokens_in=getattr(usage, "input_tokens", 0) or 0,
            tokens_out=getattr(usage, "output_tokens", 0) or 0,
        )

