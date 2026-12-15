import UIKit
import UniformTypeIdentifiers

final class ShareViewController: UIViewController {
    private let status = UILabel()
    private let save = UIButton(type: .system)
    private let close = UIButton(type: .system)
    private var saving = false
    private var saved = false

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .systemBackground
        status.text = "Speichere die Inhalte als Entwurf. Öffne danach MatoLoop → Geteilte Inhalte, um sie zu prüfen und zu senden."
        status.numberOfLines = 0
        status.font = .preferredFont(forTextStyle: .body)
        status.adjustsFontForContentSizeCategory = true
        save.setTitle("Als Entwurf speichern", for: .normal)
        close.setTitle("Abbrechen", for: .normal)
        save.addTarget(self, action: #selector(storeDraft), for: .touchUpInside)
        close.addTarget(self, action: #selector(finish), for: .touchUpInside)
        let stack = UIStackView(arrangedSubviews: [status, save, close])
        stack.axis = .vertical
        stack.spacing = 18
        stack.translatesAutoresizingMaskIntoConstraints = false
        let scroll = UIScrollView()
        scroll.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(scroll)
        scroll.addSubview(stack)
        NSLayoutConstraint.activate([
            scroll.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            scroll.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor),
            scroll.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            stack.topAnchor.constraint(equalTo: scroll.contentLayoutGuide.topAnchor, constant: 24),
            stack.bottomAnchor.constraint(equalTo: scroll.contentLayoutGuide.bottomAnchor, constant: -24),
            stack.leadingAnchor.constraint(equalTo: scroll.contentLayoutGuide.leadingAnchor, constant: 24),
            stack.trailingAnchor.constraint(equalTo: scroll.contentLayoutGuide.trailingAnchor, constant: -24),
            stack.widthAnchor.constraint(equalTo: scroll.frameLayoutGuide.widthAnchor, constant: -48),
        ])
    }

    @objc private func storeDraft() {
        guard !saving, !saved else { return }
        saving = true
        save.isEnabled = false
        close.isEnabled = false
        status.text = "Entwurf wird gespeichert …"
        Task {
            do {
                let inputs = extensionContext?.inputItems as? [NSExtensionItem] ?? []
                try await ShareStager.stage(inputs)
                saved = true
                status.text = "Entwurf gespeichert. Öffne MatoLoop → Geteilte Inhalte. Es wurde noch nichts gesendet."
                save.isHidden = true
                close.setTitle("Fertig", for: .normal)
            } catch {
                status.text = (error as? ShareInbox.Failure)?.userMessage ?? ShareInbox.Failure.invalid.userMessage
                save.isEnabled = true
            }
            saving = false
            close.isEnabled = true
        }
    }

    @objc private func finish() {
        guard !saving else { return }
        if saved {
            extensionContext?.completeRequest(returningItems: nil, completionHandler: nil)
        } else {
            extensionContext?.cancelRequest(withError: CocoaError(.userCancelled))
        }
    }
}

@MainActor
private enum ShareStager {
    static func stage(_ inputs: [NSExtensionItem]) async throws {
        let providers = inputs.flatMap { $0.attachments ?? [] }
        let fallback = inputs.compactMap { item -> String? in
            guard item.attachments?.isEmpty ?? true else { return nil }
            return item.attributedContentText?.string
        }.filter { !$0.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        let count = providers.count + fallback.count
        guard count > 0 else { throw ShareInbox.Failure.invalid }
        guard count <= ShareInbox.maximumItems else { throw ShareInbox.Failure.tooMany }
        let root = try ShareInbox.root()
        removeAbandonedStaging(in: root)
        guard try ShareInbox.folders(in: root).count < ShareInbox.maximumDrafts else { throw ShareInbox.Failure.full }
        let id = UUID()
        let staging = root.appendingPathComponent(".\(id.uuidString).staging", isDirectory: true)
        try FileManager.default.createDirectory(at: staging, withIntermediateDirectories: false,
                                                attributes: [.protectionKey: FileProtectionType.complete])
        defer { try? FileManager.default.removeItem(at: staging) }

        var items: [ShareInbox.Item] = []
        var remaining = ShareInbox.maximumBytes
        for (index, provider) in providers.enumerated() {
            let item = try await load(provider, destination: ShareInbox.file(in: staging, at: index), remaining: remaining)
            remaining -= item.byteCount ?? 0
            items.append(item)
        }
        for text in fallback {
            guard text.utf8.count <= ShareInbox.maximumTextBytes else { throw ShareInbox.Failure.tooLarge }
            items.append(.init(kind: .text, value: text, byteCount: nil, mimeType: nil))
        }
        let draft = ShareInbox.Draft(id: id, createdAt: Date(), items: items)
        try ShareInbox.validate(draft, in: staging)
        let manifest = try JSONEncoder().encode(draft)
        guard manifest.count <= ShareInbox.maximumManifestBytes else { throw ShareInbox.Failure.tooLarge }
        try manifest.write(to: staging.appendingPathComponent("manifest.json"), options: [.atomic, .completeFileProtection])
        guard try ShareInbox.folders(in: root).count < ShareInbox.maximumDrafts else { throw ShareInbox.Failure.full }
        try FileManager.default.moveItem(at: staging, to: ShareInbox.folder(for: id))
    }

    private static func removeAbandonedStaging(in root: URL) {
        let keys: Set<URLResourceKey> = [.isDirectoryKey, .isSymbolicLinkKey, .creationDateKey]
        let entries = try? FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: Array(keys))
        for url in entries ?? [] {
            let name = url.lastPathComponent
            guard name.hasPrefix("."), name.hasSuffix(".staging"),
                  UUID(uuidString: String(name.dropFirst().dropLast(".staging".count))) != nil,
                  let info = try? url.resourceValues(forKeys: keys), info.isDirectory == true,
                  info.isSymbolicLink == false, let created = info.creationDate,
                  Date().timeIntervalSince(created) > 86_400 else { continue }
            try? FileManager.default.removeItem(at: url)
        }
    }

