<template>
  <div ref="explorerRoot" class="column full-height no-wrap file-explorer" role="region"
    :class="{ 'file-explorer--grid': grid, 'file-explorer--active': split && active }"
    @pointerdown.capture="touch = $event.pointerType === 'touch'; menu?.hide($event); emit('activate')"
    @focusin="emit('activate')" @keydown.capture="touch = false" @keydown="handleTreeKeydown">
    <q-resize-observer :debounce="0" @resize="panelWidth = $event.width" />
    <ExplorerPathBar ref="bar" v-model:filter="workspace.filter" :width="panelWidth" :crumbs="selectedBreadcrumbs"
      :path="absoluteDirectory" :agent-id="explorerAgentId" :computers="computers" :available="explorerAvailable"
      :blocked="switchBlocked" :can-back="!!history.back.length" :can-forward="!!history.forward.length" :at-root="atBrowserRoot"
      @back="travel('back')" @forward="travel('forward')" @up="navigateUp" @navigate="navigateDirectory"
      @root="selectRoot" @path="openAbsolutePath">
      <q-btn v-if="panelWidth > 600 && createActions.length" flat round dense color="primary" icon="add"
        :disable="switchBlocked" aria-label="Datei oder Ordner erstellen" @click="showMenu($event, null, true)" />
      <q-btn flat round dense :icon="grid ? 'view_list' : 'grid_view'" :aria-label="grid ? 'Listenansicht' : 'Symbolansicht'"
        @click="workspace.explorerLayout = grid ? 'list' : 'grid'" />
      <q-btn v-if="panelWidth > 600" flat round dense icon="vertical_split" :aria-label="splitLabel" :aria-pressed="split"
        :color="split ? 'primary' : undefined" :disable="switchBlocked" @click="emit('toggle-split')">
        <q-tooltip>{{ splitLabel }}</q-tooltip>
      </q-btn>
      <q-btn flat round dense icon="more_vert" aria-label="Weitere Dateiaktionen" @click="showMenu($event)" />
    </ExplorerPathBar>
    <input ref="uploadInput" type="file" multiple class="hidden" @change="uploadSelected">
    <q-menu v-if="menuActions.length" ref="menu" no-parent-event touch-position class="app-popup-surface app-action-menu" :transition-duration="0">
      <q-list padding class="file-actions-menu">
        <q-item v-for="action in menuActions" :key="action.label" clickable :disable="action.disabled"
          :tag="action.href ? 'a' : 'div'" :href="action.href" :download="action.href ? '' : undefined" @click="menu.hide($event); action.run?.()">
          <q-item-section avatar><q-icon :name="action.icon" /></q-item-section>
          <q-item-section>{{ action.label }}</q-item-section>
          <q-item-section v-if="action.key" side>{{ action.key }}</q-item-section>
          <q-item-section v-if="action.checked" side><q-icon name="check" color="primary" :aria-label="action.checked" /></q-item-section>
        </q-item>
      </q-list>
    </q-menu>
    <q-separator />
    <q-linear-progress
      v-if="workspace.loading[workspace.directoryPath] || workspace.uploading || shared.busy"
      indeterminate
      color="primary"
      aria-label="Dateien werden geladen"
    />

    <q-scroll-area ref="scroll" class="col" :class="{ 'file-drop': dropTarget === workspace.directoryPath }"
      @click="clearBackground" @contextmenu.prevent="clearBackground"
      @dragenter.prevent.stop="dragOver" @dragover.prevent.stop="dragOver"
      @dragleave="dragLeave" @drop.prevent.stop="drop">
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
        <q-btn v-if="canWake(selectedExecutionAgent)" class="q-mt-sm" unelevated no-caps color="primary"
          label="Computer starten" :loading="executionAgents.waking.has(explorerAgentId)" @click="selectRoot(explorerAgentId)" />
      </div>
      <div
        v-else
        class="q-pa-sm"
        role="tree"
        aria-multiselectable="true"
        aria-label="Dateien und Ordner"
        :tabindex="displayEntries.some(item => item.path === treeFocusPath) ? -1 : 0"
        @focus.self="focusTreeItem(visibleTreeItems()[0])"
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
        <div v-else class="file-explorer__entries" role="none">
          <FileTreeNode
            v-for="entry in displayEntries"
            :key="`${workspace.contextVersion}:${entry.path}`"
            :entry="entry"
            :focus-path="treeFocusPath"
            :selected="selection.has(entry.path)" :multi-select="multiSelect" @toggle="select(entry, { ctrlKey: true })"
            :renaming="renameTarget?.path === entry.path" :busy="renaming"
            :draggable="!multiSelect && mutable(entry) && !switchBlocked" :drop-target="dropTarget === entry.path"
            @click.stop="clickEntry(entry, $event)" @dblclick.stop="doubleClick(entry, $event)"
            @contextmenu.stop.prevent="showMenu($event, entry)" @menu="showMenu($event, entry)"
            @pointerdown="startPress($event, entry)" @pointermove="movePress" @pointerup="endPress" @pointercancel="endPress"
            @dragstart="dragStart($event, entry)" @dragend="endDrag"
            @focus-entry="treeFocusPath = $event"
            @rename="renameEntry" @cancel-rename="renameTarget = null"
          />
        </div>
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
    <q-separator />
    <q-toolbar v-if="multiSelect" class="q-px-xs" aria-label="Mehrfachauswahl">
      <q-btn flat round icon="close" aria-label="Mehrfachauswahl beenden" @click="clearSelection" />
      <span class="col ellipsis q-mx-sm" role="status">{{ selected.length }} ausgewählt</span>
      <q-btn flat no-caps label="Aktionen" :disable="!actions.length || switchBlocked" @click="showMenu($event, selected[0])" />
    </q-toolbar>
    <FileExplorerFooter v-else :pane="workspace" :count="displayEntries.length" :selection="selected" />
    <StorageSettingsDialog v-if="settingsOpen" @close="settingsOpen = false" @saved="emit('storage')" />

    <q-dialog v-model="createDialogOpen" :transition-duration="0" :persistent="creating">
      <q-card class="file-create-dialog">
        <q-form @submit.prevent="createFile">
          <q-card-section>
            <div class="text-h6">{{ createKind === 'directory' ? 'Neuer Ordner' : 'Neue Datei' }}</div>
            <div class="text-caption app-muted q-mt-xs ellipsis">{{ workspace.directoryPath }}</div>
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
import AppSelect from 'src/shared/ui/AppSelect.vue'
import ExplorerPathBar from './ExplorerPathBar.vue'
import FileExplorerFooter from './FileExplorerFooter.vue'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import FileTreeNode from 'src/features/files/components/FileTreeNode.vue'
import { useConfirm } from 'src/composables/confirm'
import { apiErrorMessage } from 'src/utils/api-errors'
import { notifyError, withRemovalNotice } from 'src/utils/notifications'
import { absoluteComputerPath, personalPath } from 'src/features/files/state'
import { renameFileComments } from 'src/features/files/file-comments'
import { useChatStore } from 'src/features/chat/store'
import { useControlCenterStore } from 'stores/control-center'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { agentIcon, agentStatusLabel, canWake, UPDATE_REQUIRED } from 'src/features/computers/display'
import { canTransfer, childPath, locationFor, mutable, sameStorage, transferEntry } from '../transfers'
import { useCopyJobsStore } from '../copy-jobs'
import { useExplorerSelection } from '../useExplorerSelection'
import { useInstanceLimitsStore } from 'stores/instance-limits'
import {
  MAX_WORKSPACE_UPLOADS,
  parentPath,
  workspaceContextKey,
  withFileSuffix,
  useWorkspaceStore
} from 'stores/workspace'

