import AVFoundation
import Foundation
import Security
import UIKit

@MainActor
enum CarPlayAccess {
    enum Failure: LocalizedError {
        case permission, unavailable, disabled, busy, network

        var errorDescription: String? {
            switch self {
            case .permission: "Erlaube den Mikrofonzugriff auf dem iPhone."
            case .unavailable: "CarPlay benötigt iOS 26.4 und ein verfügbares Echtzeitmodell."
            case .disabled: "CarPlay ist nicht eingerichtet oder die Anmeldung ist abgelaufen."
            case .busy: "Der persönliche Chat ist gerade nicht verfügbar."
            case .network: "Die Verbindung zu MatoLoop ist unterbrochen."
            }
        }
    }

    private struct Access: Codable {
        let token: String
        let expiresAt: TimeInterval
        let scope: String
    }

    private struct Binding: Codable {
        let instance: Instance
        let access: Access
        let id: UUID
    }

    private struct Start: Decodable {
        let sessionId: UUID
        let connectionId: UUID
        let transport: String
        let sdpAnswer: String?
    }

    static let changed = Notification.Name("MatoLoop.carPlayAccessChanged")
    private static let preference = "MatoLoop.carPlayBinding.v2"
    private static var generation = UUID()
    private static let key: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "MatoLoop CarPlay",
        kSecAttrAccount as String: "Personal chat"
    ]
    private static let network: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.urlCredentialStorage = nil
        config.httpShouldSetCookies = false
        config.httpCookieStorage = nil
        config.timeoutIntervalForRequest = 8
        config.timeoutIntervalForResource = 45
        return URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
    }()

    private static var current: Binding? {
        guard let id = UserDefaults.standard.string(forKey: preference) else { return nil }
        var query = key
        query[kSecReturnData as String] = true
        var value: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &value) == errSecSuccess,
              let data = value as? Data, let binding = try? JSONDecoder().decode(Binding.self, from: data),
              binding.id.uuidString == id, binding.instance == InstanceStore.current,
              binding.access.scope == "voice", binding.access.expiresAt > Date().timeIntervalSince1970 else { return nil }
        return binding
    }

    static var isEnabled: Bool { current != nil }
    static var isAvailable: Bool {
        guard #available(iOS 26.4, *) else { return false }
        return UIDevice.current.userInterfaceIdiom == .phone
    }

    // Called only from explicit opt-in on the unlocked phone. Never prompt from a car scene.
    static func enable(activePhone: () -> Bool) async throws {
        guard isAvailable, let instance = InstanceStore.current, instance.origin.scheme == "https" else {
            throw Failure.unavailable
        }
        guard activePhone(), let login = SessionCookie.read(instance) else {
            throw Failure.disabled
        }
        let attempt = UUID()
        generation = attempt
        let api = APIClient(origin: instance.origin)
        guard await AVAudioApplication.requestRecordPermission() else {
            throw Failure.permission
        }
        try Task.checkCancellation()
        guard generation == attempt, activePhone(), SessionCookie.read(instance) == login else { throw Failure.disabled }
        let access: Access
        do {
            let data = try await api.post("/api/carplay/access", body: ["enabled": true, "scope": "voice"])
            access = try JSONDecoder().decode(Access.self, from: data)
        } catch { throw Failure.network }
        guard access.token.range(of: #"\A[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\.[A-Za-z0-9_-]{43}\z"#,
                                 options: .regularExpression) != nil else { throw Failure.disabled }
        let binding = Binding(instance: instance, access: access, id: attempt)
        guard !Task.isCancelled, generation == attempt, InstanceStore.current == instance,
              access.scope == "voice", activePhone(), SessionCookie.read(instance) == login,
              access.expiresAt > Date().timeIntervalSince1970 else {
            revoke(binding)
            throw Failure.disabled
        }
        var item = key
        item[kSecValueData as String] = try JSONEncoder().encode(binding)
        item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemDelete(key as CFDictionary)
        guard SecItemAdd(item as CFDictionary, nil) == errSecSuccess else {
            revoke(binding)
            throw Failure.disabled
        }
        UserDefaults.standard.set(attempt.uuidString, forKey: preference)
        NotificationCenter.default.post(name: changed, object: nil)
    }

    static func disable() {
        let previous = current
        generation = UUID()
        UserDefaults.standard.removeObject(forKey: preference)
        SecItemDelete(key as CFDictionary)
        NotificationCenter.default.post(name: changed, object: nil)
        if let previous { revoke(previous) }
    }

    private static func revoke(_ binding: Binding) {
        // Local opt-out is synchronous even offline. Logout also revokes the parent login.
        Task { _ = try? await transmit(binding, "access", method: "DELETE") }
    }

    private static func transmit(_ binding: Binding, _ path: String, method: String, offer: String? = nil) async throws -> Data {
        try Task.checkCancellation()
        let instance = binding.instance
        let url = instance.origin.appendingPathComponent("api/carplay/\(path)")
        guard instance.contains(url), url.path.hasPrefix("/api/carplay/"),
              method == "DELETE" || current?.id == binding.id else { throw Failure.disabled }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        request.httpMethod = method
        request.setValue("CarPlay \(binding.access.token)", forHTTPHeaderField: "Authorization")
        if let offer {
            // The provider negotiation alone may take up to 30 seconds.
            request.timeoutInterval = 40
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONEncoder().encode(["sdp_offer": offer])
        }
        let (data, response) = try await network.data(for: request)
        try Task.checkCancellation()
        guard let response = response as? HTTPURLResponse, response.url == url else { throw Failure.network }
        if method == "DELETE" { return Data() }
        switch response.statusCode {
        case 200...299: return data
        case 401:
            if current?.id == binding.id { disable() }
            throw Failure.disabled
        case 409: throw Failure.busy
        case 422: throw Failure.unavailable
        default: throw Failure.network
        }
    }

    static func startVoice(visible: @escaping () -> Bool) async throws -> VoiceCall {
        try Task.checkCancellation()
        guard visible(), VoiceCall.current == nil, let audioSession = VoiceSession() else { throw Failure.busy }
        guard AVAudioApplication.shared.recordPermission == .granted else { throw Failure.permission }
        guard let binding = current else { throw Failure.disabled }
        let valid = { [id = binding.id] in visible() && current?.id == id }
        let peer = try VoicePeer(attempt: UUID())
        return try await withTaskCancellationHandler {
            var abort: (() -> Void)?
            do {
                let offer = try await peer.offer()
                try Task.checkCancellation()
                // Once submitted, collect even a late connection ID for cleanup. Never attach it
                // if the original template, login or grant disappeared during the request.
                let data = try await Task { @MainActor in
                    guard valid() else { throw Failure.disabled }
                    return try await transmit(binding, "voice", method: "POST", offer: offer)
                }.value
                let start = try JSONDecoder().decode(Start.self, from: data)
                abort = { [id = start.connectionId.uuidString.lowercased()] in
                    Task { _ = try? await transmit(binding, "voice/\(id)", method: "DELETE") }
                }
                try Task.checkCancellation()
                guard valid() else { throw Failure.disabled }
                guard (start.transport == "pcm" && start.sdpAnswer == nil) ||
                      (start.transport == "webrtc" && start.sdpAnswer != nil) else { throw Failure.unavailable }
                let media = try await VoicePeer.negotiated(peer, answer: start.sdpAnswer)
                try Task.checkCancellation()
                let call = try VoiceCall(instance: binding.instance, session: start.sessionId, connection: start.connectionId,
                                         audioSession: audioSession, carPlayToken: binding.access.token, peer: media, valid: valid)
                call.onStartupAbort = abort
                return call
            } catch {
                peer.stop()
                audioSession.release()
                abort?()
                throw error
            }
        } onCancel: {
            Task { @MainActor in
                peer.stop()
                audioSession.release()
            }
        }
    }
}