    private static func load(_ provider: NSItemProvider, destination: URL, remaining: Int) async throws -> ShareInbox.Item {
        let types = provider.registeredTypeIdentifiers.compactMap { UTType($0) }
        let name = provider.suggestedName
        if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
            return try await withCheckedThrowingContinuation { continuation in
                provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, error in
                    do {
                        if let error { throw error }
                        guard let url = item as? URL, url.isFileURL else { throw ShareInbox.Failure.invalid }
                        let access = url.startAccessingSecurityScopedResource()
                        defer { if access { url.stopAccessingSecurityScopedResource() } }
                        let type = UTType(filenameExtension: url.pathExtension) ?? .data
                        continuation.resume(returning: try stageFile(url, to: destination, name: url.lastPathComponent,
                                                                   type: type, remaining: remaining))
                    } catch { continuation.resume(throwing: error) }
                }
            }
        }
        if let type = types.first(where: { $0.conforms(to: .image) || $0.conforms(to: .pdf) }) {
            return try await loadFile(provider, type: type, name: name, destination: destination, remaining: remaining)
        }
        if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
            return try await withCheckedThrowingContinuation { continuation in
                provider.loadItem(forTypeIdentifier: UTType.url.identifier, options: nil) { item, error in
                    if let error { continuation.resume(throwing: error); return }
                    guard let candidate = (item as? URL)?.absoluteString ?? (item as? String),
                          let url = ShareInbox.webURL(candidate), url.absoluteString.utf8.count <= ShareInbox.maximumTextBytes else {
                        continuation.resume(throwing: ShareInbox.Failure.invalid)
                        return
                    }
                    continuation.resume(returning: .init(kind: .url, value: url.absoluteString, byteCount: nil, mimeType: nil))
                }
            }
        }
        if provider.canLoadObject(ofClass: NSString.self) {
            return try await withCheckedThrowingContinuation { continuation in
                provider.loadObject(ofClass: NSString.self) { item, error in
                    if let error { continuation.resume(throwing: error); return }
                    guard let text = item as? String, !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else {
                        continuation.resume(throwing: ShareInbox.Failure.invalid)
                        return
                    }
                    guard text.utf8.count <= ShareInbox.maximumTextBytes else {
                        continuation.resume(throwing: ShareInbox.Failure.tooLarge)
                        return
                    }
                    continuation.resume(returning: .init(kind: .text, value: text, byteCount: nil, mimeType: nil))
                }
            }
        }
        guard let type = types.first(where: { $0.conforms(to: .data) }) else { throw ShareInbox.Failure.invalid }
        return try await loadFile(provider, type: type, name: name, destination: destination, remaining: remaining)
    }

    private static func loadFile(_ provider: NSItemProvider, type: UTType, name: String?,
                                 destination: URL, remaining: Int) async throws -> ShareInbox.Item {
        try await withCheckedThrowingContinuation { continuation in
            provider.loadFileRepresentation(forTypeIdentifier: type.identifier) { url, error in
                do {
                    if let error { throw error }
                    guard let url else { throw ShareInbox.Failure.invalid }
                    var filename = name ?? url.lastPathComponent
                    if (filename as NSString).pathExtension.isEmpty, let ext = type.preferredFilenameExtension {
                        filename += ".\(ext)"
                    }
                    // The provider may delete its temporary URL when this callback returns.
                    continuation.resume(returning: try stageFile(url, to: destination, name: filename,
                                                               type: type, remaining: remaining))
                } catch { continuation.resume(throwing: error) }
            }
        }
    }

    private nonisolated static func stageFile(_ url: URL, to destination: URL, name: String,
                                             type: UTType, remaining: Int) throws -> ShareInbox.Item {
        let size = try ShareInbox.fileSize(url)
        guard size > 0 else { throw ShareInbox.Failure.invalid }
        guard size <= remaining else { throw ShareInbox.Failure.tooLarge }
        let data = try ShareInbox.readFile(url, maximum: remaining)
        guard data.count == size else { throw ShareInbox.Failure.invalid }
        try data.write(to: destination, options: [.atomic, .completeFileProtection])
        let filename = name.components(separatedBy: .controlCharacters).joined()
        let bounded = String(filename.prefix(128))
        return .init(kind: .file, value: bounded.isEmpty ? "Datei" : bounded, byteCount: size, mimeType: type.preferredMIMEType)
    }
}
