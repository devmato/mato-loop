import Foundation
import UserNotifications

final class NotificationService: UNNotificationServiceExtension {
    private let lock = NSLock()
    private var completion: ((UNNotificationContent?) -> Void)?

    override func didReceive(_ request: UNNotificationRequest,
                             withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void) {
        let original = request.content
        lock.withLock {
            completion = { contentHandler($0 ?? original) }
        }
        guard let preview = PushPreview.decrypt(original.userInfo),
              let content = original.mutableCopy() as? UNMutableNotificationContent else {
            finish(nil)
            return
        }
        content.title = preview.title
        content.body = preview.body
        let categories = ["ML_MESSAGE", "ML_READ", "ML_QUESTION", "ML_YESNO", "ML_APPROVAL", "ML_APPROVAL_SESSION"]
        content.categoryIdentifier = preview.category == "ML_APPROVAL_REVIEW" || (preview.action?.isEmpty == false && categories.contains(preview.category))
            ? preview.category : ""
        finish(content)
    }

    override func serviceExtensionTimeWillExpire() {
        finish(nil)
    }

    private func finish(_ content: UNNotificationContent?) {
        let handler = lock.withLock {
            defer { completion = nil }
            return completion
        }
        handler?(content)
    }
}
