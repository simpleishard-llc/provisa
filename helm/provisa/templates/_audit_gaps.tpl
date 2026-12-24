{{/*
REQ-2410: "true" where the audit log's gap folder needs a volume of its own: it is on, and no data
volume holds the folder already.
*/}}
{{- define "provisa.auditGapsVolume" -}}
{{- and .Values.provisa.auditGaps.volume.enabled (not .Values.encryption.dataVolume.enabled) -}}
{{- end -}}

{{/*
REQ-2410: how the gap folder's claim is mounted: ReadWriteOnce by one API replica, ReadWriteMany by
several, unless provisa.auditGaps.volume.accessMode says. Several replicas on a claim one node
mounts would leave pods Pending, so that is refused.
*/}}
{{- define "provisa.auditGapsAccessMode" -}}
{{- $vol := .Values.provisa.auditGaps.volume -}}
{{- $several := or (gt (int .Values.provisa.replicaCount) 1) .Values.provisa.hpa.enabled -}}
{{- $mode := $vol.accessMode | default (ternary "ReadWriteMany" "ReadWriteOnce" $several) -}}
{{- if and $several (ne $mode "ReadWriteMany") (not $vol.existingClaim) -}}
{{- fail (printf "provisa: provisa.auditGaps.volume.accessMode is %s and more than one API replica can run (provisa.replicaCount > 1 or provisa.hpa.enabled), so every replica must mount the same volume: leave it empty or set it to ReadWriteMany, or turn the volume off with provisa.auditGaps.volume.enabled=false." $mode) -}}
{{- end -}}
{{- $mode -}}
{{- end -}}
