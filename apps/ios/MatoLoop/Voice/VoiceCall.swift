import ActivityKit
import AVFoundation
import UIKit

enum VoiceError: String, Error {
    case busy = "voice.busy"
    case invalid = "voice.protocolError"
    case microphone = "voice.microphoneFailed"
    case denied = "voice.microphoneDenied"
    case playback = "voice.playbackFailed"
    case overflow = "voice.playbackOverflow"
    case lost = "voice.connectionLost"
}

/// One audio owner, independent of WebKit's suspension. Each socket is single-use.
@MainActor final class VoiceCall: NSObject {
    static private(set) var current: VoiceCall?
    static let control = Notification.Name("MatoLoop.voice.control")
    static let ended = Notification.Name("MatoLoop.voice.ended")
    let instance: Instance
    let connectionID: String
    let carPlay: Bool
    private(set) var sessionID: String
    private(set) var phase = "starting"
    private(set) var muted = false
    private(set) var focus = false
    private let audio: VoiceAudio?
    private let peer: VoicePeer?
    private let audioSession: VoiceSession
    private var pendingPhase: String?
    private var running: Bool { peer?.running ?? audio?.running ?? false }
    private let valid: () -> Bool
    private let network: URLSession
    private let socket: URLSessionWebSocketTask
    private var reader: Task<Void, Never>?
    private var watchdog: Task<Void, Never>?
    private var queuedBytes = 0
    private let startupDeadline = ContinuousClock().now + .seconds(45)
    private var pingPending = false
    private var activity: Activity<VoiceAttributes>?
    private var update: Task<Void, Never>?
    var onPhase: ((String) -> Void)?
    var onEnd: ((Bool) -> Void)?
    var onStartupAbort: (() -> Void)?

    var canRestore: Bool { Self.current === self && valid() }

    var state: [String: Any] {
        ["active": true, "sessionId": sessionID, "connectionId": connectionID,
         "muted": muted, "focus": focus, "phase": phase]
    }

    static func path(_ session: UUID, _ connection: UUID) -> String {
        "/api/sessions/\(session.uuidString.lowercased())/voice/\(connection.uuidString.lowercased())/control"
    }

