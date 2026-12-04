"""Scaling hook (fairtag_scaler): routes, safety rules, settings, warm-up and the Kubernetes backend.

The routes run against an in-memory backend that records every change; the
Kubernetes backend runs against a small fake of the three AppsV1Api calls it uses.
"""

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from fairtag_scaler import app as scaler_app
from fairtag_scaler.app import Settings, app, get_backend, get_settings
from fairtag_scaler.backends import BackendError, DryRunBackend, KubernetesBackend, ScaleStatus


class RecordingBackend(DryRunBackend):
    """DryRunBackend that remembers every change, so a test can check that none was made."""

    def __init__(self) -> None:
        super().__init__(initial_replicas=1, initial_zone="AT")
        self.changes: list[tuple] = []

    def set(self, deployment: str, replicas: int) -> None:
        self.changes.append(("set", deployment, replicas))
        super().set(deployment, replicas)

    def set_zone(self, deployment: str, zone: str) -> None:
        self.changes.append(("set_zone", deployment, zone))
        super().set_zone(deployment, zone)


@pytest.fixture
def backend():
    return RecordingBackend()


@pytest.fixture
def client(backend):
    settings = Settings(
        backend="dry-run", allowed=("llm-large",), max_replicas=1, token="s3cret", zones=("AT", "NO", "PL")
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_backend] = lambda: backend
    yield TestClient(app)
    app.dependency_overrides.clear()


AUTH = {"X-Scaler-Token": "s3cret"}


def test_scale_down_and_up(client):
    r = client.post("/scale", json={"deployment": "llm-large", "replicas": 0, "reason": "level RED"}, headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"deployment": "llm-large", "previous_replicas": 1, "replicas": 0, "changed": True}
    assert client.get("/scale/llm-large", headers=AUTH).json()["replicas"] == 0

    r = client.post("/scale", json={"deployment": "llm-large", "replicas": 1}, headers=AUTH)
    assert r.json()["changed"] is True


def test_scale_is_idempotent(client, backend):
    r = client.post("/scale", json={"deployment": "llm-large", "replicas": 1}, headers=AUTH)
    assert r.json()["changed"] is False
    assert backend.changes == []  # no Kubernetes API call when nothing changes


@pytest.mark.parametrize("headers", [{}, {"X-Scaler-Token": "wrong"}])
def test_token_required(client, headers):
    assert client.post("/scale", json={"deployment": "llm-large", "replicas": 0}, headers=headers).status_code == 401
    assert client.get("/scale/llm-large", headers=headers).status_code == 401


def test_no_token_configured_means_open(backend):
    app.dependency_overrides[get_settings] = lambda: Settings(backend="dry-run", token="")
    app.dependency_overrides[get_backend] = lambda: backend
    try:
        assert TestClient(app).get("/scale/llm-large").status_code == 200
    finally:
        app.dependency_overrides.clear()


def test_only_allow_listed_deployments(client):
    r = client.post("/scale", json={"deployment": "postgres", "replicas": 0}, headers=AUTH)
    assert r.status_code == 403
    assert client.get("/scale/fairtag-api", headers=AUTH).status_code == 403


@pytest.mark.parametrize("replicas", [2, 10])
def test_replicas_above_max_rejected(client, replicas):
    r = client.post("/scale", json={"deployment": "llm-large", "replicas": replicas}, headers=AUTH)
    assert r.status_code == 422


def test_negative_replicas_rejected(client):
    assert client.post("/scale", json={"deployment": "llm-large", "replicas": -1}, headers=AUTH).status_code == 422


def test_backend_failure_returns_502(client, backend):
    def boom(*a):
        raise BackendError("api down")

    backend.get = boom
    assert client.post("/scale", json={"deployment": "llm-large", "replicas": 0}, headers=AUTH).status_code == 502
    assert client.get("/scale/llm-large", headers=AUTH).status_code == 502


def test_health_needs_no_token(client):
    assert client.get("/health").json()["status"] == "ok"


def test_metrics_show_the_last_scale(client):
    client.post("/scale", json={"deployment": "llm-large", "replicas": 0}, headers=AUTH)
    text = client.get("/metrics").text
    assert 'fairtag_scale_requests_total{action="scale",deployment="llm-large",result="changed"}' in text
    assert 'fairtag_scaler_desired_replicas{deployment="llm-large"} 0.0' in text


# --- zone switch (POST /move) -------------------------------------------------------


def test_move_to_other_zone_and_back(client):
    r = client.post("/move", json={"deployment": "llm-large", "zone": "NO", "reason": "NO 100 g greener"}, headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"deployment": "llm-large", "previous_zone": "AT", "zone": "NO", "changed": True}
    status = client.get("/scale/llm-large", headers=AUTH).json()
    assert status["zone"] == "NO"
    assert status["rollout_complete"] is True

    text = client.get("/metrics").text
    assert 'fairtag_scaler_zone{deployment="llm-large",zone="NO"} 1.0' in text
    assert 'fairtag_scaler_zone{deployment="llm-large",zone="AT"} 0.0' in text


