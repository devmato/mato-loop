<template>
  <section class="column full-height no-wrap" aria-label="Git">
    <div class="row items-center no-wrap q-pr-sm">
      <q-tabs v-model="changes.view" dense no-caps align="left" class="col" aria-label="Git-Ansicht">
        <q-tab name="repository" label="Repository" />
        <q-tab name="changes">
          <div class="row items-center no-wrap q-gutter-x-xs">
            <span>Änderungen</span>
            <template v-if="gitState?.repository && !gitState.error">
              <span v-if="additions > 0" class="text-positive">+{{ additions }}</span>
              <span v-if="deletions > 0" class="text-negative">−{{ deletions }}</span>
            </template>
          </div>
        </q-tab>
        <q-tab name="review" label="Review" />
        <q-tab name="commits" label="Commits" />
      </q-tabs>
      <q-btn flat dense no-caps icon="refresh" label="Aktualisieren" :loading="refreshing"
        :disable="saving || commands.managing || refreshingWorkspace || loading || gitState?.loading || (!online && !commands.workspaceUnavailable)"
        @click="refreshFromButton" />
    </div>
    <q-separator />
    <q-banner v-if="commands.workspaceUnavailable" dense rounded class="app-surface-tonal q-ma-md" role="status">Der bisherige Worktree wurde entfernt. Der aktuelle Arbeitsbereich ist noch nicht bekannt. Aktualisiere die Ansicht, um ihn vom Server zu laden.</q-banner>
    <q-banner v-else-if="!online && !waitingForSession" dense rounded class="app-surface-tonal q-ma-md" role="status">Der Computer ist nicht verbunden oder bietet keinen Git-Zugriff.</q-banner>
    <q-banner v-if="error" dense rounded class="app-surface-tonal q-ma-md" role="alert">{{ apiErrorMessage(error) }}</q-banner>
    <q-banner v-if="worktreeRecovery" dense rounded class="app-surface-tonal q-ma-md" role="status">
      {{ worktreeRecovery.commit ? 'Der bisherige Worktree fehlt. Du kannst versuchen, ihn aus dem gespeicherten Git-Stand neu anzulegen.' : 'Der bisherige Git-Stand konnte nicht ermittelt werden.' }}
      Einen Worktree vom aktuellen Zielbranch kannst du unter „Repository › Arbeitsbereich“ erstellen.
      <template v-if="worktreeRecovery.commit" #action><q-btn flat dense no-caps label="Worktree neu anlegen" :disable="busy || !online" @click="retryWorktreeRecovery" /></template>
    </q-banner>
    <q-tab-panels v-if="!commands.workspaceUnavailable" v-model="changes.view" keep-alive class="col bg-transparent">
      <q-tab-panel name="changes" class="q-pa-none">
        <q-scroll-area class="fit">
          <div class="q-pa-md q-gutter-y-md">
            <div v-if="gitState?.loading && !gitState.repository" class="q-pa-lg text-center" role="status"><q-spinner color="primary" size="32px" aria-label="Änderungen werden geladen" /></div>
            <AppStateMessage v-else-if="gitState?.error" icon="cloud_off" title="Änderungen konnten nicht geladen werden" :description="apiErrorMessage(gitState.error)">
              <template #actions><q-btn no-caps color="primary" label="Erneut versuchen" @click="refreshFromButton" /></template>
            </AppStateMessage>
            <template v-else-if="gitState?.repository">
              <q-input v-if="gitState.files.length" v-model="fileFilter" outlined dense clearable label="Dateien filtern" aria-label="Geänderte Dateien filtern" />
              <q-banner v-if="gitState.truncated" dense rounded class="app-surface-tonal">Die Dateiliste wurde begrenzt. Die Zähler beziehen sich auf die angezeigten Dateien.</q-banner>
              <FileChanges v-if="filteredFiles.length" :git-files="filteredFiles" :compact="false" :read-only="!online || saving" @open-diff="openGitFile" />
              <AppStateMessage v-else icon="check_circle_outline" :title="gitState.files.length ? 'Keine passenden Änderungen' : 'Keine Änderungen'" :description="gitState.files.length ? 'Passe den Dateifilter an.' : 'Es sind keine neuen, geänderten oder gelöschten Dateien vorhanden.'" />
            </template>
            <div v-else class="app-muted" role="status">{{ waitingForSession ? 'Arbeitsbereich der Session wird geladen …' : !chat.current ? 'Die Änderungsübersicht ist nach dem Sessionstart verfügbar.' : !changesAvailable ? 'Für die Änderungsübersicht ist ein verbundener Computer mit Git-Zugriff erforderlich.' : gitState?.loaded ? noRepositoryMessage : 'Änderungen werden geladen …' }}</div>
          </div>
        </q-scroll-area>
      </q-tab-panel>
      <q-tab-panel name="review" class="q-pa-none">
        <GitReview v-if="reviewContext" :key="reviewKey" :context="reviewContext"
          :active="visible && changes.view === 'review'" :refresh-version="reviewVersion"
          :read-only="activeRun || Boolean(chat.current?.readOnly || chat.current?.archived)" />
        <p v-else class="app-muted q-ma-md" role="status">{{ reviewUnavailable }}</p>
      </q-tab-panel>
      <q-tab-panel name="commits" class="q-pa-none">
        <GitCommits v-if="historyContext" :key="gitContextKey(historyContext)" :session-id="historyContext.sessionId"
          :active="visible && changes.view === 'commits'" :refresh-version="reviewVersion" />
        <p v-else class="app-muted q-ma-md" role="status">{{ historyUnavailable }}</p>
      </q-tab-panel>
      <q-tab-panel name="repository" class="q-pa-none">
        <q-scroll-area class="fit">
          <div class="q-pa-md q-gutter-y-md">
            <div v-if="!repository" class="app-muted" role="status">{{ waitingForSession ? 'Arbeitsbereich der Session wird geladen …' : loading ? 'Repository wird geprüft …' : 'Wähle einen Computer und Workspace mit installiertem Git.' }}</div>
            <div v-else-if="missingRepository" class="app-muted" role="status">{{ noRepositoryMessage }}</div>
            <section aria-labelledby="git-actions-title">
              <h2 id="git-actions-title" class="text-subtitle2 q-mt-none q-mb-sm">Aktionen</h2>
              <q-card flat bordered class="app-surface overflow-hidden">
                <GitActionList :disabled="saving || waitingForSession || (missingRepository && (!online || loading || Boolean(error)))" :missing-repository="missingRepository" :target-branch="targetBranch" :remote="configuredRemote" @refresh="refreshCommands" />
              </q-card>
            </section>
            <section v-if="project || repository?.repository" aria-labelledby="git-settings-title">
              <h2 id="git-settings-title" class="text-subtitle2 q-mt-none q-mb-sm">Einstellungen</h2>
              <GitWorkspacePanel :project="project" :repository="repository" :loading="loading" :target-branch="targetBranch"
                :remote="remote" :remote-disabled="busy || !online" @changed="refresh" @removed="refreshAfterRemoval" @edit-remote="openRemote"
                @inspect-worktrees="refreshRepository({ worktreeDetails: true })"
                @project-defaults="projectOpen = true" />
            </section>
          </div>
        </q-scroll-area>
      </q-tab-panel>
    </q-tab-panels>

    <q-dialog v-model="remoteOpen" :transition-duration="0" :maximized="$q.screen.lt.sm" :persistent="saving">
      <q-card class="integration-dialog app-surface column">
        <q-form class="col column no-wrap" @submit.prevent="saveRemote">
          <q-card-section><div class="text-h6">Remote einrichten</div></q-card-section>
          <q-card-section class="col scroll q-gutter-y-md">
            <AppSelect v-model="remoteName" outlined dense label="Name" :options="repository?.remotes || []" use-input new-value-mode="add-unique" :disable="saving" :rules="[requiredRule]" @update:model-value="selectRemote" />
            <q-input v-model.trim="remoteUrl" outlined dense label="Adresse" maxlength="4096" :disable="saving" hint="HTTPS-/SSH-Adresse ohne Zugangsdaten. Die Anmeldung wird auf dem Computer eingerichtet." persistent-hint />
            <div class="text-caption app-muted">Eine Adressänderung betrifft das gemeinsame Repository und alle seine Worktrees. Sie wird als Agentenauftrag ausgeführt. Ohne Adressänderung wählst du den vorhandenen Remote als Ziel.</div>
            <div v-if="!chat.current && context.workspaceMode === 'worktree'" class="text-caption app-muted">Die Einrichtung startet zunächst lokal. Danach kannst du hier in den Einstellungen einen Worktree auswählen.</div>
          </q-card-section>
          <q-card-actions align="right" class="q-pa-md">
            <q-btn flat no-caps label="Abbrechen" :disable="saving" v-close-popup />
            <q-btn unelevated no-caps color="primary" label="Speichern" type="submit" :loading="saving" :disable="!online || activeRun" />
          </q-card-actions>
        </q-form>
      </q-card>
    </q-dialog>
    <ProjectDialog v-if="project" v-model="projectOpen" :project="project" />
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { useQuasar } from 'quasar'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import ProjectDialog from 'src/features/projects/ProjectDialog.vue'
import AppStateMessage from 'src/shared/ui/AppStateMessage.vue'
import FileChanges from 'src/features/chat/components/FileChanges.vue'
import { useChatStore } from 'src/features/chat/store'
import { useControlCenterStore } from 'stores/control-center'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { useProjectStore } from 'stores/projects'
import { gitContext, gitContextKey, useGitChangesStore } from 'src/features/files/git-store'
import { apiErrorMessage } from 'src/utils/api-errors'
import { gitControlCenterAvailable } from 'src/app/control-center/manifest'
import { useRepositoryProbe } from './repository'
import { useGitActionStore } from './git-actions-store'
import { useCommandCatalog } from 'src/features/commands/catalog'
import GitActionList from './GitActionList.vue'
import GitReview from './GitReview.vue'
import GitCommits from './GitCommits.vue'
import GitWorkspacePanel from './GitWorkspacePanel.vue'

