<template>
  <iframe
    :key="bundled ? documentHtml : null"
    ref="frame"
    class="html-preview__frame block full-width"
    :class="inline && 'html-preview__frame--inline'"
    :style="inline && height !== null ? { height: `${height}px` } : null"
    :title="`HTML-Vorschau: ${filename}`"
    sandbox="allow-scripts"
    referrerpolicy="no-referrer"
    v-bind="bundled ? { src: '/html-preview.html' } : { srcdoc: documentHtml }"
    @load.once="onLoad"
  />
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'

const props = defineProps({
  filename: { type: String, required: true },
  html: { type: String, required: true },
  inline: Boolean,
  themed: Boolean
})
const emit = defineEmits(['resize'])
const bundled = window.matoDesktop?.bundled
const frame = ref(null)
const height = ref(null)
let themeObserver

const themeProperties = {
  '--matoloop-surface': '--app-surface',
  '--matoloop-text': '--app-text',
  '--matoloop-muted': '--app-muted',
  '--matoloop-border': '--app-surface-border',
  '--matoloop-primary': '--q-primary',
  '--preview-scrollbar-thumb': '--app-scrollbar-thumb'
}

function readTheme() {
  const styles = getComputedStyle(document.body)
  return {
    'color-scheme': document.body.classList.contains('body--dark') ? 'dark' : 'light',
    '--matoloop-font': styles.fontFamily,
    ...Object.fromEntries(Object.entries(themeProperties).map(([name, source]) => [name, styles.getPropertyValue(source).trim()]))
  }
}

function onLoad(event) {
  // Send once to a fresh, opaque frame. Never resend content on subsequent navigations.
  if (bundled) {
    event.target.contentWindow.postMessage({ type: 'matoloop:html-preview', html: documentHtml.value }, '*')
  } else {
    sendTheme()
  }
}

function sendTheme() {
  if (props.inline || props.themed) {
    frame.value?.contentWindow?.postMessage({ type: 'matoloop:html-preview-theme', theme: readTheme() }, '*')
  }
}

function themeScript() {
  // Only public style values enter the opaque-origin frame; no calls come back through this channel.
  const initialTheme = JSON.stringify(readTheme()).replaceAll('<', '\\u003c')
  return `<script>(() => {
    const root = document.documentElement;
    const initial = ${initialTheme};
    const apply = theme => {
      for (const name of Object.keys(initial)) root.style.setProperty(name, theme[name]);
    };
    apply(initial);
    addEventListener('message', event => {
      if (event.source === parent && event.data?.type === 'matoloop:html-preview-theme' && event.data.theme) apply(event.data.theme);
    });
  })();${'<'}/script>`
}

// Set the host policy before parsing any file content. The sandbox leaves the document
// with an opaque origin; CSP limits subresources, not every possible navigation.
const policy = "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'"
// App styles do not cross the iframe boundary. The neutral thumb blends with the rendered page,
// including documents that choose a different color scheme from MatoLoop.
const scrollbarStyle = `
  @media (forced-colors: none) {
    :root { scrollbar-width: thin; scrollbar-color: var(--preview-scrollbar-thumb, rgba(127, 127, 127, .6)) transparent; }
    @supports not (scrollbar-width: thin) {
      :root::-webkit-scrollbar { width: 10px; height: 10px; }
      :root::-webkit-scrollbar-track { background: transparent; }
      :root::-webkit-scrollbar-thumb { background: var(--preview-scrollbar-thumb, rgba(127, 127, 127, .6)); border-radius: 999px; }
    }
  }`
// Measure the body instead of treating the iframe viewport as a minimum content height.
const resizeScript = `<script>(() => {
  let lastHeight;
  const report = () => {
    const body = document.body;
    const root = document.documentElement;
    const bottom = body.getBoundingClientRect().bottom + scrollY;
    const margin = parseFloat(getComputedStyle(body).marginBottom) || 0;
    const overflow = root.scrollHeight > innerHeight ? root.scrollHeight : 0;
    const height = Math.ceil(Math.max(bottom + margin, overflow));
    if (height === lastHeight) return;
    lastHeight = height;
    parent.postMessage({ type: 'matoloop:html-preview-height', height }, '*');
  };
  addEventListener('DOMContentLoaded', () => {
    new ResizeObserver(report).observe(document.body);
    addEventListener('resize', report);
    report();
  }, { once: true });
})();${'<'}/script>`
const documentHtml = computed(() => {
  // An inline document must not size its page to the very viewport we resize to fit it.
  const inlineStyle = props.inline ? 'html, body { min-height: 0 !important; } html { overflow: auto !important; }' : ''
  const themed = props.inline || props.themed
  const themeStyle = themed ? ':root { background: transparent; color: var(--matoloop-text); font-family: var(--matoloop-font); }' : ''
  return `<!doctype html><meta http-equiv="Content-Security-Policy" content="${policy}"><meta name="referrer" content="no-referrer"><style>${scrollbarStyle}${themeStyle}${inlineStyle}</style>${themed ? themeScript() : ''}${props.inline ? resizeScript : ''}${props.html.replace(/^\s*<!doctype html\s*>/i, '')}`
})

function receiveHeight(event) {
  if (!frame.value?.contentWindow || event.source !== frame.value.contentWindow || event.origin !== 'null') return
  if (event.data?.type !== 'matoloop:html-preview-height' || !Number.isFinite(event.data.height) || event.data.height < 0) return
  const next = Math.max(32, Math.ceil(event.data.height))
  if (height.value === next) return
  height.value = next
  emit('resize')
}

onMounted(() => {
  if (props.inline) window.addEventListener('message', receiveHeight)
  if (!props.inline && !props.themed) return
  themeObserver = new MutationObserver(records => {
    if (records.some(record => record.target === document.body || [...record.addedNodes, ...record.removedNodes].some(node => node.id === 'appearance-theme'))) sendTheme()
  })
  themeObserver.observe(document.body, { attributes: true, attributeFilter: ['class'] })
  themeObserver.observe(document.head, { childList: true, subtree: true, attributes: true, attributeFilter: ['media'] })
})
onUnmounted(() => {
  window.removeEventListener('message', receiveHeight)
  themeObserver?.disconnect()
})
</script>

<style scoped>
.html-preview__frame {
  min-height: 0;
  border: 0;
  color-scheme: light;
  background: var(--app-surface);
}

:global(.body--dark .html-preview__frame) {
  color-scheme: dark;
}

.html-preview__frame--inline {
  height: min(60vh, 30rem);
  max-height: 85dvh;
}
</style>
