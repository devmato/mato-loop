<template>
  <q-card flat class="app-surface">
    <q-card-section v-if="admin">
      <div class="row items-center q-col-gutter-md">
        <div class="col-12 col-sm">
          <AppSelect outlined emit-value map-options label="Gruppe" :model-value="groupId" :options="groups"
            :disable="loading" @update:model-value="selectGroup" />
        </div>
        <div class="col-12 col-sm">
          <q-input v-model="search" dense outlined clearable label="Tool oder Verbindung suchen" />
        </div>
        <div v-if="auth.modelTrustEnabled" class="col-12 col-sm-auto">
          <q-btn-toggle v-model="trust" no-caps unelevated toggle-color="primary" :disable="loading"
            :options="[{ label: 'Privat', value: 'private' }, { label: 'Öffentlich', value: 'public' }]" aria-label="Modellbereich" />
        </div>
      </div>
      <p class="text-body2 app-muted q-mb-none q-mt-sm">Gespeicherte Vorgaben für aktive globale Profile. Persönliche Regeln, Ressourcen und die aktuelle Sitzung können das Ergebnis ändern.</p>
    </q-card-section>
    <q-card-section v-else>
      <div class="text-subtitle1 text-weight-bold">Aktive Integrationen nach Agent</div>
      <div class="text-body2 app-muted">
        Die Tabelle zeigt die tatsächlich wirksame Verfügbarkeit. Wähle einen Eintrag für die Berechtigungen dieses Agenten.
      </div>
    </q-card-section>
    <q-separator />
    <q-card-section v-if="admin && agents.overviewFailed" role="status">
      Die Rechteübersicht konnte nicht geladen werden.
      <q-btn flat no-caps color="primary" label="Erneut laden" @click="load" />
      <q-btn v-if="groupId" flat no-caps color="primary" label="Filter zurücksetzen" @click="selectGroup('')" />
    </q-card-section>
    <q-card-section v-else-if="loading" role="status" class="app-muted">Rechte werden geladen …</q-card-section>
    <q-card-section v-else-if="!profiles.length" class="q-pa-xl">
      <AppStateMessage
        icon="smart_toy"
        title="Keine aktiven Agentenprofile"
        :description="groupId ? 'Für diese Gruppe ist kein aktives globales Profil freigegeben.' : 'Aktiviere ein Profil, um seine Rechte anzuzeigen.'"
      />
    </q-card-section>
    <q-card-section v-else-if="!admin && !connections.length" class="q-pa-xl">
      <AppStateMessage
        icon="extension"
        title="Noch keine Integrationen"
        description="Füge zuerst eine Integration hinzu."
      />
    </q-card-section>
    <q-card-section v-else-if="!sections.length" class="app-muted" role="status">Keine passenden Tools oder Verbindungen.</q-card-section>
    <div v-else class="agent-integration-overview__scroll">
      <table class="q-table q-table--bordered q-table--dense full-width bg-transparent">
        <thead>
          <tr>
            <th class="text-left" scope="col">{{ admin ? 'Tool / Verbindung' : 'Integration' }}</th>
            <th v-for="(profile, index) in profiles" :key="profile.id" class="text-left" scope="col">
              <div class="text-weight-medium">{{ profile.name }}</div>
              <div class="text-caption app-muted">{{ activeCount(index) }} aktiv</div>
            </th>
          </tr>
        </thead>
        <tbody v-for="section in sections" :key="section.key">
          <tr v-if="admin">
            <td>
              <q-btn flat dense no-caps no-wrap :aria-expanded="!collapsed[section.key]" :label="section.label"
                :icon="collapsed[section.key] ? 'chevron_right' : 'expand_more'" @click="collapsed[section.key] = !collapsed[section.key]" />
            </td>
            <td :colspan="profiles.length" class="app-muted">{{ section.rows.length }}</td>
          </tr>
          <tr v-for="row in collapsed[section.key] ? [] : section.rows" :key="row.id">
            <td>
              <div class="row items-center no-wrap q-gutter-sm">
                <q-avatar color="primary" text-color="white" size="28px" :icon="row.icon || typeIcon(row.integrationType)" />
                <div class="col settings-list-name">
                  <div class="text-weight-medium">{{ row.name }}</div>
                  <div class="text-caption app-muted">{{ row.caption }}</div>
                </div>
              </div>
            </td>
            <td v-for="cell in row.cells" :key="cell.id">
              <div class="row items-center no-wrap q-gutter-xs">
                <q-btn
                  flat
                  no-caps
                  dense
                  :aria-label="`${row.name} für ${cell.name}: ${cell.status.label}. ${cell.excluded ? 'Gruppe' : 'Berechtigungen'} öffnen`"
                  :to="cell.to"
                >
                  <q-avatar size="24px" :color="cell.status.color" text-color="white" :icon="cell.status.icon" />
                </q-btn>
                <q-btn
                  flat
                  round
                  dense
                  icon="info_outline"
                  size="sm"
                  :aria-label="`Details zu ${row.name} für ${cell.name}`"
                >
                  <AppMenu anchor="bottom middle" self="top middle" max-width="300px">
                    <q-card flat class="agent-integration-details app-surface">
                      <q-card-section class="q-pb-sm">
                        <div class="text-subtitle2 text-weight-bold settings-list-name">{{ row.name }} · {{ cell.name }}</div>
                        <div class="text-body2">{{ cell.status.label }}</div>
                      </q-card-section>
                      <q-separator />
                      <q-list dense>
                        <q-item v-if="cell.source">
                          <q-item-section>
                            <q-item-label caption>Verfügbarkeit</q-item-label>
                            <q-item-label>{{ cell.source }}</q-item-label>
                          </q-item-section>
                        </q-item>
                        <q-item v-if="cell.loadingMode">
                          <q-item-section>
                            <q-item-label caption>Tools</q-item-label>
                            <q-item-label>{{ cell.loadingMode }}</q-item-label>
                          </q-item-section>
                        </q-item>
                        <q-item v-for="(action, index) in cell.actions" :key="index">
                          <q-item-section>
                            <q-item-label>{{ action.label }}<template v-if="action.category && row.integrationType === 'mcp'"> · {{ categories[action.category] }}</template></q-item-label>
                            <q-item-label caption>{{ states[action.policy].label }} · {{ ruleSources[action.source] || 'Vorgabe' }}</q-item-label>
                          </q-item-section>
                        </q-item>
                      </q-list>
                    </q-card>
                  </AppMenu>
                </q-btn>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <q-card-section v-if="admin && profiles.length" class="row items-center q-gutter-sm text-caption app-muted">
      <span v-for="state in states" :key="state.icon" class="row items-center no-wrap">
        <q-icon :name="state.icon" :color="state.color" size="18px" class="q-mr-xs" />{{ state.label }}
      </span>
    </q-card-section>
  </q-card>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import AppStateMessage from 'src/shared/ui/AppStateMessage.vue'