defineOptions({ name: 'FileExplorerPanel' })
const props = defineProps({ pane: Object, shared: { type: Object, default: () => ({}) }, split: Boolean, active: Boolean })
const emit = defineEmits(['activate', 'toggle-split', 'switch-pane', 'transfer', 'changed', 'storage'])
const shared = props.shared
const splitLabel = computed(() => props.split ? 'Geteilte Ansicht schließen' : 'Geteilte Ansicht')
const StorageSettingsDialog = defineAsyncComponent(() => import('./StorageSettingsDialog.vue'))

const $q = useQuasar()
const { confirm } = useConfirm()
const editor = useWorkspaceStore()
const copies = useCopyJobsStore()
const workspace = props.pane || editor
const secondary = workspace !== editor
const chat = useChatStore()
const controlCenter = useControlCenterStore()
const executionAgents = useExecutionAgentStore()
const instanceLimits = useInstanceLimitsStore()
const uploadInput = ref(null)
const explorerRoot = ref(null)
const panelWidth = ref(0)
const grid = computed(() => workspace.explorerLayout ? workspace.explorerLayout === 'grid' : panelWidth.value > 600)
const treeFocusPath = ref('.')
const bar = ref(null)
const menu = ref(null)
const scroll = ref(null)
const menuKind = ref('background')
const renameTarget = ref(null)
const renaming = ref(false)
const createDialogOpen = ref(false)
const createKind = ref('file')
const createName = ref('')
const createSuffix = ref('.txt')
const creating = ref(false)
const computer = computed(() => workspace.scope === 'filesystem')
const settingsOpen = ref(false)
const settingFolder = ref(false)
let mounted = true
let typeahead = ''
let typeaheadTimer = null
const fileTypeOptions = [
  { label: 'Textdatei (.txt)', value: '.txt' },
  { label: 'Markdown (.md)', value: '.md' },
  { label: 'OpenSCAD (.scad)', value: '.scad' }
]
const createFileName = computed(() => withFileSuffix(createName.value, createSuffix.value))
const computers = computed(() => executionAgents.items || [])
const explorerAgentId = computed(() => {
  if (workspace.sessionId === chat.current?.id && workspace.explorerAgentId !== undefined) return workspace.explorerAgentId
  if (secondary) return null
  if (!controlCenter.ready || controlCenter.sessionId !== chat.current?.id) return null
  return controlCenter.fileView?.executionAgentId || (chat.current?.controlCenter?.activeAppId === 'computer-files'
    ? chat.current.preferredExecutionAgentId : null) || null
})
const selectedExecutionAgent = computed(() => executionAgents.byId(explorerAgentId.value))
const sessionComputer = computed(() => Boolean(explorerAgentId.value && explorerAgentId.value === chat.activeContext?.preferredExecutionAgentId))
const switchBlocked = computed(() => workspace.uploading || shared.busy || settingFolder.value || creating.value || renaming.value)
function unavailableReason(agent) {
  if (!agent) return 'Der ausgewählte Computer ist nicht mehr verfügbar.'
  if (canWake(agent)) return agentStatusLabel(agent)
  if (agent.updateRequired) return UPDATE_REQUIRED
  return agent.connected ? 'Kein Dateizugriff verfügbar.' : 'Der ausgewählte Computer ist offline.'
}
function selectRoot(id) {
  if (switchBlocked.value) return
  if (id && canWake(executionAgents.byId(id))) void executionAgents.wake(id)
  if (id !== explorerAgentId.value) workspace.explorerAgentId = id
}
const directoryArchiveUrl = computed(() => workspace.archiveUrl(workspace.directoryPath))
const writableLocation = computed(() => workspace.scope !== 'vfs' || (personalPath(workspace.directoryPath)
  && !(workspace.directoryPath === '/' && workspace.storageError)))
