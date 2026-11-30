import { defineStore } from 'pinia'
import { api } from 'src/boot/axios'
import { useChatStore } from 'src/features/chat/store'
import { useControlCenterStore } from 'stores/control-center'
import { useProjectStore } from 'stores/projects'
import { randomUuid } from 'src/utils/random-id'
import { withRemovalNotice } from 'src/utils/notifications'
import { Notify } from 'quasar'
import { useWorkspaceStore } from 'stores/workspace'

const inWorktree = (path, directory) => Boolean(directory && (path === directory || path?.startsWith(`${directory}/`)))

const gitNotices = {
  'branch-create': { pending: 'Branch wird erstellt …', success: 'Branch erstellt.' },
  'branch-rename': { pending: 'Branch wird umbenannt …', success: 'Branch umbenannt.' },
  'branch-switch': { pending: 'Branch wird gewechselt …', success: 'Branch gewechselt.' },
  'branch-delete': { pending: 'Branch wird gelöscht …', success: 'Branch gelöscht.' },
  remove: { pending: 'Worktree wird entfernt …', success: 'Worktree entfernt.' }
}

export function gitFinishEntry(entry) {
  return {
    id: randomUuid(), ownerUserId: entry.ownerUserId, sessionId: entry.sessionId, projectId: entry.projectId,
    content: '/git-finish', attachments: [], activeFile: null, options: entry.options, controlCenter: entry.controlCenter,
    agentProfileId: entry.agentProfileId || entry.options?.agentProfileId || null,
    ...(entry.expectedWorktreePath ? { expectedWorktreePath: entry.expectedWorktreePath } : {}),
    afterRunId: entry.id, sourceType: 'followup', paused: false,
    queuedAt: new Date(Date.parse(entry.queuedAt) + 1).toISOString()
  }
}

