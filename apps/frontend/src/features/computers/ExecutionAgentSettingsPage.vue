<template>
  <section>
    <header class="settings-section-header">
      <div>
        <h3 class="text-h6 text-weight-bold q-my-none">Geräte</h3>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">
          {{ agents.personalComputersAllowed ? 'Lokale Datei- und Shell-Funktionen mit MatoLoop verbinden.' : 'Die Administration hat eigene Computer deaktiviert.' }}
        </p>
      </div>
      <div class="settings-scope-actions row items-center col-auto">
        <q-btn
          v-if="updateCandidates.length || maintenanceBusy" outline no-caps color="primary" icon="system_update"
          :label="`Agents aktualisieren (${updateCandidates.length})`" :loading="maintenanceBusy"
          :disable="agents.loading || actionBusy.size > 0 || maintenanceBusy" @click="maintain(null, 'update')"
        />
        <q-btn color="primary" unelevated no-caps icon="add" label="Computer hinzufügen" :disable="!agents.loaded || !agents.personalComputersAllowed" @click="openCreate" />
      </div>
    </header>

    <q-table
      flat bordered class="app-surface" row-key="id"
      :rows="agents.items" :columns="columns" :loading="agents.loading"
      :visible-columns="$q.screen.lt.sm ? ['name', 'status', 'actions'] : undefined"
      :rows-per-page-options="[0]" :pagination="{ rowsPerPage: 0 }"
    >
      <template #no-data>
        <div v-if="agents.loading" role="status">Computer werden geladen …</div>
        <div v-else-if="agents.loadFailed && !agents.loaded" class="text-body2 app-muted" role="status">
          Die Computer konnten nicht geladen werden.
          <q-btn flat dense no-caps color="primary" label="Erneut laden" @click="load" />
        </div>
        <div v-else-if="agents.loaded && !agents.personalComputersAllowed" class="q-pa-md">Kein Computer verfügbar</div>
        <div v-else-if="agents.loaded" class="q-pa-md">
          <div>Noch kein Computer eingerichtet</div>
          <div class="text-caption app-muted">Füge einen Computer hinzu und verbinde ihn mit dem einmalig angezeigten Token.</div>
        </div>
      </template>
      <template #body-cell-name="props">
        <q-td :props="props">
          <q-btn flat no-caps color="primary" padding="none" :label="agentDisplayName(props.row)" @click="openManage(props.row)" />
          <div v-if="props.row.id === agents.defaultExecutionAgentId" class="text-caption app-muted">Standardcomputer</div>
        </q-td>
      </template>
      <template #body-cell-version="props">
        <q-td :props="props">
          {{ props.row.agentVersion || 'Unbekannt' }}
          <q-icon
            v-if="props.row.agentVersion && props.row.agentVersion !== referenceVersion"
            name="info_outline" color="primary" size="xs" class="q-ml-xs"
            role="img" aria-hidden="false" tabindex="0"
            :aria-label="`Abweichende Agent-Version. ${agentVersionLabel(props.row.agentVersion, referenceVersion)}. ${referenceLabel}: ${referenceVersion || 'Unbekannt'}`"
          >
            <q-tooltip>{{ agentVersionLabel(props.row.agentVersion, referenceVersion) }} · {{ referenceLabel }}: {{ referenceVersion || 'Unbekannt' }}</q-tooltip>
          </q-icon>
        </q-td>
      </template>
      <template #body-cell-status="props">
        <q-td :props="props">
          <q-badge :color="statusColor(props.row)" :text-color="statusTextColor(props.row)" :label="statusLabel(props.row)" />
          <div v-if="props.row.maintenance" class="text-caption" role="status">{{ maintenanceLabel(props.row.maintenance) }}</div>
        </q-td>
      </template>
      <template #body-cell-actions="props">
        <q-td :props="props">
          <q-btn flat round icon="settings" color="primary" :aria-label="`${agentDisplayName(props.row)} verwalten`" @click="openManage(props.row)" />
          <q-btn v-if="!props.row.integrated" flat round icon="delete_outline" color="negative" :aria-label="`${agentDisplayName(props.row)} entfernen`" :loading="revoking.has(props.row.id)" :disable="actionBusy.has(props.row.id)" @click="revoke(props.row)" />
        </q-td>
      </template>
    </q-table>

    <ExecutionAgentConfigDialog
      :model-value="configDialogOpen && (!managedAgentId || Boolean(managedAgent))"
      :agent="managedAgent"
      :busy="actionBusy.has(managedAgentId)"
      @update:model-value="configDialogOpen = $event"
      @created="showPairingToken"
      @copy-command="copy($event, 'Installationsbefehl')"
    >
      <template v-if="managedAgent" #overview>
        <dl class="q-ma-none q-gutter-y-md">
          <div v-for="detail in computerDetails" :key="detail.label">
            <dt class="text-caption app-muted">{{ detail.label }}</dt>
            <dd class="q-ma-none settings-list-name">{{ detail.value }}</dd>
          </div>
        </dl>
        <div>
          <div class="text-subtitle2">{{ agentVersionLabel(managedAgent.agentVersion, referenceVersion) }}</div>
          <div v-if="!managedAgent.connected" class="text-caption app-muted">Zuletzt gemeldeter Agent-Stand</div>
        </div>
        <div>
          <div class="text-caption app-muted">Agent-Version · Commit-Datum (UTC) und Commit</div>
          <div>{{ managedAgent.agentVersion || 'Unbekannt' }}</div>
        </div>
        <div>
          <div class="text-caption app-muted">{{ referenceLabel }}</div>
          <div>{{ referenceVersion || 'Unbekannt' }}</div>
        </div>
        <div v-if="managedAgent.integrated" class="text-body2 app-muted">Die Instanz verwaltet die Verbindung und die Updates dieses Computers.</div>
        <div v-else class="text-body2 app-muted">
          Ein Update übernimmt die Agent-Zielversion dieser Instanz. Sie kann auch älter sein. Das Commit-Datum zeigt das Alter, nicht die neueste verfügbare Veröffentlichung.
        </div>
        <div v-if="!managedAgent.integrated && !agents.installationTarget" class="text-body2 app-muted">
          Für diesen MatoLoop-Stand ist kein reproduzierbares Web-Update verfügbar.
        </div>
        <div v-if="managedAgent.maintenance" class="text-body2" role="status">{{ maintenanceLabel(managedAgent.maintenance) }}</div>
      </template>
      <template v-if="managedAgent?.integrated" #actions>
        <div v-if="managedAgent.resetPending" role="status">Das Zurücksetzen wurde angefordert und ist noch nicht abgeschlossen.</div>
        <div v-else>
          <div class="text-body2">Beim Zurücksetzen werden dein Linux-Konto und alle Dateien im Home-Verzeichnis unwiderruflich gelöscht.</div>
          <div v-if="managedAgent.powerState === 'offline'" class="text-body2 app-muted">{{ apiErrorMessage({ code: 'executionAgent.unavailable' }) }}</div>
          <q-btn
            class="q-mt-sm" outline no-caps color="negative" icon="warning_amber" label="Computer zurücksetzen"
            :loading="agents.resetting" :disable="confirmingReset || managedAgent.powerState === 'offline'"
            @click="resetComputer(managedAgent)"
          />
        </div>
      </template>
      <template v-else-if="managedAgent" #actions>
        <div v-if="!agents.installationTarget" class="text-body2 app-muted">Für diesen MatoLoop-Stand ist kein reproduzierbares Web-Update verfügbar.</div>
        <q-list>
          <q-item v-if="supportsUpdate(managedAgent)" clickable :disable="maintenanceDisabled || !agents.installationTarget" @click="maintain(managedAgent, 'update')">
            <q-item-section avatar><q-icon name="update" /></q-item-section>
            <q-item-section>Agent aktualisieren</q-item-section>
          </q-item>
          <q-item v-if="managedAgent.pairingState !== 'paired'" clickable :disable="actionBusy.has(managedAgentId)" @click="openPairingToken(managedAgent)">
            <q-item-section avatar><q-icon name="key" /></q-item-section>
            <q-item-section>Neuen Kopplungstoken erstellen</q-item-section>
          </q-item>
          <q-item v-else clickable :disable="actionBusy.has(managedAgentId)" @click="unpair(managedAgent)">
            <q-item-section avatar><q-spinner v-if="unpairing.has(managedAgentId)" color="negative" /><q-icon v-else name="link_off" color="negative" /></q-item-section>
            <q-item-section>{{ unpairing.has(managedAgentId) ? 'Computer wird entkoppelt …' : 'Computer entkoppeln' }}</q-item-section>
          </q-item>
          <q-item v-if="!managedAgent.updateRequired && managedAgent.operations?.includes('maintenance.start')" clickable :disable="maintenanceDisabled" @click="maintain(managedAgent, 'uninstall')">
            <q-item-section avatar><q-icon name="delete_sweep" color="negative" /></q-item-section>
            <q-item-section>Agent deinstallieren</q-item-section>
          </q-item>
          <q-item clickable :disable="actionBusy.has(managedAgentId)" @click="revoke(managedAgent)">
            <q-item-section avatar><q-spinner v-if="revoking.has(managedAgentId)" color="negative" /><q-icon v-else name="delete_outline" color="negative" /></q-item-section>
            <q-item-section>{{ revoking.has(managedAgentId) ? 'Computer wird entfernt …' : 'Computer entfernen' }}</q-item-section>
          </q-item>
        </q-list>
      </template>
    </ExecutionAgentConfigDialog>

    <q-dialog v-model="pairingDialogOpen" :transition-duration="0" :maximized="$q.screen.lt.sm" :persistent="saving">
      <q-card class="execution-agent-dialog">
        <q-form @submit.prevent="createPairingToken">
          <q-card-section>
            <div class="text-h6">Neuen Kopplungstoken erstellen</div>
            <q-banner v-if="pairingAgent?.pairingState === 'pending'" rounded class="app-surface-tonal q-mt-md">
              Der bisherige Kopplungstoken wird sofort ungültig.
            </q-banner>
          </q-card-section>
          <q-card-section class="q-pt-none">
            <AppSelect dense
              v-model="pairingDurationSeconds"
              outlined
              emit-value
              map-options
              :options="pairingDurationOptions"
              label="Gültigkeitsdauer des Kopplungstokens"
            />
          </q-card-section>
          <q-card-actions align="right" class="q-pa-md q-pt-none">
            <q-btn v-close-popup flat no-caps label="Abbrechen" :disable="saving" />
            <q-btn unelevated no-caps color="primary" label="Token erstellen" type="submit" :loading="saving" />
          </q-card-actions>
        </q-form>
      </q-card>
    </q-dialog>

    <q-dialog v-model="tokenDialogOpen" :transition-duration="0" persistent :maximized="$q.screen.lt.sm" @hide="pairingResult = null">
      <q-card class="execution-agent-dialog">
        <q-card-section>
          <div class="text-h6">Kopplungstoken</div>
          <q-banner rounded class="app-surface-tonal q-mt-md">
            Dieser Kopplungstoken wird nur einmal angezeigt. Bewahre ihn sicher auf und teile ihn nicht.
          </q-banner>
        </q-card-section>
        <q-card-section class="q-pt-none q-gutter-y-md">
          <q-input dense :model-value="pairingResult?.agent?.id" readonly outlined label="Computer-ID">
            <template #append>
              <q-btn flat round dense icon="content_copy" aria-label="Computer-ID kopieren" @click="copy(pairingResult?.agent?.id, 'Computer-ID')" />
            </template>
          </q-input>
          <q-input dense :model-value="pairingResult?.websocketUrl" readonly outlined label="WebSocket-Adresse">
            <template #append>
              <q-btn flat round dense icon="content_copy" aria-label="WebSocket-Adresse kopieren" @click="copy(pairingResult?.websocketUrl, 'WebSocket-Adresse')" />
            </template>
          </q-input>
          <q-input dense :model-value="formatExpiry(pairingResult?.pairingTokenExpiresAt)" readonly outlined label="Gültig bis" />
          <q-input dense :model-value="pairingResult?.pairingToken" readonly outlined type="textarea" autogrow label="Kopplungstoken">
            <template #append>
              <q-btn flat round dense icon="content_copy" aria-label="Kopplungstoken kopieren" @click="copy(pairingResult?.pairingToken, 'Kopplungstoken')" />
            </template>
          </q-input>
        </q-card-section>
        <q-card-actions align="right" class="q-pa-md q-pt-none">
          <q-btn unelevated no-caps color="primary" label="Schließen" @click="closeTokenDialog" />
        </q-card-actions>
      </q-card>
    </q-dialog>
  </section>