def test_move_is_idempotent(client, backend):
    r = client.post("/move", json={"deployment": "llm-large", "zone": "AT"}, headers=AUTH)
    assert r.json()["changed"] is False
    assert backend.changes == []


def test_move_rejects_unknown_zone(client):
    assert client.post("/move", json={"deployment": "llm-large", "zone": "US"}, headers=AUTH).status_code == 422


def test_move_rejects_deployment_outside_allow_list(client):
    assert client.post("/move", json={"deployment": "postgres", "zone": "NO"}, headers=AUTH).status_code == 403


def test_move_requires_token(client):
    assert client.post("/move", json={"deployment": "llm-large", "zone": "NO"}).status_code == 401


def test_move_refused_while_previous_rollout_runs(client, backend):
    backend.get = lambda d: ScaleStatus(d, 1, 1, "AT", rollout_complete=False)
    r = client.post("/move", json={"deployment": "llm-large", "zone": "NO"}, headers=AUTH)
    assert r.status_code == 409
    # asking for the zone it is already in is fine even during a rollout
    assert client.post("/move", json={"deployment": "llm-large", "zone": "AT"}, headers=AUTH).status_code == 200


def test_move_disabled_without_zones(backend):
    app.dependency_overrides[get_settings] = lambda: Settings(backend="dry-run", token="", zones=())
    app.dependency_overrides[get_backend] = lambda: backend
    try:
        r = TestClient(app).post("/move", json={"deployment": "llm-large", "zone": "NO"})
        assert r.status_code == 409
        assert "disabled" in r.json()["detail"]
    finally:
        app.dependency_overrides.clear()


def test_move_backend_failure_returns_502(client, backend):
    def boom(*a):
        raise BackendError("api down")

    backend.set_zone = boom
    assert client.post("/move", json={"deployment": "llm-large", "zone": "NO"}, headers=AUTH).status_code == 502


# --- startup warm-up ----------------------------------------------------------------


def test_warm_up_reads_first_deployment(monkeypatch, caplog):
    caplog.set_level("INFO", logger="fairtag.scaler")
    monkeypatch.setattr(scaler_app, "get_backend", lambda: DryRunBackend(initial_zone="AT"))
    monkeypatch.setattr(scaler_app, "get_settings", lambda: Settings(allowed=("llm-large",)))
    scaler_app.warm_up()
    assert "ready: llm-large has 1 replica(s), zone AT" in caplog.text


def test_warm_up_never_crashes(monkeypatch, caplog):
    def no_cluster():
        raise RuntimeError("no kubeconfig")

    monkeypatch.setattr(scaler_app, "get_backend", no_cluster)
    scaler_app.warm_up()
    assert "backend not ready at startup: no kubeconfig" in caplog.text


def test_warm_up_with_empty_allow_list(monkeypatch):
    monkeypatch.setattr(scaler_app, "get_backend", lambda: DryRunBackend())
    monkeypatch.setattr(scaler_app, "get_settings", lambda: Settings(allowed=()))
    scaler_app.warm_up()  # nothing to read, no error


def test_lifespan_runs_warm_up(monkeypatch):
    calls = []
    monkeypatch.setattr(scaler_app, "warm_up", lambda: calls.append(1))
    with TestClient(app):  # entering the context runs the startup (lifespan)
        pass
    assert calls == [1]


# --- settings / backend selection -------------------------------------------------


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("SCALER_ALLOWED", "llm-large, llm-small ,")
    monkeypatch.setenv("SCALER_MAX_REPLICAS", "2")
    monkeypatch.setenv("POD_NAMESPACE", "demo")
    monkeypatch.setenv("SCALER_ZONES", "AT,NO")
    monkeypatch.setenv("SCALER_ZONE_LABEL", "fairtag/zone")
    s = Settings()
    assert s.allowed == ("llm-large", "llm-small")
    assert s.max_replicas == 2
    assert s.namespace == "demo"
    assert s.zones == ("AT", "NO")
    assert s.zone_label == "fairtag/zone"


def test_unknown_backend_fails_at_startup(monkeypatch):
    monkeypatch.setenv("SCALER_BACKEND", "kubernets")
    with pytest.raises(ValueError, match="kubernets"):
        Settings()


def test_get_backend_selects_dry_run_or_kubernetes(monkeypatch):
    get_settings.cache_clear()
    get_backend.cache_clear()
    try:
        monkeypatch.setenv("SCALER_BACKEND", "dry-run")
        monkeypatch.setenv("SCALER_ZONES", "NO,PL")
        dry = get_backend()
        assert isinstance(dry, DryRunBackend)
        assert dry.get("llm-large").zone == "NO"  # dry-run starts in the first zone

        get_settings.cache_clear()
        get_backend.cache_clear()
        monkeypatch.setenv("SCALER_BACKEND", "kubernetes")
        monkeypatch.delenv("SCALER_ZONES")
        monkeypatch.setattr(scaler_app, "KubernetesBackend", lambda ns, label: ("k8s", ns, label))
        assert get_backend() == ("k8s", "fairtag", "zone")

        get_settings.cache_clear()
        get_backend.cache_clear()
        monkeypatch.setenv("SCALER_BACKEND", "dry-run")
        assert get_backend().get("x").zone is None  # no zones configured
    finally:
        get_settings.cache_clear()
        get_backend.cache_clear()


