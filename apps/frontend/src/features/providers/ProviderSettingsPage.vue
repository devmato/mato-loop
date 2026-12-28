<template>
  <section>
    <header class="settings-section-header">
      <div>
        <h2 class="text-h6 text-weight-bold q-my-none">Provider</h2>
        <p class="text-body2 app-muted q-mb-none q-mt-xs">
          {{ admin ? 'Globale KI-Verbindungen und ihre Chat- und Medienmodelle verwalten.' : 'Persönliche KI-Verbindungen und ihre Chat- und Medienmodelle verwalten.' }}
        </p>
      </div>
      <div v-if="showManagement" class="settings-scope-actions row items-center col-auto">
        <q-btn
          class="col-auto"
          color="primary"
          unelevated
          no-caps
          no-wrap
          icon="add"
          label="Provider hinzufügen"
          :disable="pageLoading || (!admin && personalBlocked)"
          @click="openCreateDialog"
        />
      </div>
    </header>

    <q-tabs
      v-if="admin"
      v-model="section"
      dense
      no-caps
      align="left"
      active-color="primary"
      indicator-color="primary"
      class="q-mb-lg"
    >
      <q-tab name="general" icon="settings" label="Einstellungen" />
      <q-tab name="management" icon="dns" label="Verwaltung" />
    </q-tabs>

    <PersonalSettingsGate v-if="admin && section === 'general'" :model-value="providers.personalProvidersEnabled" title="Persönliche Provider erlauben" description="Benutzer können eigene Provider und Modelle verwalten." :disabled="gateLoading || pageLoading || loadFailed" @update:model-value="togglePersonalProviders" />

    <q-card v-if="admin && section === 'general'" flat class="app-surface q-mt-md">
      <q-card-section class="row items-center q-col-gutter-md">
        <div class="col-12 col-sm row items-center no-wrap q-gutter-md">
          <q-avatar color="primary" text-color="white" icon="security" />
          <div class="col">
            <div class="text-subtitle1 text-weight-bold">Modelltrennung</div>
            <div class="text-caption app-muted">Lege für jeden Provider fest, ob seine Modelle als privat oder öffentlich gelten. Bei aktiver Modelltrennung gelten dafür getrennte Tool-Rechte, Erinnerungen und persönliche Profilangaben.</div>
          </div>
        </div>
        <q-toggle dense :model-value="generalSettings.modelTrustEnabled" class="col-12 col-sm-auto" color="primary" aria-label="Modelltrennung" :disable="trustSettingsDisabled" @update:model-value="saveModelTrust('modelTrustEnabled', $event)" />
        <template v-if="generalSettings.modelTrustEnabled">
          <div v-for="group in modelSwitchSettings" :key="group.key" class="col-12 row items-center q-col-gutter-sm">
            <div class="col-12 col-sm">
              <div class="text-weight-medium">{{ group.label }}</div>
              <div class="text-caption app-muted">{{ group.hint }}</div>
            </div>
            <AppSelect class="col-12 col-sm-5" outlined emit-value map-options :aria-label="group.label"
              :model-value="generalSettings[group.key]" :options="group.options"
              :disable="trustSettingsDisabled" @update:model-value="saveModelTrust(group.key, $event)" />
          </div>
          <div class="col-12 row items-center no-wrap q-gutter-md">
            <div class="col">{{ hideSessionTrustLabel }}</div>
            <q-toggle dense color="primary" :aria-label="hideSessionTrustLabel" :model-value="generalSettings.hideSessionTrust"
              :disable="trustSettingsDisabled" @update:model-value="saveModelTrust('hideSessionTrust', $event)" />
          </div>
        </template>
      </q-card-section>
    </q-card>

    <div v-if="loadFailed && (!showManagement || !providerListLoaded)" class="text-body2 app-muted q-mb-md">
      Die Provider konnten nicht geladen werden.
      <q-btn flat no-caps color="primary" label="Erneut laden" @click="loadPage" />
    </div>

    <q-card v-if="showManagement && providerListLoaded && !llmProviders.length && !pageLoading" flat class="app-surface q-pa-lg">
      <div class="row items-center no-wrap q-gutter-md">
        <q-avatar color="grey-7" text-color="white" icon="hub" />
        <div>
          <div class="text-weight-medium">Noch kein Provider konfiguriert</div>
          <div class="text-body2 app-muted">Füge zum Beispiel GitHub Copilot, ChatGPT Codex oder einen OpenAI-kompatiblen Endpunkt hinzu.</div>
        </div>
      </div>
    </q-card>

    <div v-if="showManagement" class="provider-card-list">
      <q-card
        v-for="provider in llmProviders"
        :key="provider.id"
        flat
        class="app-surface provider-card"
      >
        <q-expansion-item v-model="expandedProviders[provider.id]" :duration="0" expand-separator switch-toggle-side header-class="settings-list-item items-start" :toggle-aria-label="`Modelle für ${provider.name} anzeigen`">
          <template #header>
            <q-item-section avatar>
              <q-avatar color="primary" text-color="white" :icon="providerIcon(provider)" />
            </q-item-section>
            <q-item-section class="provider-card__identity">
              <div class="row items-center q-gutter-sm">
                <q-item-label class="settings-list-name text-weight-bold">{{ provider.name }}</q-item-label>
                <q-chip dense :color="providerStatus(provider).color" text-color="white">
                  {{ providerStatus(provider).label }}
                </q-chip>
                <q-badge outline color="grey-7" :label="provider.scope === 'instance' ? 'Global' : 'Persönlich'" />
              </div>
              <q-item-label caption class="ellipsis">{{ providerDescription(provider) }}</q-item-label>
              <q-item-label caption>{{ activeModelCount(provider) }} aktiv · {{ providerModels(provider).length }} Modelle</q-item-label>
            </q-item-section>
            <q-item-section side top class="settings-list-actions">
              <div class="row items-center no-wrap q-gutter-sm" @click.stop>
                <q-toggle dense
                  :model-value="provider.enabled"
                  color="primary"
                  :aria-label="`${provider.name}: Provider aktiv`"
                  :disable="!canEdit(provider) || providerToggleLoading[provider.id]"
                  @update:model-value="toggleProvider(provider, $event)"
                />
                <div class="row items-center no-wrap q-gutter-xs">
                  <q-btn flat round dense icon="edit" :aria-label="`${provider.name} bearbeiten`" :disable="!canEdit(provider)" @click="openEditDialog(provider)" />
                  <q-btn flat round dense icon="more_vert" :aria-label="`Aktionen für ${provider.name}`">
                    <AppMenu>
                      <q-list dense style="min-width: 190px">
                        <q-item v-if="canShowUsage(provider)" v-close-popup clickable @click="usageProviderId = provider.id">
                          <q-item-section avatar><q-icon :name="provider.supportsAccountQuota ? 'speed' : 'attach_money'" /></q-item-section>
                          <q-item-section>Verbrauch &amp; Kosten</q-item-section>
                        </q-item>
                        <q-item v-if="!isVirtual(provider)" v-close-popup clickable :disable="!canEdit(provider) || !canTest(provider)" @click="testProvider(provider.id)">
                          <q-item-section avatar><q-icon name="network_check" /></q-item-section>
                          <q-item-section>Verbindung testen</q-item-section>
                          <q-inner-loading :showing="testingProviderId === provider.id" />
                        </q-item>
                        <q-separator v-if="!isVirtual(provider) || canShowUsage(provider)" />
                        <q-item v-close-popup clickable :disable="!canEdit(provider) || removalPending" class="text-negative" @click="removeProvider(provider)">
                          <q-item-section avatar><q-icon name="delete" /></q-item-section>
                          <q-item-section>Löschen</q-item-section>
                        </q-item>
                      </q-list>
                    </AppMenu>
                  </q-btn>
                </div>
              </div>
            </q-item-section>
          </template>

          <q-linear-progress v-if="syncing[provider.id] === 'automatic'" indeterminate color="primary" />
          <q-card-section class="provider-models-section">
            <div class="provider-models-toolbar">
              <div>
                <div class="text-subtitle1 text-weight-bold">Modelle</div>
                <div v-if="provider.modelsLastSyncedAt" class="text-caption app-muted">
                  Zuletzt aktualisiert: {{ formatDate(provider.modelsLastSyncedAt) }}
                </div>
              </div>
              <q-space />
              <q-btn
                v-if="!isVirtual(provider)"
                flat
                round
                dense
                icon="refresh"
                aria-label="Modelle aktualisieren"
                :disable="Boolean(syncing[provider.id]) || !canEdit(provider) || !supportsDiscovery(provider)"
                @click="syncProviderModels(provider, 'manual')"
              >
                <q-tooltip>{{ discoveryHint(provider) }}</q-tooltip>
              </q-btn>
              <q-btn
                v-if="supportsManualModels(provider) && showProminentManualAction(provider) && providerModels(provider).length"
                outline
                no-caps
                color="primary"
                icon="add"
                :label="isVirtual(provider) ? 'Modell hinzufügen' : 'Modell manuell hinzufügen'"
                :disable="!canEdit(provider)"
                @click="openModelDialog(provider)"
              />
              <q-btn v-else-if="supportsManualModels(provider) && !isVirtual(provider)" flat round dense icon="more_vert" aria-label="Weitere Modellaktionen">
                <AppMenu>
                  <q-list dense style="min-width: 230px">
                    <q-item v-close-popup clickable :disable="!canEdit(provider)" @click="openModelDialog(provider)">
                      <q-item-section avatar><q-icon name="add" /></q-item-section>
                      <q-item-section>Modell manuell hinzufügen</q-item-section>
                    </q-item>
                  </q-list>
                </AppMenu>
              </q-btn>
            </div>

            <q-banner v-if="syncFailed[provider.id]" rounded class="app-surface-tonal q-mt-md">
              <template #avatar><q-icon name="sync_problem" color="warning" /></template>
              Die Modelle konnten nicht automatisch ermittelt werden. Bestehende Einträge bleiben erhalten.
            </q-banner>

            <q-input
              v-if="providerModels(provider).length > 6"
              v-model="modelSearch[provider.id]"
              outlined
              dense
              clearable
              class="q-mt-md"
              label="Modelle durchsuchen"
            >
              <template #prepend><q-icon name="search" /></template>
            </q-input>

            <AppStateMessage
              v-if="!providerModels(provider).length"
              class="provider-models-empty app-surface-tonal q-mt-md"
              icon="view_in_ar"
              title="Keine Modelle verfügbar"
              :description="emptyModelsHint(provider)"
            >
              <template #actions>
                <q-btn
                  v-if="supportsManualModels(provider)"
                  unelevated
                  no-caps
                  color="primary"
                  icon="add"
                  :label="isVirtual(provider) ? 'Modell hinzufügen' : 'Modell manuell hinzufügen'"
                  :disable="!canEdit(provider)"
                  @click="openModelDialog(provider)"
                />
              </template>
            </AppStateMessage>

            <q-list v-else separator class="provider-model-list q-mt-md">
              <q-item v-for="model in filteredModels(provider)" :key="model.id" class="provider-model-item settings-list-item">
                <q-item-section avatar>
                  <q-avatar rounded color="primary" text-color="white" :icon="modelIcon(model)" size="38px" />
                </q-item-section>
                <q-item-section>
                  <q-item-label class="settings-list-name text-weight-medium">{{ model.name || model.modelId }}</q-item-label>
                  <q-item-label v-if="!isVirtual(provider)" caption class="model-technical-id">{{ model.modelId }}</q-item-label>
                  <div class="row items-center q-gutter-xs q-mt-xs">
                    <q-chip dense outline>{{ modelOriginLabel(model, provider) }}</q-chip>
                    <q-chip
                      v-for="capability in normalizeModelCapabilities(model.capabilities)"
                      :key="capability"
                      dense
                      outline
                      :icon="capabilityIcon(capability)"
                    >
                      {{ modelCapabilityLabel(capability) }}
                    </q-chip>
                    <q-chip v-if="!isModelPresent(model) || configuredModelUnavailable(model, provider)" dense color="warning" text-color="dark">Nicht verfügbar</q-chip>
                  </div>
                </q-item-section>
                <q-item-section side top class="settings-list-actions">
                  <div class="row items-center no-wrap q-gutter-sm">
                    <q-toggle dense
                      :model-value="model.enabled"
                      color="primary"
                      :aria-label="`${model.name || model.modelId}: Modell aktiv`"
                      :disable="!canEdit(provider) || !provider.enabled || !isModelPresent(model) || modelToggleLoading[model.id]"
                      @update:model-value="toggleModel(model, provider, $event)"
                    />
                    <div class="row items-center no-wrap q-gutter-xs">
                      <q-btn flat round dense icon="tune" :aria-label="`${model.name || model.modelId}: ${hasChatRuntime(model, provider) ? 'Laufzeit bearbeiten' : 'Modell bearbeiten'}`" :disable="!canEdit(provider)" @click="openModelDialog(provider, model)" />
                      <q-btn flat round dense icon="more_vert" :aria-label="`Aktionen für ${model.name || model.modelId}`">
                        <AppMenu>
                          <q-list dense style="min-width: 210px">
                            <q-item
                              v-if="hasChatRuntime(model, provider)"
                              v-close-popup
                              clickable
                              :disable="!canEdit(provider) || !canTestModel(model, provider)"
                              @click="testModel(model, provider)"
                            >
                              <q-item-section avatar><q-icon name="network_check" /></q-item-section>
                              <q-item-section>Testen</q-item-section>
                            </q-item>
                            <q-separator v-if="hasChatRuntime(model, provider)" />
                            <q-item v-close-popup clickable :disable="!canEdit(provider) || removalPending" class="text-negative" @click="removeModel(model, provider)">
                              <q-item-section avatar><q-icon name="delete" /></q-item-section>
                              <q-item-section>Löschen</q-item-section>
                            </q-item>
                          </q-list>
                        </AppMenu>
                      </q-btn>
                    </div>
                  </div>
                </q-item-section>
              </q-item>
              <q-item v-if="!filteredModels(provider).length">
                <q-item-section class="text-center app-muted q-py-lg">Keine passenden Modelle gefunden.</q-item-section>
              </q-item>
            </q-list>
          </q-card-section>
        </q-expansion-item>
      </q-card>
    </div>

    <q-inner-loading :showing="pageLoading && !llmProviders.length" />
    <q-dialog v-if="usageProvider" :model-value="true" aria-labelledby="provider-usage-title" @update:model-value="!$event && (usageProviderId = null)">
      <q-card class="full-width">
        <q-card-section>
          <h3 id="provider-usage-title" class="text-h6 q-my-none">Verbrauch &amp; Kosten</h3>
          <div class="text-caption app-muted">{{ usageProvider.name }}</div>
        </q-card-section>
        <q-card-section v-if="quotaProvider" class="q-pt-none" :aria-busy="Boolean(activeQuota?.loading)">
          <dl v-if="activeQuota?.data?.windows?.length" class="q-my-none">
            <div v-for="(window, index) in activeQuota.data.windows" :key="index" class="q-mb-sm">
              <dt class="text-weight-medium">{{ quotaWindowLabel(window.windowSeconds) || 'Limitfenster' }}</dt>
              <dd class="q-ml-none">
                {{ window.remainingPercent }} % übrig
                <span v-if="window.resetAt" class="text-caption app-muted"> · Reset: {{ formatDate(window.resetAt * 1000) }}</span>
              </dd>
            </div>
          </dl>
          <p v-else-if="activeQuota?.loading" class="app-muted q-mb-none" role="status">Kontoquote wird geladen …</p>
          <p v-else class="app-muted q-mb-none">Zurzeit ist keine Kontoquote verfügbar.</p>
          <p v-if="activeQuota?.data?.stale" class="text-caption app-muted q-mt-sm q-mb-none" role="status">
            Letzter bekannter Stand: {{ formatDate(Date.parse(activeQuota.data.observedAt)) }}
          </p>
        </q-card-section>
        <q-card-section v-if="usageDataProviderId" class="q-pt-none" :aria-busy="usage.loading">
          <UsagePeriodSelect v-model="usagePeriod" :loading="usage.loading" />
          <p v-if="usage.loading" class="app-muted q-mt-md q-mb-none" role="status">Verbrauch wird geladen …</p>
          <p v-else-if="usage.loadFailed" class="app-muted q-mt-md q-mb-none" role="status">Der Verbrauch konnte nicht geladen werden.</p>
          <template v-else>
            <p v-if="!usageTotals.length" class="app-muted q-mt-md q-mb-xs">Keine Verbrauchsdaten für diesen Zeitraum verfügbar.</p>
            <div v-for="total in usageTotals" :key="`${total.unit}:${total.source}`">
              <p class="text-subtitle1 q-mt-md q-mb-xs">{{ total.amount == null ? 'Nicht verfügbar' : formatProviderUsageValue(total) }}</p>
              <p v-if="total.unit === 'github_ai_credit' && total.amount != null" class="text-caption app-muted q-mb-none">
                {{ formatProviderUsage(total) }} · Erfasster Verbrauch in MatoLoop, kein Rechnungsbetrag
              </p>
              <p v-else class="text-caption app-muted q-mb-none">{{ providerUsageLabel(total) }} · Nur Aufrufe in MatoLoop</p>
              <p v-if="total.missingAttempts" class="text-caption app-muted q-mb-none">Unvollständig: {{ formatMetricInteger(total.missingAttempts) }} {{ total.missingAttempts === 1 ? 'Aufruf' : 'Aufrufe' }} ohne Wert</p>
            </div>
          </template>
        </q-card-section>
        <q-card-actions align="right">
          <q-btn flat no-caps label="Aktualisieren" :loading="quotaProvider ? Boolean(activeQuota?.loading) : usage.loading" @click="refreshUsage" />
          <q-btn flat no-caps label="Schließen" v-close-popup />
        </q-card-actions>
      </q-card>
    </q-dialog>
    <ProviderConfigDialog
      v-model="dialogOpen"
      :provider="selectedProvider"
      @provider-created="handleProviderCreated"
      @provider-updated="handleProviderUpdated"
      @codex-disconnected="handleCodexDisconnected"
      @update:model-value="onDialogChange"
    />
    <ModelConfigDialog
      v-model="modelDialogOpen"
      :provider="selectedModelProvider"
      :model="selectedModel"
      @update:model-value="onDialogChange"
    />
  </section>