import AppMenu from 'src/shared/ui/AppMenu.vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useAuthStore } from 'stores/auth'
import { useAgentProfileStore } from 'stores/agent-profiles'

const props = defineProps({ admin: { type: Boolean, default: false } })
const agents = useAgentProfileStore()
const auth = useAuthStore()
const route = useRoute()
const router = useRouter()
const trust = ref('private')
const search = ref('')
const term = computed(() => search.value?.trim().toLowerCase())
const groupId = computed(() => props.admin ? String(route.query.groupId || '') : '')
const loading = computed(() => props.admin && !agents.overview && !agents.overviewFailed)
const groups = computed(() => [
  { label: 'Ohne Gruppenfilter', value: '' },
  ...(agents.overview?.groups || []).map(group => ({ label: group.name, value: group.id }))
])
const profiles = computed(() => props.admin ? agents.overview?.profiles || [] : agents.agents.filter(profile => profile.enabled !== false))
const connections = computed(() => props.admin ? agents.overview?.integrations || [] : agents.integrations)
const collapsed = reactive({ integrations: false, tools: true })
watch(term, value => {
  if (value) collapsed.integrations = collapsed.tools = false
})

function selectGroup(value) {
  router.replace({ query: { ...route.query, groupId: value || undefined } })
}

function load() {
  if (props.admin) agents.fetchOverview(groupId.value, auth.modelTrustEnabled ? trust.value : 'private')
}
watch([groupId, trust], load, { immediate: true })

const categories = { read: 'Lesen', read_sensitive: 'Vertrauliches lesen', write: 'Schreiben', delete: 'Löschen' }

const states = {
  active: { label: 'Aktiv', icon: 'check', color: 'positive' },
  restricted: { label: 'Eingeschränkt', icon: 'remove_circle_outline', color: 'orange-9' },
  auto: { label: 'Automatisch', icon: 'bolt', color: 'positive' },
  ask: { label: 'Nachfragen', icon: 'help_outline', color: 'orange-9' },
  mixed: { label: 'Je nach Aktion', icon: 'tune', color: 'primary' },
  disabled: { label: 'Deaktiviert', icon: 'close', color: 'grey-7', inactive: true },
  excluded: { label: 'Durch Gruppe gesperrt', icon: 'lock', color: 'negative', inactive: true }
}
const ruleSources = {
  agent_profile: 'Agentenprofil', global: 'Instanz', default: 'Standard',
  integration: 'Verbindungsregel', hard_unavailable: 'Feste Einschränkung'
}
const sourceLabels = {
  native: 'Nativ verfügbar',
  profile: 'Für diesen Agenten festgelegt',
  base: 'Vom Basisprofil geerbt',
  selected: 'Eigene Agentenintegration',
  default: 'Profilvorgabe'
}

