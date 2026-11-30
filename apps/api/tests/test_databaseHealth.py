"""
Tests for GET /health/database, the endpoint the keep-alive job calls.

A small fake pool stands in for the real one, so these tests need no
database. The real query is covered by an integration test against
Postgres (tests/integration/test_analysisPersistence.py,
run as the real least-privilege role).
"""

from contextlib import contextmanager

from fastapi.testclient import TestClient
import psycopg
import pytest

from app.db import getConnectionPool
from app.main import app
from app.security.rateLimit import SlidingWindowRateLimiter, getRateLimiter

client = TestClient(app)


class FakeConnection:
    def __init__(self, error: Exception | None):
        self.error = error
        self.queries: list[str] = []

    def execute(self, query: str):
        self.queries.append(query)
        if self.error is not None:
            raise self.error
        return self

    def fetchone(self):
        return (True,)


class FakePool:
    def __init__(self, error: Exception | None = None):
        self.fakeConnection = FakeConnection(error)

    @contextmanager
    def connection(self):
        yield self.fakeConnection


@pytest.fixture(autouse=True)
def generousRateLimit():
    app.dependency_overrides[getRateLimiter] = lambda: SlidingWindowRateLimiter(maxRequests=10_000)
    yield
    app.dependency_overrides.clear()


def test_reportsReachableWhenTheQueryRuns():
    fakePool = FakePool()
    app.dependency_overrides[getConnectionPool] = lambda: fakePool

    response = client.get("/health/database")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "reachable"}
    assert fakePool.fakeConnection.queries == ["select exists (select 1 from public.listings)"]


def test_returns503WhenTheDatabaseIsDisabled():
    app.dependency_overrides[getConnectionPool] = lambda: None

    response = client.get("/health/database")

    assert response.status_code == 503
    assert response.json() == {"detail": "Database is not enabled."}


def test_returns503WithoutLeakingErrorDetails():
    secretDetail = "password authentication failed for user scam_api"
    app.dependency_overrides[getConnectionPool] = lambda: FakePool(psycopg.OperationalError(secretDetail))

    response = client.get("/health/database")

    assert response.status_code == 503
    assert response.json() == {"detail": "Database is unreachable."}
    assert "scam_api" not in response.text


def test_isRateLimited():
    app.dependency_overrides[getConnectionPool] = lambda: FakePool()
    app.dependency_overrides[getRateLimiter] = lambda: limiter
    limiter = SlidingWindowRateLimiter(maxRequests=2)

    statusCodes = [client.get("/health/database").status_code for _ in range(3)]

    assert statusCodes == [200, 200, 429]
