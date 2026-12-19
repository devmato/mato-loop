import AVFoundation
import Foundation
import Security
import Speech
import UIKit

private final class CarPlayTransport: NSObject, URLSessionTaskDelegate, Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

@MainActor
enum CarPlayAccess {
    enum Failure: LocalizedError {
        case permission, unavailable, disabled, busy, network

        var errorDescription: String? {
            switch self {
            case .permission: "Mikrofon und Spracherkennung müssen erlaubt sein."
            case .unavailable: "CarPlay benötigt iOS 26.4 und deutsche Spracherkennung auf diesem Gerät."
            case .disabled: "CarPlay ist nicht eingerichtet oder die Anmeldung ist abgelaufen."
            case .busy: "Der persönliche Chat ist gerade nicht verfügbar."
            case .network: "Die Verbindung zu MatoLoop ist unterbrochen."
            }
        }
    }

    private struct Access: Codable {
        let token: String
        let expiresAt: TimeInterval
    }

    private struct Binding: Codable {
        let instance: Instance
        let access: Access
        let id: UUID
    }

    private struct Accepted: Decodable { let runId: UUID }
    private struct Result: Decodable { let status: String; let answer: String? }

    static let changed = Notification.Name("MatoLoop.carPlayAccessChanged")
    private static let preference = "MatoLoop.carPlayBinding.v1"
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
        config.timeoutIntervalForResource = 15
        return URLSession(configuration: config, delegate: CarPlayTransport(), delegateQueue: nil)
    }()

    private static var current: Binding? {
        guard let id = UserDefaults.standard.string(forKey: preference) else { return nil }
        var query = key
        query[kSecReturnData as String] = true
        var value: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &value) == errSecSuccess,
              let data = value as? Data, let binding = try? JSONDecoder().decode(Binding.self, from: data),
              binding.id.uuidString == id, binding.instance == InstanceStore.current,
              binding.access.expiresAt > Date().timeIntervalSince1970 else { return nil }
        return binding
    }

    static var isEnabled: Bool { current != nil }
    static var isAvailable: Bool {
        guard #available(iOS 26.4, *) else { return false }
        return UIDevice.current.userInterfaceIdiom == .phone
    }

    // Called only from explicit opt-in on the unlocked phone. Never prompt from a car scene.
    static func enable() async throws {
        guard isAvailable, let instance = InstanceStore.current, instance.origin.scheme == "https" else {
            throw Failure.unavailable
        }
        guard UIApplication.shared.isProtectedDataAvailable, let login = SessionCookie.read(instance) else {
            throw Failure.disabled
        }
        let attempt = UUID()
        generation = attempt
        let api = APIClient(origin: instance.origin)
        let authorized = await withCheckedContinuation { continuation in
            SFSpeechRecognizer.requestAuthorization { continuation.resume(returning: $0 == .authorized) }
        }
        guard generation == attempt, authorized, await AVAudioApplication.requestRecordPermission() else {
            throw Failure.permission
        }
        guard SFSpeechRecognizer(locale: Locale(identifier: "de-DE"))?.supportsOnDeviceRecognition == true,
              AVSpeechSynthesisVoice(language: "de-DE") != nil else { throw Failure.unavailable }
        try Task.checkCancellation()
        guard generation == attempt, UIApplication.shared.applicationState != .background,
              UIApplication.shared.isProtectedDataAvailable, SessionCookie.read(instance) == login else { throw Failure.disabled }
        let access: Access
        do {
            let data = try await api.post("/api/carplay/access", body: ["enabled": true])
            access = try JSONDecoder().decode(Access.self, from: data)
        } catch { throw Failure.network }
        guard access.token.range(of: #"\A[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}\.[A-Za-z0-9_-]{43}\z"#,
                                 options: .regularExpression) != nil else { throw Failure.disabled }
        let binding = Binding(instance: instance, access: access, id: attempt)
        guard !Task.isCancelled, generation == attempt, InstanceStore.current == instance,
              UIApplication.shared.isProtectedDataAvailable, SessionCookie.read(instance) == login,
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

    private static func transmit(_ binding: Binding, _ path: String, method: String, body: Data? = nil) async throws -> Data {
        try Task.checkCancellation()
        let instance = binding.instance
        let url = instance.origin.appendingPathComponent("api/carplay/\(path)")
        guard instance.contains(url), url.path.hasPrefix("/api/carplay/"),
              method == "DELETE" || current?.id == binding.id else { throw Failure.disabled }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        request.httpMethod = method
        request.httpBody = body
        request.setValue("CarPlay \(binding.access.token)", forHTTPHeaderField: "Authorization")
        if body != nil { request.setValue("application/json", forHTTPHeaderField: "Content-Type") }
        let (data, response) = try await network.data(for: request)
        try Task.checkCancellation()
        guard let response = response as? HTTPURLResponse, response.url == url else { throw Failure.network }
        if method == "DELETE" { return Data() }
        guard current?.id == binding.id else { throw Failure.disabled }
        switch response.statusCode {
        case 200...299: return data
        case 401: disable(); throw Failure.disabled
        case 409: throw Failure.busy
        default: throw Failure.network
        }
    }

    static func ask(_ content: String) async throws -> NativeAssistant.Outcome {
        guard let binding = current else { throw Failure.disabled }
        let body = try JSONEncoder().encode(["content": content])
        // Never replay an ambiguous send, even after connectivity returns.
        let accepted = try await transmit(binding, "turns", method: "POST", body: body)
        let id = try JSONDecoder().decode(Accepted.self, from: accepted).runId
        let clock = ContinuousClock()
        let deadline = clock.now + .seconds(45)
        while clock.now < deadline {
            try await Task.sleep(for: .seconds(1))
            let data = try await transmit(binding, "turns/\(id.uuidString.lowercased())", method: "GET")
            let result = try JSONDecoder().decode(Result.self, from: data)
            switch result.status {
            case "pending": continue
            case "approval": return .approval
            case "input": return .input
            case "unspoken": return .longAnswer
            case "answer":
                // Skip phone hand-offs and sensitive prompts, even if returned as ordinary answer text.
                let excluded = ["phone", "handy", "telefon", "öffne die app", "open the app", "freigabe",
                                "approval", "passwort", "password", "einmalcode", "zugangsdaten"]
                guard let answer = result.answer, !answer.isEmpty, answer.count <= 800,
                      !excluded.contains(where: { answer.localizedCaseInsensitiveContains($0) }) else { return .longAnswer }
                return .answer(answer)
            default: return .failed
            }
        }
        return .continuing
    }
}