const canCreateDirectory = computed(() => writableLocation.value && workspace.operationAvailable('filesystem.mkdir'))
const canUpload = computed(() => writableLocation.value && workspace.operationAvailable('filesystem.import'))
const explorerAvailable = computed(() => workspace.operationAvailable('filesystem.list'))
const explorerUnavailableMessage = computed(() => {
  if (explorerAvailable.value) return ''
  if (workspace.scope === 'session') {
    return 'Dateien sind verfügbar, sobald die Session erstellt wurde.'
  }
  return unavailableReason(selectedExecutionAgent.value)
})
const explorerUnavailableIcon = computed(() => (
  selectedExecutionAgent.value?.connected === false ? agentIcon(selectedExecutionAgent.value) : 'folder_off'
))
const browserRootPath = computed(() => {
  if (workspace.scope !== 'filesystem') return '.'
  const selected = workspace.directoryPath || workspace.currentDirectory
  return /^[A-Z]:\//u.test(selected || '') ? selected.slice(0, 3) : '/'
})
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
const displayEntries = computed(() => {
  const filter = workspace.filter?.toLocaleLowerCase()
  return (workspace.entries[workspace.directoryPath] || []).filter(entry => !workspace.entryRemovalPending(entry.path)
    && (!filter || entry.name.toLocaleLowerCase().includes(filter)))
})
const { selection, selected, multiSelect, touch, clearSelection, select, clickEntry, doubleClick, startPress, movePress, endPress }
  = useExplorerSelection(displayEntries, treeFocusPath, activate, showMenu)
const filterEmpty = computed(() => workspace.filter && !displayEntries.value.length)
const rootLoadError = computed(() => apiErrorMessage(
  workspace.loadErrors[workspace.directoryPath],
  'Die Dateien konnten nicht geladen werden.'
))
const activeWorkspaceContext = computed(() => explorerAgentId.value
  ? executionAgents.workspaceContextFor({ preferredExecutionAgentId: explorerAgentId.value }) : null)
const computerDirectory = computed(() => (sessionComputer.value && chat.activeContext.currentDirectory)
  || selectedExecutionAgent.value?.homeDirectory || '/')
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
      await workspace.createDirectory(workspace.directoryPath, createName.value.trim())
      emit('changed')
    } else {
      const entry = await workspace.createFile(workspace.directoryPath, createFileName.value)
      emit('changed')
      await openViewer({ entry, edit: true })
    }
    createDialogOpen.value = false
  } catch {
    // The central API interceptor displays the error; keep the dialog open.
  } finally {
    creating.value = false
  }
}

function uploadSelected(event) {
  const files = [...(event.target.files || [])]
  event.target.value = ''
  return upload(files, workspace.directoryPath)
}
async function upload(files, folder) {
  if (!files.length || switchBlocked.value || !canUpload.value) return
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
    const count = await workspace.uploadFiles(folder, files)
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
  } finally {
    emit('changed')
  }
}

async function openViewer({ entry, edit = false }) {
  if (entry?.kind !== 'file') return
  const target = workspace.fileTarget(entry, edit)
  if (!target) return
  const tabId = await controlCenter.openFile(target, { returnTabId: 'files' })
  if (edit && tabId) editor.startFileTabEdit(tabId)
}