function typeIcon(integrationType) {
  return {
    mcp: 'hub',
    search: 'travel_explore', calendar: 'calendar_month', mail: 'mail', microsoft365: 'mail',
    support: 'confirmation_number', knowledge: 'menu_book', recipes: 'restaurant_menu',
    documents: 'description', infrastructure: 'dns', music: 'library_music',
    openscad: 'view_in_ar', coding: 'code', browser: 'web'
  }[integrationType] || 'extension'
}

function activeCount(index) {
  return sections.value.reduce((sum, section) => sum + section.rows.filter(row => !row.cells[index].status.inactive).length, 0)
}

function status(item, row, builtin) {
  if (item?.excluded || row.excluded) return states.excluded
  if (!builtin && !row.available) return { ...states.disabled, label: 'Integration nicht verfügbar' }
  if (!builtin && !item?.available) return { ...states.disabled, label: 'Nicht aktiv' }
  if (!item?.effective) return states.disabled
  if (!item.actions?.length) return states.active
  const policies = new Set(item.actions.map(action => action.policy))
  if (!builtin) {
    if (!policies.has('disabled')) return states.active
    return policies.size === 1 ? states.disabled : states.restricted
  }
  return policies.size > 1 || policies.has('disabled') ? states.mixed : states[item.actions[0].policy]
}

function target(row, profile, builtin, item, excluded) {
  if (excluded) return { name: 'admin-group-edit', params: { groupId: groupId.value } }
  if (builtin && item?.source === 'instance') return { name: 'admin-tools', query: { tab: 'availability' } }
  if (builtin || row.nativeTool) return {
    name: 'admin-tools', query: { profileId: profile.id, tab: item?.source === 'profile' ? 'availability' : 'management' }
  }
  if (row.integrationType === 'mcp') return {
    name: props.admin ? 'admin-mcp-tools' : 'settings-mcp-tools',
    params: { serverId: row.id }, query: { profileId: profile.id }
  }
  return {
    name: props.admin ? 'admin-integration-edit' : 'settings-integration-edit',
    params: { integrationId: row.id }, query: { tab: 'permissions', profileId: profile.id }
  }
}

function loadingLabel(mode) {
  return mode === 'all' ? 'Alle Tools sofort laden' : mode === 'native' ? 'Native Tools sofort laden' : 'Bei Bedarf laden'
}

function matrixRow(row, builtin) {
  const byId = new Map(row.profiles.map(item => [item.id, item]))
  return {
    ...row,
    caption: builtin ? row.id : row.scope === 'instance' ? 'Global' : 'Persönlich',
    cells: profiles.value.map(profile => {
      const item = byId.get(profile.id)
      const excluded = row.excluded || item?.excluded
      return {
        id: profile.id, name: profile.name, excluded,
        status: status(item, row, builtin), to: target(row, profile, builtin, item, excluded),
        source: excluded ? 'Gruppenvorgabe' : builtin
          ? ({ instance: 'Instanzweit deaktiviert', profile: 'Im Profil deaktiviert' }[item?.source] || 'Profil und Aktionsregeln')
          : sourceLabels[item?.source],
        loadingMode: !builtin && !excluded ? loadingLabel(item?.toolLoading) : null,
        actions: item?.actions
      }
    })
  }
}

const sections = computed(() => {
  const rows = (items, builtin) => items
    .filter(row => !term.value || `${row.name} ${builtin ? row.id : ''}`.toLowerCase().includes(term.value))
    .map(row => matrixRow(row, builtin))
  return [
    { key: 'integrations', label: 'Integrationen', rows: rows(connections.value, false) },
    { key: 'tools', label: 'Eingebaute Tools', rows: props.admin ? rows(agents.overview?.tools || [], true) : [] }
  ].filter(section => section.rows.length)
})
</script>

<style scoped>
.agent-integration-overview__scroll {
  overflow-x: auto;
  max-height: 65dvh;
}

.agent-integration-overview__scroll th,
.agent-integration-overview__scroll td {
  min-width: 112px;
  white-space: normal;
  overflow-wrap: anywhere;
}

.agent-integration-overview__scroll th:first-child,
.agent-integration-overview__scroll td:first-child {
  position: sticky;
  left: 0;
  z-index: 1;
  min-width: min(220px, 52vw);
  max-width: min(260px, 52vw);
  background: var(--app-surface);
}

.agent-integration-overview__scroll thead th {
  position: sticky;
  top: 0;
  z-index: 2;
  background: var(--app-surface);
}

.agent-integration-overview__scroll thead th:first-child {
  z-index: 3;
}

.agent-integration-details {
  min-width: 250px;
}
</style>
