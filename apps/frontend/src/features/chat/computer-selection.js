import { computed, onScopeDispose, ref, watch } from 'vue'
import { agentDisplayName, canWake } from 'src/features/computers/display'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { useChatStore } from 'src/features/chat/store'
import { errorDescriptor } from 'src/utils/api-errors'
import { notifyError } from 'src/utils/notifications'

const quiet = { suppressErrorToast: true }

export function useComputerSelection(props, emit) {
  const chat = useChatStore()
  const agents = useExecutionAgentStore()
  const waking = ref(null)
  const pending = ref(false)
  const choice = ref(null)
  let version = 0
  function clear() {
    version += 1
    choice.value = null
    if (waking.value) chat.sessionSettingsPending = Math.max(0, chat.sessionSettingsPending - 1)
    waking.value = null
  }
  // Replacing draft options or temporarily draining the outbox does not cancel a click.
  watch([() => chat.draftOwnerUserId, () => chat.activeQueueKey, () => chat.selectedSessionId,
    () => props.session?.id, () => props.session?.preferredExecutionAgentId,
    () => props.session?.currentDirectory, () => props.session?.workspaceMode], clear, { flush: 'sync' })
  onScopeDispose(clear)

  async function selectComputer(id) {
    if (props.disabled || pending.value || !props.session) return
    clear()
    let agent = agents.byId(id)
    if (canWake(agent)) {
      const request = version
      waking.value = id
      chat.sessionSettingsPending++
      agent = await agents.wake(id)
      if (request !== version) return
      clear()
    }
    if (id && (!agent || agent.updateRequired)) return
    if (props.session.id) return select(agent)
    emit('update', { preferred_execution_agent_id: id, current_directory: agent?.homeDirectory || null })
  }

  const picker = computed(() => {
    if (!choice.value) return null
    const { computer, worktree } = choice.value
    const home = computer.homeFilesystemPolicy === 'deny' ? null : computer.homeDirectory
    const name = agentDisplayName(computer)
    const windows = computer.platform === 'win32'
    return {
      modelValue: true,
      executionAgentId: computer.id,
      initialPath: home || (windows ? null : '/'),
      windows,
      homePath: home,
      switchPending: pending.value,
      allowBrowse: computer.operations?.includes('filesystem.list') === true,
      switchMessage: worktree
        ? `Wähle den Arbeitsordner auf ${name}. Der bisherige Worktree und lokale Änderungen bleiben auf dem alten Computer.`
        : `Der bisherige Ordner ist auf ${name} nicht verfügbar. Wähle einen anderen Arbeitsordner.`,
      'onUpdate:modelValue': clear,
      onSelect: path => select(computer, path)
    }
  })

  async function select(computer, path) {
    if (props.disabled || pending.value || !props.session?.id || chat.current?.id !== props.session.id) return
    const id = computer?.id ?? null
    const session = props.session
    if (id === (session.preferredExecutionAgentId ?? null)) return
    const requestVersion = ++version
    if (path === undefined) choice.value = null
    if (computer && !computer.connected) {
      notifyError({ code: 'executionAgent.unavailable' })
      return
    }
    const patch = { preferred_execution_agent_id: id }
    if (path !== undefined || !id) patch.current_directory = path ?? null
    pending.value = true
    try {
      await chat.updateCurrent(patch, quiet)
      if (requestVersion === version) clear()
    } catch (error) {
      if (requestVersion !== version) return
      const { code, field } = errorDescriptor(error) || {}
      if (id && path === undefined && field === 'currentDirectory'
        && ['session.invalidWorkingDirectory', 'session.chooseComputerDirectory', 'permission.denied'].includes(code)) {
        choice.value = { computer, worktree: code === 'session.chooseComputerDirectory' }
      } else {
        notifyError(error)
      }
    } finally {
      pending.value = false
    }
  }

  return { pending, picker, selectComputer, waking }
}
