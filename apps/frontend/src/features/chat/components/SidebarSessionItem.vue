<template>
  <q-item
    clickable dense v-ripple
    class="sidebar-row session-list-item items-center rounded-borders q-px-sm q-py-xs"
    :class="{ 'session-list-item--menu-open': menuOpen }"
    :active="active"
    active-class="sidebar-row--active"
    @mouseenter="prepareTitleScroll"
    @focusin="prepareTitleScroll"
    @click="emit('open', session)"
    @dblclick="openKeptSession(session)"
  >
    <q-item-section side class="q-pr-sm">
      <span class="session-list-item__status-slot row items-center justify-center">
        <SessionStatusIndicator v-if="indicator" :status="indicator">
          <q-tooltip v-if="$q.platform.is.mobile !== true">{{ indicator.label }}</q-tooltip>
        </SessionStatusIndicator>
      </span>
    </q-item-section>
    <q-item-section
      class="session-list-item__content"
      :draggable="draggable"
      @dragstart="emit('drag-start', $event, session)"
      @dragend="emit('drag-end')"
    >
      <q-item-label
        class="session-list-item__title text-body2"
        :class="{ 'text-weight-medium': active }"
        :title="caption || undefined"
      >
        <span class="session-list-item__title-text">{{ title || session.title }}</span>
        <span v-if="session.hasUnreadMessages" class="app-sr-only">, ungelesene Nachrichten</span>
      </q-item-label>
    </q-item-section>
    <q-item-section side class="session-list-item__trailing self-center">
      <div class="session-list-item__utility row no-wrap items-center">
        <div class="session-list-item__actions row no-wrap items-center">
          <SidebarIconButton
            v-if="showPin && !$q.screen.lt.md" icon="push_pin" class="session-list-item__pin-button"
            :class="{ 'session-list-item__pin-button--pinned': session.pinned }"
            :color="session.pinned ? 'primary' : ($q.dark.isActive ? 'grey-5' : 'grey-7')"
            :loading="pinningSessionId === session.id"
            :aria-label="session.pinned ? `${session.title} nicht mehr anheften` : `${session.title} anheften`"
            @click="toggleSessionPinned(session)"
          />
          <SidebarActionMenu
            v-model="menuOpen"
            class="session-list-item__menu-button"
            :color="$q.dark.isActive ? 'grey-5' : 'grey-7'"
            :aria-label="`Aktionen für ${title || session.title}`"
            list-class="session-actions-menu"
          >
            <slot name="menu">
              <SessionMenuItems :session="session" :show-pin="showPin && $q.screen.lt.md" />
            </slot>
          </SidebarActionMenu>
        </div>
        <time
          v-if="timestamp && !$q.screen.lt.md" class="session-list-item__time q-ml-xs text-caption app-muted text-no-wrap text-right"
          :datetime="timestamp" :title="`Letzte Aktivität: ${formatAbsoluteDateTime(timestamp)}`"
          :aria-label="`Letzte Aktivität: ${formatAbsoluteDateTime(timestamp)}`"
        >{{ formatCompactAge(timestamp, now) }}</time>
      </div>
    </q-item-section>
  </q-item>
</template>

<script setup>
import { computed, inject } from 'vue'
import { formatAbsoluteDateTime, formatCompactAge } from 'src/utils/date-time'
import { sessionSidebarStatus } from '../session-groups'
import { useChatStore } from '../store'
import SidebarIconButton from 'src/shared/ui/SidebarIconButton.vue'
import SessionMenuItems from './SessionMenuItems.vue'
import SidebarActionMenu from './SidebarActionMenu.vue'
import SessionStatusIndicator from './SessionStatusIndicator.vue'
import { useSessionTabNavigation } from '../useSessionTabs'

const props = defineProps({
  session: { type: Object, required: true },
  now: { type: Number, default: Date.now },
  active: Boolean,
  title: { type: String, default: '' },
  caption: { type: String, default: '' },
  status: { type: Object, default: null },
  showPin: { type: Boolean, default: true },
  draggable: { type: Boolean, default: true }
})
const menuOpen = defineModel('menuOpen', { type: Boolean, default: false })
const chat = useChatStore()
const { openKeptSession } = useSessionTabNavigation()
const { pinningSessionId, toggleSessionPinned } = inject('sessionActions')
const emit = defineEmits(['open', 'drag-start', 'drag-end'])
const timestamp = computed(() => props.session.lastUserMessageAt || props.session.createdAt)
const indicator = computed(() => props.status || sessionSidebarStatus(
  props.session, 0, 0, chat.sessionHasPendingSend(props.session.id, props.session.projectId)
)
  || (props.session.hasUnreadMessages ? { kind: 'unread', label: 'Ungelesene Antwort' } : null))

function prepareTitleScroll(event) {
  const title = event.currentTarget.querySelector('.session-list-item__title')
  const text = title.querySelector('.session-list-item__title-text')
  const style = window.getComputedStyle(title)
  const fade = (parseFloat(style.getPropertyValue('--session-title-fade-width')) || 0)
    + (parseFloat(style.getPropertyValue('--session-title-fade-inset')) || 0)
  const distance = Math.max(0, text.getBoundingClientRect().width - title.clientWidth + fade)
  title.style.setProperty('--session-title-scroll-distance', `${-distance}px`)
  title.style.setProperty('--session-title-scroll-duration', `${distance / 35}s`)
}
</script>