defineOptions({ name: 'GitApp' })
const $q = useQuasar()
const chat = useChatStore(), controlCenter = useControlCenterStore(), agents = useExecutionAgentStore()
const projects = useProjectStore(), commands = useGitActionStore(), changes = useGitChangesStore()
const waitingForSession = computed(() => Boolean(chat.selectedSessionId && chat.current?.id !== chat.selectedSessionId))
const context = computed(() => waitingForSession.value ? null : chat.activeContext)
const noRepositoryMessage = computed(() => {
  const agent = agents.byId(context.value?.preferredExecutionAgentId)
  return `Kein Git-Repository in ${context.value?.currentDirectory} auf ${agent?.displayName || agent?.alias || 'dem ausgewählten Computer'}.`
})
const project = computed(() => projects.items.find(item => item.id === (chat.current?.projectId || chat.sessionsProjectId)))
const visible = computed(() => controlCenter.open && controlCenter.activeContentId === 'git')
const online = computed(() => gitControlCenterAvailable(context.value, agents))
const worktreeRecovery = computed(() => chat.current?.codingWorkspace?.worktreeRecovery)
const changesAvailable = computed(() => online.value && !commands.workspaceUnavailable && Boolean(chat.current?.id)
  && agents.byId(context.value?.preferredExecutionAgentId)?.operations?.includes('git.changes'))
