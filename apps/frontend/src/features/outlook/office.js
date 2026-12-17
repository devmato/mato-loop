let ready

export function loadOffice() {
  ready ||= new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = 'https://appsforoffice.microsoft.com/lib/1/hosted/office.js'
    script.onload = () => window.Office.onReady(() => resolve(window.Office))
    script.onerror = reject
    document.head.append(script)
  })
  return ready
}

export function officeCall(office, call) {
  return new Promise((resolve, reject) => {
    call((result) => {
      if (result.status === office.AsyncResultStatus.Succeeded) resolve(result.value)
      else reject(new Error(result.error?.message || 'Office call failed'))
    })
  })
}

export const dialogTarget = () => ({ targetOrigin: window.location.origin })

export function dialogMessage(event) {
  if (event.origin !== window.location.origin) return null
  try {
    return JSON.parse(event.message)
  } catch {
    return null
  }
}
