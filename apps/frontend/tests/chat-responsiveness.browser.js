// Paste into the Chromium DevTools console on the isolated test app. See chat-responsiveness.md.
(() => {
  const budgets = { local: 50, warm: 100, cold: 300 }
  const minimumSamples = 20
  const scrollSelector = '#chat-scroll-area'
  const inputSelector = '.chat-composer__input textarea'
  const tabSelector = '.session-tabs [role="tab"]'
  const sendSelector = '.chat-composer button:is([aria-label="Nachricht senden"], [aria-label="Nachricht jetzt senden"], [aria-label="Nachricht vormerken"])'
  const viewSelector = '#control-center-panel .browser-app__view'
  const scenarios = ['baseline', 'chat-load', 'browser-visible', 'browser-hidden', 'agent-delayed', 'agent-reconnecting']
  const fixtureTitle = /^RP(?:0[1-9]|10)$/
  const canonicalId = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i
  const tabTitle = tab => tab?.querySelector('.app-closable-tab__label')?.textContent.trim()
  const checkpointKey = 'test:chat-responsiveness'
  const samples = []
  const failures = []
  const armed = new Set()
  const listeners = new AbortController()
  let scenario = 'baseline'
  let mode = null
  let pending = null
  let observingBrowser = false
  let frame

  function intersects(element, clip) {
    if (!element || element.closest('[inert]') || !element.checkVisibility({ visibilityProperty: true, opacityProperty: true })) return false
    const box = element.getBoundingClientRect()
    return box.width > 0 && box.height > 0
      && box.left < Math.min(clip.right, innerWidth) && box.right > Math.max(clip.left, 0)
      && box.top < Math.min(clip.bottom, innerHeight) && box.bottom > Math.max(clip.top, 0)
  }

  function visibleTranscript(marker) {
    const scroll = document.querySelector(`${scrollSelector} > .scroll`)
    if (!scroll) return null
    const clip = scroll.getBoundingClientRect()
    const contents = scroll.querySelectorAll('.chat-transcript [data-message-id] .chat-message__content')
    for (const content of contents) {
      const message = content.closest('[data-message-id]')
      if (content.textContent.includes(marker) && canonicalId.test(message.dataset.messageId) && intersects(content, clip)) {
        return message.dataset.messageId
      }
    }
    return null
  }

  function browserCanvases() {
    const view = document.querySelector(viewSelector)
    if (!view) return []
    const clip = view.getBoundingClientRect()
    return [...view.querySelectorAll('canvas')].filter(canvas => intersects(canvas, clip))
  }

  function browserState() {
    const canvases = browserCanvases()
    // A cached preview canvas has no sibling input element from BrowserView.
    const canvas = canvases.find(node => node.parentElement.querySelector('.browser-view-input'))
    return { visibleCanvases: canvases.length, viewerCanvas: Boolean(canvas?.width && canvas.height), canvas }
  }

  function record(event, label, check) {
    const start = event.timeStamp
    const at = performance.timeOrigin + start
    const category = mode
    if (pending) {
      failures.push({ mode: category, label, at, reason: 'New input arrived before the previous result rendered' })
      return
    }
    const browserCheck = scenario.startsWith('browser-')
    const browserAtInput = browserCheck ? browserState() : null
    if (browserAtInput && (scenario === 'browser-visible' ? !browserAtInput.viewerCanvas : browserAtInput.visibleCanvases !== 0)) {
      failures.push({ mode: category, label, at, reason: `Input did not start with the expected ${scenario} condition` })
      return
    }
    performance.mark(`ml-chat:${label}:input`, { startTime: start })
    pending = label
    function observe() {
      if (document.visibilityState !== 'visible' || performance.now() - start > 10000) {
        failures.push({ mode: category, label, at, reason: 'Expected visible result missing within 10 s in the foreground' })
        pending = null
        return
      }
      const result = check()
      if (result) {
        const end = performance.now()
        samples.push({ mode: category, label, at, ms: end - start, result })
        performance.measure(`ml-chat:${label}`, { start, end })
        pending = null
      } else frame = requestAnimationFrame(observe)
    }
    frame = requestAnimationFrame(observe)
  }

  document.addEventListener('keydown', event => {
    if (!event.isTrusted || mode !== 'local' || event.repeat || event.key !== 'x'
      || event.altKey || event.ctrlKey || event.metaKey || event.isComposing
      || !event.target.matches?.(inputSelector) || event.target.value !== ''
      || document.querySelector(`${sendSelector}:enabled`)) return
    record(event, 'draft-send-ready', () => {
      const input = document.querySelector(inputSelector)
      return input?.value === 'x'
        && intersects(document.querySelector(`${sendSelector}:enabled`), { left: 0, top: 0, right: innerWidth, bottom: innerHeight })
        ? 'draft visible and send enabled' : null
    })
  }, { capture: true, signal: listeners.signal })

  document.addEventListener('click', event => {
    if (!event.isTrusted || !['warm', 'cold'].includes(mode)) return
    const tab = event.target.closest?.(tabSelector)
    const title = tabTitle(tab)
    if (!fixtureTitle.test(title) || tab.getAttribute('aria-selected') === 'true') return
    record(event, title, () => {
      const selected = document.querySelector(`${tabSelector}[aria-selected="true"]`)
      return tabTitle(selected) === title ? visibleTranscript(`${title}-`) : null
    })
  }, { capture: true, signal: listeners.signal })

  window.chatResponsiveness?.dispose()
  window.chatResponsiveness = {
    scenario(name) {
      if (mode || pending || armed.size || observingBrowser) throw new Error('Select the scenario before arming a fresh probe.')
      if (!scenarios.includes(name)) throw new Error(`Unknown scenario: ${name}`)
      scenario = name
    },
    arm(next) {
      if (pending) throw new Error(`Still waiting for ${pending}`)
      if (observingBrowser) throw new Error('Finish checking Browser frames before timing chat.')
      if (next !== null && !Object.hasOwn(budgets, next)) throw new Error('Mode must be local, warm, cold, or null.')
      const fixtures = new Set([...document.querySelectorAll(tabSelector)].map(tabTitle).filter(title => fixtureTitle.test(title)))
      if (next && (document.visibilityState !== 'visible' || fixtures.size !== 10)) {
        throw new Error('Use the foreground app with all ten fixture tabs visible.')
      }
      if (next) armed.add(next)
      mode = next
    },
    ready: () => pending === null,
    async sampleBrowser() {
      if (mode || pending || observingBrowser) throw new Error('Pause chat timing before sampling Browser frames.')
      observingBrowser = true
      try {
        const pixel = new OffscreenCanvas(1, 1).getContext('2d', { willReadFrequently: true })
        const samples = []
        for (let index = 0; index < 12; index++) {
          if (listeners.signal.aborted || document.hidden) throw new Error('Keep the app foreground while checking frames.')
          const { visibleCanvases, viewerCanvas, canvas } = browserState()
          let color = null
          if (viewerCanvas) {
            // The fixture fills the lower-right quadrant with a saturated color.
            pixel.clearRect(0, 0, 1, 1)
            pixel.drawImage(canvas, Math.floor(canvas.width * 0.75), Math.floor(canvas.height * 0.75), 1, 1, 0, 0, 1, 1)
            const [r, g, b, a] = pixel.getImageData(0, 0, 1, 1).data
            if (a === 255) {
              if (r > 140 && r > g + 75 && r > b + 75) color = 'red'
              if (g > 140 && g > r + 75 && g > b + 75) color = 'green'
              if (b > 140 && b > r + 75 && b > g + 75) color = 'blue'
            }
          }
          samples.push({ at: Date.now(), visibleCanvases, viewerCanvas, color })
          if (index < 11) await new Promise(resolve => setTimeout(resolve, 125))
        }
        const live = samples.every(row => row.viewerCanvas) && new Set(samples.map(row => row.color).filter(Boolean)).size >= 2
        const hidden = samples.every(row => row.visibleCanvases === 0)
        return { live, hidden, samples }
      } finally {
        observingBrowser = false
      }
    },
    checkpoint() {
      if (pending) throw new Error(`Still waiting for ${pending}`)
      sessionStorage.setItem(checkpointKey, JSON.stringify({ scenario, samples, failures, armed: [...armed] }))
    },
    restore() {
      if (pending || armed.size) throw new Error('Restore only immediately after installing a fresh probe.')
      const saved = JSON.parse(sessionStorage.getItem(checkpointKey) || 'null')
      if (!saved) throw new Error('No checkpoint is saved in this browser tab.')
      scenario = saved.scenario || 'baseline'
      samples.push(...saved.samples)
      failures.push(...saved.failures)
      saved.armed.forEach(group => armed.add(group))
      sessionStorage.removeItem(checkpointKey)
    },
    report({ enforce = false } = {}) {
      if (pending) throw new Error(`Still waiting for ${pending}`)
      const summary = Object.entries(budgets).map(([group, budgetMs]) => {
        const sorted = samples.filter(sample => sample.mode === group).map(sample => sample.ms).sort((a, b) => a - b)
        const p95 = sorted[Math.ceil(sorted.length * 0.95) - 1]
        const misses = failures.filter(sample => sample.mode === group).length
        return { mode: group, count: sorted.length, misses, p95Ms: p95 === undefined ? null : Number(p95.toFixed(1)),
          budgetMs, met: sorted.length >= minimumSamples && p95 <= budgetMs && !misses }
      })
      console.table(summary)
      const report = { scenario, summary, samples: [...samples], failures: [...failures],
        viewport: [innerWidth, innerHeight, devicePixelRatio], userAgent: navigator.userAgent }
      if (enforce && (!armed.size || summary.some(row => armed.has(row.mode) && !row.met))) {
        throw new Error('Armed responsiveness modes missed a budget, failed to render, or have too few samples.')
      }
      return report
    },
    dispose() {
      cancelAnimationFrame(frame)
      listeners.abort()
      delete window.chatResponsiveness
    }
  }
})()
