"""GET /api/cost-model (T-013): coefficients, R², the low-confidence flag and the last fit time."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from surplus.api.app import create_app
from surplus.api.auth import load_or_create_token
from surplus.clock import FakeClock
from surplus.collector.service import COST_MODEL_REFIT_EVERY, Collector
from surplus.collector.store import save_cost_model
from surplus.config import Paths, Settings
from surplus.domain.models import FIVE_HOUR, SEVEN_DAY, TokenCounts
from surplus.predictor.cost_model import FAMILIES, MIN_WINDOWS, R2_THRESHOLD, FitWindow, fit_cost_model

from conftest import T0

BASE = "http://127.0.0.1:8765"
OPUS = 1e-5


@pytest.fixture
def client(paths: Paths, clock: FakeClock) -> Iterator[TestClient]:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url=BASE) as c:
        token = load_or_create_token(paths.api_token_file)
        assert c.get(f"/auth?token={token}", follow_redirects=False).status_code == 303
        yield c


def _collector(client: TestClient) -> Collector:
    collector = client.app.state.collector  # type: ignore[attr-defined]
    assert isinstance(collector, Collector)
    return collector


def _windows(bucket: str, n: int) -> list[FitWindow]:
    return [
        FitWindow(bucket, T0, T0, OPUS * 100 * k, {"opus": TokenCounts(input=100 * k)})
        for k in range(1, n + 1)
    ]


def test_requires_auth(paths: Paths, clock: FakeClock) -> None:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url=BASE) as c:
        assert c.get("/api/cost-model").status_code == 401


def test_empty_before_any_fit(client: TestClient) -> None:
    body = client.get("/api/cost-model").json()
    assert body["fits"] == []
    assert body["last_fit_at"] is None
    assert body["next_fit_at"] is None
    assert body["r2_threshold"] == R2_THRESHOLD
    assert body["min_windows"] == MIN_WINDOWS
    assert body["refit_every_hours"] == COST_MODEL_REFIT_EVERY.total_seconds() / 3600


def test_reports_latest_fit_per_bucket(client: TestClient, clock: FakeClock) -> None:
    collector = _collector(client)
    with collector.sm.begin() as session:
        save_cost_model(session, fit_cost_model(SEVEN_DAY, _windows(SEVEN_DAY, 3), clock))
        save_cost_model(session, fit_cost_model(FIVE_HOUR, _windows(FIVE_HOUR, 2), clock))
    clock.advance(timedelta(hours=1))
    with collector.sm.begin() as session:
        save_cost_model(session, fit_cost_model(FIVE_HOUR, _windows(FIVE_HOUR, 10), clock))

    body = client.get("/api/cost-model").json()
    assert [f["bucket"] for f in body["fits"]] == [FIVE_HOUR, SEVEN_DAY]
    five, week = body["fits"]

    # The newer 5-hour fit wins: enough windows, exact data → trustworthy.
    assert five["n_windows"] == 10
    assert five["low_confidence"] is False
    assert five["r2"] == pytest.approx(1.0)
    assert five["weights"]["input"] == 1.0
    coefs = {c["family"]: c for c in five["coefficients"]}
    assert [c["family"] for c in five["coefficients"]] == ["haiku", "sonnet", "opus", "other"]
    assert coefs["opus"]["source"] == "fit"
    assert coefs["opus"]["pct_per_weighted_token"] == pytest.approx(OPUS, rel=1e-6)
    assert coefs["opus"]["n_windows"] == 10
    assert coefs["haiku"]["source"] == "prior"

    # Too few windows: flagged, with the reason.
    assert week["low_confidence"] is True
    assert any("only 3 windows" in r for r in week["reasons"])
    assert five["dropped_windows"] == 0
    assert week["dropped_windows"] == 0

    latest = T0 + timedelta(hours=1)
    assert body["last_fit_at"].startswith(latest.isoformat()[:19])
    assert body["next_fit_at"].startswith((latest + COST_MODEL_REFIT_EVERY).isoformat()[:19])


def test_reports_windows_left_out_for_invisible_usage(client: TestClient, clock: FakeClock) -> None:
    windows = _windows(SEVEN_DAY, 12)
    marked = [replace(w, invisible_pct=0.5 if k < 2 else 0.0) for k, w in enumerate(windows)]
    with _collector(client).sm.begin() as session:
        save_cost_model(session, fit_cost_model(SEVEN_DAY, marked, clock, drop_invisible=True))

    (week,) = client.get("/api/cost-model").json()["fits"]
    assert week["n_windows"] == 10
    assert week["dropped_windows"] == 2
    assert "dropped 2 windows with measured invisible usage" in week["reasons"]


def test_last_fit_counts_attempts_that_stored_nothing(client: TestClient, clock: FakeClock) -> None:
    assert _collector(client).refit_cost_models() == []
    body = client.get("/api/cost-model").json()
    assert body["fits"] == []
    assert body["last_fit_at"].startswith(T0.isoformat()[:19])


# ------------------------------------------------------------------ GET /api/cost-model/history (T-029)


def test_history_requires_auth(paths: Paths, clock: FakeClock) -> None:
    app = create_app(paths, Settings(), clock, background=False)
    with TestClient(app, base_url=BASE) as c:
        assert c.get("/api/cost-model/history").status_code == 401


def test_history_is_empty_before_any_fit(client: TestClient) -> None:
    body = client.get("/api/cost-model/history").json()
    assert body == {"days": 90, "r2_threshold": R2_THRESHOLD, "buckets": []}


def test_history_lists_every_fit_per_bucket_oldest_first(client: TestClient, clock: FakeClock) -> None:
    collector = _collector(client)
    for n in (3, 9, 10):  # the first fit has too few windows, the later ones are trusted
        with collector.sm.begin() as session:
            save_cost_model(session, fit_cost_model(SEVEN_DAY, _windows(SEVEN_DAY, n), clock))
            save_cost_model(session, fit_cost_model(FIVE_HOUR, _windows(FIVE_HOUR, n), clock))
        clock.advance(timedelta(days=1))

    body = client.get("/api/cost-model/history").json()
    assert [b["bucket"] for b in body["buckets"]] == [FIVE_HOUR, SEVEN_DAY]
    for bucket in body["buckets"]:
        fits = bucket["fits"]
        assert [f["n_windows"] for f in fits] == [3, 9, 10]
        assert [f["low_confidence"] for f in fits] == [True, False, False]
        assert [f["fitted_at"][:10] for f in fits] == [
            (T0 + timedelta(days=d)).date().isoformat() for d in range(3)
        ]
        assert any("only 3 windows" in r for r in fits[0]["reasons"])
        # Each fit keeps its own four coefficients.
        assert all([c["family"] for c in f["coefficients"]] == list(FAMILIES) for f in fits)

    # The newest point is the fit that is live now.
    assert body["buckets"][0]["fits"][-1] == client.get("/api/cost-model").json()["fits"][0]


def test_history_range(client: TestClient, clock: FakeClock) -> None:
    collector = _collector(client)
    for n in (9, 10):
        with collector.sm.begin() as session:
            save_cost_model(session, fit_cost_model(FIVE_HOUR, _windows(FIVE_HOUR, n), clock))
        clock.advance(timedelta(days=10))

    def windows(days: int) -> list[int]:
        body = client.get(f"/api/cost-model/history?days={days}").json()
        assert body["days"] == days
        return [f["n_windows"] for b in body["buckets"] for f in b["fits"]]

    assert windows(20) == [9, 10]
    assert windows(19) == [10]
    assert windows(5) == []
    assert client.get("/api/cost-model/history?days=0").status_code == 422
    assert client.get("/api/cost-model/history?days=366").status_code == 422
