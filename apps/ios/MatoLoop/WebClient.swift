import Capacitor
import SwiftUI
import WebKit

@MainActor final class WebClient: NSObject, ObservableObject, WKNavigationDelegate, @preconcurrency CAPBridgeDelegate {
    let instance: Instance
    let view: WKWebView
    private let local: LocalTransport
    private let streams: MatoStreams
    private let device = MatoDevice()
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
    private var ready = false
    private var queuedPath: String?
    private var downloads: [WKDownload: URL] = [:]

    init(_ instance: Instance) {
        self.instance = instance
        local = LocalTransport(instance)
        streams = MatoStreams(instance: instance)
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
            let script = "Object.defineProperty(window, 'matoLoopOrigin', {value: \(String(decoding: encoded, as: UTF8.self))});"
            delegation.contentController.addUserScript(WKUserScript(source: script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        }
        capacitor = CapacitorBridge(with: config, delegate: self, cordovaConfiguration: descriptor.cordovaConfiguration,
                                    assetHandler: local.assets, delegationHandler: delegation, autoRegisterPlugins: false)
        capacitor?.registerPluginInstance(streams)
        capacitor?.registerPluginInstance(device)
        device.onRouterReady = { [weak self] in
            guard let self, active else { return }
            ready = true
            if let path = queuedPath { queuedPath = nil; load(path) }
        }
        local.offline = { [weak self] in self?.failed = true }
        view.navigationDelegate = self
        view.uiDelegate = delegation
        view.scrollView.contentInsetAdjustmentBehavior = .never
        view.scrollView.keyboardDismissMode = .interactive
        view.scrollView.bounces = false
        retry()
    }

    func load(_ path: String) {
        guard active, path.hasPrefix("/"), !path.hasPrefix("//"), !path.contains("\\") else { return }
        lastPath = path
        if failed { retry(); return }
        guard ready else { queuedPath = path; return }
        view.callAsyncJavaScript("window.dispatchEvent(new CustomEvent('matoloop:open', {detail: path}))",
                                 arguments: ["path": path], in: nil, in: .page, completionHandler: nil)
    }

    func retry() {
        guard active, let url = URL(string: "capacitor://localhost" + lastPath), isLocalPage(url) else { return }
        ready = false
        failed = false
        queuedPath = nil
        view.load(URLRequest(url: url))
    }

    func detach() {
        active = false
        view.stopLoading()
        present = nil
        streams.shutdown()
        local.shutdown()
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

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { failed = true }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard let url = action.request.url else { return .cancel }
        if action.targetFrame?.isMainFrame == false { return .allow }
        guard action.sourceFrame.isMainFrame else { return .cancel }
        if action.shouldPerformDownload && (isLocalPage(url) || isOwnBlob(url)) { return .download }
        if isOwnBlob(url) { return .download }
        if isLocalPage(url) {
            if url.path.hasPrefix("/api/auth/external/") { beginExternalLogin(url); return .cancel }
            if url.path.hasPrefix("/api/") { return .download }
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
        UIApplication.shared.open(url)
    }
}

extension WebClient: WKDownloadDelegate {
    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String) async -> URL? {
        let name = (suggestedFilename as NSString).lastPathComponent
        guard !name.isEmpty, name != ".", name != "..", name.utf8.count < 256 else { return nil }
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
        do { try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: false) }
        catch { return nil }
        let file = directory.appendingPathComponent(name, isDirectory: false)
        downloads[download] = file
        return file
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let file = downloads.removeValue(forKey: download) else { return }
        let cleanup: () -> Void = { try? FileManager.default.removeItem(at: file.deletingLastPathComponent()) }
        guard active, let window = view.window, var presenter = window.rootViewController else { cleanup(); return }
        while let next = presenter.presentedViewController { presenter = next }
        let share = UIActivityViewController(activityItems: [file], applicationActivities: nil)
        share.popoverPresentationController?.sourceView = view
        share.popoverPresentationController?.sourceRect = CGRect(x: view.bounds.midX, y: view.bounds.midY, width: 1, height: 1)
        share.completionWithItemsHandler = { _, _, _, _ in cleanup() }
        presenter.present(share, animated: true)
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if let file = downloads.removeValue(forKey: download) { try? FileManager.default.removeItem(at: file.deletingLastPathComponent()) }
    }
}

struct WebPane: UIViewRepresentable {
    let client: WebClient
    func makeUIView(context: Context) -> WKWebView { client.view }
    func updateUIView(_ view: WKWebView, context: Context) {}
}
