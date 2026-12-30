import Capacitor
import SwiftUI
import UIKit
import WebKit

enum WebDestination: Equatable {
    case page(String)
    case conversation(NativeAssistant.Request, expires: Date)
}

@MainActor final class WebClient: NSObject, ObservableObject, WKNavigationDelegate, @preconcurrency CAPBridgeDelegate {
    let instance: Instance
    let view: WKWebView
    private let local: LocalTransport
    private let streams: MatoStreams
    private let voice: MatoVoice
    private let device: MatoDevice
    private let delegation = LocalDelegation()
    private var capacitor: CapacitorBridge?
    var bridgedWebView: WKWebView? { view }
    var bridgedViewController: UIViewController? { view.window?.rootViewController }
    var present: ((String) -> Void)? {
        didSet { device.present = present }
    }
    @Published private(set) var failed = false
    private var lastPath = "/"
    private var active = true
    private let presenceClientId = UUID().uuidString.lowercased()
    private var presenceRelease: Task<Void, Never>?
    @Published private(set) var ready = false
    private var queuedDestination: WebDestination?
    private var downloads: [WKDownload: URL] = [:]
    private var pendingExports: [URL] = []
    private var exporting: (picker: UIDocumentPickerViewController, file: URL)?

    init(_ instance: Instance) {
        self.instance = instance
        local = LocalTransport(instance)
        streams = MatoStreams(instance: instance)
        voice = MatoVoice(instance: instance)
        device = MatoDevice(instance: instance)
        let descriptor = InstanceDescriptor()
        let config = InstanceConfiguration(with: descriptor, isDebug: false)
        local.assets.setAssetPath(config.appLocation.path)
        local.assets.setServerUrl(config.serverURL)
        let configuration = WKWebViewConfiguration()
        configuration.setURLSchemeHandler(local, forURLScheme: "capacitor")
        configuration.userContentController = delegation.contentController
        configuration.websiteDataStore = WKWebsiteDataStore(forIdentifier: instance.storeID)
        configuration.allowsInlineMediaPlayback = true
        configuration.applicationNameForUserAgent = "MatoLoop-iOS/1"
        view = WKWebView(frame: .zero, configuration: configuration)
        super.init()
        if let encoded = try? JSONEncoder().encode(instance.origin.absoluteString) {
            let script = """
            Object.defineProperty(window, 'matoLoopOrigin', {value: \(String(decoding: encoded, as: UTF8.self))});
            Object.defineProperty(window, 'matoLoopPresenceClientId', {value: '\(presenceClientId)'});
            """
            delegation.contentController.addUserScript(WKUserScript(source: script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        capacitor = CapacitorBridge(with: config, delegate: self, cordovaConfiguration: descriptor.cordovaConfiguration,
                                    assetHandler: local.assets, delegationHandler: delegation, autoRegisterPlugins: false)
        capacitor?.registerPluginInstance(streams)
        capacitor?.registerPluginInstance(voice)
        capacitor?.registerPluginInstance(device)
        device.onRouterReady = { [weak self] in
            guard let self, active else { return }
            ready = true
            if let target = queuedDestination { queuedDestination = nil; load(target) }
        }
        local.offline = { [weak self] in self?.failed = true }
        view.navigationDelegate = self
        view.uiDelegate = delegation
        view.scrollView.contentInsetAdjustmentBehavior = .never
        view.scrollView.keyboardDismissMode = .interactive
        view.scrollView.bounces = false
        NotificationCenter.default.addObserver(self, selector: #selector(discardQueuedConversation(_:)),
                                               name: UIApplication.didEnterBackgroundNotification, object: nil)
        retry()
    }

    @objc private func discardQueuedConversation(_ notification: Notification) {
        if case .conversation = queuedDestination { queuedDestination = nil }
    }

    func setPresenceSuspended(_ suspended: Bool) {
        guard active, InstanceStore.current == instance else { return }
        presenceRelease?.cancel()
        view.callAsyncJavaScript("window.dispatchEvent(new CustomEvent('matoloop:presence-suspended', {detail}))",
                                 arguments: ["detail": suspended], in: nil, in: .page, completionHandler: nil)
        // WebKit can freeze before visibilitychange reaches the local transport.
        guard suspended else { return }
        let api = APIClient(origin: instance.origin)
        let release = Task { [presenceClientId] in
            _ = try? await api.json("/api/notifications/presence", method: "PUT", body: [
                "clientId": presenceClientId, "sessionId": NSNull(), "active": false, "pushSeconds": 0
            ])
        }
        presenceRelease = release
        let background = UIApplication.shared.beginBackgroundTask { release.cancel() }
        Task {
            await release.value
            if background != .invalid { UIApplication.shared.endBackgroundTask(background) }
        }
    }

    func load(_ target: WebDestination) {
        guard active else { return }
        let path: String
        var detail: Any
        switch target {
        case let .page(value):
            guard value.hasPrefix("/"), !value.hasPrefix("//"), !value.contains("\\") else { return }
            path = value
            detail = value
        case let .conversation(request, expires):
            guard request.scope.origin == instance.origin, expires > Date(),
                  AssistantIntentRouter.shared.conversationID == request.runId else { return }
            let id = request.sessionId.uuidString.lowercased()
            path = "/?session=\(id)"
            // Never encode microphone activation in a URL, navigation history or retry path.
            detail = ["voiceSession": id, "launchId": request.runId.uuidString, "owner": request.scope.userId.uuidString.lowercased(),
                      "expires": expires.timeIntervalSince1970 * 1000] as [String: Any]
        }
        lastPath = path
        if failed { retry() }
        guard ready else { queuedDestination = target; return }
        view.callAsyncJavaScript("window.dispatchEvent(new CustomEvent('matoloop:open', {detail}))",
                                 arguments: ["detail": detail], in: nil, in: .page, completionHandler: nil)
    }

    func openNotification(_ route: Push.Route) async {
        guard active, !Task.isCancelled, Push.shared.pending == route else { return }
        if failed { retry(); return }
        do {
            let result = try await view.callAsyncJavaScript("return await window.matoLoopOpenNotification(path)",
                arguments: ["path": route.path], in: nil, in: .page)
            guard active, !Task.isCancelled, Push.shared.pending == route else { return }
            switch result as? String {
            case "opened": lastPath = route.path
            case "cancelled": break
            default: return // Retry only navigation, never the underlying notification action.
            }
            Push.shared.finishOpen(route.id)
        } catch {
            // Keep the destination across WebKit process loss. Retry only after routerReady.
            if active, !Task.isCancelled, Push.shared.pending == route { failed = true }
        }
    }

    func retry() {
        guard active else { return }
        // Avoid restoring (and marking read) the previous chat before routerReady.
        // The pending tap is still delivered to the router for confirmation.
        var path = lastPath
        if let route = Push.shared.pending, InstanceStore.current == instance,
           Push.shared.accepts(subscription: route.subscription) { path = route.path }
        guard let url = URL(string: "capacitor://localhost" + path), isLocalPage(url) else { return }
        ready = false
        failed = false
        queuedDestination = nil
        view.load(URLRequest(url: url))
    }

    func detach() {
        active = false
        view.stopLoading()
        present = nil
        streams.shutdown()
        voice.shutdown()
        local.shutdown()
        for file in downloads.values { discardDownload(file) }
        downloads.removeAll()
        for file in pendingExports { discardDownload(file) }
        pendingExports.removeAll()
        if let exporting {
            self.exporting = nil
            exporting.picker.dismiss(animated: false)
            discardDownload(exporting.file)
        }
        capacitor = nil
        SessionCookie.save(nil, for: instance)
        // No other instance will use this identifier, even if WebKit delays deletion.
        let storeID = instance.storeID
        Task { @MainActor [weak self] in
            for _ in 0..<3 {
                try? await Task.sleep(for: .seconds(1))
                if self == nil { try? await WKWebsiteDataStore.remove(forIdentifier: storeID); return }
            }
        }
    }

    func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
        voice.resetPage()
        ready = false
        delegation.webView(webView, didStartProvisionalNavigation: navigation)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        delegation.webView(webView, didFinish: navigation)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled { failed = true }
    }

    func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled { failed = true }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        voice.resetPage()
        failed = true
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .cancel }
        if action.targetFrame?.isMainFrame == false { return .allow }
        guard action.sourceFrame.isMainFrame else { return .cancel }
        if isOwnBlob(url) { return .download }
        if isLocalPage(url) {
            if url.path.hasPrefix("/api/auth/external/") { beginExternalLogin(url); return .cancel }
            if url.path.hasPrefix("/api/") {
                guard (action.request.httpMethod ?? "GET") == "GET", isLocalPage(action.sourceFrame.request.url) else { return .cancel }
                // WKDownload does not go through the app's authenticated API transport reliably.
                Task { await downloadAPIFile(url) }
                return .cancel
            }
            if action.shouldPerformDownload { return .download }
            if url.path.hasPrefix("/docs/") { openExternal(instance.origin.appendingPathComponent("docs/")); return .cancel }
            guard !url.path.hasPrefix("/_capacitor_") else { return .cancel }
            if action.targetFrame == nil { webView.load(action.request); return .cancel }
            return .allow
        }
        if action.navigationType == .linkActivated || url.scheme == "https" { openExternal(url) }
        return .cancel
    }