</template>

<script setup>
import AppMenu from 'src/shared/ui/AppMenu.vue'
import { computed, reactive, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useRoute, useRouter } from 'vue-router'
import { api } from 'src/boot/axios'
import AppStateMessage from 'src/shared/ui/AppStateMessage.vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { quotaWindowLabel, useAccountQuota } from './account-quota'
import ModelConfigDialog from 'src/features/providers/ModelConfigDialog.vue'
import ProviderConfigDialog from 'src/features/providers/ProviderConfigDialog.vue'
import { useConfirm } from 'src/composables/confirm'
import { withRemovalNotice } from 'src/utils/notifications'
import { formatMetricInteger } from 'src/utils/resource-metrics'
import {
  discoveryState,
  isModelEffective,
  isModelPresent,
  isProviderEffective,
  MODEL_CAPABILITY_OPTIONS,
  modelCanExecuteCapability,
  modelCapabilityLabel,
  modelSupportsCapability,
  normalizeModelCapabilities,
  openAIVoiceKind
} from 'src/features/providers/models'
import { useProviderStore } from 'stores/providers'
import { useAuthStore } from 'stores/auth'
import PersonalSettingsGate from 'src/features/settings/PersonalSettingsGate.vue'
import { useGeneralSettingsStore } from 'src/features/settings/general-settings-store'
import UsagePeriodSelect from 'src/features/settings/UsagePeriodSelect.vue'
import { formatProviderUsage, formatProviderUsageValue, providerUsageLabel, useTokenUsageStore } from 'src/features/settings/token-usage-store'

