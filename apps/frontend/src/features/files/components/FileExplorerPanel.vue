<template>
  <div ref="explorerRoot" class="column full-height no-wrap file-explorer">
    <div class="file-explorer__controls">
      <q-toolbar class="file-explorer__toolbar q-px-sm" role="toolbar" aria-label="Dateien durchsuchen und verwalten">
        <q-btn
          class="file-icon-action"
          flat
          round
          dense
          icon="arrow_upward"
          aria-label="Zum übergeordneten Ordner"
          :disable="!explorerAvailable || atBrowserRoot"
          @click="navigateUp"
        >
          <q-tooltip>Zum übergeordneten Ordner</q-tooltip>
        </q-btn>
        <q-separator vertical inset class="q-mx-xs" />
        <InlineToolbarSearch v-model="workspace.filter" search-label="Dateien durchsuchen" :disable="!explorerAvailable">
          <q-breadcrumbs class="file-breadcrumbs col q-px-sm" gutter="xs" active-color="primary">
            <template #separator><q-icon name="chevron_right" size="18px" /></template>
            <q-breadcrumbs-el
              v-for="crumb in selectedBreadcrumbs"
              :key="crumb.path"
              :icon="crumb.icon"
              :label="crumb.label"
              :aria-label="crumb.ariaLabel"
              :class="{ 'cursor-pointer': explorerAvailable && crumb.path !== workspace.directoryPath }"
              @click="explorerAvailable && crumb.path !== workspace.directoryPath && navigateDirectory(crumb.path)"
            />
          </q-breadcrumbs>
        </InlineToolbarSearch>
        <q-btn
          flat
          round
          dense
          icon="refresh"
          aria-label="Dateien aktualisieren"
          :loading="workspace.loading[workspace.directoryPath]"
          :disable="!explorerAvailable"
          @click="refreshFiles"
        >
          <q-tooltip>Dateien aktualisieren</q-tooltip>
        </q-btn>
        <q-separator
          v-if="hasOverflowActions || canCreateFile || canCreateDirectory || canUpload"
          vertical
          inset
          class="q-mx-xs"
        />
        <q-btn
          v-if="canCreateFile || canCreateDirectory"
          class="file-explorer__primary-action"
          flat
          round
          dense
          color="primary"
          icon="add"
          aria-label="Datei oder Ordner erstellen"
        >
          <q-tooltip>Neu</q-tooltip>
          <AppMenu anchor="bottom right" self="top right">
            <q-list padding class="file-actions-menu">
              <q-item v-if="canCreateFile" clickable v-ripple v-close-popup @click="openCreateDialog('file')">
                <q-item-section avatar><q-icon name="note_add" /></q-item-section>
                <q-item-section>Neue Datei</q-item-section>
              </q-item>
              <q-item v-if="canCreateDirectory" clickable v-ripple v-close-popup @click="openCreateDialog('directory')">
                <q-item-section avatar><q-icon name="create_new_folder" /></q-item-section>
                <q-item-section>Neuer Ordner</q-item-section>
              </q-item>
            </q-list>
          </AppMenu>
        </q-btn>
        <q-btn
          v-if="canUpload"
          class="file-upload-action file-explorer__primary-action"
          flat
          round
          dense
          color="primary"
          icon="upload_file"
          aria-label="Dateien hochladen"
          :loading="workspace.uploading"
          @click="uploadInput.click()"
        >
          <q-tooltip>Dateien hochladen</q-tooltip>
        </q-btn>
        <q-btn
          v-if="hasOverflowActions || canCreateFile || canCreateDirectory || canUpload"
          flat
          round
          dense
          icon="more_vert"
          aria-label="Weitere Dateiaktionen"
        >
          <q-tooltip>Weitere Aktionen</q-tooltip>
          <AppMenu anchor="bottom right" self="top right">
            <q-list padding>
              <template v-if="!computer">
                <q-item v-if="canPaste" clickable v-ripple v-close-popup :disable="pasting" @click="pasteFile">
                  <q-item-section avatar><q-icon name="content_paste" /></q-item-section>
                  <q-item-section>„{{ clipboard.name }}“ {{ clipboard.move ? 'hierher verschieben' : 'einfügen' }}</q-item-section>
                </q-item>
                <q-item v-if="writableLocation && workspace.sessionId && (workspace.scope === 'vfs' || workspace.rootIdentity === workspace.sessionId)" clickable v-ripple v-close-popup
                  :disable="settingFolder || Boolean(workspace.loadErrors[workspace.directoryPath])" @click="setWorkingFolder">
                  <q-item-section avatar><q-icon name="home_work" /></q-item-section>
                  <q-item-section>Als Arbeitsordner festlegen</q-item-section>
                  <q-item-section v-if="workspace.workingFolder?.path === absoluteDirectory" side>
                    <q-icon name="check" color="primary" aria-label="Aktueller Arbeitsordner" />
                  </q-item-section>
                </q-item>
                <q-item v-if="chat.current && workspace.rootIdentity !== chat.current.id" clickable v-ripple v-close-popup
                  @click="openDirectory(sessionFolder(chat.current))">
                  <q-item-section avatar><q-icon name="folder_special" /></q-item-section>
                  <q-item-section>Zu dieser Session</q-item-section>
                </q-item>
                <q-item clickable v-ripple v-close-popup @click="openSettings">
                  <q-item-section avatar><q-icon name="settings" /></q-item-section>
                  <q-item-section>Persönlicher Speicher</q-item-section>
                </q-item>
              </template>
              <q-item
                v-if="directoryArchiveUrl"
                tag="a"
                :href="directoryArchiveUrl"
                download
                clickable
                v-ripple
                v-close-popup
              >
                <q-item-section avatar><q-icon name="folder_zip" /></q-item-section>
                <q-item-section>Ordner als ZIP herunterladen</q-item-section>
              </q-item>
              <q-item
                v-if="workspace.scope === 'filesystem' && selectedIsDirectory && workspace.operationAvailable('filesystem.list')"
                clickable
                v-ripple
                v-close-popup
                :disable="chat.historyActionPending || chat.outboxSaving"
                @click="setWorkdir"
              >
                <q-item-section avatar><q-icon name="home_work" /></q-item-section>
                <q-item-section>Als aktuellen Ordner verwenden</q-item-section>
              </q-item>
              <q-item
                v-if="workspace.scope === 'filesystem' && explorerAvailable"
                clickable
                v-ripple
                v-close-popup
                @click="openAbsolutePath"
              >
                <q-item-section avatar><q-icon name="drive_file_move" /></q-item-section>
                <q-item-section>Absoluten Pfad öffnen</q-item-section>
              </q-item>
              <q-separator v-if="hasOverflowActions && (canCreateFile || canCreateDirectory || canUpload)" spaced />
              <q-item v-if="canCreateFile" clickable v-ripple v-close-popup @click="openCreateDialog('file')">
                <q-item-section avatar><q-icon name="note_add" /></q-item-section>
                <q-item-section>Neue Datei</q-item-section>
              </q-item>
              <q-item v-if="canCreateDirectory" clickable v-ripple v-close-popup @click="openCreateDialog('directory')">
                <q-item-section avatar><q-icon name="create_new_folder" /></q-item-section>
                <q-item-section>Neuer Ordner</q-item-section>
              </q-item>
              <q-item v-if="canUpload" clickable v-ripple v-close-popup @click="uploadInput.click()">
                <q-item-section avatar><q-icon name="upload_file" /></q-item-section>
                <q-item-section>Dateien hochladen</q-item-section>
              </q-item>
            </q-list>
          </AppMenu>
        </q-btn>
      </q-toolbar>
      <input ref="uploadInput" type="file" multiple class="hidden" @change="uploadSelected">
    </div>
    <q-separator />
    <q-linear-progress
      v-if="workspace.loading[workspace.directoryPath]"
      indeterminate
      color="primary"
      aria-label="Dateien werden geladen"
    />

    <q-scroll-area class="col">
      <div v-if="workspace.scope === 'vfs' && workspace.directoryPath === '/' && workspace.storageError"
        class="file-load-state q-ma-sm q-pa-md" role="alert">
        OneDrive ist nicht verfügbar. Du kannst weiterhin auf Sessions und Projekte zugreifen.
      </div>
      <div
        v-if="explorerUnavailableMessage"
        class="file-load-state app-muted q-ma-md q-pa-lg text-center"
        role="status"
      >
        <q-icon :name="explorerUnavailableIcon" size="40px" />
        <div class="q-mt-sm">{{ explorerUnavailableMessage }}</div>
      </div>
      <div
        v-else
        class="q-pa-sm"
        role="tree"
        aria-label="Dateien und Ordner"
        :tabindex="treeFocusPath === workspace.directoryPath ? 0 : -1"
        @focus.self="focusTreeItem(visibleTreeItems()[0])"
        @keydown="handleTreeKeydown"
      >
        <div v-if="workspace.loadErrors[workspace.directoryPath]" class="file-load-state q-ma-sm q-pa-md text-center" role="alert">
          <q-icon name="cloud_off" size="32px" class="app-muted" />
          <div class="q-mt-sm">{{ rootLoadError }}</div>
          <q-btn class="q-mt-sm" flat no-caps color="primary" label="Erneut versuchen" @click="workspace.load(workspace.directoryPath)" />
        </div>
        <div v-else-if="workspace.loading[workspace.directoryPath] && !workspace.entries[workspace.directoryPath]" class="q-pa-lg text-center">
          <q-spinner color="primary" size="32px" />
          <div class="app-muted q-mt-sm">Dateien werden geladen ...</div>
        </div>
        <div v-else-if="filterEmpty" class="file-load-state app-muted q-ma-sm q-pa-md text-center">
          <q-icon name="search_off" size="32px" />
          <div class="q-mt-sm">Keine Dateien oder Ordner entsprechen dem Filter.</div>
        </div>
        <div
          v-else-if="!displayEntries.length"
          class="file-load-state app-muted q-ma-sm q-pa-md text-center"
        >
          <q-icon name="folder_open" size="32px" />
          <div class="q-mt-sm">Hier sind noch keine Dateien oder Ordner.</div>
        </div>
        <FileTreeNode
          v-for="entry in displayEntries"
          :key="`${workspace.contextVersion}:${entry.path}`"
          :entry="entry"
          :filter="workspace.filter || ''"
          :focus-path="treeFocusPath"
          :mutable="!entry.system"
          @copy-entry="prepareTransfer($event, false)"
          @move-entry="prepareTransfer($event, true)"
          @open-file="openViewer"
          @open-directory="openDirectory"
          @focus-entry="treeFocusPath = $event"
          @download-entry="workspace.download($event.path)"
          @rename-entry="openRenameDialog"
          @delete-entry="removeEntry"
        />
        <q-btn
          v-if="workspace.hasMore[workspace.directoryPath]"
          flat
          dense
          no-caps
          color="primary"
          label="Weitere laden"
          class="q-ml-xl"
          :disable="workspace.loading[workspace.directoryPath]"
          @click="workspace.load(workspace.directoryPath, true)"
        />
      </div>
    </q-scroll-area>
    <StorageSettingsDialog v-if="settingsOpen" @close="settingsOpen = false" @saved="clipboard = null" />
    <q-dialog v-model="renameDialogOpen" :transition-duration="0" :persistent="renaming">
      <q-card class="file-rename-dialog">
        <q-form @submit.prevent="renameEntry">
          <q-card-section>
            <div class="text-h6">{{ renameTarget?.kind === 'directory' ? 'Ordner umbenennen' : 'Datei umbenennen' }}</div>
            <div class="text-caption app-muted q-mt-xs ellipsis">{{ renameTarget?.path }}</div>
          </q-card-section>
          <q-card-section class="q-pt-none">
            <q-input dense
              v-model="renameName"
              autofocus
              outlined
              label="Name"
              maxlength="255"
              lazy-rules
              :rules="[requiredRule]"
            />
          </q-card-section>
          <q-card-actions align="right" class="q-pa-md q-pt-none">
            <q-btn v-close-popup flat no-caps label="Abbrechen" :disable="renaming" />
            <q-btn
              unelevated
              no-caps
              color="primary"
              label="Umbenennen"
              type="submit"
              :loading="renaming"
              :disable="!canRename"
            />
          </q-card-actions>
        </q-form>
      </q-card>
    </q-dialog>

    <q-dialog v-model="createDialogOpen" :transition-duration="0" :persistent="creating">
      <q-card class="file-create-dialog">
        <q-form @submit.prevent="createFile">
          <q-card-section>
            <div class="text-h6">{{ createKind === 'directory' ? 'Neuer Ordner' : 'Neue Datei' }}</div>
            <div class="text-caption app-muted q-mt-xs ellipsis">{{ mutationDirectory }}</div>
          </q-card-section>
          <q-card-section class="q-pt-none q-gutter-y-md">
            <AppSelect dense
              v-if="createKind === 'file'"
              v-model="createSuffix"
              outlined
              emit-value
              map-options
              label="Dateityp"
              :options="fileTypeOptions"
            />
            <q-input dense
              v-model="createName"
              autofocus
              outlined
              :label="createKind === 'directory' ? 'Ordnername' : 'Dateiname'"
              maxlength="240"
              lazy-rules
              :rules="[requiredRule]"
              :hint="createKind === 'file' ? (createName.trim() ? `Wird als „${createFileName}“ angelegt.` : 'Die Endung wird automatisch ergänzt.') : undefined"
            />
          </q-card-section>
          <q-card-actions align="right" class="q-pa-md q-pt-none">
            <q-btn v-close-popup flat no-caps label="Abbrechen" :disable="creating" />
            <q-btn
              unelevated
              no-caps
              color="primary"
              label="Anlegen"
              type="submit"
              :loading="creating"
              :disable="!createName.trim()"
            />
          </q-card-actions>
        </q-form>
      </q-card>
    </q-dialog>

  </div>
