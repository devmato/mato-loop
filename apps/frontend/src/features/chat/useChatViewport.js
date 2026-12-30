import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { positionedSessionCandidate, reportOpen } from 'src/utils/performance-diagnostics'
import { mergeMessages } from './model'
import { watchSessionProgress } from './session-load'
import {
  chatBottomDistance,
  chatReadingAnchor,
  chatReadingOffset,
  chatScrollKey,
  chatScrollTouch,
  chatScrollWheel,
  chatShouldFollowBottom,
  scrollChatToBottom
} from './scroll'

const SCROLL_HISTORY_PAGE_SIZE = 8
const HISTORY_PROGRESS_DELAY = 250
const STORED_MESSAGE_ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

export function useChatViewport({
  chat, tabs, routeSessionId, routeMessageId, active, historyPaused,
  scrollArea, scrollContent, transcript, olderHistoryLoader, displayMessages, historyWindow, setWorkHistoryExpanded
}) {
  const followingBottom = ref(true)
  const transcriptPreparing = ref(Boolean(chat.current))
  const positionLoadFailed = ref(false)
  const showScrollToBottom = computed(() => positionLoadFailed.value || !transcriptPreparing.value && !followingBottom.value)
  const showHistoryProgress = ref(false)
  const highlightedMessageId = ref(null)
  const scrollTarget = shallowRef(null)
  const historyOffset = ref(0)
  const historyRequest = shallowRef(null)
  const revealMessageId = ref(null)
  let target, observer, operation, scheduledFrame, userScrollTimer, highlightTimer
  let diagnosticsFrame
  let disposed = false
  let readingAnchor = null
  // null: idle, 0: scrollbar drag, +/-1: directed input.
  let gesture = null
  let touchStartY = null
  let lastScrollTop = 0
  const failedHistoryCursors = ref({})
  const historyCursor = computed(() => historyWindow.value ? historyWindow.value.nextCursor : chat.current?.nextMessageCursor)
  const olderHistoryFailed = computed(() => Boolean(historyCursor.value)
    && historyCursor.value === failedHistoryCursors.value.nextCursor)
  const newerHistoryFailed = computed(() => Boolean(historyWindow.value?.newerCursor)
    && historyWindow.value.newerCursor === failedHistoryCursors.value.newerCursor)
  // Reopening a cached tab can fail to bridge history before Quasar starts paging.
  watch(() => chat.olderMessagesLoadFailed, failed => {
    if (failed && !historyWindow.value) failedHistoryCursors.value.nextCursor = historyCursor.value
  })
  const pagingPaused = computed(() => !active.value || historyPaused.value || chat.transcriptUnverified
    || chat.loading || transcriptPreparing.value || Boolean(revealMessageId.value) || positionLoadFailed.value
    || !chat.current?.id || chat.current.id !== routeSessionId.value)
  // Keep an older load enabled through done(), including its final page.
  const olderHistoryDisabled = computed(() => historyRequest.value?.newer ?? (
    pagingPaused.value || !historyOffset.value || !historyCursor.value || chat.olderMessagesLoading || olderHistoryFailed.value
  ))
  let historyProgressTimer
  let positionSessionId = chat.current?.id || null

  function savePosition() {
    if (tabs?.items.some(tab => tab.key === positionSessionId) && !transcriptPreparing.value) {
      const anchor = !followingBottom.value && (operation ? readingAnchor : captureAnchor() || readingAnchor)
      if (anchor) tabs.readingPositions[positionSessionId] = anchor
      else delete tabs.readingPositions[positionSessionId]
    }
  }
  watch(routeSessionId, savePosition, { flush: 'sync' })

  // A live collection tracks inserted rows without rebuilding a list on each layout.
  const rows = computed(() => transcript.value?.getElementsByClassName('chat-message') || [])
  const captureAnchor = () => chatReadingAnchor(target, rows.value)
  function findAnchor(anchor) {
    if (!anchor) return null
    for (const row of rows.value) {
      if (row.dataset.renderId === anchor.id || row.dataset.messageId === anchor.messageId) return row
    }
  }
  const matchesView = request => !disposed && active.value
    && transcript.value === request.view && chat.current?.id === request.sessionId
    && routeSessionId.value === request.routeId
  const isCurrent = request => operation === request && matchesView(request)

  // The request guard hands off to the viewport only after data is available.
  // A hidden tab cannot complete a requestAnimationFrame layout.
  const foreground = ref(!document.hidden)
  function visibilityChanged() { foreground.value = !document.hidden }
  const positioning = computed(() => active.value && foreground.value && !positionLoadFailed.value
    && !chat.loading && !chat.sessionVerifying && !chat.sessionHistoryBridging && !chat.loadError
    && chat.current?.id === routeSessionId.value && (transcriptPreparing.value || Boolean(revealMessageId.value)))
  watch([positioning, routeSessionId, routeMessageId, () => revealMessageId.value && historyCursor.value],
    ([pending, id, message], _, onCleanup) => {
      if (!pending || !id || !tabs) return
      const finish = watchSessionProgress(id, 'position', () => {
        cancelLayout()
        positionLoadFailed.value = true
      })
      onCleanup(() => {
        const cancelled = disposed || id !== routeSessionId.value || message !== routeMessageId.value || !active.value
        finish(cancelled ? 'cancelled' : positionLoadFailed.value || chat.loadError ? 'failed' : 'recovered')
      })
    }, { immediate: true, flush: 'post' })

  function cancelLayout() {
    clearTimeout(highlightTimer)
    highlightedMessageId.value = null
    if (scheduledFrame != null) window.cancelAnimationFrame(scheduledFrame)
    scheduledFrame = null
    operation?.controller?.abort()
    operation = null
  }

  async function rendered(request) {
    await nextTick()
    if (!isCurrent(request)) return false
    await new Promise(resolve => window.requestAnimationFrame(resolve))
    await nextTick()
    return isCurrent(request)
  }

  function scheduleTranscriptLayout() {
    if (disposed || !active.value || scheduledFrame != null) return
    scheduledFrame = window.requestAnimationFrame(layoutTranscript)
  }

  async function loadUntil(findIndex, request) {
    request.controller ??= new AbortController()
    while (isCurrent(request) && chat.current?.nextMessageCursor && findIndex() < 0) {
      const cursor = chat.current.nextMessageCursor
      await chat.loadOlderMessages(request.sessionId, undefined, request.controller.signal)
      if (chat.current?.nextMessageCursor === cursor) break
    }
  }

  async function jumpToMessageWindow(id, request) {
    // Local transcript rows (e.g. context summaries) have no stored message ID.
    if (!chat.fetchMessageWindow || !STORED_MESSAGE_ID.test(id)) return 'fallback'
    request.controller = new AbortController()
    const result = await chat.fetchMessageWindow(request.sessionId, id, request.controller.signal)
    if (!isCurrent(request) || !result) return 'missing'
    if (!result.items?.length) return 'fallback'
    transcriptPreparing.value = true
    historyWindow.value = chat.joinHistoryWindow(result) ? null : result
    failedHistoryCursors.value = {}
    return result
  }

  function retryPositionLoad() {
    positionLoadFailed.value = false
    scheduleTranscriptLayout()
  }

  function alignPosition(element, anchor) {
    if (followingBottom.value) scrollChatToBottom(target)
    else {
      const offset = chatReadingOffset(target, element, anchor, transcriptPreparing.value)
      if (offset != null && Math.abs(offset - target.scrollTop) > 0.5) target.scrollTop = offset
    }
    lastScrollTop = target?.scrollTop || 0
  }

  async function resolveMessageLink(messageId, request) {
    const matches = message => message.id === messageId || message.workHistory?.entries?.some(entry => (
      entry.message?.id === messageId || entry.batchId === messageId || entry.result?.id === messageId
    ))
    const find = () => displayMessages.value.findIndex(matches)
    if (find() >= 0) return find
    if (chat.loading || chat.transcriptUnverified) return null
    if (!historyCursor.value && !chat.current?.messages?.some(message => message.id === messageId)) return find
    const result = await jumpToMessageWindow(messageId, request)
    if (!isCurrent(request)) return null
    if (result === 'fallback') await loadUntil(find, request)
    else if (result !== 'missing' && find() < 0) {
      // A folded row may only be visible as its section's reply.
      const ids = new Set(result.items.map(message => message.id))
      const section = () => displayMessages.value.findLastIndex(message => message.role === 'assistant' && ids.has(message.id))
      if (section() >= 0) return section
      historyWindow.value = null
    }
    return find
  }

  function reportVisiblePosition(request, searchedMessage, element) {
    if (!tabs) return
    const deepLink = Boolean(routeMessageId.value)
    const action = positionedSessionCandidate(request.routeId, deepLink)
    if (!action || deepLink && !searchedMessage) return
    if (diagnosticsFrame != null) window.cancelAnimationFrame(diagnosticsFrame)
    // Vue removes the invisible/inert state before the next browser frame.
    // A visible positioned frame is a rendering opportunity, not a paint timestamp.
    diagnosticsFrame = window.requestAnimationFrame(() => {
      diagnosticsFrame = null
      if (!matchesView(request) || transcriptPreparing.value || positionLoadFailed.value
        || positionedSessionCandidate(routeSessionId.value, Boolean(routeMessageId.value)) !== action) return
      const row = element || request.view
      if (!target?.contains(row) || row.closest('[inert]') || window.getComputedStyle(row).visibility !== 'visible') return
      const viewport = target.getBoundingClientRect()
      const rect = row.getBoundingClientRect()
      const left = Math.max(0, viewport.left, rect.left)
      const top = Math.max(0, viewport.top, rect.top)
      const right = Math.min(window.innerWidth, viewport.right, rect.right)
      const bottom = Math.min(window.innerHeight, viewport.bottom, rect.bottom)
      if (left >= right || top >= bottom) return
      if (row.contains(document.elementFromPoint((left + right) / 2, (top + bottom) / 2))) reportOpen(action)
    })
  }

  function layoutTranscript() {
    if (scheduledFrame != null) window.cancelAnimationFrame(scheduledFrame)
    scheduledFrame = null
    const view = transcript.value
    const sessionId = chat.current?.id
    const routeId = routeSessionId.value
    if (disposed || !active.value || !view || routeId && sessionId !== routeId || positionLoadFailed.value) return
    if (operation) {
      operation.pending = true
      return
    }
    if (!transcriptPreparing.value && !revealMessageId.value) {
      // Quasar owns prepends. Do not align over its correction or an active gesture.
      if (followingBottom.value) return alignPosition()
      if (gesture != null) return
      const element = findAnchor(readingAnchor)
      if (!element) readingAnchor = captureAnchor()
      return alignPosition(element, readingAnchor)
    }
    if (revealMessageId.value && (historyRequest.value || chat.olderMessagesLoading)) return
    operation = { view, sessionId, routeId }
    void positionTranscript(operation, revealMessageId.value)
  }

  // Only navigation needs a cancellable positioning operation.
  async function positionTranscript(request, messageId) {
    let findTarget, searchedMessage
    try {
      if (messageId) {
        findTarget = await resolveMessageLink(messageId, request)
        if (!isCurrent(request) || !findTarget) return
        searchedMessage = displayMessages.value[findTarget()]
        if (searchedMessage) {
          setFollowMode(false, null)
          highlightedMessageId.value = searchedMessage.id
          if (searchedMessage.id !== messageId && searchedMessage.workHistory) {
            setWorkHistoryExpanded(searchedMessage.workHistory.id || searchedMessage.id, true)
          }
        }
      }
      // Only a cached tail can be positioned immediately. Wait for deferred
      // layout on cold openings, deep links and reading anchors.
      if (messageId || !followingBottom.value || !chat.sessionVerifying) {
        if (!await rendered(request)) return
      } else {
        await nextTick()
        if (!isCurrent(request)) return
      }

      const element = findAnchor(searchedMessage
        ? { id: searchedMessage.renderId || searchedMessage.id, messageId: searchedMessage.id }
        : readingAnchor)
      // Never fetch an older page solely to restore a tab.
      if (!element && !followingBottom.value && transcriptPreparing.value) setFollowMode(true)
      const anchor = searchedMessage && element && target ? {
        offsetTop: Math.max(0, (target.clientHeight - element.getBoundingClientRect().height) / 2)
      } : readingAnchor
      alignPosition(element, anchor)
      transcriptPreparing.value = false
      if (searchedMessage) {
        // Focus only after Vue has removed inert.
        await nextTick()
        if (!isCurrent(request)) return
        element?.focus?.({ preventScroll: true })
        clearTimeout(highlightTimer)
        highlightTimer = window.setTimeout(() => { highlightedMessageId.value = null }, 2500)
      }
      if (revealMessageId.value === messageId) revealMessageId.value = null
      if (!followingBottom.value) readingAnchor = captureAnchor() || readingAnchor
      reportVisiblePosition(request, searchedMessage, element)
    } catch {
      if (isCurrent(request)) positionLoadFailed.value = true
    } finally {
      if (isCurrent(request)) {
        operation = null
        if (request.pending) scheduleTranscriptLayout()
      }
    }
  }

  function maybeLoadNewerHistory() {
    if (historyWindow.value?.newerCursor && !newerHistoryFailed.value && target?.clientHeight > 0
      && chatBottomDistance(target) <= target.clientHeight) void loadNewerHistory()
  }

  function resetHistoryProgress() {
    clearTimeout(historyProgressTimer)
    showHistoryProgress.value = false
  }

  function resetHistoryPaging() {
    historyRequest.value?.loader?.stop()
    historyRequest.value?.controller?.abort()
    historyRequest.value = null
    failedHistoryCursors.value = {}
    resetHistoryProgress()
  }

  // Quasar measures the entire scroll height at @load. If the live tail grew
  // during the fetch, renew that measurement just before Vue inserts the page.
  watch(historyCursor, () => {
    const request = historyRequest.value
    if (!request?.loader || request.loader !== olderHistoryLoader.value || request.height === target.scrollHeight) return
    request.loader.stop()
    request.done = null
    request.loader.resume()
    if (!request.done) request.loader.trigger()
  }, { flush: 'pre' })

  function loadOlderHistory(_index, done) {
    if (historyRequest.value?.loader) historyRequest.value.done = done
    else void loadHistory(false, done)
  }
  const loadNewerHistory = () => loadHistory(true)

  async function retryOlderHistory() {
    const loader = olderHistoryLoader.value
    delete failedHistoryCursors.value.nextCursor
    await nextTick()
    if (loader === olderHistoryLoader.value && !historyRequest.value) loader?.trigger()
  }

  async function loadHistory(newer, done) {
    const currentWindow = historyWindow.value
    const cursorKey = newer ? 'newerCursor' : 'nextCursor'
    const cursor = newer ? currentWindow?.newerCursor : historyCursor.value
    const sessionId = chat.current?.id
    const pending = historyRequest.value
    if (newer && pending?.loader) pending.loadNewerNext = true
    if (pending || !cursor || disposed || pagingPaused.value || chat.olderMessagesLoading) return done?.()
    const request = {
      newer, done, loader: newer ? null : olderHistoryLoader.value, height: target?.scrollHeight,
      controller: currentWindow ? new AbortController() : null
    }
    historyRequest.value = request
    delete failedHistoryCursors.value[cursorKey]
    if (!newer) {
      clearTimeout(historyProgressTimer)
      if (!showHistoryProgress.value) {
        historyProgressTimer = window.setTimeout(() => { showHistoryProgress.value = true }, HISTORY_PROGRESS_DELAY)
      }
    }
    try {
      const pageSize = newer || !followingBottom.value ? SCROLL_HISTORY_PAGE_SIZE : undefined
      if (!currentWindow) {
        await chat.loadOlderMessages(sessionId, pageSize)
        if (historyRequest.value === request && !pagingPaused.value && historyCursor.value === cursor) {
          failedHistoryCursors.value.nextCursor = cursor
        }
        return
      }
      const page = await chat.fetchMessagePage(sessionId, cursor, pageSize, request.controller.signal, newer)
      if (historyRequest.value !== request || historyWindow.value !== currentWindow || chat.current?.id !== sessionId) return
      if (page.nextCursor === cursor || newer && page.nextCursor && !page.items?.some(message => message.id === page.nextCursor)) {
        failedHistoryCursors.value[cursorKey] = cursor
        return
      }
      const [base, preferred] = newer ? [currentWindow, page] : [page, currentWindow]
      const merged = {
        ...currentWindow,
        items: mergeMessages(base.items, preferred.items),
        contextSummaries: mergeMessages(base.contextSummaries, preferred.contextSummaries),
        [cursorKey]: page.nextCursor || null
      }
      historyWindow.value = newer && chat.joinHistoryWindow(merged) ? null : merged
    } catch {
      if (historyRequest.value === request) failedHistoryCursors.value[cursorKey] = cursor
    } finally {
      await finishHistory(request)
    }
  }

  async function finishHistory(request) {
    await nextTick()
    if (historyRequest.value !== request) return
    if (request.loader) {
      if (olderHistoryFailed.value || !showHistoryProgress.value) resetHistoryProgress()
      else historyProgressTimer = window.setTimeout(resetHistoryProgress, HISTORY_PROGRESS_DELAY)
      if (!olderHistoryFailed.value && active.value && request.loader === olderHistoryLoader.value) {
        request.done()
        await nextTick()
        if (historyRequest.value !== request) return
        lastScrollTop = target.scrollTop
        if (!followingBottom.value) readingAnchor = captureAnchor()
      } else request.loader.stop()
    }
    historyRequest.value = null
    if (request.loadNewerNext) void loadNewerHistory()
    else if (request.newer || followingBottom.value) scheduleTranscriptLayout()
  }

  function beginActivityResize() {
    if (!chat.current || followingBottom.value) return
    cancelNavigation()
    readingAnchor = captureAnchor() || readingAnchor
  }

  function setFollowMode(follow, anchor = null) {
    followingBottom.value = follow
    readingAnchor = follow ? null : anchor
    if (follow && tabs && positionSessionId) delete tabs.readingPositions[positionSessionId]
  }

  // Only user input changes the mode, never a measurement or a layout write.
  function applyMovement(direction) {
    if (direction < 0 && historyRequest.value) historyRequest.value.loadNewerNext = false
    const follow = !historyWindow.value && chatShouldFollowBottom(followingBottom.value, direction, chatBottomDistance(target))
    if (follow === followingBottom.value) return
    setFollowMode(follow, follow ? null : captureAnchor())
    if (follow) scheduleTranscriptLayout()
  }

  function handleScroll() {
    if (!historyOffset.value) historyOffset.value = target.clientHeight
    const movement = Math.sign(target.scrollTop - lastScrollTop)
    lastScrollTop = target.scrollTop
    if (!active.value || gesture == null || operation || !movement) return
    if (!gesture || movement === gesture) applyMovement(movement)
    if (movement > 0) maybeLoadNewerHistory()
    if (touchStartY == null && gesture) scheduleUserScrollEnd()
  }

  function beginUserScroll(direction) {
    if (gesture == null || operation || revealMessageId.value) cancelNavigation()
    gesture = direction
    clearTimeout(userScrollTimer)
  }

  function scheduleUserScrollEnd() {
    clearTimeout(userScrollTimer)
    userScrollTimer = window.setTimeout(() => {
      gesture = null
      // Momentum scrolling can continue after touchend; capture only when it settles.
      if (!transcriptPreparing.value && !followingBottom.value) readingAnchor = captureAnchor() || readingAnchor
    }, 180)
  }

  function scrollGesture(direction, event) {
    if (!direction || !active.value || transcriptPreparing.value || !target) return
    if (direction > 0 && followingBottom.value && !revealMessageId.value) return
    // Let nested scroll areas (e.g. terminal output) consume their own input.
    for (let node = event.target; node && node !== target && target.contains(node); node = node.parentElement) {
      if (node.scrollHeight > node.clientHeight && /auto|scroll/.test(getComputedStyle(node).overflowY)
        && (direction < 0 ? node.scrollTop > 0 : chatBottomDistance(node) > 1)) return
    }
    if (direction < 0 && target.scrollTop <= 0 && !historyCursor.value) return
    beginUserScroll(direction)
    applyMovement(direction)
    // At the end of a history window a gesture may not emit a scroll event.
    if (direction > 0) maybeLoadNewerHistory()
    if (touchStartY == null) scheduleUserScrollEnd()
  }

  function handleTouchStart(event) {
    if (transcriptPreparing.value) return
    touchStartY = event.touches?.[0]?.clientY ?? null
  }
  function handleTouchMove(event) {
    const direction = chatScrollTouch(event, touchStartY)
    if (!direction) return
    touchStartY = event.touches[0].clientY
    scrollGesture(direction, event)
  }
  function handleTouchEnd() {
    touchStartY = null
    if (gesture != null) scheduleUserScrollEnd()
  }
  function handleScrollAreaMouseDown(event) {
    if (transcriptPreparing.value || event.button !== 0 || !target || target.contains(event.target)) return
    beginUserScroll(0)
    window.removeEventListener('mouseup', scheduleUserScrollEnd)
    window.addEventListener('mouseup', scheduleUserScrollEnd, { once: true })
  }

  function stopUserScroll() {
    gesture = null
    touchStartY = null
    clearTimeout(userScrollTimer)
    window.removeEventListener('mouseup', scheduleUserScrollEnd)
  }

  function cancelNavigation() {
    cancelLayout()
    revealMessageId.value = null
    positionLoadFailed.value = false
  }

  function enableFollowMode() {
    cancelNavigation()
    stopUserScroll()
    setFollowMode(true)
    if (historyWindow.value) {
      resetHistoryPaging()
      transcriptPreparing.value = true
      historyWindow.value = null
    }
    scheduleTranscriptLayout()
  }

  watch(() => tabs?.followLatestRequest, request => {
    if (request && request.sessionId === routeSessionId.value && request.sessionId === chat.current?.id) {
      enableFollowMode()
    }
  })

  watch([() => chat.current?.id, routeSessionId, routeMessageId], ([sessionId], previous = []) => {
    cancelLayout()
    positionLoadFailed.value = false
    revealMessageId.value = routeMessageId.value
    resetHistoryPaging()
    const switched = sessionId !== previous[0] || routeSessionId.value !== previous[1]
    if (switched || historyWindow.value) {
      historyWindow.value = null
      if (switched) {
        positionSessionId = sessionId || null
        stopUserScroll()
      }
      const anchor = switched ? tabs?.readingPositions[sessionId] : null
      setFollowMode(!anchor, anchor)
      transcriptPreparing.value = Boolean(sessionId)
    }
    scheduleTranscriptLayout()
  }, { immediate: true, flush: 'sync' })

  watch([displayMessages, () => chat.current], ([, session], [, oldSession]) => {
    const reconciled = !historyWindow.value && session && session !== oldSession && session.id === oldSession?.id && !chat.loading
    if (reconciled && transcriptPreparing.value) cancelLayout()
    // Sample the old DOM before a warm preview is replaced, not on prepends.
    if (active.value && transcriptPreparing.value && followingBottom.value && !revealMessageId.value && !chat.loading) {
      nextTick(layoutTranscript)
    } else if (reconciled && active.value && !transcriptPreparing.value && !revealMessageId.value) {
      if (!followingBottom.value) readingAnchor = captureAnchor() || readingAnchor
      nextTick(layoutTranscript)
    } else {
      scheduleTranscriptLayout()
    }
  }, { flush: 'pre' })
  watch(() => chat.loading, loading => {
    if (loading) cancelLayout()
    else scheduleTranscriptLayout()
  }, { flush: 'sync' })
  watch(() => chat.olderMessagesLoading, loading => {
    if (!loading && revealMessageId.value) scheduleTranscriptLayout()
  })
  watch(active, shown => {
    if (shown) {
      scheduleTranscriptLayout()
    } else {
      // Preserve the last visible row before pausing the viewport.
      if (historyRequest.value) historyRequest.value.loadNewerNext = false
      if (!followingBottom.value && !transcriptPreparing.value && !operation) {
        readingAnchor = captureAnchor() || readingAnchor
      }
      cancelLayout()
      stopUserScroll()
    }
  }, { flush: 'sync' })
  watch(transcript, () => {
    cancelLayout()
    scheduleTranscriptLayout()
  }, { flush: 'post' })

  const listeners = {
    scroll: handleScroll, touchstart: handleTouchStart, touchmove: handleTouchMove,
    touchend: handleTouchEnd, touchcancel: handleTouchEnd, wheel: event => scrollGesture(chatScrollWheel(event), event)
  }
  onMounted(() => {
    document.addEventListener('visibilitychange', visibilityChanged)
    target = scrollArea.value?.getScrollTarget?.() || null
    scrollTarget.value = target
    if (target?.clientHeight > 0) historyOffset.value = target.clientHeight
    lastScrollTop = target?.scrollTop || 0
    for (const [event, listener] of Object.entries(listeners)) target?.addEventListener(event, listener, { passive: true })
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(() => {
        historyOffset.value = target?.clientHeight || 0
        scheduleTranscriptLayout()
        olderHistoryLoader.value?.poll()
      })
      if (scrollContent.value) observer.observe(scrollContent.value)
      if (target) observer.observe(target)
    }
    scheduleTranscriptLayout()
  })
  onBeforeUnmount(() => {
    document.removeEventListener('visibilitychange', visibilityChanged)
    savePosition()
    disposed = true
    if (diagnosticsFrame != null) window.cancelAnimationFrame(diagnosticsFrame)
    cancelLayout()
    resetHistoryPaging()
    stopUserScroll()
    observer?.disconnect()
    for (const [event, listener] of Object.entries(listeners)) target?.removeEventListener(event, listener)
  })

  return {
    followingBottom, transcriptPreparing, highlightedMessageId, positionLoadFailed, retryPositionLoad,
    scheduleTranscriptLayout, loadOlderHistory, retryOlderHistory, loadNewerHistory,
    scrollTarget, historyOffset, olderHistoryDisabled, olderHistoryFailed, newerHistoryFailed,
    showHistoryProgress, showScrollToBottom, enableFollowMode,
    beginActivityResize,
    handleScrollKey: event => scrollGesture(chatScrollKey(event), event), handleScrollAreaMouseDown,
    scrollToTop: () => { if (target) target.scrollTop = 0 }
  }
}