defineOptions({ name: 'ProviderSettingsPage' })

const { admin } = defineProps({ admin: { type: Boolean, default: false } })
const $q = useQuasar()
const router = useRouter()
const route = useRoute()
const { confirm } = useConfirm()
const providers = useProviderStore()
const auth = useAuthStore()
const generalSettings = useGeneralSettingsStore()
const hideSessionTrustLabel = 'Vertrauensstufe in den Session-Einstellungen ausblenden'
const modelSwitchSettings = [
  {
    key: 'publicModelSwitch',
    label: 'Wechsel von privaten zu öffentlichen Modellen',
    hint: '„Verhindern“ sperrt den Wechsel zu einem öffentlichen Modell, wenn die Session oder das aktuelle Modell privat ist.',
    options: [
      { value: 'allow', label: 'Erlauben' },
      { value: 'warn', label: 'Warnen' },
      { value: 'block', label: 'Verhindern' }
    ]
  },
  {
    key: 'sessionTrustOnSwitch',
    label: 'Vertrauensstufe der Session bei Modellwechsel',
    hint: 'Beim Wechsel zwischen privat und öffentlich gilt die neue Einstufung für den gesamten bisherigen Verlauf.',
    options: [
      { value: 'keep', label: 'Beibehalten' },
      { value: 'private', label: 'Nur auf privat umstellen' },
      { value: 'follow', label: 'An Modell anpassen' }
    ]
  }
]
const usage = useTokenUsageStore()
const dialogOpen = ref(false)
const modelDialogOpen = ref(false)
const selectedProvider = ref(null)
const selectedModelProvider = ref(null)
const selectedModel = ref(null)
const testingProviderId = ref(null)
const gateLoading = ref(false)
const section = ref('general')
const expandedProviders = reactive({})
const syncing = reactive({})
const syncFailed = reactive({})
const providerToggleLoading = reactive({})
const modelToggleLoading = reactive({})
const modelSearch = reactive({})
const pageLoading = ref(true)
const loadFailed = ref(false)
const trustSettingsDisabled = computed(() => pageLoading.value || generalSettings.saving || loadFailed.value)
const providerListLoaded = ref(false)
const listedProviders = ref([])
const listedModels = ref([])
const removingProviderId = ref(null)
const removingModelId = ref(null)
const removalPending = computed(() => removingProviderId.value !== null || removingModelId.value !== null)
let loadVersion = 0
const scope = computed(() => admin ? 'instance' : 'personal')
function handleCodexDisconnected(id, requestedScope) {
  if (scope.value !== requestedScope) return
  listedProviders.value = listedProviders.value.map((provider) => provider.id === id
    ? { ...provider, hasCredential: false }
    : provider)
}
const showManagement = computed(() => !admin || section.value === 'management')
const llmProviders = computed(() => listedProviders.value.filter((item) => (
  item.id !== removingProviderId.value
  && (isRealtime(item) || ['adaptive', 'openai-codex', 'github-copilot', 'openai-compatible', 'anthropic', 'lemonade', 'azure-speech'].includes(item.adapterType))
)))
const isAdaptive = (provider) => provider.adapterType === 'adaptive'
const isInternalRealtime = (provider) => provider.adapterType === 'internal-realtime'
const isRealtime = (provider) => isInternalRealtime(provider) || ['azure-openai-realtime', 'openai-realtime'].includes(provider.adapterType)
const isVirtual = (provider) => isAdaptive(provider) || isInternalRealtime(provider)
const hasChatRuntime = (model, provider) => !isVirtual(provider) && modelSupportsCapability(model, 'chat')
const personalBlocked = computed(() => !providers.personalProvidersEnabled && !auth.isAdmin)
const canEdit = (provider) => provider.scope === scope.value && (admin ? auth.isAdmin : !personalBlocked.value)
const canShowQuota = (provider) => canEdit(provider) && provider.supportsAccountQuota
  && provider.enabled && provider.hasCredential