    init(instance: Instance, session: UUID, connection: UUID, audioSession: VoiceSession, cookie: SessionCookie? = nil,
         carPlayToken: String? = nil, peer: VoicePeer? = nil,
         valid: @escaping () -> Bool) throws {
        guard Self.current == nil else { throw VoiceError.busy }
        guard peer?.failed != true else { throw VoiceError.lost }
        guard InstanceStore.current == instance, valid(),
              let url = URL(string: Self.path(session, connection), relativeTo: instance.origin)?.absoluteURL,
              instance.contains(url), var parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else {
            throw VoiceError.invalid
        }
        parts.scheme = "wss"
        guard let destination = parts.url else { throw VoiceError.invalid }
        var request = URLRequest(url: destination, cachePolicy: .reloadIgnoringLocalCacheData)
        parts.scheme = "https"
        parts.path = ""
        guard let origin = parts.string, !origin.hasSuffix("/") else { throw VoiceError.invalid }
        request.setValue(origin, forHTTPHeaderField: "Origin")
        if let cookie, carPlayToken == nil {
            request.setValue("\(instance.cookieName)=\(cookie.value)", forHTTPHeaderField: "Cookie")
        } else if let carPlayToken, cookie == nil {
            request.setValue("CarPlay \(carPlayToken)", forHTTPHeaderField: "Authorization")
        } else { throw VoiceError.invalid }
        self.instance = instance
        self.audioSession = audioSession
        self.peer = peer
        audio = peer == nil ? VoiceAudio() : nil
        self.valid = valid
        carPlay = carPlayToken != nil
        connectionID = connection.uuidString.lowercased()
        sessionID = session.uuidString.lowercased()
        let config = URLSessionConfiguration.ephemeral
        config.urlCredentialStorage = nil
        config.httpShouldSetCookies = false
        config.httpCookieStorage = nil
        config.urlCache = nil
        let transport = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        network = transport
        socket = transport.webSocketTask(with: request)
        super.init()
        Self.current = self
        for name in [AVAudioSession.interruptionNotification, AVAudioSession.routeChangeNotification,
                     AVAudioSession.mediaServicesWereLostNotification, AVAudioSession.mediaServicesWereResetNotification,
                     UIApplication.didEnterBackgroundNotification, UIApplication.didBecomeActiveNotification,
                     UIApplication.willTerminateNotification] {
            NotificationCenter.default.addObserver(self, selector: #selector(lifecycle(_:)), name: name, object: nil)
        }
        peer?.onConnection = { [weak self] connected in
            guard let self, Self.current === self else { return }
            guard connected else { self.stop(.lost); return }
            if let next = self.pendingPhase {
                do { try self.handle(["phase": next]) }
                catch { self.stop(error as? VoiceError ?? .lost) }
            }
        }
        audio?.onFrame = { [weak self] data in
            guard let self, !self.muted else { return }
            guard let data else { self.stop(.microphone); return }
            if self.queuedBytes + data.count <= 8_000 { self.write(.data(data), bytes: data.count) }
        }
        audio?.onStarted = { [weak self] id in
            guard let self, Self.current === self else { return }
            // Optional diagnostics must never end the call on a failed send.
            self.socket.send(.string("playback_started:\(id)")) { _ in }
        }
        audio?.onDrained = { [weak self] id in self?.write(.string("playback_done:\(id)")) }
        socket.maximumMessageSize = 64 * 1024
        socket.resume()
        write(.string("heartbeat"))
        reader = Task { [weak self] in await self?.receive() }
        watchdog = Task { [weak self] in
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(5)) } catch { return }
                self?.check()
            }
        }
    }

    @objc private nonisolated func lifecycle(_ notification: Notification) {
        let name = notification.name
        if name == AVAudioSession.routeChangeNotification {
            let reason = notification.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
            guard reason == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue ||
                    reason == AVAudioSession.RouteChangeReason.noSuitableRouteForCategory.rawValue else { return }
        }
        Task { @MainActor [weak self] in
            guard let self, Self.current === self else { return }
            if name == UIApplication.didBecomeActiveNotification {
                if !valid() { stop() }
            } else if name == UIApplication.didEnterBackgroundNotification {
                if !carPlay && phase == "starting" { stop() }
            } else {
                // Calls, unplugged headsets and media resets must not restart a microphone or reroute private audio.
                stop()
            }
        }
    }

    private func check() {
        guard Self.current === self else { return }
        let healthy = phase == "starting" ? ContinuousClock().now < startupDeadline : running
        guard valid(), !pingPending, healthy else { stop(.lost); return }
        pingPending = true
        socket.sendPing { [weak self] error in
            DispatchQueue.main.async {
                self?.pingPending = false
                if error != nil { self?.stop(.lost) }
            }
        }
        write(.string("heartbeat"))
    }

    private func write(_ message: URLSessionWebSocketTask.Message, bytes: Int = 0) {
        guard Self.current === self else { return }
        queuedBytes += bytes
        socket.send(message) { [weak self] error in
            DispatchQueue.main.async {
                self?.queuedBytes -= bytes
                if error != nil { self?.stop(.lost) }
            }
        }
    }

    private func receive() async {
        do {
            while Self.current === self {
                let message = try await socket.receive()
                guard Self.current === self else { return }
                switch message {
                case .data(let data):
                    guard let audio else { throw VoiceError.invalid }
                    try audio.play(data)
                case .string(let text):
                    guard let event = try? JSONSerialization.jsonObject(with: Data(text.utf8)) as? [String: Any]
                    else { throw VoiceError.invalid }
                    try handle(event)
                @unknown default: throw VoiceError.invalid
                }
            }
        } catch { stop(error as? VoiceError ?? .lost) }
    }

    private func playbackID(_ event: [String: Any]) -> String? {
        guard let id = event["playbackId"] as? String,
              id.range(of: #"\A[0-9a-f]{32}\z"#, options: .regularExpression) != nil else { return nil }
        return id
    }

    private func handle(_ event: [String: Any]) throws {
        if let action = event["audio"] as? String {
            guard let audio else { throw VoiceError.invalid }
            if action == "clear" { audio.clear(); return }
            guard action == "done", let id = playbackID(event) else { throw VoiceError.invalid }
            audio.done(id)
            return
        }
        if event["type"] as? String == "playback.trace" {
            if let id = playbackID(event) { audio?.beginTrace(id) }
            return
        }
        if event["errorCode"] is String || ["ended", "closing"].contains(event["phase"] as? String ?? "") {
            emit(event)
            stop(failed: event["errorCode"] is String)
            return
        }
        if let next = event["phase"] as? String, next != phase {
            guard ["listening", "thinking", "speaking"].contains(next) else { throw VoiceError.invalid }
            if phase == "starting" {
                // ICE/DTLS and authenticated backend initialization can finish in either order.
                if peer?.failed == true { throw VoiceError.lost }
                if let peer, !peer.connected { pendingPhase = next; return }
                pendingPhase = nil
                guard valid(), carPlay || UIApplication.shared.applicationState == .active,
                      AVAudioApplication.shared.recordPermission == .granted else { throw VoiceError.denied }
                do {
                    try audioSession.activate()
                    if let peer { try peer.start(muted: muted) }
                    else { try audio?.start(muted: muted) }
                } catch { throw VoiceError.microphone }
                onStartupAbort = nil
            }
            phase = next
            onPhase?(next)
            publishActivity()
        }
        if event["type"] as? String == "focus", let enabled = event["enabled"] as? Bool {
            focus = enabled
            publishActivity()
        }
        if event["type"] as? String == "session.changed" {
            guard let id = event["sessionId"] as? String, UUID(uuidString: id) != nil else { throw VoiceError.invalid }
            sessionID = id
        }
        emit(event)
    }

    private func emit(_ event: [String: Any]) {
        var data = event
        data["connectionId"] = connectionID
        NotificationCenter.default.post(name: Self.control, object: self, userInfo: data)
    }

    func send(_ message: [String: Any]) throws {
        guard Self.current === self, valid() else { throw VoiceError.lost }
        switch message["type"] as? String {
        case "interrupt":
            audio?.cancelTrace()
            write(.string("interrupt"))
            return
        case "session.switch":
            guard let id = message["sessionId"] as? String, UUID(uuidString: id) != nil else { throw VoiceError.invalid }
        case "focus": guard message["enabled"] is Bool else { throw VoiceError.invalid }
        default: throw VoiceError.invalid
        }
        let data = try JSONSerialization.data(withJSONObject: message)
        guard data.count <= 1024 else { throw VoiceError.invalid }
        write(.string(String(decoding: data, as: UTF8.self)))
    }

    func mute(_ value: Bool) {
        guard Self.current === self, value != muted else { return }
        guard valid(), phase == "starting" || running else { stop(.lost); return }
        if phase != "starting" {
            peer?.setMuted(value)
            do { try audio?.setMuted(value) } catch { stop(.microphone); return }
        }
        muted = value
        emit(["type": "muted", "muted": value, "enabled": value])
        onPhase?(phase)
        publishActivity()
    }

    func stop(_ error: VoiceError? = nil, failed: Bool = false) {
        guard Self.current === self else { return }
        Self.current = nil
        NotificationCenter.default.removeObserver(self)
        reader?.cancel()
        watchdog?.cancel()
        peer?.stop()
        audio?.stop()
        audioSession.release()
        socket.cancel(with: .normalClosure, reason: nil)
        network.invalidateAndCancel()
        onStartupAbort?()
        onStartupAbort = nil
        update?.cancel()
        if let activity { Task { await activity.end(nil, dismissalPolicy: .immediate) } }
        if let error { emit(["phase": "ended", "errorCode": error.rawValue]) }
        NotificationCenter.default.post(name: Self.ended, object: self, userInfo: ["connectionId": connectionID])
        onEnd?(failed || error != nil)
    }

    private func publishActivity() {
        guard !carPlay, phase != "starting", Self.current === self else { return }
        let state = VoiceAttributes.ContentState(phase: phase, muted: muted, focus: focus)
        let content = ActivityContent(state: state, staleDate: nil)
        if let activity {
            update?.cancel()
            update = Task { if !Task.isCancelled { await activity.update(content) } }
        } else if ActivityAuthorizationInfo().areActivitiesEnabled {
            activity = try? Activity.request(attributes: VoiceAttributes(), content: content, pushType: nil)
        }
    }

    static func clearOrphans() {
        for old in Activity<VoiceAttributes>.activities where old.id != current?.activity?.id {
            Task { await old.end(nil, dismissalPolicy: .immediate) }
        }
    }

    static func perform(_ action: String, id: String) {
        guard let call = current, call.activity?.attributes.id == id else { clearOrphans(); return }
        switch action {
        case "mute", "unmute": call.mute(action == "mute")
        case "focus", "unfocus": try? call.send(["type": "focus", "enabled": action == "focus"])
        case "end": call.stop()
        default: break
        }
    }
}