</template>

<script setup>
import AppMenu from 'src/shared/ui/AppMenu.vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import InlineToolbarSearch from 'src/shared/ui/InlineToolbarSearch.vue'
import { computed, defineAsyncComponent, nextTick, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import FileTreeNode from 'src/features/files/components/FileTreeNode.vue'
import { useConfirm } from 'src/composables/confirm'
import { apiErrorMessage } from 'src/utils/api-errors'
import { withRemovalNotice } from 'src/utils/notifications'
import { absoluteComputerPath, personalPath } from 'src/features/files/state'
import { renameFileComments } from 'src/features/files/file-comments'
import { useChatStore } from 'src/features/chat/store'
import { useControlCenterStore } from 'stores/control-center'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { UPDATE_REQUIRED } from 'src/features/computers/display'
import { useInstanceLimitsStore } from 'stores/instance-limits'
import {
  MAX_WORKSPACE_UPLOADS,
  parentPath,
  workspaceContextKey,
  withFileSuffix,
  useWorkspaceStore
} from 'stores/workspace'

defineOptions({ name: 'FileExplorerPanel' })
const StorageSettingsDialog = defineAsyncComponent(() => import('./StorageSettingsDialog.vue'))
const props = defineProps({
  scope: { type: String, default: 'session' }
})

const $q = useQuasar()
const { confirm } = useConfirm()
const workspace = useWorkspaceStore()
const chat = useChatStore()
const controlCenter = useControlCenterStore()
const executionAgents = useExecutionAgentStore()
const instanceLimits = useInstanceLimitsStore()
const uploadInput = ref(null)
const explorerRoot = ref(null)
const treeFocusPath = ref('.')
const renameDialogOpen = ref(false)
const renameTarget = ref(null)
const renameName = ref('')
const renaming = ref(false)
const createDialogOpen = ref(false)
const createKind = ref('file')
const createName = ref('')
const createSuffix = ref('.txt')
const creating = ref(false)
const computer = computed(() => workspace.scope === 'filesystem')
const settingsOpen = ref(false)
const settingFolder = ref(false)
const clipboard = ref(null)
const pasting = ref(false)
let typeahead = ''
let typeaheadTimer = null
const fileTypeOptions = [
  { label: 'Textdatei (.txt)', value: '.txt' },
  { label: 'Markdown (.md)', value: '.md' },
  { label: 'OpenSCAD (.scad)', value: '.scad' }
]
const createFileName = computed(() => withFileSuffix(createName.value, createSuffix.value))
const selectedIsDirectory = computed(() => workspace.selectedKind === 'directory')
const selectedExecutionAgent = computed(() => (
  executionAgents.byId(chat.activeContext?.preferredExecutionAgentId)
))
const directoryArchiveUrl = computed(() => workspace.archiveUrl(workspace.directoryPath))
const hasOverflowActions = computed(() => Boolean(
  !computer.value || directoryArchiveUrl.value || explorerAvailable.value
))
const targetDirectory = computed(() => {
  if (selectedIsDirectory.value) return workspace.selectedPath
  return parentPath(workspace.selectedPath)
})
const mutationDirectory = computed(() => targetDirectory.value)
const writableLocation = computed(() => workspace.scope !== 'vfs' || (personalPath(workspace.directoryPath)
  && !(workspace.directoryPath === '/' && workspace.storageError)))
const canPaste = computed(() => clipboard.value && writableLocation.value && !computer.value
  && clipboard.value.binding === workspace.storageSettings?.binding
  && (!clipboard.value.move || (clipboard.value.target.scope === workspace.scope
    && clipboard.value.target.rootIdentity === workspace.rootIdentity
    && absoluteDirectory.value !== clipboard.value.source
    && !absoluteDirectory.value.startsWith(`${clipboard.value.source}/`)))
  && clipboard.value.source !== childPath(absoluteDirectory.value, clipboard.value.name))
const canCreateFile = computed(() => writableLocation.value && workspace.operationAvailable('filesystem.import'))
const canCreateDirectory = computed(() => writableLocation.value && workspace.operationAvailable('filesystem.mkdir'))
const canUpload = computed(() => writableLocation.value && workspace.operationAvailable('filesystem.import'))
const canRename = computed(() => Boolean(
  !renaming.value
  && renameName.value.trim()
  && renameTarget.value
  && renameName.value.trim() !== renameTarget.value.name
))
const explorerAvailable = computed(() => workspace.operationAvailable('filesystem.list'))
const explorerUnavailableMessage = computed(() => {
  if (explorerAvailable.value) return ''
  if (workspace.scope === 'session') {
    return 'Dateien sind verfügbar, sobald die Session erstellt wurde.'
  }
  if (!chat.activeContext?.preferredExecutionAgentId) {
    return workspace.sessionId
      ? 'Wähle einen Computer aus, um Dateien anzuzeigen.'
      : 'Erstelle zuerst eine Session oder wähle einen Computer aus, um Dateien anzuzeigen.'
  }
  if (!selectedExecutionAgent.value) {
    return 'Der ausgewählte Computer ist nicht mehr verfügbar.'
  }
  if (selectedExecutionAgent.value.updateRequired) return UPDATE_REQUIRED
  if (!selectedExecutionAgent.value.connected) {
    return 'Der ausgewählte Computer ist offline.'
  }
  return 'Der ausgewählte Computer bietet keinen Dateizugriff an.'
})
const explorerUnavailableIcon = computed(() => (
  selectedExecutionAgent.value?.connected === false ? 'cloud_off' : 'folder_off'
))
const browserRootPath = computed(() => {
  if (workspace.scope !== 'filesystem') return '.'
  const selected = workspace.currentDirectory || workspace.directoryPath
  return /^[A-Z]:\//u.test(selected || '') ? selected.slice(0, 3) : '/'
})
function childPath(parent, name) {
  return `${parent === '/' ? '' : parent}/${name}`
}

function sessionFolder(session) {
  const parent = session.projectId ? `/Projekte/${session.projectId}` : '/Sessions'
  return { path: childPath(parent, session.id), name: session.title || 'Session', sessionId: session.id }
}

const rootFolder = computed(() => workspace.sessionFolder || sessionFolder(chat.current || { id: workspace.sessionId }))
function absolutePath(path) {
  if (workspace.scope !== 'session') return path
  return path === '.' ? rootFolder.value.path : childPath(rootFolder.value.path, path)
}
const absoluteDirectory = computed(() => absolutePath(workspace.directoryPath))
const atBrowserRoot = computed(() => computer.value ? workspace.directoryPath === browserRootPath.value : absoluteDirectory.value === '/')
const selectedBreadcrumbs = computed(() => {
  const root = computer.value ? browserRootPath.value : '/'
  const crumbs = [{ icon: computer.value ? 'computer' : 'folder_open', ariaLabel: computer.value ? 'Computer' : 'Ablage', path: root }]
  let path = root
  for (const part of absoluteDirectory.value.slice(root.length).split('/').filter(Boolean)) {
    const parent = path
    path = path.replace(/\/$/u, '') + '/' + part
    let label = part
    if (!computer.value && parent === '/Projekte') {
      label = workspace.entries[parent]?.find(entry => entry.path === path)?.name || 'Projekt'
    }
    let target = path
    if (workspace.scope === 'session') {
      const sessionRoot = rootFolder.value.path
      if (path === sessionRoot) {
        label = rootFolder.value.name
        target = '.'
      } else if (path.startsWith(sessionRoot + '/')) target = path.slice(sessionRoot.length + 1)
    }
    crumbs.push({ label, ariaLabel: label, path: target })
  }
  return crumbs
})
const displayEntries = computed(() => (workspace.entries[workspace.directoryPath] || []).filter((entry) => !workspace.entryRemovalPending(entry.path)))
const filterEmpty = computed(() => Boolean(
  workspace.filter
  && !displayEntries.value.some((entry) => (
    entry.name?.toLocaleLowerCase().includes(workspace.filter.toLocaleLowerCase())
  ))
))
const rootLoadError = computed(() => apiErrorMessage(
  workspace.loadErrors[workspace.directoryPath],
  'Die Dateien konnten nicht geladen werden.'
))
const activeWorkspaceContext = computed(() => executionAgents.workspaceContextFor(chat.activeContext))
function refreshFiles() {
  const requests = [workspace.refresh()]
  if (!computer.value) requests.push(workspace.fetchWorkingFolder())
  if (workspace.scope === 'session' && workspace.rootIdentity) requests.push(workspace.fetchStorageUsage(workspace.rootIdentity))
  return Promise.all(requests)
}

function requiredRule(value) {
  const name = String(value || '').trim()
  if (!name) return 'Name erforderlich.'
  return !['.', '..'].includes(name) && !/[/\\]/u.test(name) || 'Bitte gib nur einen Namen ohne Pfad an.'
}

function openCreateDialog(kind) {
  createKind.value = kind
  createName.value = ''
  createSuffix.value = '.txt'
  createDialogOpen.value = true
}

async function createFile() {
  if (!createName.value.trim() || creating.value) return
  creating.value = true
  try {
    if (createKind.value === 'directory') {
      await workspace.createDirectory(mutationDirectory.value, createName.value.trim())
    } else {
      const entry = await workspace.createFile(mutationDirectory.value, createFileName.value)
      await openViewer({ entry, edit: true })
    }
    createDialogOpen.value = false
  } catch {
    // The central API interceptor displays the error; keep the dialog open.
  } finally {
    creating.value = false
  }
}

async function uploadSelected(event) {
  const files = [...(event.target.files || [])]
  event.target.value = ''
  if (!files.length || workspace.uploading) return
  if (files.length > MAX_WORKSPACE_UPLOADS) {
    $q.notify({ type: 'negative', message: `Bitte höchstens ${MAX_WORKSPACE_UPLOADS} Dateien gleichzeitig auswählen.` })
    return
  }
  const maxMiB = workspace.scope === 'vfs' ? Math.min(64, instanceLimits.maxUploadMib) : instanceLimits.maxUploadMib
  const maxBytes = Math.min(instanceLimits.maxUploadBytes, maxMiB * 1024 * 1024)
  const oversized = files.find((file) => file.size > maxBytes)
  if (oversized) {
    $q.notify({ type: 'negative', message: `„${oversized.name}“ ist größer als ${maxMiB} MiB.` })
    return
  }
  try {
    const count = await workspace.uploadFiles(mutationDirectory.value, files)
    if (count) {
      $q.notify({ type: 'positive', message: `${count} ${count === 1 ? 'Datei' : 'Dateien'} hochgeladen.` })
    }
  } catch (error) {
    if (error.uploadedCount) {
      $q.notify({
        type: 'warning',
        message: error.uploadCompleted
          ? 'Der Upload wurde noch in der vorherigen Ansicht abgeschlossen.'
          : error.uploadInterrupted
          ? `${error.uploadedCount} Dateien wurden hochgeladen; die übrigen wurden nach dem Ansichtswechsel übersprungen.`
          : `${error.uploadedCount} Dateien wurden hochgeladen, bevor ein Fehler auftrat.`
      })
    } else if (error.uploadInterrupted) {
      $q.notify({ type: 'info', message: 'Der Upload wurde nach dem Ansichtswechsel abgebrochen.' })
    }
  }
}

async function openViewer({ entry, edit = false }) {
  if (entry?.kind !== 'file') return
  const target = workspace.fileTarget(entry, edit)
  if (!target) return
  const tabId = await controlCenter.openFile(target, {
    returnTabId: props.scope === 'filesystem' ? 'computer-files' : 'files'
  })
  if (edit && tabId) workspace.startFileTabEdit(tabId)
}

function visibleTreeItems() {
  return [...(explorerRoot.value?.querySelectorAll('[role="treeitem"]') || [])]
}

function focusTreeItem(item) {
  if (!item) return
  treeFocusPath.value = item.dataset.filePath
  item.focus()
}

function handleTreeKeydown(event) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.target.closest('button')) return
  const current = event.target.closest('[role="treeitem"]')
  if (!current) return
  const items = visibleTreeItems()
  const index = items.indexOf(current)
  let target = null
  if (event.key === 'ArrowDown') target = items[index + 1] || current
  else if (event.key === 'ArrowUp') target = items[index - 1] || current
  else if (event.key === 'Home') target = items[0]
  else if (event.key === 'End') target = items.at(-1)
  else if (event.key === 'ArrowRight' && current.dataset.fileKind === 'directory') {
    event.preventDefault()
    current.click()
    return
  } else if (event.key === 'ArrowLeft' && !atBrowserRoot.value) {
    event.preventDefault()
    navigateUp()
    return
  } else if (event.key === 'Enter' || event.key === ' ') {
    current.click()
  } else if (event.key.length === 1 && /\S/u.test(event.key)) {
    clearTimeout(typeaheadTimer)
    typeahead += event.key.toLocaleLowerCase()
    typeaheadTimer = setTimeout(() => { typeahead = '' }, 700)
    target = [...items.slice(index + 1), ...items.slice(0, index + 1)].find((item) => (
      item.textContent.trim().toLocaleLowerCase().startsWith(typeahead)
    ))
  } else return
  event.preventDefault()
  focusTreeItem(target)
}