const canShowUsageData = (provider) => canEdit(provider) && provider.supportsUsageAccounting
const canShowUsage = (provider) => canShowQuota(provider) || canShowUsageData(provider)
const usageProviderId = ref(null)
const usageProvider = computed(() => llmProviders.value.find(provider => provider.id === usageProviderId.value && canShowUsage(provider)))
const quotaProvider = computed(() => usageProvider.value && canShowQuota(usageProvider.value) ? usageProvider.value : null)
const activeQuota = useAccountQuota(computed(() => quotaProvider.value?.id))
const usageDataProviderId = computed(() => usageProvider.value && canShowUsageData(usageProvider.value) ? usageProvider.value.id : null)
const usagePeriod = ref({ period: '30' })
const usageTotals = computed(() => {
  const totals = new Map()
  for (const row of usage.rows) {
    if (row.provider_id !== usageDataProviderId.value || !row.provider_usage) continue
    const { unit, source, amount, missingAttempts } = row.provider_usage
    const key = `${unit}:${source}`
    const total = totals.get(key) ?? { unit, source, amount: null, missingAttempts: 0 }
    if (amount != null) total.amount = (total.amount ?? 0) + Number(amount)
    total.missingAttempts += missingAttempts
    totals.set(key, total)
  }
  return [...totals.values()]
})
async function loadUsageData() {
  if (!usageDataProviderId.value) return
  try { await usage.fetchUsage(admin, usagePeriod.value, usageDataProviderId.value) } catch { /* Central API notification. */ }
}
watch([usageDataProviderId, usagePeriod], loadUsageData)

