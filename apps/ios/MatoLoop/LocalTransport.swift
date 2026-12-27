import Capacitor
import UIKit
import WebKit

func isLocalPage(_ url: URL?) -> Bool {
    guard let url else { return false }
    return url.scheme == "capacitor" && url.host == "localhost" && url.port == nil
        && url.user == nil && url.password == nil
}

// Interactive HTML previews live in sandboxed subframes. They are never bridge callers.
final class LocalDelegation: WebViewDelegationHandler {
    override func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                          initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                          decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        guard frame.isMainFrame, isLocalPage(frame.request.url),
              origin.protocol == "capacitor", origin.host == "localhost", origin.port == 0 else {
            decisionHandler(.deny)
            return
        }
        // All microphone use belongs to MatoVoice. WebKit must not start a parallel capture.
        decisionHandler(type == .camera ? .prompt : .deny)
    }

    override func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.frameInfo.isMainFrame, isLocalPage(message.frameInfo.request.url),
              let body = message.body as? [String: Any], body["type"] as? String == "message",
              let plugin = body["pluginId"] as? String,
              ["MatoStreams", "MatoDevice", "MatoVoice"].contains(plugin) else { return }
        super.userContentController(userContentController, didReceive: message)
    }
}

@objc(MatoDevice)
final class MatoDevice: CAPPlugin, CAPBridgedPlugin {
    let identifier = "MatoDevice"
    let jsName = "MatoDevice"
    let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "open", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "getDeviceState", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "setPush", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "openNotificationSettings", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "setCarPlay", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "consumeConversation", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "routerReady", returnType: CAPPluginReturnPromise)
    ]
    @MainActor var present: ((String) -> Void)?
    @MainActor var onRouterReady: (() -> Void)?
    private let instance: Instance

    @MainActor init(instance: Instance) {
        self.instance = instance
        super.init()
    }

    @MainActor private var activePhone: Bool {
        InstanceStore.current == instance && isLocalPage(webView?.url) &&
            webView?.window?.windowScene?.activationState == .foregroundActive && UIApplication.shared.isProtectedDataAvailable
    }

    override func load() {
        super.load()
        DispatchQueue.main.async {
            for name in [Push.changed, CarPlayAccess.changed] {
                NotificationCenter.default.addObserver(self, selector: #selector(self.deviceChanged), name: name, object: nil)
            }
        }
    }

    @objc private func deviceChanged(_ notification: Notification) {
        notifyListeners("deviceStateChanged", data: [:])
    }

    @MainActor private func resolveState(_ call: CAPPluginCall) async {
        let push = Push.shared
        let permission = await push.permission()
        call.resolve(["permission": permission, "pushEnabled": push.enabled, "pushRegistered": push.registered,
                      "pushStatus": push.message(permission: permission), "carPlayAvailable": CarPlayAccess.isAvailable,
                      "carPlayEnabled": CarPlayAccess.isEnabled])
    }

    @objc func getDeviceState(_ call: CAPPluginCall) {
        Task { @MainActor in await self.resolveState(call) }
    }

    @objc func setPush(_ call: CAPPluginCall) {
        Task { @MainActor in
            guard let enabled = call.getBool("enabled") else { call.reject("Missing push state"); return }
            await Push.shared.setEnabled(enabled)
            await self.resolveState(call)
        }
    }

    @objc func openNotificationSettings(_ call: CAPPluginCall) {
        Task { @MainActor in
            guard let url = URL(string: UIApplication.openNotificationSettingsURLString),
                  await UIApplication.shared.open(url) else { call.reject("Settings unavailable"); return }
            call.resolve()
        }
    }

    @objc func setCarPlay(_ call: CAPPluginCall) {
        Task { @MainActor in
            guard activePhone, let enabled = call.getBool("enabled"), !enabled || call.getString("scope") == "voice"
            else { call.reject("CarPlay unavailable"); return }
            do {
                CarPlayAccess.disable()
                if enabled { try await CarPlayAccess.enable { [weak self] in self?.activePhone == true } }
                await self.resolveState(call)
            } catch { call.reject("CarPlay unavailable") }
        }
    }

    @objc func consumeConversation(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            let id = call.getString("launchId").flatMap(UUID.init(uuidString:))
            call.resolve(["allowed": id.map { AssistantIntentRouter.shared.consumeConversation($0) } ?? false])
        }
    }

    @objc func routerReady(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            self.onRouterReady?()
            call.resolve()
        }
    }

    @objc func open(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard let screen = call.getString("screen"), let present = self.present else {
                call.reject("Screen unavailable")
                return
            }
            present(screen)
            call.resolve()
        }
    }
}

