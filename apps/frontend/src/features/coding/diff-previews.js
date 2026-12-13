import { shallowReactive } from 'vue'

export function useDiffPreviews(request) {
  const previews = shallowReactive(new Map())
  async function loadDiff(file, signal) {
    if (!signal || signal.aborted || previews.get(file.path)?.loading) return
    previews.set(file.path, { loading: true })
    try {
      const { data } = await request(file, signal)
      if (!signal.aborted) previews.set(file.path, { data })
    } catch {
      if (!signal.aborted) previews.set(file.path, { error: true })
    }
  }
  return { previews, loadDiff }
}
