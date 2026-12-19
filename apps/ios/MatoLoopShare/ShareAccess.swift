import Foundation
import Security

/// Only this scoped grant crosses into the Share extension, never the app's login cookie.
struct ShareAccess: Codable, Equatable, Sendable {
    struct Grant: Codable, Equatable, Sendable {
        let token: String
        let expiresAt: TimeInterval
        let userId: UUID
        let username: String
    }

    let origin: URL
    let grant: Grant

    private static var query: [String: Any]? {
        guard let group = Bundle.main.object(forInfoDictionaryKey: "MatoLoopAppGroup") as? String,
              group.hasPrefix("group.") else { return nil }
        return [kSecClass as String: kSecClassGenericPassword, kSecAttrAccessGroup as String: group,
                kSecAttrService as String: "MatoLoop.share.v1", kSecAttrAccount as String: "Current login"]
    }

    static var current: Self? {
        guard var query else { return nil }
        query[kSecReturnData as String] = true
        var result: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data, let access = try? JSONDecoder().decode(Self.self, from: data),
              access.origin.scheme == "https", access.grant.expiresAt > Date().timeIntervalSince1970 else { return nil }
        return access
    }

    static func clear() {
        if let query { SecItemDelete(query as CFDictionary) }
    }

    func save() {
        guard var item = Self.query, let data = try? JSONEncoder().encode(self) else { return }
        let attributes: [String: Any] = [kSecValueData as String: data,
                                         kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly]
        let status = SecItemUpdate(item as CFDictionary, attributes as CFDictionary)
        if status == errSecItemNotFound {
            item.merge(attributes) { _, value in value }
            SecItemAdd(item as CFDictionary, nil)
        }
    }
}

final class NoRedirects: NSObject, URLSessionTaskDelegate, Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}