</template>

<script setup>
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { copyToClipboard, useQuasar } from 'quasar'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import ExecutionAgentConfigDialog from 'src/features/computers/ExecutionAgentConfigDialog.vue'
import { agentDisplayName, agentPlatformLabel, agentStatusLabel as statusLabel, canWake } from 'src/features/computers/display'
import { agentVersionLabel } from 'src/features/computers/version'
import { useConfirm } from 'src/composables/confirm'
import { formatAbsoluteDateTime } from 'src/utils/date-time'
import { apiErrorMessage, errorDescriptor, isApiConnectionFailure } from 'src/utils/api-errors'
import { muteAgentUpdateErrors, notifyError, withProgressNotice, withRemovalNotice } from 'src/utils/notifications'
import { MAINTENANCE_LIMIT_MS } from './store'
import { useExecutionAgentStore } from 'stores/execution-agents'

defineOptions({ name: 'ExecutionAgentSettingsPage' })

const pairingDurationChoices = [
  { label: '30 Minuten', value: 1800 },
  { label: '1 Stunde', value: 3600 },
  { label: '4 Stunden', value: 14_400 },
  { label: '12 Stunden', value: 43_200 },
  { label: '24 Stunden', value: 86_400 }
]
const expiryFormatter = new Intl.DateTimeFormat('de-DE', {
  day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', timeZoneName: 'short'
})
const $q = useQuasar()
const { confirm } = useConfirm()
const agents = useExecutionAgentStore()
const referenceVersion = computed(() => agents.installationTarget?.version ?? agents.backendVersion)
const referenceLabel = computed(() => agents.installationTarget ? 'Agent-Zielversion dieser Instanz' : 'MatoLoop-Version')
const configDialogOpen = ref(false)
const pairingDialogOpen = ref(false)
const tokenDialogOpen = ref(false)
const pairingAgent = ref(null)
const pairingResult = ref(null)
const pairingDurationSeconds = ref(null)
const saving = ref(false)
const maintenanceBusy = ref(false)
const confirmingReset = ref(false)
const resetPhrase = 'ZURÜCKSETZEN'
const revoking = ref(new Set())
const unpairing = ref(new Set())
const actionBusy = computed(() => new Set([...revoking.value, ...unpairing.value]))
const managedAgentId = ref(null)
const managedAgent = computed(() => agents.byId(managedAgentId.value))
const maintenanceDisabled = computed(() => (
  actionBusy.value.has(managedAgentId.value) || maintenanceBusy.value || !canMaintain(managedAgent.value)
))
const updateCandidates = computed(() => agents.items.filter(needsUpdate))
const columns = [
  { name: 'name', label: 'Name', field: agentDisplayName, align: 'left', sortable: true },
  { name: 'platform', label: 'Betriebssystem', field: 'platform', format: agentPlatformLabel, align: 'left' },
  { name: 'version', label: 'Agent-Version', field: 'agentVersion', align: 'left' },
  { name: 'status', label: 'Status', field: statusLabel, align: 'left' },
  { name: 'actions', label: 'Aktionen', field: 'id', align: 'right' }
]
const computerDetails = computed(() => managedAgent.value ? [
  { label: 'Computer-ID', value: managedAgent.value.id },
  { label: 'Computername', value: managedAgent.value.computerName || 'Noch nicht gemeldet' },
  { label: 'Betriebssystem', value: agentPlatformLabel(managedAgent.value.platform) },
  { label: 'Status', value: statusLabel(managedAgent.value) },
  { label: 'Home-Verzeichnis', value: managedAgent.value.homeDirectory || 'Noch nicht gemeldet' },
  { label: 'Zuletzt gesehen', value: managedAgent.value.lastSeenAt ? formatAbsoluteDateTime(managedAgent.value.lastSeenAt) : 'Noch keine Verbindung' },
  ...(!managedAgent.value.integrated && managedAgent.value.pairingState === 'pending' && managedAgent.value.pairingTokenExpiresAt
    ? [{ label: 'Kopplungstoken gültig bis', value: formatExpiry(managedAgent.value.pairingTokenExpiresAt) }] : [])
] : [])

