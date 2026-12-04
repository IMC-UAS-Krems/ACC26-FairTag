"""Where scaling and moving actually happen (owner: Lucía, ADR-008).

- KubernetesBackend: talks to the Kubernetes API with the pod's ServiceAccount.
  RBAC (charts/fairtag/templates/scaler.yaml) only allows get/patch on the
  allow-listed deployments, so even a bug here can't touch anything else.
- DryRunBackend: keeps replica counts and zones in memory. Used by docker
  compose and for local development, where there is no cluster.

"Moving" a deployment to a zone = setting `nodeSelector: {<zone label>: <zone>}`
in its pod template. Kubernetes then starts a new pod on a node of that zone
and, once it is Ready, stops the old one (rolling update).
"""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException


class BackendKind(StrEnum):
    """Value of SCALER_BACKEND."""

    KUBERNETES = "kubernetes"
    DRY_RUN = "dry-run"


@dataclass(frozen=True)
class ScaleStatus:
    """One deployment as GET /scale/{deployment} reports it."""

    deployment: str
    replicas: int  # desired (spec.replicas)
    ready_replicas: int  # pods that passed their readiness probe
    zone: str | None = None  # zone in the nodeSelector (None = not pinned)
    rollout_complete: bool = True  # all pods updated + available, old pods gone


class BackendError(RuntimeError):
    """The scaling backend (e.g. the Kubernetes API) failed."""


class ScaleBackend(Protocol):
    """Reads and changes one deployment. Every method raises BackendError when the backend fails."""

    def get(self, deployment: str) -> ScaleStatus:
        """Current replicas, zone and rollout state."""
        ...

    def set(self, deployment: str, replicas: int) -> None:
        """Set the desired replica count."""
        ...

    def set_zone(self, deployment: str, zone: str) -> None:
        """Pin the deployment's pods to nodes of `zone` (starts a rolling update)."""
        ...


class DryRunBackend:
    """ScaleBackend in memory: nothing is really scaled or moved."""

    def __init__(self, initial_replicas: int = 1, initial_zone: str | None = None) -> None:
        self._initial = initial_replicas
        self._initial_zone = initial_zone
        self._replicas: dict[str, int] = {}
        self._zones: dict[str, str | None] = {}

    def get(self, deployment: str) -> ScaleStatus:
        replicas = self._replicas.get(deployment, self._initial)
        return ScaleStatus(deployment, replicas, replicas, self._zones.get(deployment, self._initial_zone))

    def set(self, deployment: str, replicas: int) -> None:
        self._replicas[deployment] = replicas

    def set_zone(self, deployment: str, zone: str) -> None:
        self._zones[deployment] = zone


class KubernetesBackend:
    """ScaleBackend on the Kubernetes API, in one namespace."""

    def __init__(self, namespace: str, zone_label: str = "zone", apps_api: client.AppsV1Api | None = None) -> None:
        if apps_api is None:
            try:
                config.load_incluster_config()  # inside the cluster: ServiceAccount token
            except config.ConfigException:
                config.load_kube_config()  # local dev: ~/.kube/config (minikube)
            apps_api = client.AppsV1Api()
        self._api = apps_api
        self._namespace = namespace
        self._zone_label = zone_label

    def _call(self, what: str, method: Callable[..., Any], deployment: str, *args: Any) -> Any:
        """Call the Kubernetes API; its errors become BackendError (-> HTTP 502)."""
        try:
            return method(deployment, self._namespace, *args)
        except ApiException as exc:
            raise BackendError(f"{what} {deployment}: {exc.status} {exc.reason}") from exc

    def get(self, deployment: str) -> ScaleStatus:
        found = self._call("read", self._api.read_namespaced_deployment, deployment)
        desired = found.spec.replicas or 0
        status = found.status
        selector = found.spec.template.spec.node_selector or {}
        # Same rule as `kubectl rollout status`: the controller has seen the newest
        # spec, every pod runs it and is available, and no old pod is left.
        complete = (
            (status.observed_generation or 0) >= (found.metadata.generation or 0)
            and (status.updated_replicas or 0) == desired
            and (status.available_replicas or 0) == desired
            and (status.replicas or 0) == desired
        )
        return ScaleStatus(deployment, desired, status.ready_replicas or 0, selector.get(self._zone_label), complete)

    def set(self, deployment: str, replicas: int) -> None:
        self._call("scale", self._api.patch_namespaced_deployment_scale, deployment, {"spec": {"replicas": replicas}})

    def set_zone(self, deployment: str, zone: str) -> None:
        # Only the nodeSelector is sent; the strategic merge patch leaves the rest unchanged.
        body = {"spec": {"template": {"spec": {"nodeSelector": {self._zone_label: zone}}}}}
        self._call(f"move to {zone}", self._api.patch_namespaced_deployment, deployment, body)
