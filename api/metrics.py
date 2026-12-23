"""Prometheus metrics. The alert rules in infra/alerting use these names."""

from __future__ import annotations

import time

from prometheus_client import Counter, Histogram
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response

REQUESTS = Counter("http_requests_total", "Requests by route", ["method", "endpoint", "status"])
DURATION = Histogram(
    "http_request_duration_seconds",
    "Response time by route",
    ["endpoint"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 1, 2.5, 5),
)
GOVERNOR_DECISIONS = Counter(
    "harmoni_governor_decisions_total",
    "Governor answers. No tenant or account is included",
    ["operation", "mode", "decision", "rule_id"],
)


class MetricsMiddleware(BaseHTTPMiddleware):
    """Counts and times every request by route, never by account."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        start = time.perf_counter()
        status = "500"
        try:
            response = await call_next(request)
            status = str(response.status_code)
            return response
        finally:
            route = request.scope.get("route")
            # Unknown paths share one label, so nobody can create unlimited series
            endpoint = getattr(route, "path", "unmatched")
            REQUESTS.labels(request.method, endpoint, status).inc()
            DURATION.labels(endpoint).observe(time.perf_counter() - start)