function refreshUsage() {
  if (quotaProvider.value) void providers.fetchAccountQuota(quotaProvider.value.id, { refresh: true })
  if (usageDataProviderId.value) void loadUsageData()
}

async function prepareScope(scope) {
  providers.selectScope(scope)
  await providers.fetchAll()
}

async function loadPage() {
  const version = ++loadVersion
  const requestedScope = scope.value
  const isCurrent = () => version === loadVersion && scope.value === requestedScope
  pageLoading.value = true
  loadFailed.value = false
  try {
    if (admin) await generalSettings.fetchSettings()
    if (!isCurrent()) return
    await providers.fetchPersonalPolicy()
    if (!isCurrent()) return
    if (!admin && personalBlocked.value) {
      await router.replace({ name: 'settings-personalization' })
      return
    }
    const data = (await api.get('/providers', { params: { scope: requestedScope } })).data
    if (!isCurrent()) return
    listedProviders.value = data.providers.map((provider) => ({ ...provider, scope: requestedScope }))
    listedModels.value = data.models
    providerListLoaded.value = true
  } catch {
    if (isCurrent()) loadFailed.value = true
    // The central API interceptor displays the error.
  } finally {
    if (isCurrent()) pageLoading.value = false
  }
}

function onDialogChange(open) { if (!open) void loadPage() }

