{{/*
REQ-2410: "true" where the audit log's gap folder needs a volume of its own: it is on, and no data
volume holds the folder already.
*/}}
{{- define "provisa.auditGapsVolume" -}}
{{- and .Values.provisa.auditGaps.volume.enabled (not .Values.encryption.dataVolume.enabled) -}}
{{- end -}}
