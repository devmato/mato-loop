import { toValue, watch } from 'vue'
import { useChatStore } from 'src/features/chat/store'
import { useCommandStore } from './store'

export function useCommandCatalog(enabled = true) {
  const chat = useChatStore()
  const commands = useCommandStore()
  const sessionId = () => chat.current?.id || null
  watch([() => toValue(enabled), sessionId], ([shown, id]) => {
    if (shown) void commands.load(id)
  }, { immediate: true })
  return { commands, refresh: () => commands.load(sessionId(), true) }
}
