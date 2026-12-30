<template>
  <section>
    <header class="settings-section-header">
      <h2 class="text-h6 text-weight-bold q-my-none">App-Einstellungen</h2>
    </header>
    <q-card flat class="app-surface">
      <q-card-section>
        <h3 class="text-subtitle1 text-weight-medium q-my-none q-mb-sm"><q-icon name="directions_car" color="primary" class="q-mr-sm" />CarPlay</h3>
        <div v-if="failed" role="status">
          Die CarPlay-Einstellungen konnten nicht geladen werden.
          <q-btn flat no-caps color="primary" label="Erneut versuchen" @click="refresh" />
        </div>
        <div v-else-if="!state" role="status">CarPlay-Einstellungen werden geladen.</div>
        <template v-else>
          <q-toggle label="CarPlay auf diesem Gerät aktivieren" :model-value="state.carPlayEnabled"
            :disable="saving || (!state.carPlayAvailable && !state.carPlayEnabled)" @update:model-value="setCarPlay" />
          <p v-if="!state.carPlayAvailable" class="text-body2 app-muted q-mb-none">CarPlay ist derzeit nicht verfügbar.</p>
          <p class="text-body2 q-mb-none q-mt-sm">{{ warning }}</p>
        </template>
      </q-card-section>
    </q-card>
  </section>
</template>

<script setup>
import { useConfirm } from 'src/composables/confirm'
import { device } from 'src/mobile/client'
import { useDeviceSettings } from 'src/mobile/useDeviceSettings'

const { confirm } = useConfirm()
const { state, failed, saving, refresh, change } = useDeviceSettings()
const warning = 'Auch bei gesperrtem iPhone können Mitfahrende private Gespräche und Ergebnisse aus deinen Chats und Projekt-Chats hören. '
  + 'Sie können zwischen Chats wechseln, Aufgaben starten und über Freigaben entscheiden, die per Sprache erlaubt sind. '
  + 'MatoLoop prüft nicht, wer spricht. Achte auf den Verkehr und bediene das Gerät nur im Stand.'

async function setCarPlay(enabled) {
  if (enabled && !await confirm(warning, 'CarPlay aktivieren?', { okLabel: 'Aktivieren', okColor: 'primary' })) return
  await change(() => device.setCarPlay(enabled ? { enabled: true, scope: 'voice' } : { enabled: false }))
}
</script>
