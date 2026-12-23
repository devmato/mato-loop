'use strict'

const { contextBridge, ipcRenderer } = require('electron')

if (process.isMainFrame && location.protocol === 'https:') {
  contextBridge.exposeInMainWorld('matoDesktop', {
    setAuthenticated: active => ipcRenderer.send('identity', active === true),
    notify: ({ id, title, body }) => ipcRenderer.send('notice', { id, title, body }),
    onNotificationClick(callback) {
      const receive = (_, id) => callback(id)
      ipcRenderer.on('open-notice', receive)
      return () => ipcRenderer.off('open-notice', receive)
    },
    prepareBrowser: ({ sessionId, agentId }) => ipcRenderer.invoke('prepare-view', { sessionId, agentId }),
    showBrowser: ({ nativeView, tabId, inputEpoch, x, y, width, height }) =>
      ipcRenderer.invoke('show-view', { nativeView, tabId, inputEpoch, x, y, width, height }),
    hideBrowser: id => ipcRenderer.send('hide-view', id)
  })
} else if (process.isMainFrame && location.protocol === 'file:') {
  window.addEventListener('DOMContentLoaded', () => {
    const form = document.querySelector('form')
    const input = form.elements.server
    const status = document.querySelector('[role=status]')
    ipcRenderer.invoke('configuration').then(({ server, failed }) => {
      input.value = server || ''
      if (failed) status.textContent = 'Verbindung fehlgeschlagen. Prüfe Adresse, Netzwerk und Zertifikat.'
    })
    form.addEventListener('submit', async event => {
      event.preventDefault()
      status.textContent = 'Verbindung wird hergestellt …'
      if (!await ipcRenderer.invoke('connect-instance', input.value)) {
        status.textContent = 'Gib eine gültige HTTPS-Adresse ohne Pfad und Zugangsdaten ein.'
      }
    })
  })
}