@MainActor extension Instance {
    func updateLogin(_ next: SessionCookie?) throws {
        guard InstanceStore.current == self, UIApplication.shared.isProtectedDataAvailable else { throw APIClient.Failure.changedSession }
        guard next != SessionCookie.read(self) else { return }
        NotificationCenter.default.post(name: MatoVoice.loginChanged, object: nil)
        VoiceCall.current?.stop()
        CarPlayAccess.disable()
        ShareAccess.clear()
        guard SessionCookie.save(next, for: self) else { throw APIClient.Failure.changedSession }
        Push.shared.cookieLost()
        if next != nil {
            Push.shared.sync()
            Task { await ShareAccess.refresh() }
        }
    }

    func session(from cookies: [HTTPCookie]) throws -> SessionCookie {
        guard let item = cookies.first(where: { cookie in
            cookie.name == cookieName && cookie.isHTTPOnly && cookie.path == "/"
                && cookie.domain.lowercased() == origin.host?.lowercased()
                && cookie.value.range(of: #"\A[A-Za-z0-9_-]{1,512}\z"#, options: .regularExpression) != nil
                && (cookie.expiresDate.map { $0 > Date() } ?? true)
        }) else { throw APIClient.Failure.changedSession }
        return SessionCookie(value: item.value, expires: item.expiresDate)
    }
}

// Keep the app's relative API URLs, including media elements and ranged requests.
// Never load an instance's JavaScript or expose the login cookie to the page.
@MainActor final class LocalTransport: NSObject, WKURLSchemeHandler {
    let assets = WebViewAssetHandler(router: CapacitorRouter())
    let instance: Instance
    var offline: (() -> Void)?
    private let network: URLSession
    private var tasks: [ObjectIdentifier: Task<Void, Never>] = [:]

    init(_ instance: Instance) {
        self.instance = instance
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCredentialStorage = nil
        config.urlCache = nil
        config.timeoutIntervalForRequest = 210
        network = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        super.init()
    }

    func shutdown() {
        for task in tasks.values { task.cancel() }
        tasks.removeAll()
        network.invalidateAndCancel()
    }

    func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {
        tasks.removeValue(forKey: ObjectIdentifier(task))?.cancel()
    }

    func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
        guard let url = task.request.url, isLocalPage(url), !url.path.hasPrefix("/_capacitor_"),
              !url.path.contains("\\"), !url.path.split(separator: "/").contains("..") else {
            task.didFailWithError(URLError(.unsupportedURL)); return
        }
        guard url.path.hasPrefix("/api/") else {
            assets.webView(webView, start: task)
            return
        }
        let key = ObjectIdentifier(task)
        tasks[key] = Task {
            defer { tasks[key] = nil }
            do {
                try Task.checkCancellation()
                try await forward(task, url)
            } catch {
                guard !Task.isCancelled else { return }
                task.didFailWithError(URLError(.cannotConnectToHost))
                if url.path == "/api/auth/status" { offline?() }
            }
        }
    }

    private func apiURL(_ local: URL) throws -> URL {
        guard isLocalPage(local), !local.path.contains("\\"), !local.path.split(separator: "/").contains(".."),
              let parts = URLComponents(url: local, resolvingAgainstBaseURL: false),
              let remote = URL(string: instance.origin.absoluteString + parts.percentEncodedPath + (parts.percentEncodedQuery.map { "?" + $0 } ?? "")),
              instance.contains(remote), remote.path.hasPrefix("/api/"), !remote.path.hasPrefix("/api/carplay/"),
              !remote.path.hasPrefix("/api/notifications/native-push/subscriptions") else { throw APIClient.Failure.invalidURL }
        return remote
    }

    func download(_ local: URL) async throws -> (file: URL, filename: String) {
        let remote = try apiURL(local)
        guard InstanceStore.current == instance, UIApplication.shared.isProtectedDataAvailable,
              let cookie = SessionCookie.read(instance) else { throw APIClient.Failure.changedSession }
        var request = URLRequest(url: remote, cachePolicy: .reloadIgnoringLocalCacheData)
        request.setValue("\(instance.cookieName)=\(cookie.value)", forHTTPHeaderField: "Cookie")
        let (file, response) = try await network.download(for: request)
        guard !Task.isCancelled, InstanceStore.current == instance, UIApplication.shared.isProtectedDataAvailable,
              SessionCookie.read(instance) == cookie,
              let http = response as? HTTPURLResponse, http.url == remote, http.statusCode == 200 else {
            try? FileManager.default.removeItem(at: file)
            throw URLError(.badServerResponse)
        }
        return (file, http.suggestedFilename ?? "Datei")
    }