function canMaintain(agent) {
  return agent?.connected && !agent.integrated && !(['running', 'unknown'].includes(agent.maintenance?.status)
    && Date.now() - Date.parse(agent.maintenance.startedAt) <= MAINTENANCE_LIMIT_MS)
}

function supportsUpdate(agent) {
  return agent?.operations?.some(operation => ['maintenance.start', 'maintenance.update'].includes(operation))
}

function needsUpdate(agent) {
  return agents.installationTarget && canMaintain(agent) && supportsUpdate(agent)
    && agent.agentVersion !== agents.installationTarget.version
}
const pairingDurationOptions = computed(() => pairingDurationChoices.filter((option) => (
  option.value <= (agents.pairingPolicy?.maximumDurationSeconds || 0)
)))
function openCreate() {
  managedAgentId.value = null
  configDialogOpen.value = true
}

async function openPairingToken(agent) {
  try {
    const policy = await agents.fetchPairingPolicy()
    pairingDurationSeconds.value = policy.defaultDurationSeconds
  } catch {
    return
  }
  if (!agents.personalComputersAllowed) return
  pairingAgent.value = agent
  pairingDialogOpen.value = true
}

function openManage(agent) {
  managedAgentId.value = agent.id
  configDialogOpen.value = true
}

function showPairingToken(result) {
  if (!agents.personalComputersAllowed) return
  pairingResult.value = result
  tokenDialogOpen.value = true
}

