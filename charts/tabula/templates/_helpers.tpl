{{/* Names, labels and images come from the zollo-app library chart (zollo/platform). */}}
{{- define "tabula.name" -}}{{ include "zollo-app.name" . }}{{- end }}
{{- define "tabula.fullname" -}}{{ include "zollo-app.fullname" . }}{{- end }}
{{- define "tabula.chart" -}}{{ include "zollo-app.chart" . }}{{- end }}
{{- define "tabula.labels" -}}{{ include "zollo-app.labels" . }}{{- end }}
{{/* Selector labels for one component: include "tabula.selectorLabels" (list . "backend") */}}
{{- define "tabula.selectorLabels" -}}{{ include "zollo-app.selectorLabels" . }}{{- end }}
{{- define "tabula.tag" -}}{{ include "zollo-app.tag" . }}{{- end }}
{{- define "tabula.backendImage" -}}{{ include "zollo-app.image" (list . .Values.image.backend) }}{{- end }}
{{- define "tabula.browserImage" -}}{{ include "zollo-app.image" (list . .Values.image.browser) }}{{- end }}
{{- define "tabula.frontendImage" -}}{{ include "zollo-app.image" (list . .Values.image.frontend) }}{{- end }}

{{- define "tabula.secretName" -}}
{{- .Values.existingSecret | default (printf "%s-secrets" (include "tabula.fullname" .)) }}
{{- end }}

{{- define "tabula.postgresHost" -}}
{{- if .Values.postgresql.enabled }}
{{- printf "%s-postgres" (include "tabula.fullname" .) }}
{{- else }}
{{- required "externalDatabase.host is required when postgresql.enabled is false" .Values.externalDatabase.host }}
{{- end }}
{{- end }}

{{- define "tabula.postgresPort" -}}
{{- if .Values.postgresql.enabled }}5432{{ else }}{{ .Values.externalDatabase.port }}{{ end }}
{{- end }}

{{- define "tabula.postgresUser" -}}
{{- if .Values.postgresql.enabled }}{{ .Values.postgresql.user }}{{ else }}{{ .Values.externalDatabase.user }}{{ end }}
{{- end }}

{{- define "tabula.postgresDatabase" -}}
{{- if .Values.postgresql.enabled }}{{ .Values.postgresql.database }}{{ else }}{{ .Values.externalDatabase.database }}{{ end }}
{{- end }}

{{- define "tabula.redisUrl" -}}
{{- if .Values.redis.enabled }}
{{- printf "redis://%s-redis:6379/0" (include "tabula.fullname" .) }}
{{- else }}
{{- required "externalRedis.url is required when redis.enabled is false" .Values.externalRedis.url }}
{{- end }}
{{- end }}

{{/* envFrom shared by the backend, worker and migration init container */}}
{{- define "tabula.envFrom" -}}
- configMapRef:
    name: {{ include "tabula.fullname" . }}-config
- secretRef:
    name: {{ include "tabula.secretName" . }}
{{- end }}

{{/* Restart pods when the chart-managed config or secret changes */}}
{{- define "tabula.configChecksum" -}}
checksum/config: {{ include (print $.Template.BasePath "/configmap.yaml") . | sha256sum }}
{{- if not .Values.existingSecret }}
checksum/secret: {{ include (print $.Template.BasePath "/secret.yaml") . | sha256sum }}
{{- end }}
{{- end }}
