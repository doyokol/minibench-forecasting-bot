"""Thin Metaculus API client (based on the official metac-bot-template).

API base: https://www.metaculus.com/api
Auth:     Authorization: Token <METACULUS_TOKEN>   (the *bot* account's token)

Reads work without a token; forecasts/comments require the bot token.
"""

from __future__ import annotations

import time
from typing import Any, Iterator, Optional

import requests

API_BASE_URL = "https://www.metaculus.com/api"
FORECAST_TYPES = ["binary", "multiple_choice", "numeric", "discrete", "date"]


class MetaculusClient:
    def __init__(self, token: Optional[str] = None, timeout: int = 30):
        self.token = token
        self.timeout = timeout
        self.session = requests.Session()

    def _headers(self) -> dict:
        return {"Authorization": f"Token {self.token}"} if self.token else {}

    def _get(self, path: str, params: Optional[dict] = None) -> dict:
        resp = self.session.get(
            f"{API_BASE_URL}{path}",
            params=params,
            headers=self._headers(),
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(f"GET {path} -> {resp.status_code}: {resp.text[:500]}")
        return resp.json()

    def _post(self, path: str, payload: Any) -> dict:
        if not self.token:
            raise RuntimeError("Cannot POST without a Metaculus bot token.")
        resp = self.session.post(
            f"{API_BASE_URL}{path}",
            json=payload,
            headers=self._headers(),
            timeout=self.timeout,
        )
        if not resp.ok:
            raise RuntimeError(f"POST {path} -> {resp.status_code}: {resp.text[:500]}")
        return resp.json() if resp.content else {}

    # ------------------------------------------------------------------ reads
    def list_open_posts(
        self, tournament: str | int, page_size: int = 50
    ) -> Iterator[dict]:
        """Yield all currently-open posts of a tournament (paginated)."""
        offset = 0
        while True:
            data = self._get(
                "/posts/",
                params={
                    "limit": page_size,
                    "offset": offset,
                    "forecast_type": ",".join(FORECAST_TYPES),
                    "tournaments": [tournament],
                    "statuses": "open",
                    "include_description": "true",
                },
            )
            results = data.get("results", [])
            yield from results
            if not data.get("next") or not results:
                return
            offset += len(results)
            time.sleep(0.3)

    def get_post(self, post_id: int) -> dict:
        return self._get(f"/posts/{post_id}/")

    # ----------------------------------------------------------------- writes
    def post_forecast(self, question_id: int, forecast_payload: dict) -> dict:
        """Submit one forecast. Payload comes from forecasting.build_payload()."""
        return self._post(
            "/questions/forecast/",
            [{"question": question_id, "source": "api", **forecast_payload}],
        )

    def post_private_comment(self, post_id: int, text: str) -> dict:
        """Bot-tournament rules require a private comment (the rationale)
        on every question the bot forecasts."""
        return self._post(
            "/comments/create/",
            {
                "text": text,
                "parent": None,
                "included_forecast": True,
                "is_private": True,
                "on_post": post_id,
            },
        )


def iter_questions(post: dict) -> Iterator[dict]:
    """Yield the question dicts contained in a post (single or group)."""
    if post.get("question"):
        yield post["question"]
    for sub in post.get("group_of_questions") or []:
        yield sub