const overviewContext = computed(() => changesAvailable.value ? gitContext(chat.current) : null)
const gitState = computed(() => gitContextKey(changes.overview) === gitContextKey(overviewContext.value) ? changes.overview : null)
const additions = computed(() => gitState.value?.files.some(file => file.additions == null) ? '–' : (gitState.value?.files || []).reduce((sum, file) => sum + file.additions, 0))
const deletions = computed(() => gitState.value?.files.some(file => file.deletions == null) ? '–' : (gitState.value?.files || []).reduce((sum, file) => sum + file.deletions, 0))
const fileFilter = ref('')
const filteredFiles = computed(() => (gitState.value?.files || []).filter(file => file.path.toLocaleLowerCase().includes((fileFilter.value || '').toLocaleLowerCase())))
const { refresh: refreshCommands } = useCommandCatalog(visible)
const saving = ref(false), remoteOpen = ref(false), projectOpen = ref(false)
const refreshing = ref(false), refreshingWorkspace = ref(false)
const remoteName = ref('origin'), remoteUrl = ref('')
const remoteScope = ref(null)
const scopeKey = computed(() => JSON.stringify([context.value?.preferredExecutionAgentId, context.value?.currentDirectory,
  chat.current?.projectId || chat.sessionsProjectId]))
const binding = computed(() => chat.current?.codingWorkspace || {})
const { repository, loading, error, refresh: refreshRepository } = useRepositoryProbe(
  () => context.value?.preferredExecutionAgentId,
  () => commands.workspaceUnavailable ? null : context.value?.currentDirectory, visible
)
const missingRepository = computed(() => Boolean(repository.value && !repository.value.repository))
const boundContext = computed(() => binding.value.executionAgentId === context.value?.preferredExecutionAgentId
  && (Boolean(repository.value?.commonDirectory && repository.value.commonDirectory === binding.value.commonDirectory)
    || [binding.value.repository, binding.value.path].includes(repository.value?.repository)))
