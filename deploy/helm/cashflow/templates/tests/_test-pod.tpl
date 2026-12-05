{{/*
A `helm test` pod: the backend image runs `python -m cashflow.ops.checks` (stdlib HTTP,
the Temporal client, SQLAlchemy). Restricted like every pod; only the roads it needs.
Kept after the run (delete policy before-hook-creation) so `helm test --logs` can read it;
`make k3d-test` / the proof delete them afterwards (label cashflow.io/helm-test=true).
Called with (dict "root" $ "name" "api" "args" (list ...) "labels" (dict ...) "env" (list ...)).
*/}}
{{- define "cashflow.testPod" -}}
{{- $root := .root -}}
apiVersion: v1
kind: Pod
metadata:
  name: {{ include "cashflow.componentName" (list $root (printf "test-%s" .name)) }}
  labels:
    {{- include "cashflow.labels" $root | nindent 4 }}
    app.kubernetes.io/component: test
    cashflow.io/helm-test: "true"
    {{- with .labels }}
    {{- toYaml . | nindent 4 }}
    {{- end }}
  annotations:
    helm.sh/hook: test
    helm.sh/hook-delete-policy: before-hook-creation
spec:
  restartPolicy: Never
  serviceAccountName: {{ include "cashflow.componentName" (list $root "tests") }}
  automountServiceAccountToken: false
  enableServiceLinks: false
  securityContext:
    {{- include "cashflow.podSecurityContext" (list $root 10001) | nindent 4 }}
  {{- with $root.Values.imagePullSecrets }}
  imagePullSecrets:
    {{- toYaml . | nindent 4 }}
  {{- end }}
  containers:
    - name: check
      image: {{ include "cashflow.image" (list $root $root.Values.image.backend) }}
      imagePullPolicy: {{ $root.Values.image.backend.pullPolicy }}
      command: ["python", "-m", "cashflow.ops.checks"]
      args:
        {{- toYaml .args | nindent 8 }}
      {{- with .env }}
      env:
        {{- toYaml . | nindent 8 }}
      {{- end }}
      resources:
        {{- toYaml $root.Values.tests.resources | nindent 8 }}
      securityContext:
        {{- include "cashflow.containerSecurityContext" $root | nindent 8 }}
      volumeMounts:
        {{- include "cashflow.tmpMount" $root | nindent 8 }}
  volumes:
    {{- include "cashflow.tmpVolume" "16Mi" | nindent 4 }}
{{- end -}}
