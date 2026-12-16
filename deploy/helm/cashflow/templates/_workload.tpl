{{/*
One backend Deployment (api, mcp, worker-workflows, worker-agents, events): the same image,
security context, settings and shutdown rules; only the command, ports, probes, roads and
mounts differ (ADR-036: one image, many commands). Called with a dict:

  root       the chart root ($)
  component  "api" | "mcp" | "worker-workflows" | "worker-agents" | "events"
  w          the workload's values (.Values.api, ...)
  command    the container command (list)
  port       the HTTP port of the process (api 8000, mcp 8001) or 0 (then the health port)
  live       liveness path   (/healthz or /livez)
  ready      readiness path  (/readyz)
  jwt        mount the JWT key pair
  egress     dict of roads: postgres, redis, temporal, s3, internet, kafka
  env        extra env (list of {name, value})
  image      the image values (.Values.image.backend or .backendEmbed)
  resources  the container resources
  volumes / mounts / initContainers   optional extra lists
  clientOf   list of components this pod calls in-cluster ("api"): ingress label
*/}}
{{- define "cashflow.backendDeployment" -}}
{{- $root := .root -}}
{{- $w := .w -}}
{{- $component := .component -}}
{{- $probePort := ternary .port $root.Values.healthPort (gt (int .port) 0) -}}
{{- $egress := merge (dict "aws" $root.Values.networkPolicy.egress.aws.enabled) .egress -}}
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "cashflow.componentName" (list $root $component) }}
  labels:
    {{- include "cashflow.componentLabels" (list $root $component) | nindent 4 }}
