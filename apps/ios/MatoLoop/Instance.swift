import Foundation
import Security

struct Instance: Codable, Equatable {
    let origin: URL
    let cookieName: String
    let storeID: UUID

    static func origin(from input: String) -> URL? {
        let text = input.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.contains("\\"), var parts = URLComponents(string: text),
              parts.scheme?.lowercased() == "https", let host = parts.host, !host.isEmpty,
              parts.user == nil, parts.password == nil, parts.query == nil, parts.fragment == nil,
              ["", "/"].contains(parts.percentEncodedPath),
              parts.port.map({ (1...65535).contains($0) }) ?? true else { return nil }
        parts.scheme = "https"
        parts.host = host.lowercased()
        if parts.port == 443 { parts.port = nil }
        parts.path = ""
        return parts.url
    }

    func contains(_ url: URL?) -> Bool {
        url?.scheme?.lowercased() == "https" && url?.host?.lowercased() == origin.host?.lowercased()
            && (url?.port ?? 443) == (origin.port ?? 443) && url?.user == nil && url?.password == nil
    }
}

@MainActor enum InstanceStore {
    private static let key = "MatoLoop.instance.v1"
    static var current: Instance? {
        get { UserDefaults.standard.data(forKey: key).flatMap { try? JSONDecoder().decode(Instance.self, from: $0) } }
        set { UserDefaults.standard.set(newValue.flatMap { try? JSONEncoder().encode($0) }, forKey: key) }
    }
    static var currentURL: URL? { current?.origin }
}

struct SessionCookie: Codable, Equatable {
    let value: String
    let expires: Date?

    static func read(_ instance: Instance) -> Self? {
        var query = key(instance)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess,
              let bytes = item as? Data, let cookie = try? JSONDecoder().decode(Self.self, from: bytes),
              cookie.expires.map({ $0 > Date() }) ?? true else { return nil }
        return cookie
    }

    @discardableResult static func save(_ cookie: Self?, for instance: Instance) -> Bool {
        let query = key(instance)
        guard let cookie, let data = try? JSONEncoder().encode(cookie) else {
            let status = SecItemDelete(query as CFDictionary)
            return status == errSecSuccess || status == errSecItemNotFound
        }
        let status = SecItemUpdate(query as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if status == errSecSuccess { return true }
        guard status == errSecItemNotFound else { return false }
        var item = query
        item[kSecValueData as String] = data
        item[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        return SecItemAdd(item as CFDictionary, nil) == errSecSuccess
    }

    private static func key(_ instance: Instance) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "MatoLoop native session",
         kSecAttrAccount as String: instance.storeID.uuidString]
    }
}

extension ShareAccess {
    @MainActor static func refresh() async {
        guard let instance = InstanceStore.current, let login = SessionCookie.read(instance) else { return }
        if current?.origin == instance.origin { return }
        let api = APIClient(origin: instance.origin)
        guard let data = try? await api.post("/api/ios-share/access", body: [:]),
              let grant = try? JSONDecoder().decode(Grant.self, from: data),
              !Task.isCancelled, InstanceStore.current == instance, SessionCookie.read(instance) == login,
              grant.token.range(of: #"\A[0-9a-f]{32}\.[0-9a-f]{64}\z"#, options: .regularExpression) != nil else { return }
        ShareAccess(origin: instance.origin, grant: grant).save()
    }
}

@MainActor struct APIClient {
    enum Failure: Error { case invalidURL, changedSession, incompatible, http(Int), runActive, voiceActive }
    private struct Conflict: Decodable {
        struct Detail: Decodable { let code: String }
        let error: Detail
    }
    private struct Handshake: Decodable { let service: String; let `protocol`: Int; let sessionCookieName: String }

