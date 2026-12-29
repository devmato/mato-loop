<template>
  <div class="fit">
    <q-resize-observer :debounce="0" @resize="width = $event.width" />
    <q-splitter class="fit" :model-value="main.split ? main.splitRatio : left ? 100 : 0"
      :disable="!main.split" :horizontal="stacked" :limits="limits"
      :separator-class="main.split ? '' : 'hidden'" :before-class="left ? 'overflow-hidden' : 'hidden'"
      :after-class="right ? 'overflow-hidden' : 'hidden'" @update:model-value="setRatio">
      <template v-for="(pane, side) in panes" :key="side" #[side]>
        <FileExplorerPanel v-if="main.split || main.activePane === side" :ref="el => panels[side] = el"
          :pane="pane" :shared="shared" :split="main.split" :active="main.activePane === side"
          :aria-label="main.split ? labels[side] : 'Dateien'" @activate="main.activePane = side"
          @toggle-split="toggle(side)" @switch-pane="panels[other(side)]?.focusPane()"
          @transfer="panels[other(side)]?.paste($event)" @changed="panels[other(side)]?.reload()" @storage="syncStorage" />
      </template>
    </q-splitter>
  </div>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { useChatStore } from 'src/features/chat/store'
import { useWorkspaceStore, useSecondExplorer } from '../store'
import FileExplorerPanel from './FileExplorerPanel.vue'

const main = useWorkspaceStore()
const chat = useChatStore()
const second = computed(() => useSecondExplorer())
const panels = {}
const shared = reactive({ clipboard: null, drag: null, busy: false })
const width = ref(0)
const stacked = computed(() => width.value < 680)
const labels = computed(() => stacked.value ? { before: 'Oben', after: 'Unten' } : { before: 'Links', after: 'Rechts' })
const left = computed(() => main.split || main.activePane === 'before')
const right = computed(() => main.split || main.activePane === 'after')
const panes = computed(() => ({ before: main, after: right.value ? second.value : null }))
const limits = computed(() => {
  if (!main.split) return [0, 100]
  const minimum = stacked.value ? 30 : Math.ceil(32000 / width.value)
  return [minimum, 100 - minimum]
})
function setRatio(ratio) {
  if (main.split) main.splitRatio = ratio
}
function other(side) {
  return side === 'before' ? 'after' : 'before'
}
function syncStorage() {
  shared.clipboard = null
  main.explorerHistory = {}
  const peer = second.value
  peer.explorerHistory = {}
  peer.storageSettings = main.storageSettings
  if (peer.virtualDirectory) peer.virtualDirectory = '/'
  if (peer.scope === 'vfs' && panels.after) {
    peer.reset(false)
    peer.rootIdentity = main.storageSettings.binding
    void peer.openDirectory('/')
  }
  if (panels.after) void peer.fetchWorkingFolder()
}
function toggle(side) {
  if (shared.busy || main.uploading || panes.value.after?.uploading) return
  main.activePane = side
  main.split = !main.split
}
watch([() => chat.selectedSessionId || chat.current?.id, () => chat.draftOwnerUserId], ([id], previous) => {
  if (!previous.length && main.sessionId === id) return
  panes.value.after?.configure({ sessionId: id || null })
  main.split = false
  main.activePane = 'before'
  shared.clipboard = shared.drag = null
}, { immediate: true })
</script>
