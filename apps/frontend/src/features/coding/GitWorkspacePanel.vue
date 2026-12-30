<template>
  <q-card flat bordered class="app-surface git-workspace-panel">
    <q-card-section v-if="repository?.repository" class="q-py-sm">
      <div class="text-caption app-muted"><q-icon name="folder_open" class="q-mr-xs" />Arbeitsbereich</div>
      <div class="row items-center no-wrap q-gutter-x-sm">
        <span class="col text-weight-medium git-workspace-path">{{ context.currentDirectory || 'Nicht ausgewählt' }}</span>
        <span v-if="currentWorktree?.dirty" class="text-caption text-warning">● Geändert</span>
        <q-btn flat dense round class="col-auto" icon="content_copy" aria-label="Pfad kopieren" :disable="!context.currentDirectory" @click="copyPath">
          <q-tooltip>Pfad kopieren</q-tooltip>
        </q-btn>
        <q-btn flat dense round class="col-auto" icon="edit" aria-label="Arbeitsbereich bearbeiten" :disable="disabled" @click="openPicker('workspace')" />
      </div>
    </q-card-section>
    <q-separator v-if="repository?.repository" />
    <q-card-section v-if="repository?.repository" class="git-workspace-status q-py-sm">
      <div v-for="row in rows" :key="row.label" class="overflow-hidden">
        <div class="text-caption app-muted q-mb-xs"><q-icon :name="row.icon" class="q-mr-xs" />{{ row.label }}</div>
        <div class="row items-center no-wrap q-gutter-x-sm">
          <span class="col text-weight-medium git-workspace-path">{{ row.value }}</span>
          <q-btn flat dense round class="col-auto" icon="edit" :aria-label="`${row.label} bearbeiten`" :disable="row.disabled" @click="row.edit" />
        </div>
      </div>
    </q-card-section>
    <q-card-section v-if="project" class="q-pa-sm">
      <q-btn flat no-caps icon="tune" label="Projektvorgaben" @click="emit('project-defaults')" />
    </q-card-section>
  </q-card>

  <q-dialog :model-value="Boolean(picker)" :transition-duration="0" :maximized="$q.screen.lt.sm" @update:model-value="picker = $event ? picker : null">
    <q-card class="integration-dialog app-surface column">
      <q-card-section class="row items-center no-wrap q-gutter-x-sm">
        <div class="col text-h6">{{ picker === 'workspace' ? 'Arbeitsbereich' : 'Branches' }}</div>
        <q-btn v-if="picker === 'workspace'" flat dense round icon="add" aria-label="Worktree erstellen" :disable="busy || !canCreate" @click="run('select', { create: true })" />
        <q-btn v-else flat dense round icon="add" aria-label="Branch erstellen" :disable="actions.messageDisabled || !chat.current" @click="promptBranch(false)" />
        <q-btn flat dense round icon="close" aria-label="Schließen" v-close-popup />
      </q-card-section>
      <q-card-section class="q-pt-none">
        <q-input v-model="search" outlined dense clearable :label="picker === 'workspace' ? 'Arbeitsbereich suchen' : 'Branch suchen'" />
        <div v-if="picker === 'workspace' && !worktreesEnabled" class="text-caption app-muted q-mt-xs">Worktrees sind in der Sessionvorlage deaktiviert.</div>
      </q-card-section>
      <q-list class="col scroll">
        <template v-if="picker === 'workspace'">
          <template v-for="(item, index) in filteredWorkspaces" :key="item.path">
            <q-separator v-if="index" />
            <q-item clickable manual-focus :focused="selected === item.path"
              :aria-label="`Arbeitsbereich ${item.path} markieren`" @click="selected = item.path">
              <q-item-section class="git-workspace-row">
                <q-item-label class="row items-baseline git-workspace-label">
                  <span class="ellipsis">{{ workspaceName(item.path) }}</span>
                  <span v-if="item.sessions?.length" class="row items-baseline git-workspace-sessions">
                    <button v-for="session in item.sessions" :key="session.id" type="button"
                      class="git-workspace-session app-muted" :title="sessionTitle(session)"
                      :aria-label="`Session ${sessionTitle(session)} öffnen`"
                      @click.stop="openSession(session)" @keydown.stop @keyup.stop>
                      <span aria-hidden="true">·</span><span class="ellipsis">{{ sessionTitle(session) }}</span>
                    </button>
                  </span>
                </q-item-label>
                <q-item-label caption class="app-muted ellipsis">{{ item.main ? item.path : parentDirectory(item.path) }}</q-item-label>
              </q-item-section>
              <q-item-section v-if="repository?.repository === item.path" side>
                <q-icon name="my_location" role="img" aria-hidden="false" aria-label="Aktiver Arbeitsbereich" />
              </q-item-section>
              <q-item-section side>
                <q-btn flat dense round icon="more_vert"
                  :aria-label="item.main ? 'Aktionen für lokalen Arbeitsbereich' : `Aktionen für Worktree ${baseName(item.path)}`" @click.stop>
                  <AppMenu>
                    <q-list dense>
                      <q-item v-close-popup clickable :aria-label="`Arbeitsbereich ${item.path} aktivieren`"
                        :disable="busy || item.path === repository?.repository || (!item.main && (item.locked || !worktreesEnabled))"
                        @click="run('select', { directory: item.path })">
                        <q-item-section side><q-icon name="play_arrow" /></q-item-section>
                        <q-item-section>Aktivieren</q-item-section>
                      </q-item>
                      <q-separator v-if="!item.main" />
                      <q-item v-if="!item.main" v-close-popup clickable :disable="actions.messageDisabled || item.locked" class="text-negative"
                        :aria-label="`Worktree ${baseName(item.path)} entfernen`" @click="removeWorktree(item.path)">
                        <q-item-section side><q-icon name="delete_outline" /></q-item-section>
                        <q-item-section>Entfernen</q-item-section>
                      </q-item>
                    </q-list>
                  </AppMenu>
                </q-btn>
              </q-item-section>
            </q-item>
          </template>
          <q-item v-if="!filteredWorkspaces.length"><q-item-section class="app-muted">Keine Arbeitsbereiche gefunden.</q-item-section></q-item>
        </template>
        <template v-else>
          <q-item v-for="name in filteredBranches" :key="name" clickable :active="selected === name"
            :aria-label="`Branch ${name} markieren`" @click="selected = name">
            <q-item-section>
              <q-item-label class="row no-wrap">
                <span v-if="name.includes('/')" class="col-shrink ellipsis app-muted">{{ name.slice(0, name.lastIndexOf('/') + 1) }}</span>
                <span class="col-auto ellipsis">{{ baseName(name) }}</span>
              </q-item-label>
              <q-item-label v-if="branchWorktree(name)" caption class="ellipsis">in {{ workspaceName(branchWorktree(name).path) }}</q-item-label>
            </q-item-section>
            <q-item-section v-if="name === currentBranch" side>
              <q-icon name="check" role="img" aria-hidden="false" aria-label="Aktueller Branch" />
            </q-item-section>
            <q-item-section side>
              <q-btn flat dense round icon="more_vert" :aria-label="`Aktionen für Branch ${name}`" @click.stop>
                <AppMenu>
                  <q-list dense>
                    <q-item v-if="name === currentBranch" v-close-popup clickable :disable="busy" aria-label="Aktuellen Branch umbenennen" @click="promptBranch(true)">
                      <q-item-section side><q-icon name="edit" /></q-item-section>
                      <q-item-section>Umbenennen</q-item-section>
                    </q-item>
                    <q-item v-else v-close-popup clickable class="text-negative" :aria-label="`Branch ${name} löschen`"
                      :disable="!canDeleteBranch(name)" @click="removeBranch(name)">
                      <q-item-section side><q-icon name="delete_outline" /></q-item-section>
                      <q-item-section>Löschen</q-item-section>
                    </q-item>
                  </q-list>
                </AppMenu>
              </q-btn>
            </q-item-section>
          </q-item>
          <q-item v-if="!filteredBranches.length"><q-item-section class="app-muted">Keine Branches gefunden.</q-item-section></q-item>
        </template>
      </q-list>
      <q-separator />
      <q-card-section v-if="picker !== 'workspace' || markedWorkspace" class="scroll">
        <template v-if="picker === 'workspace'">
          <div class="git-workspace-path">{{ markedWorkspace.path }}</div>
          <div v-if="markedWorkspace.dirty === true" class="text-caption text-warning">● Geändert</div>
          <div v-else-if="markedWorkspace.dirty == null" class="text-caption app-muted">Status nicht geprüft</div>
          <div v-if="markedWorkspace.locked" class="text-caption app-muted">Worktree gesperrt</div>
        </template>
        <template v-else-if="!hiddenBranch(selected)">
          <div v-if="selected" class="git-workspace-path">{{ selected }}</div>
          <div v-if="branchWorktree(selected)" class="text-caption app-muted git-workspace-path">Ausgecheckt in: {{ branchWorktree(selected).path }}</div>
          <div v-if="repository?.localBranchesTruncated" class="text-caption app-muted q-mt-sm">Die Branchliste ist auf 1.000 Einträge begrenzt.</div>
        </template>
      </q-card-section>
      <q-card-actions align="right">
        <q-btn flat no-caps :label="picker === 'workspace' ? 'Schließen' : 'Abbrechen'" v-close-popup />
        <q-btn v-if="picker === 'branch'" unelevated no-caps color="primary" label="Wechseln" aria-label="Branch wechseln"
          :disable="busy || !selected || !repository?.localBranches?.includes(selected) || selected === currentBranch || Boolean(branchWorktree(selected))" @click="selectBranch(selected)" />
      </q-card-actions>
    </q-card>
  </q-dialog>

  <q-dialog v-model="targetOpen" :transition-duration="0" :maximized="$q.screen.lt.sm">
    <q-card class="integration-dialog app-surface">
      <q-form @submit.prevent="setTarget(targetDraft)">
        <q-card-section><div class="text-h6">Zielbranch</div></q-card-section>
        <q-card-section>
          <AppSelect v-model="targetDraft" outlined dense label="Zielbranch" :options="repository?.localBranches || []"
            use-input new-value-mode="add-unique" :disable="busy" />
        </q-card-section>
        <q-card-actions align="right">
          <q-btn flat no-caps label="Abbrechen" v-close-popup />
          <q-btn unelevated no-caps color="primary" type="submit" label="Speichern" :disable="busy || !targetDraft || targetDraft === targetBranch" />
        </q-card-actions>
      </q-form>
    </q-card>
  </q-dialog>
