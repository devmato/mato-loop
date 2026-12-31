const byId = id => document.getElementById(id)
const status = byId('status')

function failed() {
  status.hidden = false
  status.textContent = 'PDF konnte nicht angezeigt werden.'
}

async function openPdf() {
  // The protocol handler only accepts blob URLs minted by this instance.
  const response = await fetch(new URL(location.href).searchParams.get('src'))
  if (!response.ok) throw Error('PDF unavailable')
  const pdf = await import('/pdfjs/build/pdf.min.mjs')
  const { EventBus, PDFFindController, PDFLinkService, PDFViewer } = await import('/pdfjs/web/pdf_viewer.mjs')
  pdf.GlobalWorkerOptions.workerSrc = '/pdfjs/build/pdf.worker.min.mjs'
  const eventBus = new EventBus()
  const linkService = new PDFLinkService({ eventBus })
  linkService.externalLinkEnabled = false
  const findController = new PDFFindController({ eventBus, linkService })
  const container = byId('pages')
  const viewer = new PDFViewer({
    container, eventBus, linkService, findController, enableAutoLinking: false,
    annotationMode: pdf.AnnotationMode.ENABLE, annotationEditorMode: pdf.AnnotationEditorType.DISABLE
  })
  linkService.setViewer(viewer)
  const page = byId('page')
  const fit = () => { viewer.currentScaleValue = 'page-width' }
  eventBus.on('pagesinit', () => {
    document.querySelector('header').hidden = false
    byId('count').textContent = page.max = viewer.pagesCount
    fit()
  })
  eventBus.on('pagerendered', ({ error }) => {
    if (error) failed()
    else status.hidden = true
  })
  eventBus.on('pagechanging', ({ pageNumber }) => { page.value = pageNumber })
  eventBus.on('scalechanging', ({ scale }) => { byId('fit').textContent = `${Math.round(scale * 100)} %` })
  page.onchange = () => {
    if (page.value && page.validity.valid) viewer.currentPageNumber = page.valueAsNumber
    page.value = viewer.currentPageNumber
  }
  byId('out').onclick = () => viewer.decreaseScale()
  byId('in').onclick = () => viewer.increaseScale()
  byId('fit').onclick = fit
  new ResizeObserver(() => {
    if (viewer.currentScaleValue === 'page-width') fit()
  }).observe(container)

  const search = byId('search')
  const find = (type, findPrevious = false) => eventBus.dispatch('find', {
    source: search, type, query: search.value, highlightAll: true, findPrevious
  })
  search.oninput = () => find('')
  search.onkeydown = event => { if (event.key === 'Enter') find('again', event.shiftKey) }
  document.onkeydown = event => {
    if ((event.ctrlKey || event.metaKey) && event.key === 'f') {
      event.preventDefault()
      search.select()
    }
  }
  const updateMatches = ({ matchesCount: { current, total } }) => {
    byId('matches').value = search.value ? `${current}/${total}` : ''
  }
  eventBus.on('updatefindmatchescount', updateMatches)
  eventBus.on('updatefindcontrolstate', updateMatches)

  const task = pdf.getDocument({
    data: await response.arrayBuffer(), cMapUrl: '/pdfjs/cmaps/', standardFontDataUrl: '/pdfjs/standard_fonts/',
    wasmUrl: '/pdfjs/wasm/', iccUrl: '/pdfjs/iccs/'
  })
  task.onPassword = submit => {
    const dialog = document.querySelector('dialog')
    const input = dialog.querySelector('input')
    dialog.returnValue = ''
    dialog.onclose = () => {
      submit(dialog.returnValue === 'open' ? input.value : Error('Password cancelled'))
      input.value = ''
    }
    dialog.showModal()
  }
  const doc = await task.promise
  linkService.setDocument(doc)
  viewer.setDocument(doc)
  await viewer.pagesPromise
}

openPdf().catch(failed)
