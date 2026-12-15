import Capacitor
import Foundation
import UIKit

@objc(MatoStreams)
final class MatoStreams: CAPPlugin, CAPBridgedPlugin {
    let identifier = "MatoStreams"
    let jsName = "MatoStreams"
    let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "connect", returnType: CAPPluginReturnCallback),
        CAPPluginMethod(name: "send", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "close", returnType: CAPPluginReturnPromise)
    ]

    private let instance: Instance
    @MainActor private var active = true
    @MainActor private var paused = false
    @MainActor private var streams: [String: MobileStream] = [:]

    init(instance: Instance) {
        self.instance = instance
        super.init()
        NotificationCenter.default.addObserver(self, selector: #selector(background(_:)),
                                               name: UIApplication.didEnterBackgroundNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(foreground(_:)),
                                               name: UIApplication.didBecomeActiveNotification, object: nil)
    }

    // Capacitor invokes these methods on its serial bridge queue. Preserve call order on main.
    @objc func connect(_ call: CAPPluginCall) {
        call.keepAlive = true
        DispatchQueue.main.async { self.start(call) }
    }

    @MainActor private func start(_ call: CAPPluginCall) {
        guard let id = call.callbackId, !id.isEmpty, streams[id] == nil else {
            call.keepAlive = false
            call.resolve(["type": "close", "code": 1006])
            return
        }
        guard active,
              let page = webView?.url, page.scheme == "capacitor", page.host == "localhost", page.port == nil,
              let kind = call.getString("kind"), ["ws", "sse"].contains(kind),
              let path = call.getString("path"), path.hasPrefix("/api/"), !path.contains("\\"),
              let parts = URLComponents(string: path), parts.fragment == nil,
              parts.percentEncodedPath.range(of: #"%(2f|5c|25|00)"#, options: [.regularExpression, .caseInsensitive]) == nil,
              !parts.path.split(separator: "/").contains(where: { $0 == "." || $0 == ".." }),
              let url = URL(string: path, relativeTo: instance.origin)?.absoluteURL,
              instance.contains(url), url.path.hasPrefix("/api/"),
              InstanceStore.current == instance, let cookie = SessionCookie.read(instance) else {
            finish(call, code: 4401)
            return
        }
        let stream = MobileStream(instance: instance, cookie: cookie, url: url, socket: kind == "ws", call: call)
        streams[id] = stream
        stream.onClose = { [weak self] code in self?.finish(call, code: code) }
        if !paused { stream.start() }
    }

    @objc func send(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            guard let id = call.getString("id"), let stream = self.streams[id] else {
                call.reject("Stream closed")
                return
            }
            stream.send(call)
        }
    }

    @objc func close(_ call: CAPPluginCall) {
        DispatchQueue.main.async {
            if let id = call.getString("id") { self.streams[id]?.stop(1000) }
            call.resolve()
        }
    }

    @MainActor private func finish(_ call: CAPPluginCall, code: Int) {
        streams.removeValue(forKey: call.callbackId)
        call.keepAlive = false
        call.resolve(["type": "close", "code": code])
        bridge?.releaseCall(call)
    }

    @MainActor @objc private func background(_ notification: Notification) {
        paused = true
        for stream in streams.values { stream.pause() }
    }

    @MainActor @objc private func foreground(_ notification: Notification) {
        paused = false
        for stream in streams.values { stream.start() }
    }

    @MainActor func shutdown() {
        active = false
        NotificationCenter.default.removeObserver(self)
        for stream in streams.values { stream.stop(1001) }
    }
}

@MainActor private final class MobileStream: NSObject, URLSessionWebSocketDelegate {
    let instance: Instance
    let cookie: SessionCookie
    let url: URL
    let isSocket: Bool
    let call: CAPPluginCall
    var onClose: ((Int) -> Void)?
    private var socket: URLSessionWebSocketTask?
    private var eventTask: URLSessionDataTask?
    private var reader: Task<Void, Never>?
    private var lastID = ""
    private var retry = 3000
    private var session: URLSession!

    init(instance: Instance, cookie: SessionCookie, url: URL, socket: Bool, call: CAPPluginCall) {
        self.instance = instance
        self.cookie = cookie
        self.url = url
        isSocket = socket
        self.call = call
        super.init()
        let options = URLSessionConfiguration.ephemeral
        options.httpCookieStorage = nil
        options.httpShouldSetCookies = false
        options.urlCredentialStorage = nil
        options.urlCache = nil
        options.timeoutIntervalForRequest = 210 // Browser relay startup can wait for a tool lock.
        session = URLSession(configuration: options, delegate: self, delegateQueue: nil)
    }

    nonisolated func urlSession(_ session: URLSession, task: URLSessionTask,
                                willPerformHTTPRedirection response: HTTPURLResponse,
                                newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    private func authorized() -> Bool {
        guard onClose != nil else { return false }
        guard InstanceStore.current == instance, SessionCookie.read(instance) == cookie else {
            stop(4401)
            return false
        }
        return true
    }

    private func request() -> URLRequest {
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        request.setValue("\(instance.cookieName)=\(cookie.value)", forHTTPHeaderField: "Cookie")
        return request
    }

    func start() {
        guard reader == nil, socket == nil, authorized() else { return }
        if isSocket {
            guard var components = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return stop(1006) }
            components.scheme = "wss"
            guard let destination = components.url else { return stop(1006) }
            var handshake = request()
            handshake.url = destination
            handshake.setValue(instance.origin.absoluteString, forHTTPHeaderField: "Origin")
            socket = session.webSocketTask(with: handshake)
            socket?.maximumMessageSize = 8 * 1024 * 1024
            socket?.resume()
        } else {
            reader = Task { await self.readEvents() }
        }
    }