async function createPairingToken() {
  if (!agents.personalComputersAllowed || !pairingAgent.value || saving.value) return
  saving.value = true
  try {
    const result = await agents.createPairingToken(pairingAgent.value.id, pairingDurationSeconds.value)
    pairingDialogOpen.value = false
    showPairingToken(result)
  } finally {
    saving.value = false
  }
}

async function resetComputer(agent) {
  if (!agent.integrated || agent.resetPending || confirmingReset.value || agents.resetting) return
  confirmingReset.value = true
  try {
    const confirmation = await confirm(
      `„${agentDisplayName(agent)}“ wird neu eingerichtet. Deine Terminals und Prozesse enden. ` +
      'Dein Linux-Konto, seine Gruppe und das gesamte Home-Verzeichnis einschließlich Arbeitskopien und Schlüssel werden unwiderruflich gelöscht. ' +
      'Für diesen Computer entfallen Session-Freigaben und gespeicherte Arbeitsordner in Sessions und Projekten. ' +
      `Computer-ID, Chats und Session-Ablage bleiben erhalten. Gib zur Bestätigung genau ${resetPhrase} ein.`,
      'Integrierten Computer zurücksetzen?', {
        okLabel: 'Zurücksetzen', maximized: $q.screen.lt.sm,
        prompt: { model: '', label: 'Bestätigung', outlined: true, autocomplete: 'off', isValid: value => value === resetPhrase }
      }
    )
    if (confirmation !== resetPhrase || !configDialogOpen.value || managedAgentId.value !== agent.id) return
    await agents.resetIntegrated(agent, confirmation)
  } catch {
    // The central API interceptor displays the error.
  } finally {
    confirmingReset.value = false
  }
}