export const useGitActionStore = defineStore('git-actions', {
  state: () => ({ managing: false, pendingRemoval: null, removedWorkspaces: {} }),
  getters: {
    workspaceUnavailable() {
      const session = useChatStore().current
      const removed = session && this.removedWorkspaces[session.id]
      return Boolean(removed && session.preferredExecutionAgentId === removed.agentId
        && (!session.currentDirectory || inWorktree(session.currentDirectory, removed.directory)))
    },
    busy() {
      const chat = useChatStore()
      return Boolean(this.messageDisabled || chat.running || chat.runId || chat.current?.activeRun)
    },
    messageDisabled() {
      const chat = useChatStore()
      return Boolean(this.managing || this.workspaceUnavailable || chat.loading || chat.outboxSaving || chat.historyActionPending
        || chat.sessionSettingsPending || !chat.outboxLoaded
        || chat.current?.readOnly || chat.current?.archived || chat.current?.archivedAt)
    }
  },
  actions: {
    async refreshWorkspace(sessionId = useChatStore().current?.id) {
      const chat = useChatStore()
      await chat.refreshSession(sessionId, { suppressErrorToast: true }).catch(() => {})
      if (chat.current?.id === sessionId && !this.workspaceUnavailable) delete this.removedWorkspaces[sessionId]
    },
    async workspaceAction(action, values = {}, repository = null) {
      const chat = useChatStore(), session = chat.current
      if (!session || this.messageDisabled || (!['branch-create', 'branch-delete', 'remove'].includes(action) && this.busy)) return false
      const workspace = useWorkspaceStore()
      if ((action === 'select' && workspace.hasDirtyEditors)
        || (['branch-switch', 'remove'].includes(action) && workspace.hasDirtyFiles(
          session.preferredExecutionAgentId, action === 'remove' ? values.directory : repository || session.currentDirectory
        ))) {
        Notify.create({ type: 'warning', message: 'Bitte zuerst die ungespeicherten Editoränderungen speichern oder verwerfen.' })
        return false
      }
      this.managing = true
      try {
        if (action === 'select') {
          const select = () => api.put(`/coding/sessions/${session.id}/workspace`, {
            ...values, ...(values.create && !values.restore ? { worktree_id: randomUuid() } : {})
          })
          const notice = values.restore && values.create
            ? { pending: 'Worktree wird wiederhergestellt …', success: 'Worktree wiederhergestellt.' }
            : values.create
              ? { pending: 'Worktree wird erstellt …', success: 'Worktree erstellt.' }
              : { pending: 'Arbeitsbereich wird gewechselt …', success: 'Arbeitsbereich gewechselt.' }
          const { data } = await withRemovalNotice(select, notice)
          chat.updateCachedSession(session.id, item => ({ ...item, ...data }))
          if (chat.current?.id === session.id) {
            Object.assign(chat.current, data)
            useControlCenterStore().syncSession(chat.current)
          }
          if (data.codingWorkspace?.warningCode) await chat.refreshSession(session.id)
        } else {
          const mutate = () => api.post(`/coding/sessions/${session.id}/git`, { action, directory: session.currentDirectory, ...values })
          if (action === 'remove' || action === 'branch-delete') {
            this.pendingRemoval = {
              action, sessionId: session.id, agentId: session.preferredExecutionAgentId,
              currentDirectory: session.currentDirectory, repository, target: values.directory || values.name
            }
            const losesWorkspace = action === 'remove' && inWorktree(session.currentDirectory, values.directory)
            await withRemovalNotice(mutate, gitNotices[action])
            if (losesWorkspace) {
              this.removedWorkspaces[session.id] = { agentId: this.pendingRemoval.agentId, directory: values.directory }
            }
            // A failed refresh does not undo a committed Git removal.
            await this.refreshWorkspace(session.id)
          } else {
            if (Object.hasOwn(gitNotices, action)) await withRemovalNotice(mutate, gitNotices[action])
            else await mutate()
            await chat.refreshSession(session.id)
          }
        }
        return true
      } finally {
        this.pendingRemoval = null
        this.managing = false
      }
    },
    async setTarget(targetBranch) {
      const chat = useChatStore()
      if (!chat.current || this.busy) return
      chat.sessionSettingsPending += 1
      try {
        await this.updateTarget({ target_branch: targetBranch })
      } finally { chat.sessionSettingsPending -= 1 }
    },
    async run(name, argumentsList = []) {
      const chat = useChatStore()
      if (this.messageDisabled) return null
      if (!chat.current) {
        const context = chat.activeContext, projectId = chat.sessionsProjectId
        if (['git-init', 'git-remote'].includes(name) && context.workspaceMode === 'worktree') {
          await chat.updateActive({ workspace_mode: 'local' })
          if (chat.current || chat.activeContext !== context || chat.sessionsProjectId !== projectId) return null
        }
        const session = await chat.createEmptySession(useControlCenterStore())
        if (!session || chat.current?.id !== session.id) return null
        await chat.waitForDraftDefaults(projectId)
        if (chat.current?.id !== session.id) return null
      }
      if (this.messageDisabled) return null
      const sessionId = chat.current?.id
      const result = await chat.send(`/${name}${argumentsList.map(value => ` ${JSON.stringify(value)}`).join('')}`, {
        preserveDraft: true, activeFile: null
      })
      return sessionId || result?.sessionId || null
    },
    async updateTarget(values) {
      const chat = useChatStore()
      if (!chat.current) return null
      const id = chat.current.id
      const { data } = await api.put(`/coding/sessions/${id}/target`, values)
      if (chat.current?.id === id) chat.current.codingWorkspace = data.codingWorkspace
      chat.updateCachedSession(id, session => ({ ...session, codingWorkspace: data.codingWorkspace }))
      if (data.projectId && values.remote !== undefined) {
        const projects = useProjectStore()
        projects.revision += 1
        projects.items = projects.items.map(project => project.id === data.projectId ? { ...project, gitRemote: values.remote } : project)
      }
      return id
    }
  }
})