const projectDefaults = computed(() => project.value?.defaultExecutionAgentId === context.value?.preferredExecutionAgentId
  && (project.value?.defaultCurrentDirectory === (repository.value?.repository || context.value?.currentDirectory)
    || repository.value?.worktrees?.some(item => item.path === project.value.defaultCurrentDirectory))
  ? project.value : null)
const configuredRemote = computed(() => (boundContext.value && binding.value.remote) || projectDefaults.value?.gitRemote)
const remote = computed(() => configuredRemote.value || repository.value?.defaultRemote || null)
const targetBranch = computed(() => (boundContext.value ? binding.value.targetBranch : null) || projectDefaults.value?.gitTargetBranch || repository.value?.defaultBranch)
const activeRun = computed(() => Boolean(chat.running || chat.runId || chat.current?.activeRun))
const reviewVersion = ref(0)
const historyContext = computed(() => online.value && !commands.workspaceUnavailable
  && agents.byId(context.value?.preferredExecutionAgentId)?.operations?.includes('git.history') ? gitContext(chat.current) : null)
const historyUnavailable = computed(() => waitingForSession.value ? 'Arbeitsbereich der Session wird geladen …'
  : !chat.current ? 'Commits sind nach dem Sessionstart verfügbar.'
    : !online.value ? 'Für die Commit-Historie ist ein verbundener Computer erforderlich.'
      : 'Für die Commit-Historie ist ein aktueller MatoLoop Agent und ein Arbeitsbereich erforderlich.')
const reviewContext = computed(() => {
  if (!overviewContext.value) return null
  const operations = agents.byId(overviewContext.value.executionAgentId)?.operations || []
  const headReview = operations.includes('git.review.head')
  const branch = operations.includes('git.review') ? targetBranch.value : null
  if (!headReview && !branch) return null
  return { ...overviewContext.value, headReview, targetBranch: branch, remote: remote.value || null, commentOwner: chat.draftOwnerUserId }
})
const reviewKey = computed(() => JSON.stringify(reviewContext.value))
const reviewUnavailable = computed(() => waitingForSession.value ? 'Arbeitsbereich der Session wird geladen …'
  : !chat.current ? 'Der Review ist nach dem Sessionstart verfügbar.'
    : !online.value ? 'Für den Review ist ein verbundener Computer erforderlich.'
      : !agents.byId(context.value?.preferredExecutionAgentId)?.operations?.some(op => op === 'git.review' || op === 'git.review.head')
        ? 'Der MatoLoop Agent auf diesem Computer unterstützt noch keinen Git-Review.'
        : loading.value ? 'Zielbranch wird ermittelt …' : 'Für den Review ist ein Zielbranch erforderlich.')
const busy = computed(() => saving.value || commands.busy)
const requiredRule = value => Boolean(String(value || '').trim()) || 'Pflichtfeld'
async function retryWorktreeRecovery() {
  try {
    if (await commands.workspaceAction('select', { create: true, restore: true })) await refresh()
  } catch { /* Central API toast. */ }
}

async function refreshFromButton() {
  if (refreshing.value || commands.managing) return
  refreshing.value = true
  try { await refresh() } finally { refreshing.value = false }
}