    private func beginExternalLogin(_ url: URL) {
        guard active, let presenter = bridgedViewController, presenter.presentedViewController == nil,
              let login = ExternalLogin(instance: instance, url: url, finished: { [weak self] path in
                  self?.lastPath = path
                  self?.retry()
              }) else { return }
        presenter.present(UINavigationController(rootViewController: login), animated: true)
    }

    func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse) async -> WKNavigationResponsePolicy {
        if response.isForMainFrame && !isLocalPage(response.response.url) {
            return .cancel
        }
        return response.canShowMIMEType ? .allow : .download
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) { download.delegate = self }
    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) { download.delegate = self }

    private func isOwnBlob(_ url: URL) -> Bool {
        guard url.scheme == "blob" else { return false }
        return isLocalPage(URL(string: String(url.absoluteString.dropFirst("blob:".count))))
    }

    private func openExternal(_ url: URL) {
        guard ["https", "http", "mailto", "tel"].contains(url.scheme?.lowercased() ?? ""),
              url.user == nil, url.password == nil else { return }
        UIApplication.shared.open(url) { [weak self] opened in
            if !opened {
                self?.showError(title: "Link nicht geöffnet", message: "Der Link konnte nicht geöffnet werden.")
            }
        }
    }
}

extension WebClient: WKDownloadDelegate, UIDocumentPickerDelegate, UIAdaptivePresentationControllerDelegate {
    private func downloadAPIFile(_ url: URL) async {
        guard active else { return }
        do {
            let (temporaryFile, filename) = try await local.download(url)
            defer { try? FileManager.default.removeItem(at: temporaryFile) }
            guard active else { return }
            let file = try downloadDestination(filename)
            do { try FileManager.default.moveItem(at: temporaryFile, to: file) }
            catch { discardDownload(file); throw error }
            exportDownload(file)
        } catch { showDownloadError() }
    }

