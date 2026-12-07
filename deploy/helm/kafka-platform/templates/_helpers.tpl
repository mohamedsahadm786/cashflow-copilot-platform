{{/* Shared names and labels (6.2b, ADR-038). */}}

{{- define "kp.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: cashflow-copilot
{{- end -}}

{{/* Strimzi resources name their cluster with this label. */}}
{{- define "kp.clusterLabel" -}}
strimzi.io/cluster: {{ .Values.cluster.name }}
{{- end -}}

{{/* A Kubernetes object name for a topic: `_` is not allowed in names (`cashflow.bank_statement`
     -> `cashflow.bank-statement`); leading `_` dropped. spec.topicName keeps the real name. */}}
{{- define "kp.topicObjectName" -}}
{{- . | trimPrefix "__" | replace "_" "-" | lower | trunc 253 -}}
{{- end -}}

{{/* The event topics: cashflow.<aggregate> (catalog.topic_for). */}}
{{- define "kp.eventTopics" -}}
{{- range .Values.topics.aggregates }}
- {{ printf "%s%s" $.Values.topics.prefix . }}
{{- end }}
{{- end -}}

{{- define "kp.dlqTopic" -}}
{{- printf "%sdlq.%s" .root.Values.topics.prefix .consumer -}}
{{- end -}}

{{- define "kp.image" -}}
{{- if .digest -}}
{{- printf "%s:%s@%s" .repository .tag .digest -}}
{{- else -}}
{{- printf "%s:%s" .repository .tag -}}
{{- end -}}
{{- end -}}

{{/* The Secret a KafkaUser's password comes from (made outside the chart: make k3d-secrets
     on k3d, External Secrets in the cloud, 6.6). Call with (list $ "erp-writer"). */}}
{{- define "kp.userSecret" -}}
{{- printf "%s%s" (index . 0).Values.users.passwordSecretPrefix (index . 1) -}}
{{- end -}}

{{- define "kp.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: {{ . }}
runAsGroup: {{ . }}
fsGroup: {{ . }}
fsGroupChangePolicy: OnRootMismatch
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{- define "kp.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
runAsNonRoot: true
privileged: false
capabilities:
  drop: ["ALL"]
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/* Settings that can't work: refuse to render, with the reason. */}}
{{- define "kp.validate" -}}
{{- $brokers := 0 -}}
{{- range .Values.cluster.nodePools -}}
{{- if has "broker" .roles }}{{ $brokers = add $brokers .replicas }}{{ end -}}
{{- end -}}
{{- if lt (int $brokers) (int .Values.topics.replicas) -}}
{{- fail (printf "topics.replicas (%v) is more than the brokers (%v)" .Values.topics.replicas $brokers) -}}
{{- end -}}
{{- if ge (int .Values.topics.minInsyncReplicas) (add 1 (int .Values.topics.replicas)) -}}
{{- fail "topics.minInsyncReplicas must be at most topics.replicas" -}}
{{- end -}}
{{- if and (gt (int .Values.topics.replicas) 1) (ge (int .Values.topics.minInsyncReplicas) (int .Values.topics.replicas)) -}}
{{- fail "topics.minInsyncReplicas must be below topics.replicas (one broker may be down for maintenance)" -}}
{{- end -}}
{{- if and .Values.cdc.enabled (not .Values.cdc.database.host) -}}
{{- fail "cdc.database.host is required (the Postgres the outbox lives in)" -}}
{{- end -}}
{{- end -}}