# --- KubernetesBackend (fake Kubernetes API) ----------------------------------------


def _deployment(replicas=1, generation=2, observed=2, updated=1, available=1, total=1, ready=None, selector=None):
    return SimpleNamespace(
        metadata=SimpleNamespace(generation=generation),
        spec=SimpleNamespace(replicas=replicas, template=SimpleNamespace(spec=SimpleNamespace(node_selector=selector))),
        status=SimpleNamespace(
            observed_generation=observed,
            updated_replicas=updated,
            available_replicas=available,
            replicas=total,
            ready_replicas=ready,
        ),
    )


class FakeAppsApi:
    """The three AppsV1Api calls KubernetesBackend uses: returns `deployment`, records patches, or raises `error`."""

    def __init__(self, deployment: SimpleNamespace | None = None, error: Exception | None = None) -> None:
        self.deployment = deployment or _deployment()
        self.error = error
        self.patches: list[tuple] = []

    def read_namespaced_deployment(self, name: str, namespace: str) -> SimpleNamespace:
        if self.error:
            raise self.error
        return self.deployment

    def patch_namespaced_deployment_scale(self, name: str, namespace: str, body: dict) -> None:
        self._patch("scale", name, namespace, body)

    def patch_namespaced_deployment(self, name: str, namespace: str, body: dict) -> None:
        self._patch("deployment", name, namespace, body)

    def _patch(self, what: str, name: str, namespace: str, body: dict) -> None:
        if self.error:
            raise self.error
        self.patches.append((what, name, namespace, body))


def test_kubernetes_backend_get_and_set():
    api = FakeAppsApi(_deployment(ready=None, selector=None))
    kb = KubernetesBackend("fairtag", apps_api=api)
    assert kb.get("llm-large") == ScaleStatus("llm-large", 1, 0, None, True)
    kb.set("llm-large", 0)
    assert api.patches == [("scale", "llm-large", "fairtag", {"spec": {"replicas": 0}})]


def test_kubernetes_backend_reads_zone_and_rollout_state():
    api = FakeAppsApi(_deployment(ready=1, selector={"zone": "NO", "other": "x"}))
    kb = KubernetesBackend("fairtag", zone_label="zone", apps_api=api)
    status = kb.get("llm-large")
    assert status.zone == "NO"
    assert status.rollout_complete is True

    # move in progress: new pod not available yet, old pod still there
    api.deployment = _deployment(updated=1, available=1, total=2, selector={"zone": "NO"})
    assert kb.get("llm-large").rollout_complete is False

    # controller hasn't processed the newest spec yet
    api.deployment = _deployment(generation=3, observed=2)
    assert kb.get("llm-large").rollout_complete is False

    # scaled to 0: nothing to roll out
    api.deployment = _deployment(replicas=0, updated=None, available=None, total=None, ready=None)
    assert kb.get("llm-large").rollout_complete is True


def test_kubernetes_backend_set_zone_patches_only_node_selector():
    api = FakeAppsApi()
    KubernetesBackend("fairtag", zone_label="zone", apps_api=api).set_zone("llm-large", "PL")
    body = {"spec": {"template": {"spec": {"nodeSelector": {"zone": "PL"}}}}}
    assert api.patches == [("deployment", "llm-large", "fairtag", body)]


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda kb: kb.get("llm-large"), id="get"),
        pytest.param(lambda kb: kb.set("llm-large", 0), id="set"),
        pytest.param(lambda kb: kb.set_zone("llm-large", "NO"), id="set_zone"),
    ],
)
def test_kubernetes_backend_wraps_api_errors(call):
    kb = KubernetesBackend("fairtag", apps_api=FakeAppsApi(error=ApiException(status=403, reason="Forbidden")))
    with pytest.raises(BackendError, match="403 Forbidden"):
        call(kb)


def test_kubernetes_backend_loads_in_cluster_config_or_falls_back(monkeypatch):
    from kubernetes import client, config

    calls = []
    monkeypatch.setattr(client, "AppsV1Api", lambda: "apps-api")

    monkeypatch.setattr(config, "load_incluster_config", lambda: calls.append("incluster"))
    assert KubernetesBackend("fairtag")._api == "apps-api"

    def not_in_cluster():
        raise config.ConfigException("no service account")

    monkeypatch.setattr(config, "load_incluster_config", not_in_cluster)
    monkeypatch.setattr(config, "load_kube_config", lambda: calls.append("kubeconfig"))
    KubernetesBackend("fairtag")
    assert calls == ["incluster", "kubeconfig"]
