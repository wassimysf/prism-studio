"""Prometheus metrics, served at /metrics when PRISM_METRICS_TOKEN is set."""

from __future__ import annotations

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest


class Telemetry:
    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "prism_http_requests_total", "HTTP requests", ["method", "route", "status"], registry=self.registry
        )
        self.latency = Histogram(
            "prism_http_request_seconds", "HTTP request duration", ["method", "route"], registry=self.registry
        )
        self.audits = Counter("prism_audits_total", "Finished audits", ["status", "verdict"], registry=self.registry)
        self.audit_seconds = Histogram(
            "prism_audit_seconds",
            "Audit duration",
            buckets=(0.1, 0.5, 1, 5, 15, 60, 180, 600),
            registry=self.registry,
        )

    def render(self) -> bytes:
        return generate_latest(self.registry)
