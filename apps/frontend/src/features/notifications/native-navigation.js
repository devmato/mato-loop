import { nextTick, watch } from 'vue'
import { isNavigationFailure, NavigationFailureType } from 'vue-router'

export async function openNativeNotification(router, path) {
  if (typeof path !== 'string' || !/^\/(?![/\\])/.test(path)) return 'cancelled'
  const target = router.resolve(path)
  const failure = await router.push(path)
  if (failure && !isNavigationFailure(failure, NavigationFailureType.duplicated)) return 'cancelled'
  const { session, approval, question } = target.query
  if (!session) return router.currentRoute.value.fullPath === target.fullPath ? 'opened' : 'cancelled'

  const matches = () => {
    const { name, query } = router.currentRoute.value
    return name === 'chat' && query.session === session && query.approval === approval
      && query.question === question && !query.subagent
  }
  if (!matches()) return 'retry'
  const { useChatStore } = await import('src/features/chat/store')
  const chat = useChatStore()
  if (!matches()) return 'cancelled'
  window.dispatchEvent(new Event('matoloop:reveal-chat'))
  await nextTick()
  // Keep the target through the chat's own load-error/retry UI. A later navigation wins.
  const done = () => !matches() || chat.liveTranscriptSessionId === session
  if (!done()) await new Promise(resolve => {
    const finish = () => { clearTimeout(timer); stop(); resolve() }
    const timer = setTimeout(finish, 30000)
    const stop = watch(done, finish, { flush: 'post' })
  })
  if (!matches()) return 'cancelled'
  return chat.liveTranscriptSessionId === session ? 'opened' : 'retry'
}