</template>

<script setup>
import { computed, onScopeDispose, ref, watch } from 'vue'
import { copyToClipboard, useQuasar } from 'quasar'
import { useRouter } from 'vue-router'
import AppMenu from 'src/shared/ui/AppMenu.vue'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { useChatStore } from 'src/features/chat/store'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { useConfirm } from 'src/composables/confirm'
import { useGitActionStore } from './git-actions-store'

const props = defineProps({
  project: { type: Object, default: null }, repository: { type: Object, default: null }, loading: Boolean,
  targetBranch: { type: String, default: null }, remote: { type: String, default: null }, remoteDisabled: Boolean
})
const emit = defineEmits(['changed', 'removed', 'edit-remote', 'project-defaults', 'inspect-worktrees'])
const $q = useQuasar(), { confirm } = useConfirm()
const router = useRouter()
const chat = useChatStore(), agents = useExecutionAgentStore(), actions = useGitActionStore()
const context = computed(() => chat.activeContext)
const picker = ref(null), selected = ref(null), search = ref('')
const targetOpen = ref(false), targetDraft = ref(null)
const agent = computed(() => agents.byId(context.value.preferredExecutionAgentId))
const available = computed(() => props.project && agent.value?.connected && agent.value.operations?.includes('git.branch'))
const busy = computed(() => actions.busy || props.loading)
const disabled = computed(() => !available.value || !chat.current)
const worktrees = computed(() => props.repository?.worktrees || [])
const workspaceOptions = computed(() => [...worktrees.value]
  .sort((a, b) => Number(b.path === props.repository?.repository) - Number(a.path === props.repository?.repository)
    || Number(Boolean(b.main)) - Number(Boolean(a.main))))
