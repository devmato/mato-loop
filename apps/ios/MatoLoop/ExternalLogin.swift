import UIKit
import WebKit

/// A separate ephemeral browser, without Capacitor scripts or access to the app's local data.
@MainActor final class ExternalLogin: UIViewController, WKNavigationDelegate {
    private let instance: Instance
    private let start: URL
    private let previous: SessionCookie?
    private let finished: (String) -> Void
    private let browser: WKWebView
    private var callbackStarted = false

    init?(instance: Instance, url: URL, finished: @escaping (String) -> Void) {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.path.range(of: #"\A/api/auth/external/[0-9a-fA-F-]{36}/(login|link|test)\z"#, options: .regularExpression) != nil,
              let remote = URL(string: instance.origin.absoluteString + parts.path + (parts.percentEncodedQuery.map { "?" + $0 } ?? "")),
              instance.contains(remote) else { return nil }
        self.instance = instance
        start = remote
        previous = SessionCookie.read(instance)
        self.finished = finished
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        browser = WKWebView(frame: .zero, configuration: config)
        super.init(nibName: nil, bundle: nil)
    }

    required init?(coder: NSCoder) { nil }

    override func viewDidLoad() {
        super.viewDidLoad()
        view = browser
        title = "Anmeldung"
        navigationItem.leftBarButtonItem = UIBarButtonItem(systemItem: .cancel, primaryAction: UIAction { [weak self] _ in
            self?.dismiss(animated: true)
        })
        browser.navigationDelegate = self
        Task {
            do { try await begin() } catch { fail() }
        }
    }

    private func begin() async throws {
        var request = URLRequest(url: start)
        if let previous { request.setValue("\(instance.cookieName)=\(previous.value)", forHTTPHeaderField: "Cookie") }
        let options = URLSessionConfiguration.ephemeral
        options.httpCookieStorage = nil
        options.urlCredentialStorage = nil
        options.timeoutIntervalForRequest = 15
        let (_, reply) = try await URLSession(configuration: options).data(for: request, delegate: NoRedirects())
        guard let http = reply as? HTTPURLResponse, http.statusCode == 307, http.url == start,
              let location = http.value(forHTTPHeaderField: "Location"), let provider = URL(string: location),
              provider.scheme == "https", let header = http.value(forHTTPHeaderField: "Set-Cookie"),
              let state = HTTPCookie.cookies(withResponseHeaderFields: ["Set-Cookie": header], for: start)
                .first(where: { $0.path == "/api/auth/entra" && $0.isHTTPOnly && $0.domain == instance.origin.host }) else {
            throw APIClient.Failure.incompatible
        }
        await browser.configuration.websiteDataStore.httpCookieStore.setCookie(state)
        browser.load(URLRequest(url: provider))
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
        guard action.targetFrame?.isMainFrame == true else { return .allow }
        guard let url = action.request.url, url.scheme == "https" else { return .cancel }
        guard instance.contains(url) else { return .allow }
        if url.path == "/api/auth/entra/callback" { callbackStarted = true; return .allow }
        guard callbackStarted, !url.path.hasPrefix("/api/"), !url.path.hasPrefix("//"),
              let parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return .cancel }
        callbackStarted = false
        let cookies = await browser.configuration.websiteDataStore.httpCookieStore.allCookies()
        guard InstanceStore.current == instance, SessionCookie.read(instance) == previous,
              presentingViewController != nil else { return .cancel }
        if start.lastPathComponent == "login" && url.path != "/login" {
            do { try instance.updateLogin(instance.session(from: cookies)) }
            catch { fail(); return .cancel }
        }
        let route = parts.percentEncodedPath + (parts.percentEncodedQuery.map { "?" + $0 } ?? "")
        dismiss(animated: true) { self.finished(route) }
        return .cancel
    }

    private func fail() {
        dismiss(animated: true) { self.finished("/login?authError=auth.externalLoginFailed") }
    }
}
