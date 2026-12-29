<template>
  <div class="column fit no-wrap">
    <div class="q-px-md q-py-sm">
      <div class="row items-center justify-between q-gutter-x-sm text-caption">
        <div class="row items-center q-gutter-x-sm">
          <AppSelect v-if="options.length > 1" :model-value="comparison" :options="options" outlined emit-value map-options
            aria-label="Vergleichsbasis" @update:model-value="selectComparison" />
          <span v-else class="app-muted">{{ options[0]?.label }}</span>
          <span v-if="overview?.baseCommit" class="app-muted">{{ overview.baseCommit.slice(0, 7) }}</span>
        </div>
        <span v-if="overview?.files.length" role="status">{{ progressLabel }}</span>
      </div>
      <q-linear-progress v-if="overview?.files.length" class="q-mt-xs" :value="viewed.size / overview.files.length"
        size="4px" rounded :aria-label="progressLabel" />
    </div>
    <q-scroll-area class="col" :content-style="scrollContentStyle" :content-active-style="scrollContentStyle">
      <div ref="fileList" class="q-pa-md q-gutter-y-sm">
        <q-linear-progress v-if="loading" indeterminate size="4px" aria-label="Review wird geladen" />
        <div v-if="error" class="text-negative" role="alert">{{ apiErrorMessage(error) }}</div>
        <template v-else-if="overview">
          <div v-if="overview.truncated" class="app-muted text-caption">Dateiliste begrenzt. Der Fortschritt zählt nur die angezeigten Dateien.</div>
          <div v-if="!overview.files.length" class="app-muted">
            {{ !overview.repository ? 'Kein Git-Repository im Arbeitsbereich.' : comparison === 'head' ? 'Keine nicht committeten Änderungen.' : 'Keine Änderungen gegen den Zielbranch.' }}
            <q-btn v-if="overview.repository && comparison === 'head' && context.targetBranch" flat dense no-caps
              label="Gesamten Branch prüfen" @click="selectComparison('target')" />
          </div>
          <q-card v-for="(file, index) in overview.files" :key="file.path" flat bordered class="app-surface review-file">
            <header class="review-header row items-center no-wrap q-gutter-x-sm q-px-sm q-py-xs">
              <q-btn flat dense round :icon="isOpen(file.path) ? 'expand_more' : 'chevron_right'"
                :aria-label="`${file.path}: Diff ${isOpen(file.path) ? 'einklappen' : 'aufklappen'}`"
                :aria-expanded="isOpen(file.path)" @click="toggleOpen(file.path)" />
              <span class="col text-weight-medium review-path">{{ file.path }}</span>
              <q-checkbox dense label="Gesichtet" :aria-label="`${file.path}: Gesichtet`"
                :model-value="viewed.has(file.path)" :disable="!canMark(file)"
                @update:model-value="mark(file, index, $event)" />
            </header>
            <template v-if="isOpen(file.path)">
              <q-separator />
              <GitReviewDiff :preview="previews.get(file.path)" :epoch="previewEpoch" :context="context"
                :active="active && !readOnly" @load="active && !loading && loadDiff(file, controller?.signal)" />
            </template>
          </q-card>
        </template>
      </div>
    </q-scroll-area>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, reactive, ref, shallowRef, watch } from 'vue'
import { useDiffPreviews } from './diff-previews'
import { api } from 'src/boot/axios'
import { apiErrorMessage } from 'src/utils/api-errors'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import GitReviewDiff from './GitReviewDiff.vue'

const props = defineProps({
  context: { type: Object, required: true }, active: Boolean, readOnly: Boolean, refreshVersion: Number
})
const options = computed(() => [
  ...(props.context.headReview ? [{ value: 'head', label: 'Gegen HEAD', caption: 'Nicht committete Änderungen' }] : []),
  ...(props.context.targetBranch ? [{ value: 'target', label: `Gegen ${props.context.targetBranch}`, caption: 'Gesamter Branch und lokale Änderungen' }] : [])
])
const preferenceKey = `matoloop.git-review.comparison.${props.context.sessionId}`
const comparison = ref(defaultComparison())
const scrollContentStyle = { width: '100%' }
const fileList = ref(null)
const overview = shallowRef(null), error = shallowRef(null), loading = ref(false)
const viewed = ref(new Set()), open = reactive(new Map()), pending = reactive(new Set())
const { previews, loadDiff } = useDiffPreviews(requestDiff)
const previewEpoch = ref(0)
const progressLabel = computed(() => `${viewed.value.size} von ${overview.value?.files.length || 0} gesichtet · ${(overview.value?.files.length || 0) - viewed.value.size} offen`)
let controller, disposed = false

