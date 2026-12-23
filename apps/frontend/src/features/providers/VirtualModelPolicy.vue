<template>
  <q-banner rounded class="provider-form-section app-surface-tonal">
    <template v-if="auth.modelTrustEnabled">
      <strong>Provider-Vorgabe: {{ trustLevel === 'private' ? 'Privat' : 'Öffentlich' }}.</strong>
      <template v-if="trustLevel === 'public'">
        Auch private Ziele gelten hier als öffentlich.
      </template>
      <template v-else-if="adaptive">
        Ein öffentliches Ziel macht nur die jeweilige Stufe oder die Klassifikation öffentlich.
      </template>
      <template v-else>
        Ein öffentliches Ziel macht den gesamten Sprachstack öffentlich.
      </template>
      <div v-if="conflicts.length" class="q-mt-xs text-weight-medium" role="status">
        Abweichende {{ trustLevel === 'private' ? 'öffentliche' : 'private' }} Ziele:
        <div v-for="entry in conflicts" :key="entry.id">
          <template v-if="entry.name">{{ entry.name }}: </template>{{ entry.targets.join(', ') }}
        </div>
      </div>
    </template>
    <div v-if="adaptive">
      Das Klassifikationsmodell erhält deine Anfrage mit Kontext. Die gewählte Stufe kann den Sessionverlauf erhalten.
    </div>
    <div v-else>
      Das Mikrofon-Audio kann an die Transkription und an ein audiofähiges Gesprächsmodell gehen.
      Auch öffentliche Ziele können für ihre Aufgabe private Profilangaben, Sessioninhalte oder Freigabefragen erhalten.
      MatoLoop speichert den Textverlauf, keine Audioaufnahme.
    </div>
    Für die Pseudonymisierung gelten zusätzlich die Einstellungen des jeweiligen Ziels.
    <template v-if="!adaptive">Sie schützt Texte, nicht deine Stimme.</template>
  </q-banner>
</template>

<script setup>
import { computed } from 'vue'
import { useAuthStore } from 'stores/auth'
import { useProviderStore } from 'stores/providers'
import { adaptiveFields, effectiveTrustLevel, internalModelFields } from './models'

const props = defineProps({
  adaptive: Boolean,
  trustLevel: { type: String, default: 'public' },
  providerId: { type: String, default: null },
  config: { type: Object, default: null }
})
const providers = useProviderStore()
const auth = useAuthStore()
const conflicts = computed(() => {
  const models = props.config ? [{ id: 'draft', config: props.config }]
    : providers.models.filter(model => model.providerId === props.providerId)
  if (!models.length) return []
  const fields = props.adaptive ? adaptiveFields : internalModelFields
  const targets = new Map(providers.virtualTargets.map(target => [target.model.id, target]))
  return models.flatMap(({ id, name, config }) => {
    const mismatches = []
    for (const { key, label } of fields) {
      const target = targets.get(props.adaptive ? config?.[key]?.model_id : config?.[key])
      if (target && effectiveTrustLevel(target.model, target.provider) !== props.trustLevel) {
        mismatches.push(`${label} (${target.model.name || target.model.modelId})`)
      }
    }
    return mismatches.length ? [{ id, name, targets: mismatches }] : []
  })
})
</script>
