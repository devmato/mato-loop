<template>
  <section>
    <header class="settings-section-header">
      <h2 class="text-h6 text-weight-bold q-my-none">CarPlay</h2>
    </header>
    <q-card flat class="app-surface">
      <q-card-section>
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
          <template v-if="state.carPlayEnabled">
            <q-toggle label="Wechsel zu eigenen Chats erlauben" :model-value="state.carPlayNavigation === true"
              :disable="saving" @update:model-value="setNavigation" />
            <p class="text-body2 app-muted q-mb-none">{{ navigationWarning }}</p>
          </template>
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
const warning = 'Achte immer auf den Verkehr. Bediene das Gerät nur im Stand. Auch bei gesperrtem iPhone können Mitfahrende Aufgaben im persönlichen Chat starten und Antworten hören.'
const navigationWarning = 'Damit können Mitfahrende auch in deinen anderen Chats und Projekt-Chats Aufgaben starten und Antworten hören. Eine Änderung beendet das laufende CarPlay-Gespräch.'

async function setCarPlay(enabled) {
  if (enabled && !await confirm(warning, 'CarPlay aktivieren?', { okLabel: 'Aktivieren', okColor: 'primary' })) return
  await change(() => device.setCarPlay({ enabled }))
}

async function setNavigation(navigation) {
  if (navigation && !await confirm(navigationWarning, 'Chatwechsel erlauben?', { okLabel: 'Erlauben', okColor: 'primary' })) return
  await change(() => device.setCarPlay({ enabled: true, navigation }))
}
</script>
