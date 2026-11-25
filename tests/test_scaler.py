from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from fairtag_scaler import app as scaler_app
from fairtag_scaler.app import Settings, app, get_backend, get_settings
from fairtag_scaler.backends import BackendError, DryRunBackend, KubernetesBackend, ScaleStatus


@pytest.fixture
def backend():
    return DryRunBackend(initial_replicas=1, initial_zone="AT")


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
    backend.set = MagicMock(wraps=backend.set)
    r = client.post("/scale", json={"deployment": "llm-large", "replicas": 1}, headers=AUTH)
    assert r.json()["changed"] is False
    backend.set.assert_not_called()  # no Kubernetes API call when nothing changes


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


def test_health_and_metrics(client):
    client.post("/scale", json={"deployment": "llm-large", "replicas": 0}, headers=AUTH)
    assert client.get("/health").json()["status"] == "ok"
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
    backend.set_zone = MagicMock(wraps=backend.set_zone)
    r = client.post("/move", json={"deployment": "llm-large", "zone": "AT"}, headers=AUTH)
    assert r.json()["changed"] is False
    backend.set_zone.assert_not_called()


def test_move_rejects_unknown_zone_and_deployment(client):
    assert client.post("/move", json={"deployment": "llm-large", "zone": "US"}, headers=AUTH).status_code == 422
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


# --- KubernetesBackend (Kubernetes API mocked) --------------------------------------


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


def test_kubernetes_backend_get_and_set():
    api = MagicMock()
    api.read_namespaced_deployment.return_value = _deployment(ready=None, selector=None)
    kb = KubernetesBackend("fairtag", apps_api=api)
    assert kb.get("llm-large") == ScaleStatus("llm-large", 1, 0, None, True)
    kb.set("llm-large", 0)
    api.patch_namespaced_deployment_scale.assert_called_once_with("llm-large", "fairtag", {"spec": {"replicas": 0}})


def test_kubernetes_backend_reads_zone_and_rollout_state():
    api = MagicMock()
    kb = KubernetesBackend("fairtag", zone_label="zone", apps_api=api)

    api.read_namespaced_deployment.return_value = _deployment(ready=1, selector={"zone": "NO", "other": "x"})
    st = kb.get("llm-large")
    assert st.zone == "NO"
    assert st.rollout_complete is True

    # move in progress: new pod not available yet, old pod still there
    api.read_namespaced_deployment.return_value = _deployment(updated=1, available=1, total=2, selector={"zone": "NO"})
    assert kb.get("llm-large").rollout_complete is False

    # controller hasn't processed the newest spec yet
    api.read_namespaced_deployment.return_value = _deployment(generation=3, observed=2)
    assert kb.get("llm-large").rollout_complete is False

    # scaled to 0: nothing to roll out
    api.read_namespaced_deployment.return_value = _deployment(
        replicas=0, updated=None, available=None, total=None, ready=None
    )
    assert kb.get("llm-large").rollout_complete is True


def test_kubernetes_backend_set_zone_patches_only_node_selector():
    api = MagicMock()
    KubernetesBackend("fairtag", zone_label="zone", apps_api=api).set_zone("llm-large", "PL")
    api.patch_namespaced_deployment.assert_called_once_with(
        "llm-large", "fairtag", {"spec": {"template": {"spec": {"nodeSelector": {"zone": "PL"}}}}}
    )


def test_kubernetes_backend_wraps_api_errors():
    api = MagicMock()
    api.read_namespaced_deployment.side_effect = ApiException(status=403, reason="Forbidden")
    api.patch_namespaced_deployment_scale.side_effect = ApiException(status=404, reason="Not Found")
    api.patch_namespaced_deployment.side_effect = ApiException(status=422, reason="Invalid")
    kb = KubernetesBackend("fairtag", apps_api=api)
    with pytest.raises(BackendError, match="403"):
        kb.get("llm-large")
    with pytest.raises(BackendError, match="404"):
        kb.set("llm-large", 0)
    with pytest.raises(BackendError, match="422"):
        kb.set_zone("llm-large", "NO")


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
