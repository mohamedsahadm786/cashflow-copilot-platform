{{- define "eksplatform.labels" -}}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: cashflow-copilot
app.kubernetes.io/instance: {{ .Release.Name }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{/* infra.<key>, required: the eks-demo root Application passes Terraform's gitops_values. */}}
{{- define "eksplatform.infra" -}}
{{- $root := index . 0 -}}
{{- $key := index . 1 -}}
{{- required (printf "infra.%s is required (Terraform output gitops_values, set on the eks-demo root Application by the aws-apply up job)" $key) (index $root.Values.infra $key) -}}
{{- end -}}

{{/* A Secrets Manager name under this environment's prefix: (list $ "db-app"). */}}
{{- define "eksplatform.secretName" -}}
{{- printf "%s/%s" (include "eksplatform.infra" (list (index . 0) "secretsPrefix")) (index . 1) -}}
{{- end -}}

{{- define "eksplatform.storeRef" -}}
secretStoreRef:
  kind: ClusterSecretStore
  name: {{ .Values.secretStore.name }}
{{- end -}}

{{/* The RDS CA bundle file for the infra Region. */}}
{{- define "eksplatform.rdsCa" -}}
{{- $region := include "eksplatform.infra" (list . "region") -}}
{{- $file := printf "files/rds-ca-%s.pem" $region -}}
{{- $pem := .Files.Get $file -}}
{{- if not $pem -}}
{{- fail (printf "%s is missing: add the Region's RDS CA bundle (https://truststore.pki.rds.amazonaws.com/%s/%s-bundle.pem)" $file $region $region) -}}
{{- end -}}
{{- $pem -}}
{{- end -}}