async function unpair(agent) {
  if (actionBusy.value.has(agent.id)) return
  const accepted = await confirm(
    `„${agentDisplayName(agent)}“ entkoppeln? Der Computer wird sofort getrennt und muss für eine neue Verbindung erneut gekoppelt werden.`,
    'Computer entkoppeln',
    { okLabel: 'Entkoppeln', okColor: 'negative' }
  )
  if (!accepted || actionBusy.value.has(agent.id)) return
  unpairing.value.add(agent.id)
  try {
    await withRemovalNotice(() => agents.unpair(agent.id), {
      pending: 'Computer wird entkoppelt …', success: 'Computer entkoppelt'
    })
  } catch {
    // The central API interceptor displays the error.
  } finally {
    unpairing.value.delete(agent.id)
  }
}

async function revoke(agent) {
  if (actionBusy.value.has(agent.id)) return
  const accepted = await confirm(
    `„${agentDisplayName(agent)}“ entfernen? Der Zugriff wird sofort widerrufen und der Computer aus der Liste entfernt.`,
    'Computer entfernen',
    { okLabel: 'Entfernen', okColor: 'negative' }
  )
  if (!accepted || actionBusy.value.has(agent.id)) return
  revoking.value.add(agent.id)
  try {
    await withRemovalNotice(async () => {
      await agents.revoke(agent.id)
      if (managedAgentId.value === agent.id) {
        configDialogOpen.value = false
        managedAgentId.value = null
      }
    }, { pending: 'Computer wird entfernt …', success: 'Computer entfernt' })
  } catch {
    // The central API interceptor displays the error.
  } finally {
    revoking.value.delete(agent.id)
  }
}

