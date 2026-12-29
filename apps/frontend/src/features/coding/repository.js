import { computed, ref, toValue, watch, onScopeDispose } from 'vue'
import { api } from 'src/boot/axios'
import { useExecutionAgentStore } from 'stores/execution-agents'
import { agentAvailable, canWake } from 'src/features/computers/display'

export function useRepositoryProbe(agentId, directory, enabled = true, targetBranch = null) {
  const agents = useExecutionAgentStore()
  const repository = ref(null)
  const loading = ref(false)
  const error = ref(null)
  let version = 0
  let timer
  const key = computed(() => JSON.stringify([agentId, directory, targetBranch].map(toValue)))
  const available = computed(() => {
    if (!toValue(enabled) || !toValue(directory)) return false
    const agent = agents.byId(toValue(agentId))
    return Boolean(agentAvailable(agent) && agent.operations?.includes('git.repository'))
  })

  async function refresh({ worktreeDetails = false, wake = false } = {}) {
    // The availability watcher probes after startup. Its own refresh never wakes.
    if (wake && toValue(enabled) && canWake(agents.byId(toValue(agentId)))) return agents.wake(toValue(agentId))
    clearTimeout(timer)
    const request = ++version
    error.value = null
    loading.value = false
    if (!available.value) return
    const context = key.value
    const isCurrent = () => request === version && available.value && key.value === context
    loading.value = true
    try {
      const { data } = await api.post('/coding/repository', {
        execution_agent_id: toValue(agentId), current_directory: toValue(directory), target_branch: toValue(targetBranch) || null,
        ...(worktreeDetails ? { worktree_details: true } : {})
      }, { suppressErrorToast: true })
      if (!isCurrent()) return
      repository.value = data
    } catch (cause) {
      if (isCurrent()) error.value = cause
    } finally {
      if (request === version) loading.value = false
    }
  }

  watch([key, available, () => toValue(enabled)], ([context, ready], [previousKey, wasReady, wasEnabled] = []) => {
    ++version
    if (context !== previousKey) repository.value = null
    error.value = null
    clearTimeout(timer)
    loading.value = ready && (!repository.value || (wasEnabled && !wasReady))
    if (loading.value) timer = setTimeout(refresh, 300)
  }, { immediate: true })
  onScopeDispose(() => { ++version; clearTimeout(timer) })
  return { repository, loading, error, refresh }
}