    func pause() {
        if isSocket { return stop(1001) }
        reader?.cancel()
        reader = nil
        eventTask?.cancel()
        eventTask = nil
        call.resolve(["type": "retry"])
    }

    func stop(_ code: Int) {
        guard let finish = onClose else { return }
        onClose = nil
        reader?.cancel()
        reader = nil
        socket?.cancel(with: code == 1000 ? .normalClosure : .goingAway, reason: nil)
        socket = nil
        session.invalidateAndCancel()
        finish(code)
    }

    func send(_ call: CAPPluginCall) {
        guard authorized(), let socket, let data = call.getString("data") else {
            call.reject("Stream closed")
            return
        }
        let message: URLSessionWebSocketTask.Message
        if call.getBool("binary") == true {
            guard let bytes = Data(base64Encoded: data) else { return call.reject("Invalid frame") }
            message = .data(bytes)
        } else {
            message = .string(data)
        }
        Task { @MainActor in
            do { try await socket.send(message) }
            catch { stop(1006) }
            call.resolve()
        }
    }

    nonisolated func urlSession(_ session: URLSession, webSocketTask task: URLSessionWebSocketTask,
                                didOpenWithProtocol _: String?) {
        DispatchQueue.main.async {
            guard self.authorized() else { return }
            self.call.resolve(["type": "open"])
            self.reader = Task {
                do {
                    while !Task.isCancelled {
                        let message = try await task.receive()
                        guard self.authorized() else { return }
                        switch message {
                        case .string(let text): self.call.resolve(["type": "text", "data": text])
                        case .data(let data): self.call.resolve(["type": "binary", "data": data.base64EncodedString()])
                        @unknown default: self.stop(1006)
                        }
                    }
                } catch {
                    self.socketClosed(task)
                }
            }
        }
    }

    private func socketClosed(_ task: URLSessionWebSocketTask) {
        stop(task.closeCode == .invalid ? 1006 : task.closeCode.rawValue)
    }

    nonisolated func urlSession(_ session: URLSession, webSocketTask task: URLSessionWebSocketTask,
                                didCloseWith closeCode: URLSessionWebSocketTask.CloseCode, reason: Data?) {
        DispatchQueue.main.async { self.stop(closeCode.rawValue) }
    }

    nonisolated func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        // A failed handshake never starts the receive loop.
        guard let task = task as? URLSessionWebSocketTask else { return }
        DispatchQueue.main.async { self.socketClosed(task) }
    }

    private func readEvents() async {
        while !Task.isCancelled && authorized() {
            var get = request()
            get.setValue("text/event-stream", forHTTPHeaderField: "Accept")
            if !lastID.isEmpty { get.setValue(lastID, forHTTPHeaderField: "Last-Event-ID") }
            do {
                let (bytes, response) = try await session.bytes(for: get, delegate: self)
                defer { bytes.task.cancel() }
                guard !Task.isCancelled, authorized() else { return }
                eventTask = bytes.task
                guard let http = response as? HTTPURLResponse, http.statusCode == 200,
                      instance.contains(http.url), http.mimeType == "text/event-stream" else { return stop(1006) }
                call.resolve(["type": "open"])
                try await readBlocks(bytes)
            } catch {
                if Task.isCancelled { return }
            }
            guard !Task.isCancelled, authorized() else { return }
            call.resolve(["type": "retry"])
            try? await Task.sleep(for: .milliseconds(retry))
        }
    }

    // AsyncBytes.lines can omit empty lines. Frame complete SSE records off-main, preserving
    // blank delimiters and arbitrary UTF-8 boundaries without bridging individual bytes.
    private nonisolated func readBlocks(_ bytes: URLSession.AsyncBytes) async throws {
        var line = [UInt8]()
        var lines = [String]()
        var cr = false
        var first = true
        var size = 0
        for try await byte in bytes {
            if cr && byte == 10 { cr = false; continue }
            cr = byte == 13
            size += 1
            guard size <= 16 * 1024 * 1024 else { throw URLError(.dataLengthExceedsMaximum) }
            if !cr && byte != 10 { line.append(byte); continue }
            var field = String(decoding: line, as: UTF8.self)
            if first && field.first == "\u{FEFF}" { field.removeFirst() }
            first = false
            line.removeAll(keepingCapacity: true)
            if field.isEmpty {
                try Task.checkCancellation()
                await deliver(lines)
                lines.removeAll(keepingCapacity: true)
                size = 0
            } else if !field.hasPrefix(":") { lines.append(field) }
        }
    }

    private func deliver(_ lines: [String]) {
        guard !Task.isCancelled, authorized() else { return }
        var name = "message"
        var data = [String]()
        for line in lines {
            let pair = line.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false)
            var value = pair.count == 2 ? String(pair[1]) : ""
            if value.first == " " { value.removeFirst() }
            switch pair[0] {
            case "event": name = value.isEmpty ? "message" : value
            case "data": data.append(value)
            case "id" where !value.contains("\0"): lastID = value
            case "retry": if let delay = Int(value), delay >= 0 { retry = min(max(delay, 250), 60000) }
            default: break
            }
        }
        if !data.isEmpty {
            call.resolve(["type": "event", "name": name, "data": data.joined(separator: "\n"), "lastEventId": lastID])
        }
    }
}