function activate(entry) {
  if (switchBlocked.value || !entry || renameTarget.value) return
  if (entry.kind === 'directory') openDirectory(entry)
  else if (entry.kind === 'file' && workspace.operationAvailable('filesystem.read')) openViewer({ entry })
}
function clearBackground(event) {
  if (event.target.closest('button,input,[role="treeitem"]')) return
  clearSelection()
  if (event.type === 'contextmenu') showMenu(event)
  else focusPane()
}
async function showMenu(event, entry, create = false) {
  if (switchBlocked.value || renameTarget.value) return
  endPress()
  if (entry && !selection.value.has(entry.path)) select(entry, { ctrlKey: multiSelect.value })
  menuKind.value = entry ? 'entry' : create ? 'create' : 'background'
  if (entry && !actions.value.length) return
  await nextTick()
  menu.value?.show(event)
}
const createActions = computed(() => [
  canUpload.value && { label: 'Neue Datei', icon: 'note_add', run: () => openCreateDialog('file') },
  canCreateDirectory.value && { label: 'Neuer Ordner', icon: 'create_new_folder', run: () => openCreateDialog('directory') },
  canUpload.value && { label: 'Dateien hochladen', icon: 'upload_file', run: () => uploadInput.value.click() }
].filter(Boolean))
const selectAction = {
  label: 'Mehrfachauswahl', icon: 'checklist', run: () => {
    if (menuKind.value !== 'entry') clearSelection()
    multiSelect.value = true
  }
}
const menuActions = computed(() => {
  if (menuKind.value === 'entry') return actions.value
  if (menuKind.value === 'create') return createActions.value
  const clip = shared.clipboard
  return [
    !multiSelect.value && displayEntries.value.length > 0 && selectAction,
    panelWidth.value <= 600 && { label: splitLabel.value, icon: 'vertical_split', run: () => emit('toggle-split') },
    clip && { label: `${clip.move ? 'Hierher verschieben' : 'Einfügen'} (${clip.entries.length})`, icon: 'content_paste',
      disabled: !accepts(clip, workspace.directoryPath), run: () => paste(clip) },
    ...createActions.value,
    { label: 'Dateien aktualisieren', icon: 'refresh', disabled: !explorerAvailable.value, run: refreshFiles },
    { label: 'Ansicht automatisch wählen', icon: 'auto_awesome_mosaic', checked: !workspace.explorerLayout && 'Automatisch',
      run: () => { workspace.explorerLayout = null } },
    explorerAvailable.value && { label: 'Absoluten Pfad öffnen', icon: 'drive_file_move', run: () => bar.value.editPath() },
    directoryArchiveUrl.value && { label: 'Ordner als ZIP herunterladen', icon: 'folder_zip', href: directoryArchiveUrl.value },
    computer.value && sessionComputer.value && explorerAvailable.value && { label: 'Als aktuellen Ordner verwenden',
      icon: 'home_work', disabled: chat.historyActionPending || chat.outboxSaving, run: setWorkdir },
    !computer.value && writableLocation.value && workspace.sessionId && (workspace.scope === 'vfs' || workspace.rootIdentity === workspace.sessionId)
      && { label: 'Als Arbeitsordner festlegen', icon: 'home_work', disabled: settingFolder.value || Boolean(workspace.loadErrors[workspace.directoryPath]),
        checked: workspace.workingFolder?.path === absoluteDirectory.value && 'Aktueller Arbeitsordner', run: setWorkingFolder },
    !computer.value && chat.current && workspace.rootIdentity !== chat.current.id
      && { label: 'Zu dieser Session', icon: 'folder_special', run: () => openDirectory(sessionFolder(chat.current)) },
    !computer.value && { label: 'Persönlicher Speicher', icon: 'settings', run: openSettings }
  ].filter(Boolean)
})
const actions = computed(() => {
  const list = []
  const one = selected.value.length === 1 ? selected.value[0] : null
  if (!selected.value.length) return list
  const allowed = operation => workspace.operationAvailable(`filesystem.${operation}`)
  if (one && (one.kind === 'directory' || allowed('read'))) {
    list.push({ label: 'Öffnen', icon: 'open_in_new', key: 'Enter', run: () => activate(one) })
    if (one.kind === 'directory' && mutable(one) && accepts(shared.clipboard, one.path)) {
      list.push({ label: 'In Ordner einfügen', icon: 'content_paste', run: () => paste(shared.clipboard, one.path) })
    }
  }
  if (!multiSelect.value) list.push(selectAction)
  if (one?.kind === 'file' && allowed('export')) list.push({ label: 'Herunterladen', icon: 'download', run: () => workspace.download(one.path) })
  if (selected.value.every(mutable)) {
    for (const move of [false, true]) {
      if (move ? !allowed('move') : !allowed('copy') && !allowed('export')) continue
      if (!move && workspace.scope === 'vfs' && selected.value.some(entry => entry.kind === 'directory')) continue
      list.push({ label: move ? 'Ausschneiden' : 'Kopieren', icon: move ? 'content_cut' : 'content_copy',
        key: move ? 'Ctrl+X' : 'Ctrl+C', run: () => {
          shared.clipboard = batch(move)
          $q.notify({ type: 'info', message: `${selected.value.length} ${move ? 'zum Verschieben' : 'zum Kopieren'} markiert.` })
        } })
      if (props.split) list.push({ label: move ? 'Zur anderen Seite verschieben' : 'Zur anderen Seite kopieren',
        icon: move ? 'drive_file_move' : 'file_copy', key: move ? 'F6' : 'F5', run: () => emit('transfer', batch(move)) })
    }
    if (one && allowed('rename')) list.push({ label: 'Umbenennen', icon: 'edit', key: 'F2', run: () => { renameTarget.value = one } })
    if (allowed('delete')) list.push({ label: 'Löschen', icon: 'delete_outline', key: 'Delete', run: removeSelection })
  }
  return list
})

function visibleTreeItems() {
  return [...(explorerRoot.value?.querySelectorAll('[role="treeitem"]') || [])]
}

function focusTreeItem(item) {
  if (!item) return
  treeFocusPath.value = item.dataset.filePath
  item.focus()
}