async function refresh() {
  if (commands.workspaceUnavailable) {
    if (refreshingWorkspace.value || commands.managing) return
    refreshingWorkspace.value = true
    try { await commands.refreshWorkspace() } finally { refreshingWorkspace.value = false }
    if (commands.workspaceUnavailable) return
  }
  changes.setOverviewContext(overviewContext.value)
  await Promise.all([refreshRepository({ worktreeDetails: changes.view === 'repository' }), refreshCommands(), changes.refresh(changes.overview)])
  reviewVersion.value += 1
}
function refreshAfterRemoval(action, { directory, name }) {
  const info = repository.value
  if (info && action === 'remove' && directory !== info.repository) {
    info.worktrees = info.worktrees?.filter(item => item.path !== directory)
  } else if (info && action === 'branch-delete' && name !== info.branch) {
    info.localBranches = info.localBranches?.filter(item => item !== name)
  }
  return refresh()
}
watch([visible, () => gitContextKey(overviewContext.value), () => chat.running], async ([shown, key, running], [wasShown, , wasRunning] = []) => {
  if (!shown) return
  const changed = key !== gitContextKey(changes.overview)
  changes.setOverviewContext(overviewContext.value)
  if (changed) fileFilter.value = ''
  const runEnded = wasShown && wasRunning && !running
  const lastUserMessage = runEnded ? chat.current?.messages?.findLast(message => message.role === 'user') : null
  const gitCommandEnded = lastUserMessage?.commandPrompt && /^\s*\/git-/iu.test(lastUserMessage.content || '')
  if (gitCommandEnded) {
    await refresh()
    return
  }
  if (runEnded) reviewVersion.value += 1
  if (!changesAvailable.value || (!runEnded && !changed && wasShown)) return
  const state = changes.overview
  await changes.refresh(state)
  if (state !== changes.overview || gitContextKey(state) !== gitContextKey(overviewContext.value) || !visible.value) return
  if ((state.loaded && !state.error && state.repository !== repository.value?.repository && repository.value)
    || (binding.value.path && ['file.pathNotFound', 'file.directoryNotFound'].includes(state.error?.response?.data?.error?.code))) {
    if (!loading.value) await refreshRepository()
  }
}, { immediate: true })
watch(() => chat.current?.id, (id, previous) => {
  if (previous && id !== previous) { remoteOpen.value = false; projectOpen.value = false; fileFilter.value = '' }
})
watch(scopeKey, () => { remoteOpen.value = false; projectOpen.value = false })

function selectRemote(name) { remoteUrl.value = repository.value?.remoteUrls?.[name] || '' }
function openRemote() {
  remoteScope.value = scopeKey.value
  remoteName.value = remote.value || repository.value?.defaultRemote || 'origin'
  selectRemote(remoteName.value)
  remoteOpen.value = true
}
async function saveRemote() {
  const name = remoteName.value?.trim(), url = remoteUrl.value.trim()
  if (!name || busy.value || !repository.value || remoteScope.value !== scopeKey.value) return
  const info = repository.value
  const scope = scopeKey.value
  saving.value = true
  try {
    const exists = info.remotes.includes(name)
    if (exists && (!url || url === info.remoteUrls?.[name])) {
      if (chat.current) {
        await commands.updateTarget({ remote: name })
      } else if (projectDefaults.value) {
        const item = projectDefaults.value
        await projects.update(item.id, item.name, item.instructions, { gitRemote: name })
      } else {
        if (context.value.workspaceMode === 'worktree') await chat.updateActive({ workspace_mode: 'local' })
        if (chat.current || scopeKey.value !== scope) return
        const session = await chat.createEmptySession(controlCenter)
        if (!session || chat.current?.id !== session.id || scopeKey.value !== scope) return
        await commands.updateTarget({ remote: name })
      }
      $q.notify({ type: 'positive', message: 'Git-Ziel gespeichert.' })
    } else {
      if (!url) return
      const sessionId = await commands.run('git-remote', [name, url])
      if (!sessionId) return
      $q.notify({ type: 'positive', message: 'Remote-Einrichtung gestartet.' })
    }
    remoteOpen.value = false
  } catch { /* Central API toast; keep the input for correction. */ }
  finally { saving.value = false }
}
async function openGitFile(path) {
  if (!gitState.value || !changesAvailable.value) return
  try { await changes.openFile(path, gitState.value) }
  catch { /* Central API toast. */ }
}
</script>