async function togglePersonalProviders(enabled) {
  gateLoading.value = true
  try {
    await providers.setPersonalProvidersEnabled(enabled)
  } finally {
    gateLoading.value = false
  }
}

async function saveModelTrust(key, value) {
  try {
    await generalSettings.saveSettings({ [key]: value })
    $q.notify({ type: 'positive', message: 'Einstellung gespeichert.' })
  } catch { /* Central API toast. */ }
}

function openCreateDialog() {
  selectedProvider.value = null
  void prepareScope(scope.value).then(() => { dialogOpen.value = true }).catch(() => {})
}

function openEditDialog(provider) {
  selectedProvider.value = provider
  void prepareScope(provider.scope).then(() => { dialogOpen.value = true }).catch(() => {})
}

function openModelDialog(provider, model = null) {
  if (!model && !supportsManualModels(provider)) return
  selectedModelProvider.value = provider
  selectedModel.value = model
  void prepareScope(provider.scope).then(() => { modelDialogOpen.value = true }).catch(() => {})
}

function providerModels(provider) {
  return listedModels.value.filter((model) => model.providerId === provider.id)
}

function filteredModels(provider) {
  const query = (modelSearch[provider.id] || '').trim().toLocaleLowerCase('de')
  return providerModels(provider).filter((model) => (
    model.id !== removingModelId.value && (!query || `${model.name || ''} ${model.modelId}`.toLocaleLowerCase('de').includes(query))
  ))
}

function activeModelCount(provider) {
  return providerModels(provider).filter((model) => (
    isModelEffective(model, provider) && !configuredModelUnavailable(model, provider)
  )).length
}

function configuredModelUnavailable(model, provider) {
  if (!provider.enabled || !model.enabled) return false
  if (isAdaptive(provider)) return model.agentAvailable === false
  const voice = isRealtime(provider) || (openAIVoiceKind(provider, model.modelId) && modelSupportsCapability(model, 'realtime_audio'))
  return voice && !modelCanExecuteCapability(model, 'realtime_audio')
}

function modelOriginLabel(model, provider) {
  if (isAdaptive(provider)) return 'Adaptiv'
  if (isInternalRealtime(provider)) return 'Virtuell'
  return model.origin === 'manual' ? 'Manuell' : 'Entdeckt'
}

function providerIcon(provider) {
  if (isAdaptive(provider)) return 'alt_route'
  if (provider.adapterType === 'openai-codex') return 'key'
  if (provider.adapterType === 'github-copilot') return 'smart_toy'
  if (provider.adapterType === 'lemonade') return 'developer_board'
  if (provider.adapterType === 'azure-speech') return 'graphic_eq'
  if (isRealtime(provider)) return 'record_voice_over'
  return 'hub'
}

