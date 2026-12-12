{{/*
REQ-2399: the in-cluster Redis's maxmemory in bytes, redis.maxmemoryPercent of its container's memory
limit. Provisa reads maxmemory before each batch of a GraphQL answer it writes there; without one it
sees no limit, and an answer larger than the container gets Redis killed for memory.
*/}}
{{- define "provisa.redisMaxmemory" -}}
{{- $units := dict "" 1 "k" 1000 "M" 1000000 "G" 1000000000 "T" 1000000000000 "Ki" 1024 "Mi" 1048576 "Gi" 1073741824 "Ti" 1099511627776 -}}
{{- $limit := .Values.redis.resources.limits.memory -}}
{{- if kindIs "float64" $limit -}}{{- $limit = int64 $limit -}}{{- end -}}
{{- $limit = toString $limit -}}
{{- if not (regexMatch "^[0-9]+([.][0-9]+)?(k|M|G|T|Ki|Mi|Gi|Ti)?$" $limit) -}}
{{- fail (printf "provisa: redis.resources.limits.memory must be a memory size such as 512Mi or 4Gi (got %q). The in-cluster Redis's maxmemory is derived from it." $limit) -}}
{{- end -}}
{{- $percent := int .Values.redis.maxmemoryPercent -}}
{{- if or (lt $percent 1) (gt $percent 99) -}}
{{- fail (printf "provisa: redis.maxmemoryPercent must be between 1 and 99 (got %v): maxmemory stays below the container's memory limit." .Values.redis.maxmemoryPercent) -}}
{{- end -}}
{{- $size := regexFind "^[0-9.]+" $limit -}}
{{- $bytes := mulf $size (get $units (trimPrefix $size $limit)) -}}
{{- divf (mulf $bytes $percent) 100 | floor | int64 -}}
{{- end }}
