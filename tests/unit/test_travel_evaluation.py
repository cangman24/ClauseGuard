"""Evaluation must isolate local state and keep execution separate from semantics."""

import json
from unittest.mock import AsyncMock

import pytest
from pydantic import SecretStr

from app.config.settings import Settings
from app.providers.deepseek import DeepSeekProvider
from eval.travel import run


@pytest.mark.asyncio
async def test_offline_travel_report_is_isolated_and_does_not_claim_model_accuracy(
    monkeypatch, tmp_path
):
    sentinel = tmp_path / "personal.db"
    sentinel.write_bytes(b"personal database must not be opened")
    settings = Settings(
        _env_file=None,
        deepseek_api_key=SecretStr("configured-key-must-not-be-used"),
        embedding_api_key=SecretStr("configured-embedding-key"),
        embedding_base_url="https://unused.invalid",
        database_url=f"sqlite+aiosqlite:///{sentinel}",
    )
    monkeypatch.setattr("eval.travel.Settings", lambda: settings)
    model = AsyncMock(side_effect=AssertionError("offline evaluation called a model"))
    monkeypatch.setattr(DeepSeekProvider, "generate", model)
    report = await run(task="all", llm=False)
    assert sentinel.read_bytes() == b"personal database must not be opened"
    model.assert_not_called()
    manifest = report["manifest"]
    assert manifest["dataset_role"] == "development_regression"
    assert len(manifest["policies"]) == 5
    assert len(manifest["source_sha256"]) == 64
    assert manifest["model"]["enabled"] is False
    assert "configured-key" not in json.dumps(report)
    assert "configured-embedding-key" not in json.dumps(report)
    assert report["routing"]["n"] == 12
    assert all(case["passed"] for case in report["routing"]["cases"])
    assert report["retrieval"]["n"] == 15
    assert report["retrieval"]["dense_backend"] == "hash-vector"
    answers = report["answers"]
    assert answers["n"] == 20
    assert answers["execution_checks_passed"]
    assert answers["semantic_accuracy"] is None
    assert all(case["manual_review"] == "pending" for case in answers["cases"])
    assert answers["answer_origins"]["deterministic_calculation"] >= 1
    assert "model_generation" not in answers["answer_origins"]
    assert answers["business"]["passed"]
    assert answers["business"]["submission_audit_count"] == 1
    assert report["generation"]["status"] == "skipped_without_llm"


@pytest.mark.asyncio
async def test_generation_requires_explicit_model_opt_in():
    with pytest.raises(ValueError, match="requires --llm"):
        await run(task="generation", llm=False)


@pytest.mark.asyncio
async def test_model_opt_in_requires_credentials(monkeypatch):
    monkeypatch.setattr(
        "eval.travel.Settings", lambda: Settings(_env_file=None, deepseek_api_key="")
    )
    with pytest.raises(ValueError, match="model key"):
        await run(task="all", llm=True)


def test_manifest_handles_image_without_git(monkeypatch):
    from eval.travel import DATASET, POLICIES, manifest

    def missing_git(*args, **kwargs):
        raise FileNotFoundError("git is not installed")

    monkeypatch.setattr("eval.travel.subprocess.run", missing_git)
    report = manifest(Settings(_env_file=None), DATASET, POLICIES, False)
    assert report["commit"] == "unavailable"
    assert report["working_tree_dirty"] is None
    assert len(report["source_sha256"]) == 64


def test_cli_preserves_report_but_exits_on_failed_automated_checks(monkeypatch, tmp_path):
    from eval import runner

    async def failed_run(**kwargs):
        return {"automated_checks_passed": False, "semantic_accuracy": None}

    output = tmp_path / "failed.json"
    monkeypatch.setattr("eval.travel.run", failed_run)
    monkeypatch.setattr(runner, "REPORT_DIR", tmp_path)
    monkeypatch.setattr("sys.argv", ["eval.runner", "--profile", "travel", "--output", str(output)])
    with pytest.raises(SystemExit, match="1"):
        runner.main()
    assert json.loads(output.read_text())["automated_checks_passed"] is False


def test_cli_handles_non_unicode_console_without_corrupting_saved_report(monkeypatch, tmp_path):
    import io

    from eval import runner

    async def unicode_run(**kwargs):
        return {"automated_checks_passed": True, "answer": "差旅回答"}

    output = tmp_path / "unicode.json"
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="ascii")
    monkeypatch.setattr("eval.travel.run", unicode_run)
    monkeypatch.setattr(runner, "REPORT_DIR", tmp_path)
    monkeypatch.setattr("sys.argv", ["eval.runner", "--profile", "travel", "--output", str(output)])
    monkeypatch.setattr("sys.stdout", stream)
    runner.main()
    stream.flush()
    assert b"\\u5dee" in buffer.getvalue()
    assert json.loads(output.read_text(encoding="utf-8"))["answer"] == "差旅回答"