async function openSettings() {
  if (await workspace.loadStorageSettings()) settingsOpen.value = true
}

async function setWorkingFolder() {
  settingFolder.value = true
  const version = workspace.viewVersion
  try {
    const settings = await workspace.loadStorageSettings()
    if (!settings || version !== workspace.viewVersion) return
    await workspace.setWorkingFolder(absoluteDirectory.value, settings.binding)
    $q.notify({ type: 'positive', message: 'Arbeitsordner für diese Session festgelegt.' })
  } finally {
    settingFolder.value = false
  }
}

async function prepareTransfer(entry, move) {
  const version = workspace.contextVersion
  const settings = await workspace.loadStorageSettings()
  if (!settings || version !== workspace.contextVersion) return
  const target = fileTargetForPath(entry.path)
  if (!target || (target.scope === 'vfs' && settings.binding !== target.rootIdentity)) return
  clipboard.value = { name: entry.name, source: absolutePath(entry.path), binding: settings.binding, move, target }
  $q.notify({ type: 'info', message: move
    ? 'Öffne einen Ordner im selben Speicher und wähle „Hierher verschieben“ unter „Weitere Dateiaktionen“.'
    : 'Öffne den Zielordner und wähle „Einfügen“ unter „Weitere Dateiaktionen“.' })
}

