import { Dialog } from 'quasar'

export function useConfirm() {
  function confirm(
    message = 'Soll die Aktion wirklich ausgeführt werden?',
    title = 'Bestätigung',
    { okLabel = 'Bestätigen', okColor = 'negative', cancelLabel = 'Abbrechen', prompt, maximized = false } = {}
  ) {
    return new Promise((resolve) => {
      Dialog.create({
        transitionDuration: 0,
        title,
        message,
        maximized,
        ...(prompt && { prompt }),
        ok: { label: okLabel, color: okColor, unelevated: true, noCaps: true },
        cancel: { label: cancelLabel, color: undefined, class: 'app-muted', flat: true, noCaps: true }
      })
        .onOk((value) => resolve(prompt ? value : true))
        .onCancel(() => resolve(false))
        .onDismiss(() => resolve(false))
    })
  }

  return { confirm }
}