    private func downloadDestination(_ filename: String) throws -> URL {
        let name = (filename as NSString).lastPathComponent
        guard !name.isEmpty, name != "/", name != ".", name != "..", name.utf8.count < 256 else { throw URLError(.cannotCreateFile) }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false)
        return directory.appendingPathComponent(name, isDirectory: false)
    }

    private func discardDownload(_ file: URL) {
        try? FileManager.default.removeItem(at: file.deletingLastPathComponent())
    }

    private var downloadPresenter: UIViewController? {
        guard active, var presenter = bridgedViewController else { return nil }
        while let next = presenter.presentedViewController { presenter = next }
        return presenter
    }

    private func showDownloadError() {
        showError(title: "Download fehlgeschlagen", message: "Die Datei konnte nicht heruntergeladen werden. Versuch es erneut.")
    }

    private func showError(title: String, message: String) {
        guard let presenter = downloadPresenter, !(presenter is UIAlertController) else { return }
        let alert = UIAlertController(title: title, message: message, preferredStyle: .alert)
        alert.addAction(UIAlertAction(title: "OK", style: .default))
        presenter.present(alert, animated: true)
    }

    private func exportDownload(_ file: URL) {
        guard active else { discardDownload(file); return }
        pendingExports.append(file)
        presentNextExport()
    }

    private func presentNextExport() {
        guard exporting == nil, !pendingExports.isEmpty else { return }
        guard let presenter = downloadPresenter else {
            for file in pendingExports { discardDownload(file) }
            pendingExports.removeAll()
            return
        }
        let file = pendingExports.removeFirst()
        let picker = UIDocumentPickerViewController(forExporting: [file], asCopy: true)
        picker.delegate = self
        picker.presentationController?.delegate = self
        exporting = (picker, file)
        presenter.present(picker, animated: true)
    }

    private func finishExport(_ picker: UIDocumentPickerViewController) {
        guard let exporting, exporting.picker === picker else { return }
        discardDownload(exporting.file)
        let next = { [weak self] in
            guard let self, self.exporting?.picker === picker else { return }
            self.exporting = nil
            presentNextExport()
        }
        if let transition = picker.transitionCoordinator, transition.animate(alongsideTransition: nil, completion: { _ in next() }) { return }
        if picker.presentingViewController != nil, !picker.isBeingDismissed { picker.dismiss(animated: true, completion: next) }
        else { next() }
    }

    func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) { finishExport(controller) }
    func documentPickerWasCancelled(_ controller: UIDocumentPickerViewController) { finishExport(controller) }
    func presentationControllerDidDismiss(_ presentationController: UIPresentationController) {
        if let picker = presentationController.presentedViewController as? UIDocumentPickerViewController { finishExport(picker) }
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String) async -> URL? {
        guard active else { return nil }
        do {
            let file = try downloadDestination(suggestedFilename)
            downloads[download] = file
            return file
        } catch { showDownloadError(); return nil }
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let file = downloads.removeValue(forKey: download) else { return }
        exportDownload(file)
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if let file = downloads.removeValue(forKey: download) { discardDownload(file) }
        showDownloadError()
    }
}