async function pasteFile() {
  if (pasting.value || !canPaste.value) return
  pasting.value = true
  const { name, source, binding, target, move } = clipboard.value
  const owner = chat.draftOwnerUserId
  const sessionId = workspace.sessionId
  const destination = childPath(absoluteDirectory.value, name)
  const path = workspace.directoryPath === '.' ? name : childPath(workspace.directoryPath, name)
  try {
    await workspace.transferEntry(source, destination, binding, move)
    if (move && sessionId === workspace.sessionId) {
      clipboard.value = null
      await followRename(owner, target, path)
    }
    $q.notify({ type: 'positive', message: move ? 'Eintrag verschoben.' : 'Datei kopiert.' })
  } finally {
    pasting.value = false
  }
}

async function navigateDirectory(path, folder = null) {
  if (!computer.value && path.startsWith('/')) await workspace.openVirtualDirectory(path, folder)
  else await workspace.openDirectory(path)
  treeFocusPath.value = workspace.directoryPath
  focusPath(treeFocusPath.value)
}

function navigateUp() {
  navigateDirectory(parentPath(workspace.directoryPath === '.' ? absoluteDirectory.value : workspace.directoryPath))
}

function openDirectory(entry) {
  navigateDirectory(entry.path, entry.sessionId ? entry : null)
}

