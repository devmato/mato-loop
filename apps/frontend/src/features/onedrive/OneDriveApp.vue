<template>
  <section class="column full-height no-wrap" aria-label="OneDrive">
    <div v-if="oneDrive.accountsLoading && !oneDrive.accountsLoaded" class="col flex flex-center">
      <q-spinner color="primary" size="40px" aria-label="OneDrive-Verbindungen werden geladen" />
    </div>
    <AppStateMessage
      v-else-if="oneDrive.accountsLoadFailed && !oneDrive.accountsLoaded"
      class="col q-pa-xl"
      icon="cloud_off"
      title="OneDrive konnte nicht geladen werden"
    >
      <template #actions>
        <q-btn outline no-caps color="primary" label="Erneut laden" @click="loadAccounts" />
      </template>
    </AppStateMessage>
    <AppStateMessage
      v-else-if="!oneDrive.accounts.length"
      class="col q-pa-xl"
      icon="cloud_off"
      title="Keine OneDrive-Verbindung verfügbar"
      description="Aktiviere in einer Microsoft-365-Verbindung den Dateizugriff und melde dich erneut an."
    />
    <template v-else>
      <div class="row items-center q-col-gutter-sm q-pa-sm">
        <AppSelect
          :model-value="accountId"
          class="col"
          outlined
          dense
          emit-value
          map-options
          label="Microsoft-365-Verbindung"
          :options="accountOptions"
          :disable="saving"
          @update:model-value="selectAccount"
        />
        <q-btn
          flat
          round
          dense
          icon="refresh"
          aria-label="OneDrive aktualisieren"
          :loading="itemsLoading"
          :disable="saving"
          @click="refresh"
        />
      </div>
      <q-separator />
      <div class="onedrive-layout col">
        <div v-show="!selectedItem || !$q.screen.lt.md" class="column no-wrap onedrive-list">
          <q-toolbar class="q-px-sm">
            <q-btn
              v-if="folders.length"
              flat
              round
              dense
              icon="arrow_upward"
              aria-label="Übergeordneten Ordner öffnen"
              :disable="itemsLoading || saving"
              @click="back"
            />
            <q-toolbar-title class="text-subtitle2">{{ folderTitle }}</q-toolbar-title>
            <q-btn
              v-if="currentFolder && !currentFolder.virtual && activeAccount?.config?.write_files"
              flat
              round
              dense
              icon="upload_file"
              aria-label="Datei in OneDrive hochladen"
              :disable="itemsLoading || saving"
              @click="uploadDialog = true"
            />
          </q-toolbar>
          <q-separator />
          <q-scroll-area class="col">
            <q-list separator>
              <q-item v-if="itemsLoading && !items.length" class="q-pa-lg">
                <q-item-section><q-skeleton v-for="row in 5" :key="row" type="text" /></q-item-section>
              </q-item>
              <q-item v-else-if="itemsLoadFailed" class="q-pa-lg">
                <q-item-section>
                  <q-item-label>Der Ordner konnte nicht geladen werden.</q-item-label>
                  <q-btn flat no-caps color="primary" label="Erneut laden" class="self-start q-mt-sm" @click="refresh" />
                </q-item-section>
              </q-item>
              <q-item v-else-if="!items.length" class="q-pa-lg text-center app-muted">
                <q-item-section>Dieser Ordner ist leer.</q-item-section>
              </q-item>
              <q-item
                v-for="item in items"
                :key="item.id"
                clickable
                v-ripple
                :disable="itemsLoading || saving"
                :active="selectedItem?.id === item.id"
                active-class="app-surface-tonal text-primary"
                @click="openItem(item)"
              >
                <q-item-section avatar>
                  <q-icon :name="item.virtual ? 'folder_open' : item.isFolder ? 'folder' : 'description'" :class="{ 'app-muted': item.virtual }" />
                </q-item-section>
                <q-item-section>
                  <q-item-label lines="1">{{ item.name }}</q-item-label>
                  <q-item-label caption lines="1">{{ itemCaption(item) }}</q-item-label>
                </q-item-section>
                <q-item-section side top><q-icon name="chevron_right" /></q-item-section>
              </q-item>
            </q-list>
            <div v-if="nextCursor" class="q-pa-sm">
              <q-btn outline no-caps color="primary" class="full-width" label="Weitere laden" :loading="itemsLoading" @click="loadMore" />
            </div>
          </q-scroll-area>
        </div>
        <div v-show="!$q.screen.lt.md || selectedItem" class="column no-wrap onedrive-detail">
          <q-toolbar v-if="$q.screen.lt.md && selectedItem">
            <q-btn flat round dense icon="arrow_back" aria-label="Zurück zur Dateiliste" :disable="saving" @click="closeFile" />
            <q-toolbar-title class="text-subtitle1">{{ selectedItem?.name }}</q-toolbar-title>
          </q-toolbar>
          <q-separator v-if="$q.screen.lt.md && selectedItem" />
          <AppStateMessage v-if="!selectedItem" class="col q-pa-xl" icon="description" description="Wähle eine Datei aus." />
          <AppStateMessage v-else-if="contentLoading" class="col q-pa-xl" icon="cloud_download" description="Datei wird geladen." />
          <div v-else class="col column no-wrap">
            <div class="row items-center no-wrap q-pa-sm">
              <div class="col">
                <div class="text-subtitle1 ellipsis">{{ selectedItem.name }}</div>
                <div class="text-caption app-muted">{{ selectedItem.path }} · {{ formatSize(selectedItem.size) }}</div>
              </div>
              <q-btn
                flat
                round
                dense
                icon="download"
                :href="downloadUrl"
                :aria-label="`${selectedItem.name} herunterladen`"
                download
              />
            </div>
            <q-separator />
            <q-input
              v-if="textLoaded"
              v-model="editorText"
              class="col q-pa-sm"
              outlined
              type="textarea"
              autogrow
              label="Dateiinhalt"
              :readonly="!canWrite || saving || agentBusy"
              input-style="min-height: 18rem; font-family: monospace"
            />
            <div v-if="textLoaded && agentBusy" class="text-caption app-muted q-px-sm" role="status">
              Während einer laufenden oder vorgemerkten Chat-Anfrage ist die Datei schreibgeschützt.
            </div>
            <img
              v-if="!textLoaded && previewKind === 'image' && previewUrl"
              :src="previewUrl"
              :alt="selectedItem.name"
              class="col onedrive-image q-pa-sm"
            >
            <PdfViewerPanel
              v-else-if="!textLoaded && ['pdf', 'office'].includes(previewKind) && previewUrl"
              :key="previewUrl"
              :src="previewUrl"
              :name="selectedItem.name"
              class="col q-pa-sm"
            />
            <AppStateMessage
              v-else-if="!textLoaded && previewFailed"
              class="col q-pa-xl"
              icon="description"
              title="Vorschau konnte nicht geladen werden"
              description="Diese Datei kannst du herunterladen."
            >
              <template #actions>
                <q-btn outline no-caps color="primary" label="Erneut versuchen" @click="loadContent(selectedItem)" />
              </template>
            </AppStateMessage>
            <AppStateMessage v-else-if="!textLoaded" class="col q-pa-xl" icon="description" title="Dateivorschau nicht verfügbar" description="Diese Datei kannst du herunterladen. Eine neue Datei kannst du in diesem Ordner hochladen." />
            <q-separator v-if="textLoaded && canWrite" />
            <q-card-actions v-if="textLoaded && canWrite" align="right">
              <q-btn unelevated no-caps color="primary" icon="save" label="Speichern" :loading="saving" :disable="!contentChanged" @click="save" />
            </q-card-actions>
          </div>
        </div>
      </div>
    </template>

    <q-dialog v-model="uploadDialog" :persistent="saving">
      <q-card class="app-surface" style="min-width: min(30rem, 90vw)">
        <q-card-section class="row items-center">
          <div class="text-h6 col">Datei hochladen</div>
          <q-btn flat round dense icon="close" aria-label="Dialog schließen" :disable="saving" @click="uploadDialog = false" />
        </q-card-section>
        <q-card-section>
          <q-file v-model="uploadFile" outlined clearable label="Datei auswählen" :disable="saving" />
          <div class="text-caption app-muted q-mt-sm">
            Die Datei wird als neuer Eintrag gespeichert. Bestehende Namen werden nicht überschrieben.
          </div>
        </q-card-section>
        <q-card-actions align="right">
          <q-btn flat no-caps label="Abbrechen" :disable="saving" @click="uploadDialog = false" />
          <q-btn unelevated no-caps color="primary" label="Hochladen" :loading="saving" :disable="!uploadFile || !currentFolder" @click="upload" />
        </q-card-actions>
      </q-card>
    </q-dialog>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import { useConfirm } from 'src/composables/confirm'