function handleTreeKeydown(event) {
  if (event.target.closest('input,textarea,button,[contenteditable=true]') || switchBlocked.value || renameTarget.value) return
  const mod = event.ctrlKey || event.metaKey
  const key = mod ? `Ctrl+${event.key.toUpperCase()}` : event.altKey ? `Alt+${event.key}` : event.key
  if (props.split && ['F5', 'F6'].includes(key)) event.preventDefault()
  const shortcut = {
    'Alt+ArrowLeft': () => travel('back'), 'Alt+ArrowRight': () => travel('forward'), 'Alt+ArrowUp': navigateUp,
    'Ctrl+L': () => bar.value.editPath(), 'Ctrl+V': () => paste(shared.clipboard),
    'Ctrl+A': () => { selection.value = new Set(displayEntries.value.map(item => item.path)) },
    Escape: clearSelection, Tab: props.split && !event.shiftKey ? () => emit('switch-pane') : null
  }[key] || actions.value.find(action => action.key === key)?.run
  if (shortcut) {
    event.preventDefault()
    event.stopPropagation()
    if (!event.repeat) shortcut()
    return
  }
  if (mod || event.altKey) return
  const current = event.target.closest('[role="treeitem"]')
  if (!current) return
  const items = visibleTreeItems()
  const index = items.indexOf(current)
  let target = null
  if (grid.value && event.key.startsWith('Arrow')) {
    const nextRow = items.findIndex(item => item.offsetTop > items[0].offsetTop)
    const columns = nextRow > 0 ? nextRow : items.length
    const step = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: columns, ArrowUp: -columns }[event.key]
    target = items[index + step] || current
  } else if (event.key === 'ArrowDown') target = items[index + 1] || current
  else if (event.key === 'ArrowUp') target = items[index - 1] || current
  else if (event.key === 'Home') target = items[0]
  else if (event.key === 'End') target = items.at(-1)
  else if (event.key === 'ArrowRight' && current.dataset.fileKind === 'directory') {
    event.preventDefault()
    activate(displayEntries.value[index])
    return
  } else if (event.key === 'ArrowLeft' && !atBrowserRoot.value) {
    event.preventDefault()
    navigateUp()
    return
  } else if (event.key === 'Enter' || event.key === ' ') {
    if (event.key === 'Enter') activate(displayEntries.value[index])
    else select(displayEntries.value[index], { ctrlKey: true })
  } else if (event.key.length === 1 && /\S/u.test(event.key)) {
    clearTimeout(typeaheadTimer)
    typeahead += event.key.toLocaleLowerCase()
    typeaheadTimer = setTimeout(() => { typeahead = '' }, 700)
    target = [...items.slice(index + 1), ...items.slice(0, index + 1)].find((item) => (
      (item.getAttribute('aria-label') || item.textContent).trim().toLocaleLowerCase().startsWith(typeahead)
    ))
  } else return
  event.preventDefault()
  if (target) select(displayEntries.value[items.indexOf(target)], event)
  focusTreeItem(target)
}