function providerStatus(provider) {
  if (!provider.enabled) return { label: 'Deaktiviert', color: 'grey-7' }
  if (provider.adapterType === 'github-copilot' && !provider.hasCredential) {
    return { label: 'GitHub-Token fehlt', color: 'warning' }
  }
  if (['anthropic', 'azure-speech', 'azure-openai-realtime', 'openai-realtime'].includes(provider.adapterType) && !provider.hasCredential) {
    return { label: 'API-Key fehlt', color: 'warning' }
  }
  if (provider.adapterType === 'openai-codex' && !provider.hasCredential) {
    return { label: 'Nicht verbunden', color: 'warning' }
  }
  return { label: 'Aktiv', color: 'positive' }
}

function providerDescription(provider) {
  if (isAdaptive(provider)) return 'MatoLoop Adaptive · Automatische Modellauswahl'
  if (isInternalRealtime(provider)) return 'Interner Sprachstack · Echtzeit-Sprachgespräche'
  if (isRealtime(provider)) {
    const service = provider.adapterType === 'azure-openai-realtime' ? 'Azure' : 'OpenAI'
    return `${provider.config?.baseUrl || provider.config?.base_url || 'Globale Verbindung'} · Realtime · ${service}`
  }
  if (provider.adapterType === 'openai-codex') return 'ChatGPT-Abonnement · Codex OAuth'
  if (provider.adapterType === 'github-copilot') return 'GitHub Copilot · Abonnement'
  if (provider.adapterType === 'anthropic') return 'Anthropic · Claude Messages API'
  if (provider.scope === 'instance' && !Object.keys(provider.config || {}).length) return 'Globale Verbindung'
  if (provider.adapterType === 'lemonade') {
    return `${provider.config?.baseUrl || provider.config?.base_url || 'Keine URL'} · Lemonade`
  }
  if (provider.adapterType === 'azure-speech') {
    return `${provider.config?.baseUrl || provider.config?.base_url || 'Keine URL'} · Azure Speech`
  }
  const apiType = provider.config?.apiType || provider.config?.api_type
  const protocol = apiType === 'messages' ? 'Anthropic Messages' : apiType === 'responses' ? 'Responses API' : 'Chat Completions'
  return `${provider.config?.baseUrl || provider.config?.base_url || 'Keine URL'} · ${protocol}`
}

function canTest(provider) {
  return providerModels(provider).some((model) => (
    modelSupportsCapability(model, 'chat')
    && isModelEffective(model, provider)
  ))
}

function canTestModel(model, provider) {
  return isModelPresent(model)
    && isProviderEffective(provider)
    && modelSupportsCapability(model, 'chat')
}

function supportsDiscovery(provider) {
  if (['anthropic', 'azure-speech', 'github-copilot', 'openai-codex'].includes(provider.adapterType)) return provider.hasCredential === true
  return ['openai-compatible', 'lemonade'].includes(provider.adapterType)
}

function supportsManualModels(provider) {
  return !['azure-speech', 'github-copilot'].includes(provider.adapterType)
}

function discoveryHint(provider) {
  if (supportsDiscovery(provider)) return 'Modelle vom Provider aktualisieren'
  if (provider.adapterType === 'github-copilot') return 'Für die Modellerkennung fehlt der GitHub-Token.'
  if (provider.adapterType === 'anthropic') return 'Für die Modellerkennung fehlt der Anthropic-API-Key.'
  return 'Automatische Erkennung wird nicht unterstützt'
}

function emptyModelsHint(provider) {
  if (isAdaptive(provider)) return 'Lege ein Chatmodell mit Klassifikationsmodell und den Stufen Schnell, Gründlich und Experte an.'
  if (isInternalRealtime(provider)) return 'Kombiniere vorhandene Modelle für Transkription, Gesprächssteuerung und Sprachausgabe.'
  if (provider.adapterType === 'github-copilot') {
    return provider.hasCredential
      ? 'Aktualisiere die Modelle, um die für dein Copilot-Abonnement verfügbaren Modelle zu laden.'
      : 'Hinterlege einen GitHub-Token, um die verfügbaren Modelle zu laden.'
  }
  return supportsManualModels(provider) ? 'Starte die Erkennung erneut oder hinterlege ein Modell manuell.'
    : 'Aktualisiere die Modelle, um Azure Speech Fast Transcription zu erkennen.'
}

function capabilityIcon(capability) {
  return MODEL_CAPABILITY_OPTIONS.find((option) => option.value === capability)?.icon || 'extension'
}

function modelIcon(model) {
  const capability = normalizeModelCapabilities(model.capabilities).find((item) => item !== 'chat') || 'chat'
  return capabilityIcon(capability)
}

function showProminentManualAction(provider) {
  return discoveryState(provider, syncing[provider.id], syncFailed[provider.id]) !== 'synced'
    || providerModels(provider).length === 0
}

function formatDate(value) {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : new Intl.DateTimeFormat('de', {
    dateStyle: 'medium',
    timeStyle: 'short'
  }).format(date)
}

async function handleProviderCreated(id) {
  expandedProviders[id] = true
  const found = providers.providers.find((item) => item.id === id)
  const provider = found && { ...found, scope: providers.scope }
  if (provider && supportsDiscovery(provider)) return syncProviderModels(provider)
  await loadPage()
}

