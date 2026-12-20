{{- define "odoo.labels" -}}
app.kubernetes.io/name: odoo
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/part-of: cashflow-copilot
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{- define "odoo.selector" -}}
app.kubernetes.io/name: odoo
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{/* infra.<key>, required: the eks-demo root Application passes Terraform's gitops_values. */}}
{{- define "odoo.infra" -}}
{{- $root := index . 0 -}}
{{- $key := index . 1 -}}
{{- $v := index $root.Values.infra $key -}}
{{- if not $v -}}
{{- fail (printf "infra.%s is required (Terraform output gitops_values, set on the eks-demo root Application by the aws-apply up job)" $key) -}}
{{- end -}}
{{- if kindIs "slice" $v }}{{ toJson $v }}{{ else }}{{ $v }}{{ end -}}
{{- end -}}

{{- define "odoo.securityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
runAsNonRoot: true
privileged: false
capabilities:
  drop: ["ALL"]
seccompProfile:
  type: RuntimeDefault
{{- end -}}

{{/* P2-15: the spare databases as "name|company|trn" lines for files/setup.sh. */}}
{{- define "odoo.extraDatabases" -}}
{{- range .Values.extraDatabases }}{{ printf "%s|%s|%s\n" .name .company (.trn | default "100000000000003") }}{{ end }}
{{- end -}}
