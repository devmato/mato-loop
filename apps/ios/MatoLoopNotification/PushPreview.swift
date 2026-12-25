import CryptoKit
import Foundation
import Security

enum PushPreview {
    struct Content: Codable {
        let title: String
        let body: String
        let category: String
        let action: String?
        let target: [String: String]?
        let refs: [String]?

        var notificationCategory: String {
            if category == "ML_APPROVAL_REVIEW" { return category }
            guard action?.isEmpty == false else { return "" }
            switch category {
            case "ML_APPROVAL", "ML_APPROVAL_SESSION":
                // Older servers sent multi-paragraph details for a separate review sheet.
                let lines = body.components(separatedBy: "\n")
                return body.unicodeScalars.count <= 180 && lines.count <= 4 && !lines.contains("")
                    ? category : "ML_APPROVAL_REVIEW"
            case "ML_MESSAGE", "ML_READ", "ML_QUESTION", "ML_YESNO", "ML_CHOICE_2", "ML_CHOICE_3":
                return category
            default: return ""
            }
        }
    }

    private struct Binding: Codable {
        let subscription: UUID
        let key: Data
    }

    private enum StorageError: Error { case invalidKey, unavailable }

    // Only the preview item uses the App Group. The app's default Keychain stays private.
    private static var query: [String: Any]? {
        guard let group = Bundle.main.object(forInfoDictionaryKey: "MatoLoopAppGroup") as? String,
              group.hasPrefix("group.") else { return nil }
        return [kSecClass as String: kSecClassGenericPassword,
                kSecAttrAccessGroup as String: group,
                kSecAttrService as String: "MatoLoop.push.v1",
                kSecAttrAccount as String: "Current subscription"]
    }

    static func save(key: Data, subscription: UUID) throws {
        guard key.count == 32 else { throw StorageError.invalidKey }
        guard var item = query else { throw StorageError.unavailable }
        let data = try JSONEncoder().encode(Binding(subscription: subscription, key: key))
        let attributes: [String: Any] = [
            kSecValueData as String: data,
            kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        ]
        // Replace the subscription and key together, never retaining keys for old subscriptions.
        let status = SecItemUpdate(item as CFDictionary, attributes as CFDictionary)
        if status == errSecSuccess { return }
        guard status == errSecItemNotFound else { throw StorageError.unavailable }
        item.merge(attributes) { _, value in value }
        guard SecItemAdd(item as CFDictionary, nil) == errSecSuccess else { throw StorageError.unavailable }
    }

    static func clear() {
        guard let query else { return }
        SecItemDelete(query as CFDictionary)
    }

    static func key(for subscription: UUID) -> Data? {
        guard var item = query else { return nil }
        item[kSecReturnData as String] = true
        var result: CFTypeRef?
        guard SecItemCopyMatching(item as CFDictionary, &result) == errSecSuccess,
              let data = result as? Data,
              let binding = try? JSONDecoder().decode(Binding.self, from: data),
              binding.subscription == subscription, binding.key.count == 32 else { return nil }
        return binding.key
    }

    static func decrypt(_ info: [AnyHashable: Any]) -> Content? {
        guard let id = info["subscriptionId"] as? String, let subscription = UUID(uuidString: id),
              id == subscription.uuidString.lowercased(),
              let sealed = info["sealed"] as? String, let data = Data(base64Encoded: sealed),
              let box = try? AES.GCM.SealedBox(combined: data),
              let key = key(for: subscription) else { return nil }
        let aad = Data("MatoLoop.push.v1:\(id)".utf8)
        guard let plaintext = try? AES.GCM.open(box, using: SymmetricKey(data: key), authenticating: aad) else { return nil }
        return try? JSONDecoder().decode(Content.self, from: plaintext)
    }
}