const worktreesEnabled = computed(() => Boolean(context.value.sessionProfile?.worktreesEnabled))
const canCreate = computed(() => worktreesEnabled.value && Boolean(props.repository?.projectCheckout))
const currentWorktree = computed(() => worktrees.value.find(item => item.path === props.repository?.repository))
const currentBranch = computed(() => props.repository?.branch)
const pendingRemoval = computed(() => actions.pendingRemoval?.sessionId === chat.current?.id
  && actions.pendingRemoval?.agentId === context.value.preferredExecutionAgentId
  && actions.pendingRemoval?.currentDirectory === context.value.currentDirectory
  && actions.pendingRemoval?.repository === props.repository?.repository ? actions.pendingRemoval : null)
const hiddenWorkspace = (path) => pendingRemoval.value?.action === 'remove' && pendingRemoval.value.target === path
  && path !== props.repository?.repository
const hiddenBranch = (name) => pendingRemoval.value?.action === 'branch-delete' && pendingRemoval.value.target === name
  && name !== currentBranch.value
const baseName = path => path?.split('/').filter(Boolean).pop() || path || 'Lokal'
const parentDirectory = path => path?.slice(0, path.lastIndexOf('/') + 1) || '/'
const workspaceName = path => worktrees.value.some(item => item.path === path && item.main) ? 'Lokal' : baseName(path)
const sessionTitle = session => session.title || 'Ohne Titel'
const branchWorktree = name => name ? worktrees.value.find(item => item.branch === name && item.path !== props.repository?.repository) : null
const filteredWorkspaces = computed(() => {
  const query = (search.value || '').trim().toLowerCase()
  return workspaceOptions.value.filter(item => !hiddenWorkspace(item.path) && (
    `${workspaceName(item.path)} ${item.path}`.toLowerCase().includes(query)
    || item.sessions?.some(session => sessionTitle(session).toLowerCase().includes(query))))
})
const markedWorkspace = computed(() => workspaceOptions.value.find(item => item.path === selected.value && !hiddenWorkspace(item.path)))
const filteredBranches = computed(() => (props.repository?.localBranches || [])
  .filter(name => !hiddenBranch(name) && name.toLowerCase().includes((search.value || '').trim().toLowerCase()))
  .sort((a, b) => Number(b === currentBranch.value) - Number(a === currentBranch.value)))