function defaultComparison() {
  let saved
  try { saved = localStorage.getItem(preferenceKey) } catch { /* Storage is optional. */ }
  return options.value.find(option => option.value === saved)?.value || options.value[0]?.value
}
function selectComparison(next) {
  if (next === comparison.value) return
  controller?.abort()
  overview.value = null
  viewed.value = new Set()
  open.clear()
  previews.clear()
  comparison.value = next
  try { localStorage.setItem(preferenceKey, next) } catch { /* Storage is optional. */ }
}
function comparisonParams() {
  const { targetBranch, remote } = props.context
  return comparison.value === 'target' ? { target_branch: targetBranch, ...(remote ? { remote } : {}) } : {}
}
function params(file) {
  return { session_id: props.context.sessionId, ...comparisonParams(), ...(file ? { file } : {}) }
}
function isOpen(path) { return open.get(path) ?? !viewed.value.has(path) }
function toggleOpen(path) { open.set(path, !isOpen(path)) }
function markKey(path) { return `${comparison.value}:${path}` }
function canMark(file) {
  return !props.readOnly && !loading.value && !pending.has(markKey(file.path)) && Boolean(file.revision)
    && (viewed.value.has(file.path) || previews.get(file.path)?.data?.file.revision === file.revision)
}

async function refresh() {
  controller?.abort()
  const current = new AbortController()
  controller = current
  loading.value = true
  error.value = null
  try {
    const { data } = await api.get('/workspace/git-review', { params: params(), signal: current.signal, suppressErrorToast: true })
    if (current.signal.aborted) return
    const nextViewed = new Set(data.viewed)
    const previous = new Map(overview.value?.files.map(file => [file.path, file.revision]))
    const unchanged = new Set(data.files.filter(file => file.revision && previous.get(file.path) === file.revision).map(file => file.path))
    for (const [path, preview] of previews) {
      if (!unchanged.has(path) || preview.data?.baseCommit !== data.baseCommit || preview.data?.repository !== data.repository) previews.delete(path)
    }
    for (const path of open.keys()) {
      if (!unchanged.has(path) || viewed.value.has(path) !== nextViewed.has(path)) open.delete(path)
    }
    previewEpoch.value += 1
    viewed.value = nextViewed
    overview.value = data
  } catch (failure) {
    if (!current.signal.aborted) { error.value = failure; overview.value = null }
  } finally {
    if (!current.signal.aborted) loading.value = false
  }
}

async function requestDiff(file, signal) {
  const snapshot = overview.value
  const { data } = await api.get('/workspace/git-review', { params: params(file.path), signal, suppressErrorToast: true })
  if (!signal.aborted && (data.baseCommit !== snapshot.baseCommit || data.repository !== snapshot.repository
    || (data.file.revision && data.file.revision !== file.revision))) void refresh()
  return { data }
}

async function mark(file, index, checked) {
  if (!canMark(file)) return
  const snapshot = overview.value
  const selected = comparison.value
  const key = markKey(file.path)
  pending.add(key)
  try {
    await api.patch('/workspace/git-review', {
      ...comparisonParams(),
      scope: snapshot.scope, file: file.path, revision: file.revision, viewed: checked
    }, { params: { session_id: props.context.sessionId } })
    if (disposed || selected !== comparison.value) return
    if (loading.value || overview.value !== snapshot) {
      if (props.active) await refresh()
      return
    }
    if (checked) viewed.value.add(file.path)
    else viewed.value.delete(file.path)
    open.set(file.path, !checked)
    if (checked && props.active) {
      await nextTick()
      fileList.value?.getElementsByClassName('review-file')[index + 1]?.scrollIntoView({ block: 'start' })
    }
  } catch { /* Central API toast. */ }
  finally { pending.delete(key) }
}

watch([() => props.active, () => props.refreshVersion, comparison], ([active]) => {
  if (active) void refresh()
  else controller?.abort()
}, { immediate: true })
onBeforeUnmount(() => { disposed = true; controller?.abort() })
</script>

<style scoped>
.review-file { overflow: clip; }
.review-header {
  position: sticky;
  top: 0;
  z-index: 1;
  background: inherit;
}
.review-path { min-width: 0; overflow-wrap: anywhere; }
</style>
