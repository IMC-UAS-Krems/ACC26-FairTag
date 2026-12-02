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

from dataclasses import dataclass
from typing import Protocol

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException


@dataclass(frozen=True)
class ScaleStatus:
    deployment: str
    replicas: int  # desired (spec.replicas)
    ready_replicas: int  # pods that passed their readiness probe
    zone: str | None = None  # zone in the nodeSelector (None = not pinned)
    rollout_complete: bool = True  # all pods updated + available, old pods gone


class BackendError(RuntimeError):
    """The scaling backend (e.g. the Kubernetes API) failed."""


class ScaleBackend(Protocol):
    def get(self, deployment: str) -> ScaleStatus: ...

    def set(self, deployment: str, replicas: int) -> None: ...

    def set_zone(self, deployment: str, zone: str) -> None: ...


class DryRunBackend:
    def __init__(self, initial_replicas: int = 1, initial_zone: str | None = None) -> None:
        self._initial = initial_replicas
        self._initial_zone = initial_zone
        self._replicas: dict[str, int] = {}
        self._zones: dict[str, str | None] = {}

    def get(self, deployment: str) -> ScaleStatus:
        n = self._replicas.get(deployment, self._initial)
        return ScaleStatus(deployment, n, n, self._zones.get(deployment, self._initial_zone))

    def set(self, deployment: str, replicas: int) -> None:
        self._replicas[deployment] = replicas

    def set_zone(self, deployment: str, zone: str) -> None:
        self._zones[deployment] = zone


class KubernetesBackend:
    def __init__(self, namespace: str, zone_label: str = "zone", apps_api=None) -> None:
        if apps_api is None:
            try:
                config.load_incluster_config()  # inside the cluster: ServiceAccount token
            except config.ConfigException:
                config.load_kube_config()  # local dev: ~/.kube/config (minikube)
            apps_api = client.AppsV1Api()
        self._api = apps_api
        self._namespace = namespace
        self._zone_label = zone_label

    def _call(self, what: str, method, deployment: str, *args):
        """Call the Kubernetes API; its errors become BackendError (-> HTTP 502)."""
        try:
            return method(deployment, self._namespace, *args)
        except ApiException as exc:
            raise BackendError(f"{what} {deployment}: {exc.status} {exc.reason}") from exc

    def get(self, deployment: str) -> ScaleStatus:
        dep = self._call("read", self._api.read_namespaced_deployment, deployment)
        desired = dep.spec.replicas or 0
        st = dep.status
        selector = dep.spec.template.spec.node_selector or {}
        # Same rule as `kubectl rollout status`: the controller has seen the newest
        # spec, every pod runs it and is available, and no old pod is left.
        complete = (
            (st.observed_generation or 0) >= (dep.metadata.generation or 0)
            and (st.updated_replicas or 0) == desired
            and (st.available_replicas or 0) == desired
            and (st.replicas or 0) == desired
        )
        return ScaleStatus(deployment, desired, st.ready_replicas or 0, selector.get(self._zone_label), complete)

    def set(self, deployment: str, replicas: int) -> None:
        self._call("scale", self._api.patch_namespaced_deployment_scale, deployment, {"spec": {"replicas": replicas}})

    def set_zone(self, deployment: str, zone: str) -> None:
        # Only the nodeSelector is sent; the strategic merge patch leaves the rest unchanged.
        body = {"spec": {"template": {"spec": {"nodeSelector": {self._zone_label: zone}}}}}
        self._call(f"move to {zone}", self._api.patch_namespaced_deployment, deployment, body)