const rows = computed(() => [
  { label: 'Branch', icon: 'call_split', value: currentBranch.value || 'Losgelöster Stand', disabled: disabled.value, edit: () => openPicker('branch') },
  { label: 'Zielbranch', icon: 'arrow_forward', value: props.targetBranch || 'Nicht eingerichtet', disabled: disabled.value || busy.value, edit: () => { targetDraft.value = props.targetBranch; targetOpen.value = true } },
  { label: 'Remote', icon: 'cloud_queue', value: props.remote || 'Nicht eingerichtet', disabled: props.remoteDisabled, edit: () => emit('edit-remote') }
])
let workspaceRevision = 0, branchPrompt
function closeDialogs() {
  workspaceRevision++
  picker.value = null
  targetOpen.value = false
  branchPrompt?.hide()
}
watch([() => chat.current?.id, () => context.value.preferredExecutionAgentId, () => context.value.currentDirectory,
  () => props.repository?.repository], closeDialogs, { flush: 'sync' })
onScopeDispose(closeDialogs)

function openPicker(kind) {
  selected.value = kind === 'workspace' ? props.repository?.repository : currentBranch.value
  search.value = ''
  picker.value = kind
  if (kind === 'workspace') emit('inspect-worktrees')
}
async function openSession(session) {
  const revision = workspaceRevision
  const failure = await router.push({ name: 'chat', query: { session: session.id, ...(session.projectId ? { project: session.projectId } : {}) } })
  if (!failure && revision === workspaceRevision) picker.value = null
}