    private let origin: URL
    private let instance: Instance?
    private let cookie: SessionCookie?
    private static let redirects = NoRedirects()
    private static let transport: URLSession = {
        let options = URLSessionConfiguration.ephemeral
        options.httpShouldSetCookies = false
        options.httpCookieStorage = nil
        options.urlCredentialStorage = nil
        options.urlCache = nil
        options.timeoutIntervalForRequest = 8
        options.timeoutIntervalForResource = 25
        return URLSession(configuration: options)
    }()

    init(origin: URL) {
        self.origin = origin
        instance = InstanceStore.current.flatMap { $0.origin == origin ? $0 : nil }
        cookie = instance.flatMap(SessionCookie.read)
    }

    static func connect(to origin: URL) async throws -> Instance {
        let proposed = Instance(origin: origin, cookieName: "", storeID: UUID())
        let result = try await transmit(proposed, path: "/api/health/ios-client")
        guard let info = try? JSONDecoder().decode(Handshake.self, from: result.0), info.service == "matoloop",
              info.protocol == 1, info.sessionCookieName.range(of: #"\A[A-Za-z0-9_.-]{1,128}\z"#,
                                                               options: .regularExpression) != nil else {
            throw Failure.incompatible
        }
        return Instance(origin: origin, cookieName: info.sessionCookieName, storeID: proposed.storeID)
    }

    func get(_ path: String) async throws -> Data { try await request(path).0 }

    func post(_ path: String, body: [String: Any], siriReply: String? = nil) async throws -> Data {
        try await request(path, method: "POST", body: JSONSerialization.data(withJSONObject: body),
                          type: "application/json", siriReply: siriReply).0
    }

    func json(_ path: String, method: String, body: [String: Any]) async throws -> (Data, HTTPURLResponse) {
        try await request(path, method: method, body: JSONSerialization.data(withJSONObject: body), type: "application/json")
    }

    private func request(_ path: String, method: String = "GET", body: Data? = nil, type: String? = nil,
                         siriReply: String? = nil) async throws
        -> (Data, HTTPURLResponse) {
        guard let instance, instance.origin == origin, let cookie, InstanceStore.current == instance,
              SessionCookie.read(instance) == cookie else { throw Failure.changedSession }
        let result = try await Self.transmit(instance, path: path, method: method, body: body, type: type,
                                             cookie: cookie, siriReply: siriReply)
        guard InstanceStore.current == instance, SessionCookie.read(instance) == cookie else { throw Failure.changedSession }
        return result
    }

    private static func transmit(_ instance: Instance, path: String, method: String = "GET", body: Data? = nil,
                                 type: String? = nil, cookie: SessionCookie? = nil,
                                 siriReply: String? = nil) async throws -> (Data, HTTPURLResponse) {
        guard path.hasPrefix("/api/"), !path.contains("\\"),
              let url = URL(string: path, relativeTo: instance.origin)?.absoluteURL, instance.contains(url),
              url.path.hasPrefix("/api/") else { throw Failure.invalidURL }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        request.httpMethod = method
        request.httpBody = body
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        if method != "GET" && method != "HEAD" { request.setValue("ios", forHTTPHeaderField: "X-MatoLoop-Client") }
        if let siriReply { request.setValue(siriReply, forHTTPHeaderField: "X-MatoLoop-Siri-Reply") }
        if let type { request.setValue(type, forHTTPHeaderField: "Content-Type") }
        if let cookie { request.setValue("\(instance.cookieName)=\(cookie.value)", forHTTPHeaderField: "Cookie") }
        let (data, response) = try await transport.data(for: request, delegate: redirects)
        guard let http = response as? HTTPURLResponse, instance.contains(http.url) else { throw Failure.invalidURL }
        if http.statusCode == 409, let conflict = try? JSONDecoder().decode(Conflict.self, from: data) {
            switch conflict.error.code {
            case "session.runAlreadyActive": throw Failure.runActive
            case "voice.busy": throw Failure.voiceActive
            default: break
            }
        }
        guard (200..<300).contains(http.statusCode) else { throw Failure.http(http.statusCode) }
        return (data, http)
    }
}
