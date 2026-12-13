<template>
  <div
    ref="workspace"
    class="chat-workspace-splitter row no-wrap col relative-position"
    :class="{
      'chat-workspace-splitter--snap-preview': preview === 0,
      'chat-workspace-splitter--maximized': maximized
    }"
    :style="{ '--chat-workspace-min': MIN_CONTROL_CENTER_SPLIT_RATIO }"
  >
    <div
      id="chat-workspace-chat-pane"
      class="chat-workspace-splitter__before"
      :style="{ width: `${position}%` }"
      :inert="position === 0"
    >
      <slot name="before" />
    </div>
    <div
      v-if="open"
      class="chat-workspace-splitter__handle flex flex-center"
      :class="{ 'chat-workspace-splitter__handle--edge': position === 0 }"
      role="separator"
      aria-label="Breite des Chat-Bereichs ändern"
      aria-orientation="vertical"
      aria-controls="chat-workspace-chat-pane"
      aria-valuemin="0"
      :aria-valuemax="MAX_CONTROL_CENTER_SPLIT_RATIO"
      :aria-valuenow="Math.round(position)"
      :aria-valuetext="position === 0 ? 'Control Center maximiert' : `${Math.round(position)} Prozent Chat, ${100 - Math.round(position)} Prozent Control Center`"
      tabindex="0"
      @pointerdown="startDrag"
      @pointermove="moveDrag"
      @pointerup="finishDrag"
      @pointercancel="cancelDrag"
      @lostpointercapture="cancelDrag"
      @dblclick="toggleMaximized"
      @keydown="resizeWithKeyboard"
    >
      <q-icon :name="position === 0 ? 'chevron_right' : 'drag_indicator'" :size="position === 0 ? '14px' : '18px'" aria-hidden="true" />
    </div>
    <div v-if="open" class="chat-workspace-splitter__after col">
      <slot name="after" />
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { MAX_CONTROL_CENTER_SPLIT_RATIO, MIN_CONTROL_CENTER_SPLIT_RATIO } from 'stores/control-center'

const props = defineProps({ open: Boolean, maximized: Boolean, splitRatio: { type: Number, required: true } })
const emit = defineEmits(['update:maximized', 'update:splitRatio'])

const COLLAPSE_DISTANCE = 64
const REOPEN_DISTANCE = 24
const SNAP_HYSTERESIS = 8
const workspace = ref(null)
const preview = ref(null)
let drag = null
const position = computed(() => {
  if (!props.open) return 100
  if (preview.value === 0 && !props.maximized) return MIN_CONTROL_CENTER_SPLIT_RATIO
  return preview.value ?? (props.maximized ? 0 : props.splitRatio)
})

watch(() => [props.open, props.maximized], () => cancelDrag())

function startDrag(event) {
  if (drag || !event.isPrimary || event.button !== 0) return
  const width = workspace.value.getBoundingClientRect().width
  if (!width) return
  event.preventDefault()
  event.currentTarget.focus({ preventScroll: true })
  event.currentTarget.setPointerCapture(event.pointerId)
  drag = {
    id: event.pointerId,
    pointerX: event.clientX,
    startRatio: position.value,
    ratioPerPixel: 100 / width
  }
}

function moveDrag(event) {
  if (drag?.id !== event.pointerId) return
  const delta = event.clientX - drag.pointerX
  if (drag.startRatio === 0 && delta <= 0) {
    preview.value = null
    return
  }
  const ratio = drag.startRatio + delta * drag.ratioPerPixel
  // Use different thresholds for entering and leaving the detent.
  const snapped = drag.startRatio === 0
    ? delta < REOPEN_DISTANCE - (preview.value > 0 ? SNAP_HYSTERESIS : 0)
    : ratio <= MIN_CONTROL_CENTER_SPLIT_RATIO - (COLLAPSE_DISTANCE - (preview.value === 0 ? SNAP_HYSTERESIS : 0)) * drag.ratioPerPixel
  preview.value = snapped ? 0 : clampSplit(ratio)
}

function finishDrag(event) {
  if (drag?.id !== event.pointerId) return
  if (preview.value !== null) applyPosition(preview.value)
  cancelDrag()
}

function cancelDrag(event) {
  if (event && drag?.id !== event.pointerId) return
  preview.value = null
  drag = null
}

function clampSplit(ratio) {
  return Math.min(MAX_CONTROL_CENTER_SPLIT_RATIO, Math.max(MIN_CONTROL_CENTER_SPLIT_RATIO, ratio))
}

function applyPosition(ratio) {
  if (ratio > 0 && ratio !== props.splitRatio) emit('update:splitRatio', ratio)
  const maximized = ratio === 0
  if (maximized !== props.maximized) emit('update:maximized', maximized)
}

function toggleMaximized() {
  if (!drag) applyPosition(props.maximized ? props.splitRatio : 0)
}

function resizeWithKeyboard(event) {
  if (drag) return
  const ratio = position.value
  let next
  if (event.key === 'ArrowLeft') next = ratio <= MIN_CONTROL_CENTER_SPLIT_RATIO ? 0 : ratio - 2
  else if (event.key === 'ArrowRight') next = clampSplit(ratio + 2)
  else if (event.key === 'Home') next = 0
  else if (event.key === 'End') next = MAX_CONTROL_CENTER_SPLIT_RATIO
  else if (event.key === 'Enter') {
    event.preventDefault()
    toggleMaximized()
    return
  }
  else return
  event.preventDefault()
  applyPosition(next === 0 ? 0 : clampSplit(next))
}
</script>