async function focusPath(path, fallback = workspace.directoryPath) {
  await nextTick()
  const rows = [...(explorerRoot.value?.querySelectorAll('[data-file-path]') || [])]
  const row = rows.find((item) => item.dataset.filePath === path)
    || rows.find((item) => item.dataset.filePath === fallback)
    || rows.find((item) => item.dataset.filePath === workspace.directoryPath)
    || rows[0]
  row?.focus()
}

async function setWorkdir() {
  await chat.updateActive({ current_directory: workspace.selectedPath })
  $q.notify({ type: 'positive', message: 'Aktueller Ordner wurde geändert.' })
}

function openAbsolutePath() {
  $q.dialog({
    transitionDuration: 0,
    color: 'primary',
    title: 'Absoluten Pfad öffnen',
    prompt: {
      dense: true,
      model: workspace.directoryPath,
      type: 'text',
      label: 'Absoluter Pfad',
      isValid: (value) => absoluteComputerPath(String(value || '').trim())
    },
    cancel: { label: 'Abbrechen', color: undefined, class: 'app-muted', flat: true, noCaps: true },
    ok: { label: 'Öffnen', unelevated: true, noCaps: true, color: 'primary' }
  }).onOk((path) => workspace.openDirectory(path.trim()))
}

function openRenameDialog(entry) {
  workspace.selectPath(entry.path, entry.kind)
  renameTarget.value = entry
  renameName.value = entry.name
  renameDialogOpen.value = true
}

