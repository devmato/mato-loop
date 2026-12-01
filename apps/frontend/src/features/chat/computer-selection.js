import { computed, onScopeDispose, ref, watch } from 'vue'
import { agentDisplayName } from 'src/features/computers/display'
import { useChatStore } from 'src/features/chat/store'
import { errorDescriptor } from 'src/utils/api-errors'
import { notifyError } from 'src/utils/notifications'

const quiet = { suppressErrorToast: true }

export function useComputerSelection(props) {
  const chat = useChatStore()
  const pending = ref(false)
  const choice = ref(null)
  let version = 0
  function clear() {
    version += 1
    choice.value = null
  }
  watch([() => props.session?.id, () => props.session?.preferredExecutionAgentId,
    () => props.session?.currentDirectory, () => props.session?.workspaceMode], clear, { flush: 'sync' })
  onScopeDispose(clear)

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

  return { pending, picker, select }
}