async function openSettings() {
  if (await editor.loadStorageSettings() && mounted) settingsOpen.value = true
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

const location = computed(() => locationFor(workspace, rootFolder.value.path))
function batch(move) {
  return { source: location.value, entries: selected.value.map(entry => ({ ...entry, target: fileTargetForPath(entry.path) })),
    owner: chat.draftOwnerUserId, sessionId: workspace.sessionId, move }
}
const canReceive = computed(() => !switchBlocked.value && writableLocation.value && explorerAvailable.value
  && !workspace.loadErrors[workspace.directoryPath])
function accepts(data, folder) {
  if (!data || !folder || !canReceive.value || data.sessionId !== workspace.sessionId || data.owner !== chat.draftOwnerUserId) return false
  const target = location.value
  const same = sameStorage(data.source, target)
  if (!same && data.source.scope === 'filesystem') {
    const agent = executionAgents.byId(data.source.executionAgentId)
    if (!agent?.connected || agent.updateRequired || !agent.operations?.includes('filesystem.export')) return false
  }
  const operation = same ? (data.move ? 'move' : 'copy') : 'import'
  return workspace.operationAvailable(`filesystem.${operation}`) && canTransfer(data, target, folder)
}

// Every matching pane refreshes, but only the initiating view may change its selection.
let copyIntent
watch([selection, () => workspace.contextVersion, () => workspace.directoryPath, () => workspace.filter],
  () => { copyIntent = null }, { deep: true, flush: 'sync' })
watch(() => copies.finished, async job => {
  if (!job || !computer.value || job.destinationAgentId !== workspace.workspaceContext?.executionAgentId
    || job.folder !== workspace.directoryPath) return
  if (!await reload() || !mounted || !copyIntent || copyIntent !== job.origin || !job.completed.length) return
  const focused = document.activeElement?.closest('[role="treeitem"]')
  await selectCopies(job.completed, explorerRoot.value.contains(focused))
}, { flush: 'sync' })

async function paste(data, folder = workspace.directoryPath) {
  if (!data) return
  if (!accepts(data, folder)) {
    $q.notify({ type: 'warning', message: data.move ? 'Verschieben ist hier nicht möglich. Kopiere stattdessen in einen anderen Ordner.'
      : 'Kein gültiges Kopierziel. Zwischen Speicherorten lassen sich nur Dateien kopieren.' })
    return
  }
  const { entries, move, owner } = data
  if (!move && data.source.scope === 'filesystem' && computer.value) {
    copyIntent = Symbol()
    return copies.start(data, location.value, folder, copyIntent)
  }
  const version = workspace.contextVersion
  const isCurrent = () => mounted && owner === chat.draftOwnerUserId && version === workspace.contextVersion
  const destination = { ...location.value, folder }
  const completed = []
  shared.busy = true
  try {
    for (const entry of entries) {
      if (!isCurrent()) break
      const path = await transferEntry(data, entry, destination)
      completed.push(path)
      if (move && workspace.sessionId === data.sessionId) await followRename(owner, entry.target, path)
    }
  } catch (error) {
    notifyError(error, move ? 'Verschieben fehlgeschlagen.' : 'Kopieren fehlgeschlagen.')
  } finally {
    shared.busy = false
  }
  const count = completed.length
  if (!count || !isCurrent()) return
  if (move) shared.clipboard = null
  emit('changed')
  $q.notify({ type: count === entries.length ? 'positive' : 'warning',
    message: !move && entries.length === 1 ? `Als „${completed[0].split('/').at(-1)}“ kopiert.`
      : `${count} von ${entries.length} ${move ? 'verschoben' : 'kopiert'}.` })
  const loaded = await reload()
  if (!move && loaded && isCurrent() && folder === workspace.directoryPath) {
    await selectCopies(completed, props.active)
  }
}
async function selectCopies(completed, focus) {
  selection.value = new Set(completed)
  if (selected.value.length) {
    treeFocusPath.value = selected.value[0].path
    if (focus) await focusPath(treeFocusPath.value)
  }
}
const dropTarget = ref(null)
let hover

function clearDrop() {
  clearTimeout(hover?.timer)
  hover = dropTarget.value = null
}
function endDrag() {
  shared.drag = null
  clearDrop()
}
watch([() => shared.drag, () => workspace.contextVersion, canReceive], clearDrop, { flush: 'sync' })
onBeforeUnmount(clearDrop)

function dragStart(event, entry) {
  if (!selection.value.has(entry.path)) select(entry)
  if (!selected.value.every(mutable) || switchBlocked.value) return event.preventDefault()
  shared.drag = batch(false)
  event.dataTransfer.effectAllowed = 'copyMove'
  event.dataTransfer.setData('application/x-matoloop-files', 'internal')
}
function dropInfo(event) {
  if (!canReceive.value) return null
  // Opening a folder replaces the rows underneath the pointer. Don't descend again until it moves.
  if (hover?.opened && Math.hypot(event.clientX - hover.x, event.clientY - hover.y) > 5) clearDrop()
  const row = !hover?.opened && event.target.closest('[data-file-path]')
  const entry = row && displayEntries.value.find(item => item.path === row.dataset.filePath)
  if (row && (entry?.kind !== 'directory' || entry.system)) return null
  const folder = entry?.path || workspace.directoryPath
  if (shared.drag && event.dataTransfer.types.includes('application/x-matoloop-files')) {
    const move = !event.ctrlKey && !event.metaKey && sameStorage(shared.drag.source, location.value)
    const data = { ...shared.drag, move }
    if (accepts(data, folder)) return { data, folder, entry }
  } else if (event.dataTransfer.types.includes('Files') && canUpload.value) return { folder, entry }
  return null
}
function dragOver(event) {
  const info = dropInfo(event)
  event.dataTransfer.dropEffect = !info ? 'none' : info.data?.move ? 'move' : 'copy'
  const folder = info?.folder || null
  if (dropTarget.value !== folder) {
    clearDrop()
    dropTarget.value = folder
    if (!info?.entry) return
    hover = {}
    hover.timer = setTimeout(() => {
      if (!displayEntries.value.includes(info.entry)) return clearDrop()
      hover.opened = true
      void navigateDirectory(folder)
    }, 700)
  }
  if (hover && !hover.opened) {
    hover.x = event.clientX
    hover.y = event.clientY
  }
}
function dragLeave(event) {
  if (!event.currentTarget.contains(event.relatedTarget)) clearDrop()
}
function drop(event) {
  const info = dropInfo(event)
  endDrag()
  if (!info) return
  if (info.data) return paste(info.data, info.folder)
  if ([...event.dataTransfer.items].some(item => item.webkitGetAsEntry?.()?.isDirectory)) {
    $q.notify({ type: 'warning', message: 'Ziehe einzelne Dateien statt ganzer Ordner in die Ansicht.' })
    return
  }
  return upload([...event.dataTransfer.files], info.folder)
}
function reload() {
  if (!computer.value) void workspace.fetchWorkingFolder()
  if (workspace.scope === 'session') void workspace.refreshStorageUsage()
  return workspace.load(workspace.directoryPath, false, true)
}
function focusPane() {
  const target = visibleTreeItems().find(item => item.dataset.filePath === treeFocusPath.value)
    || explorerRoot.value.querySelector('[role="tree"]') || explorerRoot.value.querySelector('.root-picker')
  target?.focus()
}
defineExpose({ paste, reload, focusPane })

const history = computed(() => workspace.explorerHistory?.[explorerAgentId.value || 'files'] || { back: [], forward: [] })
function snapshot() {
  return { path: workspace.directoryPath, absolute: absoluteDirectory.value,
    folder: workspace.scope === 'session' ? rootFolder.value : null,
    top: scroll.value?.getScrollPosition().top || 0, focus: treeFocusPath.value }
}
function travel(direction) {
  const state = history.value[direction].at(-1)
  if (state) navigateDirectory(state.path, state.folder, direction)
}
let navigation = 0
async function navigateDirectory(path, folder = null, direction = null) {
  if (switchBlocked.value || !explorerAvailable.value) return
  const focus = !hover?.opened
  const restoreSelection = !touch.value
  const old = snapshot()
  const version = ++navigation
  const trail = history.value
  const restore = direction && trail[direction].pop()
  const stack = direction === 'back' ? trail.forward : trail.back
  stack.push(old)
  if (stack.length > 100) stack.shift()
  if (!direction) trail.forward = []
  workspace.explorerHistory[explorerAgentId.value || 'files'] = trail
  workspace.filter = ''
  clearSelection()
  if (folder && (workspace.scope !== 'session' || workspace.rootIdentity !== folder.sessionId)) {
    await workspace.openVirtualDirectory(folder.path, folder, path === folder.path ? '.' : path)
  } else if (!computer.value && path.startsWith('/')) await workspace.openVirtualDirectory(path, null)
  else await workspace.openDirectory(path)
  if (!mounted || version !== navigation) return
  await nextTick()
  const previous = displayEntries.value.find(entry => absolutePath(entry.path) === old.absolute)
  if (previous && restoreSelection) select(previous)
  treeFocusPath.value = previous?.path || restore?.focus || workspace.directoryPath
  scroll.value?.setScrollPosition('vertical', restore?.top || 0)
  if (focus) await focusPath(treeFocusPath.value, Boolean(restore))
}

function navigateUp() {
  if (!atBrowserRoot.value) navigateDirectory(parentPath(workspace.directoryPath === '.' ? absoluteDirectory.value : workspace.directoryPath))
}

function openDirectory(entry) {
  navigateDirectory(entry.path, entry.sessionId ? entry : null)
}

async function focusPath(path, preserveScroll = false) {
  await nextTick()
  const rows = [...(explorerRoot.value?.querySelectorAll('[data-file-path]') || [])]
  const row = rows.find(item => item.dataset.filePath === path) || rows[0]
  if (row) row.focus({ preventScroll: preserveScroll })
  else focusPane()
}

async function setWorkdir() {
  if (!sessionComputer.value || workspace.workspaceContext?.executionAgentId !== explorerAgentId.value) return
  await chat.updateActive({ current_directory: workspace.directoryPath })
  $q.notify({ type: 'positive', message: 'Aktueller Ordner wurde geändert.' })
}

async function openAbsolutePath(value) {
  const path = value.trim().replace(/\\/gu, '/').replace(/(?<!:)\/+$/u, '') || '/'
  const valid = value.trim() && path.length <= 1000 && !path.includes('//') && !path.split('/').some(part => part === '..' || part === '.')
  if (valid && (computer.value ? absoluteComputerPath(path) : path.startsWith('/'))) {
    if (!computer.value) {
      const mount = path.match(/^\/(?:Sessions|Projekte\/[^/]+)\/([^/]+)(?=\/|$)/u)
      if (mount) {
        const version = navigation
        const folder = mount[0] === rootFolder.value.path ? rootFolder.value : await workspace.findSessionFolder(mount[0])
        if (version !== navigation || !mounted) return
        if (!folder) return $q.notify({ type: 'warning', message: 'Session-Ordner nicht gefunden.' })
        return navigateDirectory(path.slice(mount[0].length + 1) || '.', folder)
      }
    }
    return navigateDirectory(path)
  }
  $q.notify({ type: 'warning', message: 'Gib einen absoluten Ordnerpfad ein.' })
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
  editor.rebindFileTabPaths(reboundTabs, source.path, path)
}

async function renameEntry(value) {
  const name = value.trim()
  if (!renameTarget.value || renaming.value) return
  if (name === renameTarget.value.name) {
    renameTarget.value = null
    return
  }
  const valid = requiredRule(name)
  if (valid !== true) return $q.notify({ type: 'warning', message: valid })
  renaming.value = true
  try {
    const owner = chat.draftOwnerUserId
    const source = fileTargetForPath(renameTarget.value.path)
    const renamed = await workspace.renameEntry(renameTarget.value.path, name)
    await followRename(owner, source, renamed.path)
    if (!computer.value && renamed.kind === 'directory') void workspace.fetchWorkingFolder()
    renameTarget.value = null
    emit('changed')
    selection.value = new Set([renamed.path])
    await focusPath(renamed.path)
  } catch {
    // The central API interceptor displays the error; keep the dialog open.
  } finally {
    renaming.value = false
  }
}

async function removeSelection() {
  const entries = selected.value
  if (!entries.length || entries.some(entry => workspace.entryRemovalPending(entry.path))) return
  const context = workspace.contextVersion
  const view = workspace.viewVersion
  const sessionId = controlCenter.sessionId
  const targets = entries.map(entry => fileTargetForPath(entry.path))
  if (targets.some(target => !target)) return
  const drafts = new Map()
  function captureDraft(tabId, path) {
    const content = editor.fileRemovalDraft(tabId)
    if (content !== undefined) drafts.set(tabId, { path, content })
  }
  for (const target of targets) {
    controlCenter.fileTabsForTarget(target).forEach(tab => captureDraft(tab.tabId, tab.fileTarget.path))
    const path = workspace.viewedEntry?.path
    if (!secondary && !editor.activeFileTabId && (path === target.path || path?.startsWith(`${target.path}/`))) captureDraft(null, path)
  }
  const mayDiscardDraft = (tabId, path, content) => drafts.get(tabId)?.path === path && drafts.get(tabId)?.content === content
  const dirtyHint = drafts.size
    ? ' Ungespeicherte Änderungen in geöffneten Datei-Tabs gehen verloren.'
    : ''
  const [entry] = entries
  const multiple = entries.length > 1
  const accepted = await confirm(
    multiple ? `${entries.length} Einträge einschließlich aller enthaltenen Dateien und Ordner löschen?${dirtyHint}` : entry.kind === 'directory'
      ? `Soll der Ordner „${entry.name}“ einschließlich aller enthaltenen Dateien und Ordner gelöscht werden?${dirtyHint}`
      : `Soll die Datei „${entry.name}“ gelöscht werden?${dirtyHint}`,
    multiple ? 'Einträge löschen' : entry.kind === 'directory' ? 'Ordner löschen' : 'Datei löschen',
    { okLabel: 'Löschen', okColor: 'negative' }
  )
  if (!accepted || context !== workspace.contextVersion || view !== workspace.viewVersion
    || sessionId !== controlCenter.sessionId) return
  const root = workspace.removalRoot
  const directory = workspace.directoryPath
  let count = 0
  shared.busy = true
  try {
    await withRemovalNotice(async () => {
      for (const target of targets) {
        if (!mounted || sessionId !== controlCenter.sessionId || root !== workspace.removalRoot || directory !== workspace.directoryPath) return false
        const removed = await workspace.deleteEntry(target.path, {
          mayDiscardDraft,
          async onRemoved() {
            if (sessionId !== controlCenter.sessionId) return
            const keep = [], close = []
            for (const { tabId, fileTarget } of controlCenter.fileTabsForTarget(target)) {
              const content = editor.fileRemovalDraft(tabId)
              if (content !== undefined && !mayDiscardDraft(tabId, fileTarget.path, content)) keep.push(tabId)
              else close.push(tabId)
            }
            editor.noteFileTabMutations(keep)
            const removedTabs = await controlCenter.rebindFileTargets(target, null, close).catch(() => [])
            if (sessionId === controlCenter.sessionId) removedTabs.forEach(tabId => editor.discardFileTab(tabId))
          }
        })
        if (!removed) return false
        count++
      }
      return true
    }, {
      success: multiple ? `${entries.length} Einträge gelöscht` : entry.kind === 'directory' ? 'Ordner gelöscht' : 'Datei gelöscht'
    })
  } catch {
    // The central API interceptor displays the error.
  } finally {
    shared.busy = false
    if (count && mounted && sessionId === controlCenter.sessionId) {
      if (count !== entries.length) $q.notify({ type: 'warning', message: `${count} von ${entries.length} Einträgen gelöscht.` })
      if (!computer.value) void workspace.fetchWorkingFolder()
      emit('changed')
      await focusPath(directory)
    }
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
    explorerAgentId,
    computerDirectory,
    () => workspaceContextKey(activeWorkspaceContext.value),
    () => controlCenter.requestGeneration,
    () => controlCenter.ready
  ],
  ([selectedSessionId, currentSessionId, projectId, owner, agentId, directory], previous) => {
    const sessionId = selectedSessionId || currentSessionId
    const sameSession = workspace.sessionId === sessionId && sessionId === currentSessionId
    const [, , lastProject, lastOwner, lastAgent] = previous
    const switching = sameSession && previous.length && lastAgent !== agentId
    if (sameSession && previous.length && !switching && workspace.scope === 'vfs'
      && lastProject === projectId && lastOwner === owner) return
    navigation++
    clearSelection()
    menu.value?.hide()
    settingsOpen.value = false
    createDialogOpen.value = false
    renameTarget.value = null
    const folder = sameSession && !agentId ? workspace.sessionFolder : null
    const virtualPath = sameSession && !agentId ? workspace.virtualDirectory : null
    const scope = agentId ? 'filesystem' : virtualPath ? 'vfs' : 'session'
    workspace.configure({
      sessionId,
      rootIdentity: virtualPath ? workspace.storageSettings.binding : folder?.sessionId || sessionId,
      currentDirectory: agentId ? directory : null,
      workspaceContext: activeWorkspaceContext.value,
      scope
    })
    const ready = sessionId && currentSessionId === sessionId && controlCenter.sessionId === sessionId && controlCenter.ready
    if (ready) {
      workspace.explorerAgentId = agentId
      if (!agentId) void workspace.fetchWorkingFolder()
    }
    if (virtualPath) {
      workspace.reset(false)
      workspace.rootIdentity = workspace.storageSettings.binding
      workspace.openDirectory(virtualPath)
      return
    }
    if (ready) {
      const local = agentId ? workspace.computerViews[agentId] : workspace.sessionView
      const view = local || (!secondary && controlCenter.fileViews[scope]) || null
      workspace.restoreView(view?.rootIdentity && view.rootIdentity !== workspace.rootIdentity ? null : view)
      if (switching && controlCenter.fileView?.executionAgentId !== agentId) workspace.persistView()
    }
    workspace.load(workspace.directoryPath)
  },
  { immediate: true }
)

watch(() => workspace.rootIdentity, () => { clearSelection(); renameTarget.value = null })
watch(() => workspace.contextVersion, () => { treeFocusPath.value = workspace.directoryPath })
watch(() => workspace.filter, async () => {
  await nextTick()
  if (!visibleTreeItems().some((item) => item.dataset.filePath === treeFocusPath.value)) {
    treeFocusPath.value = workspace.directoryPath
  }
})
onBeforeUnmount(() => {
  mounted = false
  clearTimeout(typeaheadTimer)
})
</script>

<style scoped>
.file-explorer--active { box-shadow: inset 0 2px var(--q-primary); }
.file-drop { outline: 2px dashed var(--q-primary); outline-offset: -3px; }
</style>
