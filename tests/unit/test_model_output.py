"""Regression coverage for truncated reasoning completions and evidence excerpts."""

import json

import httpx
import pytest

from app.agents.nodes.generate import _extractive_fallback
from app.config.settings import Settings
from app.providers.deepseek import DeepSeekProvider


@pytest.mark.asyncio
async def test_truncated_completion_retries_with_more_budget_and_counts_both_calls():
    budgets = []

    def handle(request):
        budgets.append(json.loads(request.content)["max_tokens"])
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "length" if len(budgets) == 1 else "stop",
                        "message": {"content": "" if len(budgets) == 1 else '{"ok":true}'},
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 15},
            },
        )

    async with httpx.AsyncClient(
        base_url="https://model.example/v1",
        transport=httpx.MockTransport(handle),
    ) as client:
        provider = DeepSeekProvider(
            Settings(
                _env_file=None,
                deepseek_api_key="test",
                deepseek_min_json_tokens=1024,
            ),
            client=client,
        )
        result = await provider.generate(
            [{"role": "user", "content": "Return JSON."}],
            max_tokens=256,
            response_format={"type": "json_object"},
        )
    assert budgets == [1024, 2048]
    assert result.content == '{"ok":true}'
    assert result.usage.total_tokens == 30


def test_fallback_does_not_include_the_next_internal_evidence_header():
    answer = _extractive_fallback(
        "question",
        "[first_01] title\nFirst policy text.\n\n[next_02] Other title\nOther text.",
        "",
    )
    assert "> First policy text." in answer
    assert "[next_02]" not in answer
    assert "Other text" not in answer