import PdfViewerPanel from 'src/features/files/components/PdfViewerPanel.vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import AppStateMessage from 'src/shared/ui/AppStateMessage.vue'
import { useOneDriveStore } from 'stores/onedrive'
import { useChatStore } from 'src/features/chat/store'
import { useControlCenterStore } from 'src/stores/control-center'
import { oneDrivePreviewKind } from './preview'

defineOptions({ name: 'OneDriveApp' })

const $q = useQuasar()
const { confirm } = useConfirm()
const oneDrive = useOneDriveStore()
const chat = useChatStore()
const controlCenter = useControlCenterStore()
const accountId = ref(null)
const roots = ref([])
const items = ref([])
const folders = ref([])
const nextCursor = ref(null)
const itemsLoading = ref(false)
const itemsLoadFailed = ref(false)
const selectedItem = ref(null)
const selectedSessionId = ref(null)
const contentLoading = ref(false)
const textLoaded = ref(false)
const originalText = ref('')
const editorText = ref('')
const previewUrl = ref('')
const previewFailed = ref(false)
const saving = ref(false)
const uploadDialog = ref(false)
const uploadFile = ref(null)
let loadVersion = 0
let contentVersion = 0
let preserveCrlf = false

const accountOptions = computed(() => oneDrive.accounts.map((account) => ({
  label: account.name,
  value: account.id
})))
const activeAccount = computed(() => oneDrive.accounts.find((account) => account.id === accountId.value))
const currentFolder = computed(() => folders.value.at(-1) || null)
const folderTitle = computed(() => currentFolder.value?.name || 'Freigegebene Ordner')
const previewKind = computed(() => oneDrivePreviewKind(selectedItem.value))
const canWrite = computed(() => Boolean(activeAccount.value?.config?.write_files && selectedItem.value?.etag))
const contentChanged = computed(() => editorText.value !== originalText.value)
const agentBusy = computed(() => !selectedSessionId.value
  || chat.current?.id !== selectedSessionId.value
  || chat.loading || chat.sessionVerifying || !chat.outboxLoaded
  || chat.outboxSaving || chat.messageQueueActive || Boolean(chat.current?.activeRun))