function maintenanceLabel(job) {
  if (job.retryAt && job.autoUpdate?.revision === agents.installationTarget?.revision) {
    return 'Update: Erneuter Versuch geplant'
  }
  const action = job.action === 'update' ? 'Update' : 'Deinstallation'
  const result = {
    running: 'läuft', succeeded: 'abgeschlossen', failed: 'fehlgeschlagen', unknown: 'Ergebnis unbekannt'
  }[job.status] || 'Ergebnis unbekannt'
  return `${action}: ${result}${job.errorCode ? ` – ${apiErrorMessage({ code: job.errorCode })}` : ''}`
}

async function maintain(agent, action) {
  if ((agent ? actionBusy.value.has(agent.id) : actionBusy.value.size) || maintenanceBusy.value) return
  const selected = agent ? [agent] : [...updateCandidates.value]
  if (!selected.length) return
  maintenanceBusy.value = true
  try {
    if (action === 'update') {
      if (await confirmUpdates(selected)) await updateAgents(selected, Boolean(agent))
      return
    }
    if (!await confirm(
      `Agent auf „${agentDisplayName(agent)}“ deinstallieren? Programm und Dienst werden entfernt. Kopplungsdaten und Workspaces bleiben erhalten. Den Computereintrag kannst du anschließend separat entfernen.`,
      'Agent deinstallieren', { okLabel: 'Deinstallieren', okColor: 'negative' }
    )) return
    const result = await requestMaintenance(agent, action)
    if (result.status === 'accepted') $q.notify({ type: 'positive', message: 'Wartung gestartet' })
    else if (result.error) {
      $q.notify({ type: 'negative', message: `${agentDisplayName(agent)}: ${apiErrorMessage(result.error)}` })
    }
  } finally {
    maintenanceBusy.value = false
  }
}

