"""Tests for GitHub repo fetching and LinkedIn post templates."""

from __future__ import annotations

import base64
import json

import pytest

from linkedin_publisher.client import MAX_COMMENTARY_CHARS
from linkedin_publisher.github_source import GitHubRepoError, fetch_public_repo
from linkedin_publisher.http import HttpResponse
from linkedin_publisher.templates import format_catalog_post, format_repo_post


class StubGitHubTransport:
    def __init__(self, responses: list[HttpResponse]) -> None:
        self.responses = list(responses)

    def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        return self.responses.pop(0)


def test_fetch_public_repo_refuses_private_repo() -> None:
    transport = StubGitHubTransport(
        [
            HttpResponse(
                status_code=200,
                headers={},
                body=json.dumps({"name": "secret-repo", "private": True}).encode("utf-8"),
            )
        ]
    )
    with pytest.raises(GitHubRepoError, match="private"):
        fetch_public_repo("SchemedCoder", "secret-repo", transport=transport)


def test_fetch_public_repo_extracts_clean_readme_highlights() -> None:
    readme_md = """# Market MLOps
![badge](https://img.shields.io/badge/python-3.12-blue)

- **DuckDB 2.0+** for zero-server SQL feature engineering
- [MLflow 3.18](https://mlflow.org) backed by `PostgreSQL 16`
- tiny

```bash
pytest -v
```
"""
    encoded = base64.b64encode(readme_md.encode("utf-8")).decode("ascii")
    transport = StubGitHubTransport(
        [
            HttpResponse(
                status_code=200,
                headers={},
                body=json.dumps(
                    {
                        "name": "market-mlops-phase1",
                        "private": False,
                        "html_url": "https://github.com/SchemedCoder/market-mlops-phase1",
                        "description": "End-to-end MLOps pipeline with DuckDB and MLflow",
                        "language": "Python",
                        "topics": ["mlops", "mlflow"],
                        "homepage": "",
                        "stargazers_count": 3,
                        "default_branch": "main",
                    }
                ).encode("utf-8"),
            ),
            HttpResponse(
                status_code=200,
                headers={},
                body=json.dumps({"content": encoded}).encode("utf-8"),
            ),
        ]
    )
    info = fetch_public_repo("SchemedCoder", "market-mlops-phase1", transport=transport)
    assert info.highlights == (
        "DuckDB 2.0+ for zero-server SQL feature engineering",
        "MLflow 3.18 backed by PostgreSQL 16",
    )
    post = format_repo_post(info)
    assert "https://github.com/SchemedCoder/market-mlops-phase1" in post
    assert "#MLOps" in post
    assert len(post) <= MAX_COMMENTARY_CHARS


def test_format_catalog_post_clamps_long_text_within_3000_chars() -> None:
    text = format_catalog_post(
        title="Very Long Project",
        summary="A" * 4000,
        repo_url="https://github.com/SchemedCoder/skillforge-ai",
        highlights=["Point 1", "Point 2"],
        hashtags=["MLOps", "MLOps", "GenAI", "Data Engineering"],
    )
    assert len(text) <= MAX_COMMENTARY_CHARS
    assert "https://github.com/SchemedCoder/skillforge-ai" in text
    assert "#DataEngineering" in text