async function followRename(owner, source, path) {
  if (!source || owner !== chat.draftOwnerUserId) return
  if (owner) {
    try {
      renameFileComments(owner, source, path)
    } catch {
      $q.notify({ type: 'warning', message: 'Die Kommentare konnten nicht vollständig übernommen werden.' })
    }
  }
  const reboundTabs = await controlCenter.rebindFileTargets(source, path).catch(() => [])
  workspace.rebindFileTabPaths(reboundTabs, source.path, path)
}

async function renameEntry() {
  if (!canRename.value) return
  renaming.value = true
  try {
    const owner = chat.draftOwnerUserId
    const source = fileTargetForPath(renameTarget.value.path)
    const renamed = await workspace.renameEntry(renameTarget.value.path, renameName.value.trim())
    await followRename(owner, source, renamed.path)
    if (!computer.value && renamed.kind === 'directory') void workspace.fetchWorkingFolder()
    renameDialogOpen.value = false
    await focusPath(renamed.path, targetDirectory.value)
  } catch {
    // The central API interceptor displays the error; keep the dialog open.
  } finally {
    renaming.value = false
  }
}

async function removeEntry(entry) {
  if (workspace.entryRemovalPending(entry.path)) return
  const context = workspace.contextVersion
  const view = workspace.viewVersion
  const sessionId = controlCenter.sessionId
  const target = fileTargetForPath(entry.path)
  const affectedTabs = target ? controlCenter.fileTabsForTarget(target) : []
  const affectedPath = (path) => path === entry.path || path?.startsWith(`${entry.path}/`)
  const drafts = new Map()
  function captureDraft(tabId, path) {
    const content = workspace.fileRemovalDraft(tabId)
    if (content !== undefined) drafts.set(tabId, { path, content })
  }
  affectedTabs.forEach((tab) => captureDraft(tab.tabId, tab.fileTarget.path))
  if (!workspace.activeFileTabId && affectedPath(workspace.viewedEntry?.path)) captureDraft(null, workspace.viewedEntry.path)
  const mayDiscardDraft = (tabId, path, content) => drafts.get(tabId)?.path === path && drafts.get(tabId)?.content === content
  const dirtyHint = drafts.size
    ? ' Ungespeicherte Änderungen in geöffneten Datei-Tabs gehen verloren.'
    : ''
  const accepted = await confirm(
    entry.kind === 'directory'
      ? `Soll der Ordner „${entry.name}“ einschließlich aller enthaltenen Dateien und Ordner gelöscht werden?${dirtyHint}`
      : `Soll die Datei „${entry.name}“ gelöscht werden?${dirtyHint}`,
    entry.kind === 'directory' ? 'Ordner löschen' : 'Datei löschen',
    { okLabel: 'Löschen', okColor: 'negative' }
  )
  if (!accepted || context !== workspace.contextVersion || view !== workspace.viewVersion
    || sessionId !== controlCenter.sessionId) return
  const parent = parentPath(entry.path)
  try {
    const removed = await withRemovalNotice(() => workspace.deleteEntry(entry.path, {
      mayDiscardDraft,
      async onRemoved() {
        if (!target || sessionId !== controlCenter.sessionId) return
        const keep = [], close = []
        for (const { tabId, fileTarget } of controlCenter.fileTabsForTarget(target)) {
          const content = workspace.fileRemovalDraft(tabId)
          if (content !== undefined && !mayDiscardDraft(tabId, fileTarget.path, content)) keep.push(tabId)
          else close.push(tabId)
        }
        workspace.noteFileTabMutations(keep)
        const removedTabs = await controlCenter.rebindFileTargets(target, null, close).catch(() => [])
        if (sessionId === controlCenter.sessionId) removedTabs.forEach((tabId) => workspace.discardFileTab(tabId))
      }
    }), {
      success: entry.kind === 'directory' ? 'Ordner gelöscht' : 'Datei gelöscht'
    })
    if (!removed || sessionId !== controlCenter.sessionId) return
    if (!computer.value && entry.kind === 'directory') void workspace.fetchWorkingFolder()
    if (context + 1 === workspace.contextVersion && sessionId === controlCenter.sessionId
      && workspace.selectedPath === parent) await focusPath(parent)
  } catch {
    // The central API interceptor displays the error.
  }
}

