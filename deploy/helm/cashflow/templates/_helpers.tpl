{{/*
Names, labels and the pieces every workload shares (6.2a, ADR-037).
*/}}

{{- define "cashflow.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "cashflow.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* "<fullname>-<component>", e.g. cashflow-api. Call with (list $ "api"). */}}
{{- define "cashflow.componentName" -}}
{{- $root := index . 0 -}}
{{- $component := index . 1 -}}
{{- printf "%s-%s" (include "cashflow.fullname" $root | trunc (sub 62 (len $component) | int) | trimSuffix "-") $component -}}
{{- end -}}

{{- define "cashflow.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Labels every object carries. */}}
{{- define "cashflow.labels" -}}
helm.sh/chart: {{ include "cashflow.chart" . }}
app.kubernetes.io/name: {{ include "cashflow.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: cashflow-copilot
{{- with .Values.commonLabels }}
{{ toYaml . }}
{{- end }}
{{- end -}}

{{/* Selector labels of one component. Call with (list $ "api"). */}}
{{- define "cashflow.selectorLabels" -}}
{{- $root := index . 0 -}}
{{- $component := index . 1 -}}
app.kubernetes.io/name: {{ include "cashflow.name" $root }}
app.kubernetes.io/instance: {{ $root.Release.Name }}
app.kubernetes.io/component: {{ $component }}
{{- end -}}

{{- define "cashflow.componentLabels" -}}
{{- $root := index . 0 -}}
{{ include "cashflow.labels" $root }}
app.kubernetes.io/component: {{ index . 1 }}
{{- end -}}

{{/*
The image reference: repository + (tag or appVersion) + optional @digest. A digest pins the
exact bytes (production); the tag alone is for k3d, where images are imported locally.
Call with (list $ .Values.image.backend).
*/}}
{{- define "cashflow.image" -}}
{{- $root := index . 0 -}}
{{- $img := index . 1 -}}
{{- $tag := default $root.Chart.AppVersion $img.tag -}}
{{- if $img.digest -}}
{{- printf "%s:%s@%s" $img.repository $tag $img.digest -}}
{{- else -}}
{{- printf "%s:%s" $img.repository $tag -}}
{{- end -}}
{{- end -}}

{{/* Pod Security Admission `restricted`, pod level. Call with (list $ uid). */}}
{{- define "cashflow.podSecurityContext" -}}
{{- $uid := index . 1 -}}
runAsNonRoot: true
runAsUser: {{ $uid }}
runAsGroup: {{ $uid }}
fsGroup: {{ $uid }}
fsGroupChangePolicy: OnRootMismatch
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/* Pod Security Admission `restricted`, container level. */}}
{{- define "cashflow.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
runAsNonRoot: true
privileged: false
capabilities:
  drop: ["ALL"]
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/*
The labels the NetworkPolicies select on (templates/networkpolicy.yaml): a pod gets only the
roads it needs. Call with (dict "postgres" true "redis" true ...).
*/}}
{{- define "cashflow.egressLabels" -}}
{{- range $road := list "postgres" "redis" "temporal" "s3" "internet" "kafka" }}
{{- if index $ $road }}
cashflow.io/egress-{{ $road }}: "true"
{{- end }}
{{- end }}
{{- end -}}

{{/* Environment shared by every backend process: the ConfigMap + the app Secret. */}}
{{- define "cashflow.backendEnvFrom" -}}
- configMapRef:
    name: {{ include "cashflow.componentName" (list . "config") }}
- secretRef:
    name: {{ .Values.secrets.app.existingSecret }}
{{- end -}}

{{/* The JWT key pair, as read-only files (never environment variables). */}}
{{- define "cashflow.jwtVolume" -}}
- name: jwt
  secret:
    secretName: {{ .Values.secrets.jwt.existingSecret }}
    defaultMode: 0440
    items:
      - key: {{ .Values.secrets.jwt.privateKeyKey }}
        path: jwt.pem
      - key: {{ .Values.secrets.jwt.publicKeyKey }}
        path: jwt.pub
{{- end -}}

{{- define "cashflow.jwtMount" -}}
- name: jwt
  mountPath: /run/secrets/cashflow
  readOnly: true
{{- end -}}

{{- define "cashflow.tmpVolume" -}}
- name: tmp
  emptyDir:
    sizeLimit: {{ . | default "64Mi" }}
{{- end -}}

{{- define "cashflow.tmpMount" -}}
- name: tmp
  mountPath: /tmp
{{- end -}}

{{/*
Scheduling shared by every workload: spread over zones and nodes (best effort), optional
priority class, node selector, tolerations, affinity. Call with (list $ "api" .Values.api).
*/}}
{{- define "cashflow.scheduling" -}}
{{- $root := index . 0 -}}
{{- $component := index . 1 -}}
{{- $w := index . 2 -}}
{{- with (default $root.Values.priorityClassName $w.priorityClassName) }}
priorityClassName: {{ . }}
{{- end }}
{{- if $root.Values.topologySpread.enabled }}
topologySpreadConstraints:
  - maxSkew: 1
    topologyKey: topology.kubernetes.io/zone
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "cashflow.selectorLabels" (list $root $component) | nindent 8 }}
  - maxSkew: 1
    topologyKey: kubernetes.io/hostname
    whenUnsatisfiable: ScheduleAnyway
    labelSelector:
      matchLabels:
        {{- include "cashflow.selectorLabels" (list $root $component) | nindent 8 }}
{{- end }}
{{- with (default $root.Values.nodeSelector $w.nodeSelector) }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with (default $root.Values.tolerations $w.tolerations) }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $w.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with $root.Values.imagePullSecrets }}
imagePullSecrets:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end -}}

