# Provisa Helm chart

## Sizing

The chart ships production defaults in `values.yaml`. It also ships a lean test sizing in
`ci-values.yaml` for the minikube cluster lane (`tests/e2e/test_helm_minikube.py`). Install
without `ci-values.yaml` in production.

### Production (`values.yaml`)

| Component | CPU request | CPU limit | Memory request | Memory limit | Replicas |
|---|---|---|---|---|---|
| API (`provisa.resources`) | 1 | 2 | 1Gi | 4Gi | 2, HPA 2 to 10 at 70% CPU |
| UI (`provisa.ui.resources`) | 100m | 1 | 128Mi | 512Mi | 2 |
| Trino coordinator | 1 | 2 | 2Gi | 4Gi | 1 |
| Trino worker | 1 | 4 | 2Gi | 8Gi | 2, HPA 1 to 10 |
| Zaychik | 100m | 1 | 256Mi | 512Mi | 1 |

The API requests the memory the process holds at rest. Its limit is twice the smallest limit it
boots in, which leaves room for result sets, the response cache and per-request threads. Each
request runs on its own thread and Arrow and DuckDB work runs outside the GIL, so a pod uses more
than one core under load; the 1-core request is what the HPA's 70% target measures against.

Trino query memory (`trino.memory`) is sized to the worker limit. Each node gets 2GB, each query
4GB, and the cluster 8GB in total. PostgreSQL, PgBouncer, Redis, MinIO and MongoDB carry fixed requests and limits in
their templates.

### Test (`ci-values.yaml`)

The cluster lane runs on a minikube with 6 GiB of memory and 4 CPUs, and passes the file on the
install and on every upgrade:

```bash
helm upgrade --install provisa helm/provisa --values helm/provisa/ci-values.yaml ...
```

| Component | CPU request | CPU limit | Memory request | Memory limit | Replicas |
|---|---|---|---|---|---|
| API | 250m | 1 | 512Mi | 2Gi | 1, no HPA |
| UI | 50m | 500m | 128Mi | 256Mi | 1 |
| Trino coordinator | 250m | 2 | 512Mi | 1Gi | 1 |
| Trino worker | 250m | 4 | 512Mi | 1Gi | 1, no HPA |

It also lowers Trino query memory to fit the 1Gi pods, lengthens the Trino probes for slow JVM
startup on minikube, turns MongoDB off, keeps MinIO on as the exchange store, and serves Flight
over ClusterIP.

The API's 2Gi limit is the lean size the lane boots in. `test_no_container_was_oom_killed` fails
on any container killed at its limit. `test_provisa_boot_memory_leaves_headroom` fails when the
API's measured boot peak passes 75% of the API's limit. `tests/unit/test_helm_sizing.py` checks that `values.yaml` renders the production numbers and
that the lane deploys with `ci-values.yaml`.

## Audit records of a replaced pod

A pod that stops while the audit store is unreachable keeps what it could not write (the gaps in the
query audit log, and the denials themselves) in its data folder, and a later pod writes it. The chart
puts that folder on a persistent volume, `<release>-provisa-audit-gaps`, on by default as the query
audit log is. The storage must be writable by the pod's user or by the group
`provisa.auditGaps.volume.fsGroup`; not every storage driver applies that group itself. The claim's
access mode follows the number of API replicas:

| API replicas | Claim | Needs | On an upgrade |
| --- | --- | --- | --- |
| One (`replicaCount: 1`, `hpa.enabled: false`) | `ReadWriteOnce` | Any storage class | The pod stops before the next starts |
| Several (the default) | `ReadWriteMany` | A shared storage class with file locks between nodes, such as NFSv4 | Pods are replaced in turn |

- Kubernetes does not change the access mode of a claim that exists, so going from one replica to
  several, or back, fails until the claim fits. If you expect to change, set
  `provisa.auditGaps.volume.accessMode=ReadWriteMany` from the start. Otherwise wait until the health
  report shows no missing or kept audit records, delete the claim, and upgrade.
- Several replicas with an access mode other than `ReadWriteMany` are refused when the chart renders.
- Without a shared class the claim and the pods of several replicas stay `Pending`. Name a class
  (`provisa.auditGaps.volume.storageClass`) or a claim you have
  (`provisa.auditGaps.volume.existingClaim`).
- `provisa.auditGaps.volume.enabled=false` turns it off. A pod replaced while the audit store is
  unreachable then loses the count of missing records and its unsaved denials.
- With `encryption.dataVolume.enabled=true` the folder is on that volume, and this one is not made.

## TLS certificate

Every endpoint serves TLS from the `kubernetes.io/tls` Secret that `tls.secretName` names. Choose
where that Secret comes from:

- **Your own Secret.** Create it before installing. This is the default.
- **cert-manager.** Set `tls.certManager.issuer.name`. The chart creates a `Certificate`, and
  cert-manager writes and renews the Secret. cert-manager must already be installed.

```bash
helm upgrade --install provisa helm/provisa \
  --set tls.certManager.issuer.name=corp-ca \
  --set tls.certManager.issuer.kind=ClusterIssuer ...
```

The certificate covers the in-cluster names of the API, Flight and UI Services, plus `ingress.host`
when the ingress is enabled. `tls.certManager.dnsNames` replaces that list. Set it for a public ACME
issuer, which refuses in-cluster names.

The listeners read the certificate when a pod starts. After a renewal, restart the pods:

```bash
kubectl rollout restart deployment/<release>-provisa deployment/<release>-provisa-ui
```
