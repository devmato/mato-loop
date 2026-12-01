<template>
  <svg :width="size" :height="size" viewBox="0 0 18 18" fill="none" focusable="false" aria-hidden="true">
    <rect
      x="4.75" y="4.75" width="8.5" height="8.5" rx="1.5" stroke="currentColor" stroke-width="1.5"
      :opacity="muted ? .4 : 1"
      :class="{ 'activity-indicator__pulse': pulsing }"
    />
  </svg>
</template>

<script setup>
defineProps({
  size: { type: Number, default: 18 },
  muted: Boolean,
  pulsing: Boolean
})
</script>

<style scoped>
@media (prefers-reduced-motion: no-preference) {
  .activity-indicator__pulse {
    animation: activity-indicator-pulse 2.8s ease-in-out infinite;
  }
}

@keyframes activity-indicator-pulse {
  0%, 100% { opacity: .4; }
  50% { opacity: 1; }
}
</style>