{{/* The rolling update every Deployment uses: never below the wanted count. */}}
{{- define "cashflow.strategy" -}}
strategy:
  type: RollingUpdate
  rollingUpdate:
    maxUnavailable: {{ .maxUnavailable | default 0 }}
    maxSurge: {{ .maxSurge | default 1 }}
{{- end -}}

{{/* Fail early, with a clear message, on settings that can't work. */}}
{{- define "cashflow.validate" -}}
{{- if not .Values.app.publicUrl -}}
{{- fail "app.publicUrl is required: the browser's origin, e.g. https://cashflow.example.com (PUBLIC_WEB_URL, the MCP issuer)" -}}
{{- end -}}
{{- if and (eq .Values.app.env "prod") (not .Values.app.kmsKeyId) -}}
{{- fail "app.env=prod needs app.kmsKeyId (AWS KMS / Azure Key Vault). Until those adapters exist (ADR-036), run app.env=test with LOCAL_MASTER_KEY in the app Secret" -}}
{{- end -}}
{{- if and (eq .Values.app.env "prod") (ne .Values.app.llmMode "live") -}}
{{- fail "app.env=prod needs app.llmMode=live (replay and record are for tests)" -}}
{{- end -}}
{{- if and (eq .Values.app.env "prod") (not (hasPrefix "https://" .Values.app.publicUrl)) -}}
{{- fail "app.env=prod needs an https:// app.publicUrl (the refresh cookie is Secure; MCP needs https)" -}}
{{- end -}}
{{- if and .Values.workerAgents.embed.enabled (gt (int .Values.workerAgents.replicas) 1) (eq .Values.workerAgents.embed.accessMode "ReadWriteOnce") -}}
{{- fail "workerAgents.embed with more than 1 replica needs a ReadWriteMany models volume (workerAgents.embed.accessMode) or 1 replica" -}}
{{- end -}}
{{- if not (has .Values.app.eventsBackend (list "postgres" "kafka")) -}}
{{- fail "app.eventsBackend must be postgres or kafka" -}}
{{- end -}}
{{- if and (eq .Values.app.eventsBackend "kafka") (not .Values.app.kafkaBootstrapServers) -}}
{{- fail "app.eventsBackend=kafka needs app.kafkaBootstrapServers (e.g. cashflow-kafka-bootstrap.kafka.svc:9093)" -}}
{{- end -}}
{{- if and (eq .Values.app.eventsBackend "kafka") (eq .Values.app.env "prod") (ne .Values.kafka.securityProtocol "SASL_SSL") -}}
{{- fail "app.env=prod with Kafka needs kafka.securityProtocol=SASL_SSL (TLS + SCRAM; ADR-038)" -}}
{{- end -}}
{{- if and .Values.events.devCorpusConfigMap (eq .Values.app.env "prod") -}}
{{- fail "events.devCorpusConfigMap is dev / CI only (the fake ERP): not with app.env=prod" -}}
{{- end -}}
{{- end -}}