spec:
  {{- if not (and $w.autoscaling $w.autoscaling.enabled) }}
  replicas: {{ $w.replicas }}
  {{- end }}
  revisionHistoryLimit: 5
  minReadySeconds: {{ $root.Values.minReadySeconds }}
  progressDeadlineSeconds: {{ $root.Values.progressDeadlineSeconds }}
  {{- include "cashflow.strategy" $w | nindent 2 }}
  selector:
    matchLabels:
      {{- include "cashflow.selectorLabels" (list $root $component) | nindent 6 }}
  template:
    metadata:
      labels:
        {{- include "cashflow.componentLabels" (list $root $component) | nindent 8 }}
        {{- include "cashflow.egressLabels" $egress | trim | nindent 8 }}
      annotations:
        # A settings change rolls the pods (Secrets: External Secrets + a reloader, 6.6).
        checksum/config: {{ include (print $root.Template.BasePath "/configmap.yaml") $root | sha256sum }}
        {{- with $root.Values.podAnnotations }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
    spec:
      serviceAccountName: {{ include "cashflow.componentName" (list $root $component) }}
      automountServiceAccountToken: false
      enableServiceLinks: false
      terminationGracePeriodSeconds: {{ $w.terminationGracePeriodSeconds }}
      securityContext:
        {{- include "cashflow.podSecurityContext" (list $root 10001) | nindent 8 }}
      {{- include "cashflow.scheduling" (list $root $component $w) | nindent 6 }}
      {{- with .initContainers }}
      initContainers:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      containers:
        - name: {{ $component }}
          image: {{ include "cashflow.image" (list $root .image) }}
          imagePullPolicy: {{ .image.pullPolicy }}
          command:
            {{- toYaml .command | nindent 12 }}
          envFrom:
            {{- include "cashflow.backendEnvFrom" $root | nindent 12 }}
          env:
            - name: SERVICE_NAME
              value: {{ $component | quote }}
            {{- if eq (int .port) 0 }}
            - name: HEALTH_PORT
              value: {{ $root.Values.healthPort | quote }}
            {{- end }}
            {{- with .env }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
            {{- include "cashflow.dbCaEnv" $root | nindent 12 }}
            {{- range $name, $value := $w.extraEnv }}
            - name: {{ $name }}
              value: {{ $value | quote }}
            {{- end }}
          ports:
            - name: {{ ternary "http" "health" (gt (int .port) 0) }}
              containerPort: {{ $probePort }}
              protocol: TCP
          # Startup: up to 2 minutes for the first answer (Temporal / Postgres connections);
          # then liveness (process facts only) and readiness (+ dependencies).
          startupProbe:
            httpGet:
              path: {{ .live }}
              port: {{ $probePort }}
            periodSeconds: 3
            timeoutSeconds: 3
            failureThreshold: 40
          livenessProbe:
            httpGet:
              path: {{ .live }}
              port: {{ $probePort }}
            periodSeconds: 10
            timeoutSeconds: 3
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: {{ .ready }}
              port: {{ $probePort }}
            periodSeconds: 5
            timeoutSeconds: 3
            failureThreshold: 3
          {{- if $w.preStopSleepSeconds }}
          lifecycle:
            preStop:
              sleep:
                seconds: {{ $w.preStopSleepSeconds }}
          {{- end }}
          resources:
            {{- toYaml .resources | nindent 12 }}
          securityContext:
            {{- include "cashflow.containerSecurityContext" $root | nindent 12 }}
          volumeMounts:
            {{- include "cashflow.tmpMount" $root | nindent 12 }}
            {{- if .jwt }}
            {{- include "cashflow.jwtMount" $root | nindent 12 }}
            {{- end }}
            {{- with .mounts }}
            {{- toYaml . | nindent 12 }}
            {{- end }}
            {{- include "cashflow.dbCaMount" $root | nindent 12 }}
      volumes:
        {{- include "cashflow.tmpVolume" "64Mi" | nindent 8 }}
        {{- if .jwt }}
        {{- include "cashflow.jwtVolume" $root | nindent 8 }}
        {{- end }}
        {{- with .volumes }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
        {{- include "cashflow.dbCaVolume" $root | nindent 8 }}
{{- end -}}

{{/* The ServiceAccount of one component: no token mounted, no RBAC (nothing calls the API server). */}}
{{- define "cashflow.serviceAccount" -}}
{{- $root := index . 0 -}}
{{- $component := index . 1 -}}
apiVersion: v1
kind: ServiceAccount
metadata:
  name: {{ include "cashflow.componentName" (list $root $component) }}
  labels:
    {{- include "cashflow.componentLabels" (list $root $component) | nindent 4 }}
automountServiceAccountToken: false
{{- end -}}

{{/* A PodDisruptionBudget for one component. Call with (list $ "api" .Values.api.pdb). */}}
{{- define "cashflow.pdb" -}}
{{- $root := index . 0 -}}
{{- $component := index . 1 -}}
{{- $pdb := index . 2 -}}
{{- if $pdb.enabled }}
apiVersion: policy/v1
kind: PodDisruptionBudget
metadata:
  name: {{ include "cashflow.componentName" (list $root $component) }}
  labels:
    {{- include "cashflow.componentLabels" (list $root $component) | nindent 4 }}
spec:
  {{- if hasKey $pdb "minAvailable" }}
  minAvailable: {{ $pdb.minAvailable }}
  {{- else }}
  maxUnavailable: {{ $pdb.maxUnavailable | default 1 }}
  {{- end }}
  unhealthyPodEvictionPolicy: AlwaysAllow
  selector:
    matchLabels:
      {{- include "cashflow.selectorLabels" (list $root $component) | nindent 6 }}
{{- end }}
{{- end -}}

{{/* An autoscaling/v2 HPA on CPU. Call with (list $ "api" .Values.api.autoscaling). */}}
{{- define "cashflow.hpa" -}}
{{- $root := index . 0 -}}
{{- $component := index . 1 -}}
{{- $as := index . 2 -}}
{{- if $as.enabled }}
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: {{ include "cashflow.componentName" (list $root $component) }}
  labels:
    {{- include "cashflow.componentLabels" (list $root $component) | nindent 4 }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ include "cashflow.componentName" (list $root $component) }}
  minReplicas: {{ $as.minReplicas }}
  maxReplicas: {{ $as.maxReplicas }}
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: {{ $as.targetCPUUtilizationPercentage }}
  behavior:
    scaleDown:
      stabilizationWindowSeconds: 300
      policies:
        - type: Pods
          value: 1
          periodSeconds: 60
{{- end }}
{{- end -}}
