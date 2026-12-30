// @vitest-environment jsdom
import { createApp, h, nextTick, shallowReactive } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import FileChanges from '../src/features/chat/components/FileChanges.vue'
import { buildChatTranscript } from '../src/features/chat/transcript'
import { gitContext, useGitChangesStore } from '../src/features/files/git-store'
import { useControlCenterStore } from '../src/app/control-center/store'

const { api } = vi.hoisted(() => ({ api: { get: vi.fn() } }))
vi.mock('src/boot/axios', () => ({ api }))
const context = { sessionId: 'session', executionAgentId: 'agent', currentDirectory: '/repo' }
let app
beforeEach(() => { setActivePinia(createPinia()); api.get.mockReset() })
afterEach(() => app?.unmount())

it('opens the Git changes view from the overall diff entry point', async () => {
  const git = useGitChangesStore()
  git.view = 'settings'
  const open = vi.spyOn(useControlCenterStore(), 'openApp').mockResolvedValue({})
  await git.openChanges()
  expect([open.mock.calls, git.view]).toEqual([[['git']], 'changes'])
})

it('keeps the fallback and shows deleted or uncounted Git files', async () => {
  const root = document.createElement('div')
  const onOpenFile = vi.fn(), onOpenDiff = vi.fn()
  const resizeRows = []
  const actions = [{ root: 'workspace', executionAgentId: 'agent', path: '/repo/code.py', filename: 'code.py', kind: 'file', operation: 'edit' }]
  const props = shallowReactive({ actions, gitFiles: null })
  app = createApp({ render: () => h(FileChanges, {
    ...props, onOpenFile, onOpenDiff,
    onResizeStart: () => resizeRows.push(root.querySelectorAll('button').length),
    onResized: () => resizeRows.push(root.querySelectorAll('button').length)
  }) })
  app.use(createPinia())
  for (const name of ['QList', 'QItemSection', 'QItemLabel', 'QIcon', 'QBtn']) {
    app.component(name, { render() { return h('div', this.$attrs, this.$slots.default?.()) } })
  }
  app.component('QTooltip', { render() { return h('div', { role: 'tooltip' }, this.$slots.default?.()) } })
  app.component('QItem', { render() { return h('button', this.$attrs, this.$slots.default?.()) } })
  app.mount(root)
  expect(root.querySelector('button').querySelector('[title], [role="tooltip"]')).toBeNull()
  root.querySelector('button').click()
  expect(onOpenFile).toHaveBeenCalledWith(expect.objectContaining({ path: '/repo/code.py' }))
  expect(root.textContent).not.toContain('Aktueller Git-Stand')
  const gitChanges = { executionAgentId: 'agent', repository: '/repo', files: [{ path: 'script.py', status: 'modified' }] }
  props.actions = buildChatTranscript([{ id: 'answer', role: 'assistant', content: 'Fertig', gitChanges }]).messages[0].fileChanges
  props.git = { ...gitChanges, files: [{ path: 'old.py', additions: 20, deletions: 1 }, { path: 'script.py', additions: 3, deletions: 2 }] }
  await nextTick()
  root.querySelector('button').click()
  expect([root.textContent, onOpenDiff.mock.lastCall]).toEqual([expect.stringMatching(/Dateiänderungen: 1\+3−2.*script\.py/u), ['script.py']])
  props.git = null
  props.gitFiles = [{ path: 'removed.py', status: 'deleted', additions: 0, deletions: 7 }]
  await nextTick()
  root.querySelector('button').click()
  expect(onOpenDiff).toHaveBeenCalledWith('removed.py')
  expect(root.textContent).toContain('−7')
  props.gitFiles = [{ path: 'large.py', status: 'added', additions: null, deletions: null }]
  await nextTick()
  expect([...root.querySelectorAll('.app-muted .text-positive, .app-muted .text-negative')].map((item) => item.textContent)).toEqual(['+–', '−–'])

  props.gitFiles = null
  props.actions = Array.from({ length: 11 }, (_, index) => ({ ...actions[0], path: `/repo/file-${index}.py` }))
  await nextTick()
  const visibleCounts = [root.querySelectorAll('button').length]
  root.querySelector('[aria-expanded]').click()
  await nextTick()
  visibleCounts.push(root.querySelectorAll('button').length)
  root.querySelector('[aria-expanded]').click()
  await nextTick()
  visibleCounts.push(root.querySelectorAll('button').length)
  props.compact = false
  await nextTick()
  visibleCounts.push(root.querySelectorAll('button').length)
  expect(visibleCounts).toEqual([10, 11, 10, 11])
  expect(resizeRows).toEqual([10, 11, 11, 10])
})

it('uses the captured repository directory when a diff file parent has been deleted', () => {
  const session = { id: context.sessionId, preferredExecutionAgentId: context.executionAgentId, currentDirectory: '/workspace' }
  const target = { scope: 'filesystem', executionAgentId: context.executionAgentId, path: '/repo/removed/file.py', currentDirectory: '/repo' }
  expect(gitContext(session, target, null, true)).toEqual(context)
})

it('keeps a source context stable after discovering its repository', () => {
  const session = { id: context.sessionId, preferredExecutionAgentId: context.executionAgentId, currentDirectory: '/workspace' }
  const target = { scope: 'filesystem', executionAgentId: context.executionAgentId, path: '/repo/src/file.py', currentDirectory: '/workspace' }
  const initial = gitContext(session, target)
  expect(gitContext(session, target, { ...initial, repository: '/repo' })).toEqual(initial)
})

it('discards an old context response and clears stale counts on failure', async () => {
  const git = useGitChangesStore()
  git.setContext(context)
  let finish
  api.get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
  const old = git.refresh()
  git.setContext({ ...context, currentDirectory: '/worktree' })
  finish({ data: { repository: '/repo', files: [{ path: 'old.py' }], truncated: false } })
  await old
  expect(git.current).toMatchObject({ repository: null, files: [] })
  api.get.mockResolvedValueOnce({ data: { repository: '/worktree', files: [{ path: 'one.py' }], truncated: false } })
  await git.refresh()
  api.get.mockRejectedValueOnce(new Error('offline'))
  await git.refresh()
  expect(git.current).toMatchObject({ files: [], error: expect.any(Error) })
})

it('keeps the newest refresh when an older list request is still pending', async () => {
  const git = useGitChangesStore()
  git.setContext(context)
  let finish
  api.get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
  api.get.mockResolvedValueOnce({ data: { repository: '/repo', files: [{ path: 'saved.py' }], truncated: false } })
  const pending = git.refresh()
  const latest = git.refresh()
  finish({ data: { repository: '/repo', files: [], truncated: false } })
  await Promise.all([pending, latest])
  expect(git.current.files).toEqual([{ path: 'saved.py' }])
})

it('ignores a late preview after another file has been requested', async () => {
  const git = useGitChangesStore()
  git.setContext(context)
  let finish
  api.get.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
  const old = git.loadDiff('old.py')
  api.get.mockResolvedValueOnce({ data: { file: { path: 'new.py' } } })
  await git.loadDiff('new.py')
  finish({ data: { file: { path: 'old.py' } } })
  await old
  expect(git.current.preview.file.path).toBe('new.py')
})
