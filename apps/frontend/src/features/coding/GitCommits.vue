<template>
  <div class="column fit no-wrap">
    <div v-if="selected" class="q-px-md q-py-sm">
      <q-btn flat dense no-caps icon="arrow_back" label="Zurück zu Commits" @click="closeCommit" />
      <div class="text-weight-medium commit-text q-mt-xs">{{ selected.subject || 'Ohne Betreff' }}</div>
      <div class="text-caption app-muted commit-text">{{ caption(selected) }}</div>
    </div>
    <div v-else class="q-px-md q-py-sm">
      <AppSelect v-model="branch" :options="branchOptions" emit-value map-options dense outlined label="Branch" />
    </div>
    <q-separator />
    <q-scroll-area class="col" :content-style="contentStyle" :content-active-style="contentStyle" ref="scroll">
      <div class="q-pa-md q-gutter-y-sm">
        <q-linear-progress v-if="loading" indeterminate size="4px" aria-label="Commits werden geladen" />
        <div v-if="error" role="alert" class="text-negative">{{ apiErrorMessage(error) }}</div>
        <template v-if="selected">
          <div v-if="details?.truncated" class="text-caption app-muted">Die Dateiliste wurde begrenzt.</div>
          <div v-if="details && !details.files.length" class="app-muted">Keine Dateiänderungen in diesem Commit.</div>
          <q-card v-for="file in details?.files || []" :key="file.path" flat bordered class="app-surface overflow-hidden">
            <header class="q-px-sm q-py-xs text-weight-medium commit-text">
              <span v-if="file.status === 'added'" class="text-positive" aria-label="Hinzugefügt">+ </span>
              <span v-else-if="file.status === 'deleted'" class="text-negative" aria-label="Gelöscht">− </span>{{ file.path }}
            </header>
            <q-separator />
            <GitReviewDiff :preview="previews.get(file.path)" @load="loadDiff(file, controller?.signal)" />
          </q-card>
        </template>
        <template v-else>
          <div v-if="!loading && !error && !commits.length" class="app-muted">
            {{ repository === null ? 'Kein Git-Repository im Arbeitsbereich.' : 'Keine Commits vorhanden.' }}
          </div>
          <q-list v-if="commits.length" separator bordered class="app-surface rounded-borders">
            <q-item v-for="commit in commits" :key="commit.id" clickable @click="openCommit(commit)">
              <q-item-section>
                <q-item-label class="commit-text">{{ commit.subject || 'Ohne Betreff' }}</q-item-label>
                <q-item-label caption class="commit-text">{{ caption(commit) }}</q-item-label>
              </q-item-section>
            </q-item>
          </q-list>
          <q-btn v-if="more" flat dense no-caps label="Mehr laden" :disable="loading" @click="loadHistory(true)" />
        </template>
      </div>
    </q-scroll-area>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useDiffPreviews } from './diff-previews'
import { api } from 'src/boot/axios'
import AppSelect from 'src/shared/ui/AppSelect.vue'
import { apiErrorMessage } from 'src/utils/api-errors'
import GitReviewDiff from './GitReviewDiff.vue'

const props = defineProps({ sessionId: { type: String, required: true }, active: Boolean, refreshVersion: Number })
const contentStyle = { width: '100%' }
const dateFormat = new Intl.DateTimeFormat('de-DE', { dateStyle: 'medium' })
const branch = ref('HEAD'), refs = ref([]), scroll = ref(null)
const commits = shallowRef([]), repository = ref(undefined), more = ref(false)
const selected = shallowRef(null), details = shallowRef(null)
const { previews, loadDiff } = useDiffPreviews((file, signal) => request({ commit: selected.value.id, file: file.path }, signal))
const loading = ref(false), error = shallowRef(null)
let controller, offset = 0, listPosition = 0

const branchOptions = computed(() => [
  { value: 'HEAD', label: 'HEAD' }, { value: 'all', label: 'Alle Branches' },
  ...refs.value.map(value => ({ value, label: value.replace(/^refs\/(heads|remotes)\//u, '') }))
])

function caption(commit) {
  const date = new Date(commit.date)
  return [commit.id.slice(0, 7), commit.author, Number.isNaN(date.getTime()) ? null : dateFormat.format(date)].filter(Boolean).join(' · ')
}

function request(params, signal) {
  return api.get('/workspace/git-history', { params: { session_id: props.sessionId, ...params }, signal, suppressErrorToast: true })
}

async function load(params, accept) {
  controller?.abort()
  const current = new AbortController()
  controller = current
  loading.value = true
  error.value = null
  try {
    const { data } = await request(params, current.signal)
    if (!current.signal.aborted) accept(data)
  } catch (failure) {
    if (!current.signal.aborted) error.value = failure
  } finally {
    if (!current.signal.aborted) loading.value = false
  }
}

function loadHistory(append = false) {
  if (!append) {
    commits.value = []; more.value = false; offset = 0; listPosition = 0
    scroll.value?.setScrollPosition('vertical', 0)
  }
  return load({ ref: branch.value, offset }, data => {
    repository.value = data.repository
    if (!append) refs.value = data.refs
    const known = new Set(commits.value.map(commit => commit.id))
    commits.value = [...commits.value, ...data.commits.filter(commit => !known.has(commit.id))]
    offset += data.commits.length
    more.value = data.more
  })
}

function openCommit(commit) {
  if (!selected.value) listPosition = scroll.value?.getScrollPosition().top || 0
  selected.value = commit
  details.value = null
  previews.clear()
  scroll.value?.setScrollPosition('vertical', 0)
  return load({ commit: commit.id }, data => { details.value = data })
}

async function closeCommit() {
  controller?.abort()
  selected.value = null
  details.value = null
  previews.clear()
  loading.value = false
  error.value = null
  await nextTick()
  scroll.value?.setScrollPosition('vertical', listPosition)
}

watch(branch, () => { if (props.active) void loadHistory() })
watch([() => props.active, () => props.refreshVersion], ([active]) => {
  if (active) void (selected.value ? openCommit(selected.value) : loadHistory())
  else controller?.abort()
}, { immediate: true })
onBeforeUnmount(() => controller?.abort())
</script>

<style scoped>
.commit-text { overflow-wrap: anywhere; }
</style>