const downloadUrl = computed(() => selectedItem.value
  ? `/api/integrations/microsoft365/${accountId.value}/onedrive/items/${encodeURIComponent(selectedItem.value.id)}/content`
  : '#')

function itemCaption(item) {
  if (item.virtual) return 'Enthält freigegebene Ordner'
  return item.isFolder ? 'Ordner' : formatSize(item.size)
}

// Shows allowed roots below their non-shared parent folders. Parents are derived from
// the allowed paths only and are never loaded from OneDrive.
function rootLevel(prefix = '') {
  const allowed = roots.value.filter((root) => !roots.value.some((other) => other !== root
    && other.path !== root.path && root.path.startsWith(other.path === '/' ? '/' : `${other.path}/`)))
  const level = new Map()
  for (const root of allowed) {
    if (root.path !== '/' && !root.path.startsWith(`${prefix}/`)) continue
    const rest = root.path.slice(prefix.length).split('/').filter(Boolean)
    if (rest.length <= 1) {
      level.set(root.id, root)
      continue
    }
    const path = `${prefix}/${rest[0]}`
    const key = `virtual:${path}`
    if (!level.has(key)) level.set(key, { id: key, name: rest[0], path, isFolder: true, virtual: true })
  }
  return [...level.values()].sort((left, right) => left.name.localeCompare(right.name, 'de'))
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`
}

async function loadAccounts() {
  const sessionId = controlCenter.sessionId
  try {
    await oneDrive.fetchAccounts()
    if (sessionId !== controlCenter.sessionId) return
    const savedAccount = oneDrive.drafts[sessionId]?.accountId
    if (!await selectAccount(oneDrive.accounts.some((account) => account.id === savedAccount)
      ? savedAccount : activeAccount.value?.id ?? oneDrive.accounts[0]?.id ?? null)) return
    if (sessionId !== controlCenter.sessionId) return
    const draft = oneDrive.drafts[sessionId]
    if (draft && oneDrive.accounts.some((account) => account.id === draft.accountId)) {
      folders.value = draft.folders
      originalText.value = draft.originalText
      editorText.value = draft.editorText
      preserveCrlf = draft.preserveCrlf
      textLoaded.value = true
      selectedSessionId.value = sessionId
      selectedItem.value = draft.item
      if (currentFolder.value) await loadFolder(currentFolder.value)
    }
  } catch {
    // The central API interceptor displays the error.
  }
}

async function selectAccount(id) {
  if (!await closeFile()) return false
  const version = ++loadVersion
  accountId.value = id
  folders.value = []
  roots.value = []
  items.value = []
  nextCursor.value = null
  itemsLoading.value = Boolean(id)
  itemsLoadFailed.value = false
  if (!id) return true
  try {
    const result = await oneDrive.fetchRoots(id)
    if (version !== loadVersion) return
    roots.value = result
    items.value = rootLevel()
  } catch {
    if (version === loadVersion) itemsLoadFailed.value = true
  } finally {
    if (version === loadVersion) itemsLoading.value = false
  }
  return version === loadVersion
}

async function loadFolder(folder, cursor = null) {
  const version = ++loadVersion
  if (folder.virtual) {
    items.value = rootLevel(folder.path)
    nextCursor.value = null
    itemsLoading.value = false
    itemsLoadFailed.value = false
    return
  }
  if (!cursor) items.value = []
  itemsLoading.value = true
  itemsLoadFailed.value = false
  try {
    const result = await oneDrive.fetchItems(accountId.value, folder.id, cursor)
    if (version !== loadVersion) return
    items.value = cursor ? [...items.value, ...result.items] : result.items
    nextCursor.value = result.nextCursor || null
  } catch {
    if (version === loadVersion) itemsLoadFailed.value = true
  } finally {
    if (version === loadVersion) itemsLoading.value = false
  }
}

async function openItem(item) {
  if (!await closeFile()) return
  if (item.isFolder) {
    folders.value.push(item)
    nextCursor.value = null
    await loadFolder(item)
    return
  }
  selectedSessionId.value = controlCenter.sessionId
  selectedItem.value = item
  await loadContent(item)
}

function setPreviewUrl(url) {
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
  previewUrl.value = url
}

async function loadContent(item) {
  const kind = previewKind.value
  if (!kind) return
  const version = ++contentVersion
  contentLoading.value = true
  previewFailed.value = false
  try {
    const response = await oneDrive.fetchContent(accountId.value, item.id, {
      pdf: kind === 'office', quiet: kind !== 'text'
    })
    if (version !== contentVersion) return
    const etag = response.headers.etag || item.etag
    if (kind !== 'text') {
      const type = kind === 'image'
        ? (/\.svg$/i.test(item.name) ? 'image/svg+xml' : response.data.type || item.mimeType)
        : 'application/pdf'
      setPreviewUrl(URL.createObjectURL(new Blob([response.data], { type })))
      selectedItem.value = { ...item, etag }
      return
    }
    if (response.data.size > 1024 * 1024) return
    const bytes = await response.data.arrayBuffer()
    if (version !== contentVersion) return
    const text = new TextDecoder('utf-8', { fatal: true, ignoreBOM: true }).decode(bytes)
    if (text.includes('\0')) return
    preserveCrlf = text.includes('\r\n') && !/[\r\n]/.test(text.replaceAll('\r\n', ''))
    originalText.value = editorText.value = text.replace(/\r\n?/g, '\n')
    selectedItem.value = { ...item, etag }
    textLoaded.value = true
  } catch {
    // Text request errors are reported centrally; files that cannot be decoded stay download-only.
    if (version === contentVersion && kind !== 'text') previewFailed.value = true
  } finally {
    if (version === contentVersion) contentLoading.value = false
  }
}

// Reloads the open folder and preview after the agent changed OneDrive content.
async function refreshAfterChange() {
  const folder = currentFolder.value
  if (!accountId.value || saving.value || !folder || folder.virtual) return
  const sessionId = selectedSessionId.value
  const account = accountId.value
  const selected = selectedItem.value
  await loadFolder(folder)
  if (sessionId !== selectedSessionId.value || account !== accountId.value) return
  const current = selected && items.value.find((item) => item.id === selected.id)
  if (!current || selectedItem.value?.id !== current.id || current.etag === selected.etag) return
  if (contentChanged.value) {
    $q.notify({ type: 'warning', message: 'Die Datei wurde in OneDrive geändert. Deine ungespeicherten Änderungen bleiben erhalten.' })
    return
  }
  textLoaded.value = false
  selectedItem.value = current
  await loadContent(current)
}

async function closeFile() {
  const sessionId = selectedSessionId.value
  const item = selectedItem.value
  const draft = oneDrive.drafts[sessionId]
  if ((saving.value && item) || (contentChanged.value && !await confirm(
    'Sollen die ungespeicherten Änderungen verworfen werden?', 'Änderungen verwerfen?', { okLabel: 'Verwerfen' }
  ))) return false
  if (sessionId !== selectedSessionId.value || item !== selectedItem.value
    || draft !== oneDrive.drafts[sessionId]) return false
  if (sessionId) oneDrive.discardDraft(sessionId)
  resetFile()
  return true
}

function resetFile() {
  ++contentVersion
  selectedItem.value = null
  selectedSessionId.value = null
  contentLoading.value = false
  textLoaded.value = false
  previewFailed.value = false
  setPreviewUrl('')
  originalText.value = editorText.value = ''
}

async function back() {
  if (!await closeFile()) return
  folders.value.pop()
  nextCursor.value = null
  if (!folders.value.length) {
    items.value = rootLevel()
    itemsLoadFailed.value = false
    return
  }
  await loadFolder(currentFolder.value)
}

async function refresh() {
  if (!currentFolder.value || currentFolder.value.virtual) await selectAccount(accountId.value)
  else if (await closeFile()) await loadFolder(currentFolder.value)
}

async function loadMore() {
  if (currentFolder.value && nextCursor.value) {
    await loadFolder(currentFolder.value, nextCursor.value)
  }
}

async function save() {
  if (saving.value || !textLoaded.value || !canWrite.value || !contentChanged.value) return
  const version = contentVersion
  const item = selectedItem.value
  const text = editorText.value
  saving.value = true
  try {
    const updated = await oneDrive.replace(
      accountId.value,
      item,
      preserveCrlf ? text.replaceAll('\n', '\r\n') : text,
      item.mimeType || 'text/plain'
    )
    if (version === contentVersion) {
      selectedItem.value = updated
      originalText.value = text
      items.value = items.value.map((entry) => entry.id === updated.id ? updated : entry)
    }
    $q.notify({ type: 'positive', message: 'Datei in OneDrive gespeichert' })
  } catch {
    // The central API interceptor displays the error.
  } finally {
    saving.value = false
  }
}

async function upload() {
  if (saving.value || !activeAccount.value?.config?.write_files || !uploadFile.value || !currentFolder.value) return
  saving.value = true
  try {
    const created = await oneDrive.upload(
      accountId.value, currentFolder.value.id, uploadFile.value
    )
    items.value.push(created)
    uploadDialog.value = false
    uploadFile.value = null
    $q.notify({ type: 'positive', message: 'Datei in OneDrive hochgeladen' })
  } catch {
    // The central API interceptor displays the error.
  } finally {
    saving.value = false
  }
}

onMounted(loadAccounts)
watch(() => oneDrive.changeVersion, refreshAfterChange)
watch([selectedItem, selectedSessionId, accountId, contentChanged, editorText], ([item, sessionId, account, dirty, text]) => {
  oneDrive.activeFile = item && account && sessionId
    ? { sessionId, value: { root: 'onedrive', integration_id: account, item_id: item.id, path: item.path, dirty } }
    : null
  if (item && account && sessionId && dirty) {
    oneDrive.drafts[sessionId] = {
      accountId: account, item, folders: [...folders.value], editorText: text,
      originalText: originalText.value, preserveCrlf
    }
  } else if (item && sessionId && oneDrive.drafts[sessionId]?.item.id === item.id) {
    oneDrive.discardDraft(sessionId)
  }
}, { flush: 'sync' })
watch(() => controlCenter.sessionId, (sessionId, previous) => {
  if (sessionId === previous) return
  resetFile()
  void loadAccounts()
})
onBeforeUnmount(() => {
  oneDrive.activeFile = null
  setPreviewUrl('')
})
</script>

<style scoped>
.onedrive-image {
  min-height: 0;
  object-fit: contain;
  width: 100%;
}
.onedrive-layout {
  display: grid;
  grid-template-columns: minmax(15rem, 42%) minmax(0, 1fr);
  min-height: 0;
}
.onedrive-list { border-right: 1px solid var(--q-separator-color); min-width: 0; }
.onedrive-detail { min-width: 0; }
@media (max-width: 1023px) {
  .onedrive-layout { display: block; }
  .onedrive-list, .onedrive-detail { height: 100%; border-right: 0; }
}
</style>
