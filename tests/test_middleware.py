import pytest
from fastapi.testclient import TestClient

from shedguard.app import app_from_env, create_app
from shedguard.policy import DEFAULT_BANDS

SHOP = ["/checkout", "/search", "/recommendations", "/analytics"]
PRIO = {
    "/checkout": "critical",
    "/search": "degraded",
    "/recommendations": "best_effort",
    "/analytics": "bulk",
}
BYPASS = ["/readyz", "/livez", "/metrics"]


class U:
    """Injected CPU signal: the middleware reads it on every request."""

    def __init__(self, value: float = 0.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def make(u: float = 0.0, **kwargs):
    signal = U(u)
    app = create_app(utilization=signal, work_ms=0.0, **kwargs)
    return TestClient(app, raise_server_exceptions=False), signal, app


def sample(app, name: str, **labels) -> float:
    value = app.state.metrics.registry.get_sample_value(name, labels)
    return 0.0 if value is None else value


@pytest.mark.parametrize("path", SHOP)
def test_shed_is_503_with_retry_after(path):
    client, _, _ = make(u=1.0)
    r = client.get(path)
    assert r.status_code == 503
    assert r.headers["retry-after"] == "1"
    assert r.json() == {"error": "overloaded", "priority": PRIO[path]}


@pytest.mark.parametrize("path", SHOP)
def test_served_below_target(path):
    client, _, _ = make(u=0.70)
    r = client.get(path)
    assert r.status_code == 200
    assert "retry-after" not in r.headers


@pytest.mark.parametrize(
    ("u", "shed"),
    [
        (0.70, set()),
        (0.75, {"/analytics"}),
        (0.85, {"/analytics", "/recommendations"}),
        (0.95, {"/analytics", "/recommendations", "/search"}),
        (0.98, set(SHOP)),
    ],
)
def test_routes_shed_in_priority_order(u, shed):
    client, _, _ = make(u=u)
    got = {p for p in SHOP if client.get(p).status_code == 503}
    assert got == shed


@pytest.mark.parametrize("path", BYPASS)
def test_bypass_paths_never_shed(path):
    client, _, app = make(u=1.0)
    assert client.get(path).status_code == 200
    assert sample(app, "shedguard_shed_total", priority="bulk") == 0


def test_bypass_paths_never_shed_even_with_low_bands_and_header():
    client, _, _ = make(u=1.0, bands=DEFAULT_BANDS.with_offset(-0.20), allow_priority_header=True)
    for path in BYPASS:
        assert client.get(path, headers={"X-Priority": "bulk"}).status_code == 200


def test_shedding_disabled_never_sheds():
    client, _, app = make(u=1.0, shedding_enabled=False)
    for path in SHOP * 3:
        assert client.get(path).status_code == 200
    for p in PRIO.values():
        assert sample(app, "shedguard_shed_total", priority=p) == 0


def test_header_override_ignored_by_default():
    client, _, _ = make(u=0.75)
    assert client.get("/analytics", headers={"X-Priority": "critical"}).status_code == 503
    assert client.get("/checkout", headers={"X-Priority": "bulk"}).status_code == 200


def test_header_override_when_enabled():
    client, _, app = make(u=0.75, allow_priority_header=True)
    assert client.get("/analytics", headers={"X-Priority": "critical"}).status_code == 200
    r = client.get("/checkout", headers={"X-Priority": "BULK"})
    assert r.status_code == 503
    assert r.json()["priority"] == "bulk"
    # Counted under the effective priority, against the real route.
    assert sample(app, "shedguard_requests_total",
                  route="/checkout", priority="bulk", outcome="shed") == 1


def test_invalid_header_value_falls_back_to_route_priority():
    client, _, _ = make(u=0.75, allow_priority_header=True)
    assert client.get("/analytics", headers={"X-Priority": "vip"}).status_code == 503
    assert client.get("/checkout", headers={"X-Priority": ""}).status_code == 200


def test_unknown_path_is_other_and_bulk():
    client, _, app = make(u=0.75)
    assert client.get("/nope").status_code == 503
    assert sample(app, "shedguard_shed_total", priority="bulk") == 1
    assert sample(app, "shedguard_requests_total",
                  route="other", priority="bulk", outcome="shed") == 1


def test_counters_per_outcome():
    client, u, app = make(u=0.0)
    client.get("/checkout")
    client.get("/analytics")
    u.value = 0.75
    client.get("/analytics")
    client.get("/analytics")
    client.get("/checkout")

    def req(route, outcome):
        return sample(app, "shedguard_requests_total",
                      route=route, priority=PRIO[route], outcome=outcome)

    assert req("/checkout", "ok") == 2
    assert req("/checkout", "shed") == 0
    assert req("/analytics", "ok") == 1
    assert req("/analytics", "shed") == 2
    assert sample(app, "shedguard_shed_total", priority="bulk") == 2
    assert sample(app, "shedguard_shed_total", priority="critical") == 0
    assert sample(app, "shedguard_request_duration_seconds_count", route="/analytics") == 3
    assert sample(app, "shedguard_request_duration_seconds_count", route="/checkout") == 2


def test_handler_error_counted_as_error():
    client, _, app = make(u=0.0)

    @app.get("/boom")
    def boom() -> dict:
        raise RuntimeError("boom")

    assert client.get("/boom").status_code == 500
    assert sample(app, "shedguard_requests_total",
                  route="other", priority="bulk", outcome="error") == 1


def test_bypass_requests_not_counted():
    client, _, app = make(u=0.0)
    for path in BYPASS:
        client.get(path)
    total = sum(
        sample(app, "shedguard_requests_total", route=r, priority=PRIO[r], outcome=o)
        for r in SHOP for o in ("ok", "error", "shed")
    )
    assert total == 0


def test_metrics_endpoint_exposes_zeroed_series_and_cpu_gauge():
    client, u, _ = make(u=0.42)
    text = client.get("/metrics").text
    for p in PRIO.values():
        assert f'shedguard_shed_total{{priority="{p}"}} 0.0' in text
    assert 'shedguard_requests_total{outcome="shed",priority="critical",route="/checkout"} 0.0' in text
    assert "shedguard_cpu_utilization 0.42" in text
    u.value = 0.9
    assert "shedguard_cpu_utilization 0.9" in client.get("/metrics").text


# --- configuration from the environment ---

def middleware_kwargs(app):
    return app.user_middleware[0].kwargs


BASE_ENV = {"CPU_REQUEST_MILLICORES": "250"}


def test_env_defaults():
    kw = middleware_kwargs(app_from_env(BASE_ENV))
    assert kw["shedding_enabled"] is True
    assert kw["allow_priority_header"] is False
    assert kw["bands"] == DEFAULT_BANDS


def test_env_overrides():
    kw = middleware_kwargs(app_from_env(BASE_ENV | {
        "SHEDDING_ENABLED": "0", "ALLOW_PRIORITY_HEADER": "1", "SHED_BAND_OFFSET": "-0.20",
    }))
    assert kw["shedding_enabled"] is False
    assert kw["allow_priority_header"] is True
    assert kw["bands"] == DEFAULT_BANDS.with_offset(-0.20)


def test_env_requires_cpu_request():
    with pytest.raises(ValueError):
        app_from_env({})


@pytest.mark.parametrize("value", ["", "true", "yes", "2"])
def test_env_flags_are_strict(value):
    with pytest.raises(ValueError):
        app_from_env(BASE_ENV | {"SHEDDING_ENABLED": value})