async function handleProviderUpdated(id, synchronize = true) {
  expandedProviders[id] = true
  const found = providers.providers.find((item) => item.id === id)
  const provider = found && { ...found, scope: providers.scope }
  if (synchronize && provider && supportsDiscovery(provider)) return syncProviderModels(provider)
  await loadPage()
}

async function toggleProvider(provider, enabled) {
  providerToggleLoading[provider.id] = true
  try {
    await prepareScope(provider.scope)
    await providers.setProviderEnabled(provider.id, enabled)
  } catch {
    await providers.fetchAll().catch(() => {})
  } finally {
    providerToggleLoading[provider.id] = false
    await loadPage()
  }
}

async function toggleModel(model, provider, enabled) {
  if (!enabled && !await confirm(
    isInternalRealtime(provider)
      ? `Modell „${model.name || model.modelId}“ deaktivieren? Es ist danach nicht mehr für den Echtzeit-Sprachmodus auswählbar.`
      : `Modell „${model.name || model.modelId}“ deaktivieren? Es verschwindet aus der Modellauswahl und seine Zuordnungen werden zurückgesetzt.`,
    'Modell deaktivieren', { okLabel: 'Deaktivieren' }
  )) return
  modelToggleLoading[model.id] = true
  try {
    await prepareScope(provider.scope)
    await providers.setModelEnabled(model.id, enabled)
  } catch {
    await providers.fetchAll().catch(() => {})
  } finally {
    modelToggleLoading[model.id] = false
    await loadPage()
  }
}

async function syncProviderModels(provider, mode = 'automatic') {
  if (syncing[provider.id] || !canEdit(provider) || !supportsDiscovery(provider)) return
  syncing[provider.id] = mode
  syncFailed[provider.id] = false
  try {
    const sync = () => providers.syncModels(provider.id, provider.scope, { suppressErrorToast: true })
    if (mode === 'manual') {
      await withRemovalNotice(sync, {
        pending: 'Provider-Modelle werden synchronisiert …', success: 'Provider-Modelle synchronisiert.'
      })
    } else await sync()
  } catch {
    syncFailed[provider.id] = true
  } finally {
    await loadPage()
    delete syncing[provider.id]
  }
}

async function testProvider(id) {
  testingProviderId.value = id
  try {
    await prepareScope(listedProviders.value.find((item) => item.id === id).scope)
    await providers.testProvider(id)
    $q.notify({ type: 'positive', message: 'Verbindung erfolgreich' })
  } finally {
    testingProviderId.value = null
  }
}

async function testModel(model, provider) {
  await prepareScope(provider.scope)
  await providers.testModel(model.id)
  $q.notify({ type: 'positive', message: 'Modell erfolgreich getestet' })
}

async function removeModel(model, provider) {
  if (removalPending.value || !canEdit(provider)) return
  const confirmed = await confirm(
    isInternalRealtime(provider)
      ? `Modell „${model.name || model.modelId}“ löschen? Die Zielmodelle bleiben erhalten.`
      : `Modell „${model.name || model.modelId}“ löschen? Zugewiesene Sessions verwenden danach das Standardmodell.`,
    'Modell löschen',
    { okLabel: 'Löschen' }
  )
  if (!confirmed || removalPending.value || !canEdit(provider) || !providerModels(provider).some((item) => item.id === model.id)) return
  removingModelId.value = model.id
  try {
    await withRemovalNotice(() => providers.removeModel(model.id, provider.scope), { success: 'Modell gelöscht' })
    listedModels.value = listedModels.value.filter((item) => item.id !== model.id)
  } catch { /* Central API toast. */ }
  finally { removingModelId.value = null }
}

async function removeProvider(provider) {
  if (removalPending.value || !canEdit(provider)) return
  const confirmed = await confirm(
    isVirtual(provider)
      ? `Provider „${provider.name}“ und seine virtuellen Modelle löschen? Die Zielmodelle bleiben erhalten.`
      : `Provider „${provider.name}“ einschließlich aller Modelle und Zugangsdaten löschen?`,
    'Provider löschen',
    { okLabel: 'Löschen' }
  )
  if (!confirmed || removalPending.value || !canEdit(provider) || !llmProviders.value.some((item) => item.id === provider.id)) return
  removingProviderId.value = provider.id
  try {
    await withRemovalNotice(() => providers.removeProvider(provider.id, provider.scope), { success: 'Provider gelöscht' })
    listedProviders.value = listedProviders.value.filter((item) => item.id !== provider.id)
    listedModels.value = listedModels.value.filter((item) => item.providerId !== provider.id)
  } catch { /* Central API toast. */ }
  finally { removingProviderId.value = null }
}

watch(scope, () => {
  section.value = route.query.tab === 'management' ? 'management' : 'general'
  usageProviderId.value = null
  dialogOpen.value = false
  modelDialogOpen.value = false
  providerListLoaded.value = false
  listedProviders.value = []
  listedModels.value = []
  void loadPage()
}, { immediate: true })
watch(() => route.query.tab, (tab) => { section.value = tab === 'management' ? 'management' : 'general' })
</script>