function fileTargetForPath(path) {
  return workspace.fileTarget({
    kind: 'file',
    path,
    name: path.split('/').filter(Boolean).at(-1) || path
  })
}

watch(
  [
    () => chat.selectedSessionId || null,
    () => chat.current?.id || null,
    () => chat.current?.projectId || null,
    () => chat.draftOwnerUserId,
    () => chat.current?.currentDirectory || null,
    () => chat.activeContext?.currentDirectory || null,
    () => workspaceContextKey(activeWorkspaceContext.value),
    () => controlCenter.requestGeneration,
    () => controlCenter.ready
  ],
  ([selectedSessionId, currentSessionId, projectId, owner, currentDirectory, draftCurrentDirectory], previous) => {
    const sessionId = selectedSessionId || currentSessionId
    const sameSession = workspace.sessionId === sessionId && sessionId === currentSessionId
    if (sameSession && previous.length && workspace.scope === 'vfs' && props.scope === 'session'
      && previous[2] === projectId && previous[3] === owner) return
    clipboard.value = null
    settingsOpen.value = false
    const folder = sameSession && props.scope === 'session' ? workspace.sessionFolder : null
    const virtualPath = sameSession && props.scope === 'session' ? workspace.virtualDirectory : null
    const selectedDirectory = currentSessionId === sessionId
      ? currentDirectory
      : sessionId ? null : draftCurrentDirectory
    workspace.configure({
      sessionId,
      rootIdentity: virtualPath ? workspace.storageSettings.binding : folder?.sessionId || sessionId,
      currentDirectory: selectedDirectory || selectedExecutionAgent.value?.homeDirectory || '/',
      workspaceContext: activeWorkspaceContext.value,
      scope: virtualPath ? 'vfs' : props.scope
    })
    if (virtualPath) {
      workspace.reset(false)
      workspace.rootIdentity = workspace.storageSettings.binding
      workspace.openDirectory(virtualPath)
      return
    }
    if (
      sessionId
      && currentSessionId === sessionId
      && controlCenter.sessionId === sessionId
      && controlCenter.ready
    ) {
      const view = controlCenter.fileViews[props.scope]
      workspace.restoreView(view?.rootIdentity && view.rootIdentity !== workspace.rootIdentity ? null : view)
    }
    if (props.scope === 'session' && sessionId === currentSessionId && controlCenter.ready) void workspace.fetchWorkingFolder()
    workspace.load(workspace.directoryPath)
  },
  { immediate: true }
)

watch(() => workspace.contextVersion, () => { treeFocusPath.value = workspace.directoryPath })
watch(() => workspace.filter, async () => {
  await nextTick()
  if (!visibleTreeItems().some((item) => item.dataset.filePath === treeFocusPath.value)) {
    treeFocusPath.value = workspace.directoryPath
  }
})
</script>