async function copyPath() {
  try { await copyToClipboard(context.value.currentDirectory); $q.notify({ type: 'positive', message: 'Pfad kopiert.' }) }
  catch { $q.notify({ type: 'negative', message: 'Der Pfad konnte nicht kopiert werden.' }) }
}
async function run(action, values, revision = workspaceRevision) {
  if (!picker.value || revision !== workspaceRevision) return
  const sessionId = chat.current?.id, repository = props.repository?.repository
  const activeRemoval = action === 'remove' && values.directory === repository
  try {
    if (!await actions.workspaceAction(action, values, repository) || chat.current?.id !== sessionId) return
    if (revision !== workspaceRevision) {
      if (activeRemoval || action === 'select') emit('changed')
      return
    }
    if (activeRemoval || action === 'select' || action === 'branch-switch') picker.value = null
    if (action === 'remove' || action === 'branch-delete') {
      if (selected.value === (values.directory || values.name)) selected.value = null
      emit('removed', action, values)
    } else emit('changed')
  } catch { /* Central API toast. */ }
}
async function removeWorktree(path) {
  const canRemove = () => available.value && !actions.messageDisabled && worktrees.value.some(item => item.path === path && !item.main && !item.locked)
  if (!canRemove()) return
  const revision = workspaceRevision
  const sessions = worktrees.value.find(item => item.path === path)?.sessions || []
  const impact = sessions.length ? ` ${sessions.length} Session${sessions.length === 1 ? '' : 's'} wechseln zu Lokal: ${sessions.map(sessionTitle).join(', ')}.` : ''
  const message = `Worktree „${path}“ entfernen? Nicht committete Änderungen sowie zusätzliche und ignorierte Dateien wie .env werden unwiderruflich gelöscht. Commits, die durch keinen Branch gesichert sind, können danach verloren gehen. Vorhandene Branches und Sessions bleiben erhalten.${impact}`
  if (!await confirm(message, 'Worktree entfernen', { okLabel: 'Entfernen' })) return
  if (canRemove()) await run('remove', { directory: path, force: true }, revision)
}
async function selectBranch(name) {
  if (name === currentBranch.value) return
  const revision = workspaceRevision
  if (!currentBranch.value && !await confirm(`Zu Branch „${name}“ wechseln? Commits des losgelösten Stands, die durch keinen Branch gesichert sind, können danach verloren gehen. Sichere sie bei Bedarf zuerst mit „Branch erstellen“.`, 'Losgelösten Stand verlassen', { okLabel: 'Wechseln' })) return
  await run('branch-switch', { name }, revision)
}
function canDeleteBranch(name) {
  return available.value && !actions.messageDisabled && name !== props.targetBranch && name !== currentBranch.value
    && !worktrees.value.some(item => item.branch === name)
}
async function removeBranch(name) {
  const target = props.targetBranch
  const canRemove = () => canDeleteBranch(name) && props.targetBranch === target && props.repository?.localBranches?.includes(name)
  if (!canRemove()) return
  const revision = workspaceRevision
  if (await confirm(`Lokalen Branch „${name}“ löschen? Der Branch muss vollständig im Zielbranch enthalten sein.`, 'Branch löschen', { okLabel: 'Löschen' })
    && canRemove()) await run('branch-delete', { name, target_branch: target }, revision)
}
function promptBranch(rename) {
  const revision = workspaceRevision, branch = currentBranch.value
  branchPrompt = $q.dialog({
    title: rename ? 'Branch umbenennen' : 'Branch erstellen', transitionDuration: 0,
    message: rename ? 'Worktree-Name und Pfad bleiben gleich. Veröffentlichte Branches werden hier nicht umbenannt.' : 'Legt einen Branch vom aktuellen Stand an. Kein Branchwechsel oder Commit.',
    prompt: { model: rename ? branch : '', label: 'Branchname', maxlength: 300, outlined: true, dense: true, isValid: value => Boolean(value.trim()) },
    cancel: { label: 'Abbrechen', flat: true, noCaps: true }, ok: { label: 'Speichern', color: 'primary', noCaps: true }
  }).onOk(name => {
    if (branch === currentBranch.value) run(rename ? 'branch-rename' : 'branch-create', { name: name.trim() }, revision)
  }).onDismiss(() => { branchPrompt = null })
}
async function setTarget(target) {
  if (!targetOpen.value || busy.value) return
  const revision = workspaceRevision
  try {
    if (!await actions.updateTarget({ target_branch: target }) || revision !== workspaceRevision) return
    emit('changed')
    targetOpen.value = false
    $q.notify({ type: 'positive', message: 'Zielbranch gespeichert.' })
  } catch { /* Central API toast. */ }
}
</script>

<style scoped>
.git-workspace-panel {
  container-type: inline-size;
}

.git-workspace-status {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px 16px;
}

@container (min-width: 36rem) {
  .git-workspace-status {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }

}

.git-workspace-path {
  overflow-wrap: anywhere;
}

.git-workspace-row,
.git-workspace-sessions {
  min-width: 0;
}

.git-workspace-label,
.git-workspace-sessions,
.git-workspace-session {
  gap: 4px;
}

.git-workspace-sessions {
  flex: 1 1 min(100%, 8rem);
}

.git-workspace-session {
  display: flex;
  align-items: baseline;
  max-width: 100%;
  border: 0;
  padding: 0;
  background: none;
  font: inherit;
  cursor: pointer;
}

.git-workspace-session:hover > .ellipsis,
.git-workspace-session:focus-visible > .ellipsis {
  text-decoration: underline;
}
</style>