async function updateAgents(selected, single) {
  const pending = selected.length === 1 ? 'Agent wird aktualisiert …' : `${selected.length} Agents werden aktualisiert …`
  const results = await withProgressNotice(async () => {
    const completions = []
    for (const selectedAgent of selected) {
      const { id } = selectedAgent
      const current = agents.byId(id)
      const name = agentDisplayName(current || selectedAgent)
      if (!(single ? canMaintain(current) && supportsUpdate(current) : needsUpdate(current))) {
        completions.push({ name, status: 'skipped' })
        continue
      }
      const start = await requestMaintenance(current, 'update')
      if (start.status !== 'accepted') {
        completions.push({ name, ...start })
        continue
      }
      completions.push(agents.waitForUpdate(id, start.job)
        .then(job => ({ name, ...job }))
        .finally(start.unmute))
    }
    // The shell normally delivers changes; reconcile while waiting if an event was missed.
    const refresh = setInterval(() => {
      void agents.fetchAll({ suppressErrorToast: true }).catch(() => {})
    }, 30_000)
    try { return await Promise.all(completions) } finally { clearInterval(refresh) }
  }, pending)
  const succeeded = results.filter(result => result.status === 'succeeded').length
  const groups = [
    ['failed', 'Fehlgeschlagen'], ['unknown', 'Ergebnis unbestätigt'], ['skipped', 'Nicht gestartet']
  ].flatMap(([status, label]) => {
    const entries = results.filter(result => result.status === status)
    if (!entries.length) return []
    const names = entries.map(({ name, error, errorCode }) => {
      const detail = status === 'failed' && (error || (errorCode && errorCode !== 'maintenance.failed' && { code: errorCode }))
      return detail ? `${name} (${apiErrorMessage(detail)})` : name
    })
    return [`${label}: ${names.join(', ')}`]
  })
  const updated = succeeded ? `${succeeded} ${succeeded === 1 ? 'Agent' : 'Agents'} aktualisiert` : ''
  $q.notify({
    type: groups.length ? 'warning' : 'positive',
    message: updated || 'Kein Agent-Update bestätigt',
    ...(groups.length ? { caption: groups.join(' · ') } : {}), group: false
  })
}

function confirmUpdates(selected) {
  const names = selected.map(agent => `„${agentDisplayName(agent)}“`).join(', ')
  const interruption = selected.some(agent => agent.operations?.includes('maintenance.update.interrupt'))
    ? 'Laufende MatoLoop-Aktionen werden abgebrochen. Offene MatoLoop-Terminals und Browser-Sitzungen werden geschlossen, auch aus anderen Chats. Nicht gespeicherte Eingaben können verloren gehen. '
    : ''
  const legacy = selected.some(agent => !agent.operations?.includes('maintenance.update.interrupt'))
    ? 'Ältere Agent-Versionen benötigen noch geschlossene Terminals und Browser sowie abgeschlossene Vorgänge. '
    : ''
  return confirm(
    `${names} auf die Agent-Zielversion dieser Instanz aktualisieren? Diese kann auch älter sein. ${interruption}${legacy}Die Agents sind während des Updates vorübergehend nicht verfügbar.`,
    selected.length === 1 ? 'Agent aktualisieren' : 'Agents aktualisieren', { okLabel: 'Aktualisieren' }
  )
}

