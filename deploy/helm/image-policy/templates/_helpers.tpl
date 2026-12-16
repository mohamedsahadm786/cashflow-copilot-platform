{{/*
The site values the policies cannot work without: refuse to render instead of admitting
everything (a policy with no registry would match none of our images, and one with no key
would verify nothing).
*/}}
{{- define "imagepolicy.validate" -}}
{{- if not .Values.ours.registries -}}
{{- fail "image-policy: ours.registries is empty: set the registry (host[:port][/path]) that holds our signed images (6.5: the ECR prefix; k3d: values-k3d.yaml)" -}}
{{- end -}}
{{- if and (not .Values.signing.publicKey) (not .Values.signing.kms) -}}
{{- fail "image-policy: signing.publicKey or signing.kms is required: the own key is deploy/signing/cosign.pub (scripts/signing_keygen.py); on EKS the AWS KMS signing key's PEM, deploy/signing/cosign-kms.pub (the release workflow prints it; docs/runbooks/aws.md section 10)" -}}
{{- end -}}
{{- if and .Values.signing.publicKey .Values.signing.kms -}}
{{- fail "image-policy: set signing.publicKey OR signing.kms, not both (one release key)" -}}
{{- end -}}
{{- if and .Values.signing.publicKey (not (contains "BEGIN PUBLIC KEY" .Values.signing.publicKey)) -}}
{{- fail "image-policy: signing.publicKey is not a PEM public key" -}}
{{- end -}}
{{- if not .Values.provenance.builderId -}}
{{- fail "image-policy: provenance.builderId is required (the CI workflow URL that builds and signs)" -}}
{{- end -}}
{{- range .Values.thirdParty -}}
{{- if not (regexMatch "^[^@\\s]+@sha256:[0-9a-f]{64}$" .) -}}
{{- fail (printf "image-policy: thirdParty entry %q is not pinned by digest" .) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Labels on both policies. */}}
{{- define "imagepolicy.labels" -}}
app.kubernetes.io/name: image-policy
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: cashflow
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end -}}

{{/* Both policies see Pods (CREATE, UPDATE) in our namespaces only. */}}
{{- define "imagepolicy.match" -}}
matchConstraints:
  namespaceSelector:
    matchExpressions:
      - key: kubernetes.io/metadata.name
        operator: In
        values:
          {{- toYaml .Values.namespaces | nindent 10 }}
  resourceRules:
    - apiGroups: [""]
      apiVersions: [v1]
      operations: [CREATE, UPDATE]
      resources: [pods]
{{- end -}}

{{/* Every image of the object (containers, init containers, ephemeral containers). */}}
{{- define "imagepolicy.imagesVar" -}}
- name: images
  expression: >-
    object.spec.containers.map(c, c.image) +
    object.spec.?initContainers.orValue([]).map(c, c.image) +
    object.spec.?ephemeralContainers.orValue([]).map(c, c.image)
{{- end -}}