struct WebPane: UIViewRepresentable {
    let client: WebClient

    func makeUIView(context: Context) -> UIView {
        guard UIDevice.current.userInterfaceIdiom == .phone else { return client.view }
        return PhoneWebContainer(webView: client.view)
    }

    func updateUIView(_ view: UIView, context: Context) {}
}

// Let the transcript scroll behind the status bar. WebKit exposes the top inset to CSS;
// UIKit still keeps the sides, home indicator and keyboard outside the web viewport.
private final class PhoneWebContainer: UIView {
    private var pageColor: NSKeyValueObservation?

    init(webView: WKWebView) {
        super.init(frame: .zero)
        webView.translatesAutoresizingMaskIntoConstraints = false
        addSubview(webView)
        NSLayoutConstraint.activate([
            webView.topAnchor.constraint(equalTo: topAnchor),
            webView.leadingAnchor.constraint(equalTo: safeAreaLayoutGuide.leadingAnchor),
            webView.trailingAnchor.constraint(equalTo: safeAreaLayoutGuide.trailingAnchor),
            // When hidden, the keyboard guide already ends at the home indicator's safe edge.
            webView.bottomAnchor.constraint(equalTo: keyboardLayoutGuide.topAnchor)
        ])
        pageColor = webView.observe(\.underPageBackgroundColor, options: [.initial, .new]) { [weak self] view, _ in
            self?.backgroundColor = view.underPageBackgroundColor
        }
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError() }
}