    private func forward(_ task: WKURLSchemeTask, _ local: URL) async throws {
        let source = task.request
        let method = source.httpMethod ?? "GET"
        let read = method == "GET" || method == "HEAD"
        guard InstanceStore.current == instance, UIApplication.shared.isProtectedDataAvailable,
              read || (["POST", "PUT", "PATCH", "DELETE"].contains(method) && source.value(forHTTPHeaderField: "X-MatoLoop-Client") == "ios") else {
            throw APIClient.Failure.invalidURL
        }
        let remote = try apiURL(local)
        let previous = SessionCookie.read(instance)
        var request = URLRequest(url: remote, cachePolicy: .reloadIgnoringLocalCacheData)
        request.httpMethod = method
        if remote.path == "/api/auth/status" { request.timeoutInterval = 10 }
        for name in ["Content-Type", "Accept", "Range", "If-Match", "Idempotency-Key"] {
            request.setValue(source.value(forHTTPHeaderField: name), forHTTPHeaderField: name)
        }
        if !read {
            request.setValue("ios", forHTTPHeaderField: "X-MatoLoop-Client")
            if let body = source.httpBody { request.httpBody = body }
            else if let stream = source.httpBodyStream { request.httpBodyStream = stream }
            else if source.value(forHTTPHeaderField: "X-MatoLoop-Has-Body") == "1" { throw URLError(.requestBodyStreamExhausted) }
        }
        if let previous { request.setValue("\(instance.cookieName)=\(previous.value)", forHTTPHeaderField: "Cookie") }
        let (data, response) = try await network.data(for: request)
        try Task.checkCancellation()
        guard let http = response as? HTTPURLResponse, http.url == remote,
              InstanceStore.current == instance, previous == SessionCookie.read(instance) else { throw APIClient.Failure.changedSession }
        if http.statusCode == 401 {
            // A transfer ticket or a pairing code can expire independently of the login.
            if let payload = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let error = payload["error"] as? [String: Any], let code = error["code"] as? String,
               ["auth.accountDisabled", "auth.notAuthenticated", "auth.sessionExpired", "auth.userMissing"].contains(code) {
                try instance.updateLogin(nil)
            }
        } else if http.statusCode == 204 && (remote.path == "/api/auth/logout" || remote.path == "/api/users/me/password") {
            try instance.updateLogin(nil)
        } else if (200..<300).contains(http.statusCode), method == "POST",
                  ["/api/auth/setup", "/api/auth/login"].contains(remote.path) {
            let cookies = HTTPCookie.cookies(withResponseHeaderFields: ["Set-Cookie": http.value(forHTTPHeaderField: "Set-Cookie") ?? ""], for: remote)
            try instance.updateLogin(instance.session(from: cookies))
        } else if remote.path == "/api/auth/status", previous != nil, http.statusCode == 200,
                  let status = try JSONSerialization.jsonObject(with: data) as? [String: Any], status["authenticated"] as? Bool == false {
            try instance.updateLogin(nil)
        }
        if (200..<300).contains(http.statusCode) {
            let path = remote.path
            if path == "/api/notifications" || (!read && path != "/api/notifications/presence" && (
                path.hasSuffix("/read") || path.hasPrefix("/api/notifications/") ||
                path.hasPrefix("/api/approvals/") || path.hasPrefix("/api/questions/"))) {
                Push.shared.refreshState()
            } else {
                Push.shared.resumeRefresh()
            }
        }
        var headers = ["Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'"]
        for name in ["Content-Type", "Content-Disposition", "ETag", "Accept-Ranges", "Content-Range", "Retry-After"] {
            headers[name] = http.value(forHTTPHeaderField: name)
        }
        if method != "HEAD" { headers["Content-Length"] = String(data.count) }
        guard let reply = HTTPURLResponse(url: local, statusCode: http.statusCode, httpVersion: nil, headerFields: headers) else {
            throw URLError(.badServerResponse)
        }
        task.didReceive(reply)
        if !data.isEmpty { task.didReceive(data) }
        task.didFinish()
    }
}