async function requestMaintenance(agent, action) {
  let password = null
  do {
    if (action === 'uninstall' && agents.byId(agent.id)?.updateRequired) return { status: 'skipped' }
    const unmute = action === 'update' ? muteAgentUpdateErrors(agent.id) : undefined
    try {
      const job = await agents.startMaintenance(agent.id, action, password, { suppressErrorToast: true })
      return { status: 'accepted', job, unmute }
    } catch (error) {
      unmute?.()
      const code = errorDescriptor(error)?.code
      if (code !== 'process.sudoAuthRequired' && code !== 'process.sudoAuthFailed') {
        const unknown = isApiConnectionFailure(error)
          || ['executionAgent.outcomeUnknown', 'executionAgent.timeout', 'executionAgent.replaced'].includes(code)
        return { status: unknown ? 'unknown' : 'failed', error }
      }
      if (password && action !== 'update') notifyError(error)
      const retry = password && action === 'update' ? `${apiErrorMessage(error)} ` : ''
      password = await new Promise((resolve) => {
        $q.dialog({
          transitionDuration: 0,
          color: 'primary',
          title: 'sudo-Passwort benötigt',
          message: `${retry}Gib das sudo-Passwort auf „${agentDisplayName(agent)}“ für diese Wartung ein. Es wird nur für diesen Auftrag verwendet.`,
          prompt: { model: '', type: 'password', label: 'sudo-Passwort', outlined: true, dense: true, maxlength: 4096, autocomplete: 'new-password', isValid: Boolean },
          cancel: { label: 'Abbrechen', color: undefined, class: 'app-muted', flat: true, noCaps: true },
          ok: { label: 'Wartung starten', color: 'primary', unelevated: true, noCaps: true },
          maximized: $q.screen.lt.sm
        }).onOk(resolve).onDismiss(() => resolve(null))
      })
    }
  } while (password !== null)
  return { status: 'skipped' }
}

async function copy(value, label) {
  if (!value) return
  try {
    await copyToClipboard(value)
    $q.notify({ type: 'positive', message: `${label} kopiert` })
  } catch {
    $q.notify({ type: 'negative', message: `${label} konnte nicht kopiert werden` })
  }
}

function closeTokenDialog() {
  tokenDialogOpen.value = false
  pairingResult.value = null
}

function formatExpiry(value) {
  const date = value ? new Date(value) : null
  return date && !Number.isNaN(date.getTime()) ? expiryFormatter.format(date) : ''
}

function statusColor(agent) {
  if (agent.resetPending) return 'warning'
  if (agent.integrated && !agent.updateRequired) {
    if (canWake(agent)) return 'orange-8'
    return agent.connected ? 'green-9' : 'blue-grey-8'
  }
  if (agent.pairingState === 'pending' || agent.updateRequired) return 'warning'
  if (agent.pairingState === 'unpaired') return 'blue-grey-8'
  if (agent.pairingState === 'paired' && agent.connected) return 'green-9'
  return 'grey-8'
}

function statusTextColor(agent) {
  return ['warning', 'orange-8'].includes(statusColor(agent)) ? 'black' : 'white'
}

async function load(config = null) {
  try {
    await agents.fetchAll(config)
  } catch {
    // The central API interceptor displays errors.
  }
}

const nextPairingExpiry = computed(() => Math.min(Infinity, ...agents.items
  .filter((agent) => agent.pairingState === 'pending')
  .map((agent) => Date.parse(agent.pairingTokenExpiresAt)).filter(Number.isFinite)))
let pairingExpiryTimer
watch(nextPairingExpiry, (expiry) => {
  window.clearTimeout(pairingExpiryTimer)
  if (Number.isFinite(expiry)) {
    pairingExpiryTimer = window.setTimeout(() => agents.expirePairingTokens(Date.now()), Math.max(0, expiry - Date.now()))
  }
}, { immediate: true })

watch(() => agents.items.some(agent => agent.resetPending), (pending, _, onCleanup) => {
  if (!pending) return
  // Reconcile if the shell missed the completion event.
  const timer = setInterval(() => load({ suppressErrorToast: true }), 30_000)
  onCleanup(() => clearInterval(timer))
}, { immediate: true })

watch(() => agents.personalComputersAllowed, (allowed) => {
  if (allowed) return
  if (!managedAgentId.value) configDialogOpen.value = false
  pairingDialogOpen.value = false
  closeTokenDialog()
})
onMounted(() => load())
onBeforeUnmount(() => window.clearTimeout(pairingExpiryTimer))
</script>
