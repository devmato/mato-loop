import Foundation

/// Shared by the app and extension targets. It knows nothing about accounts or transport.
enum ShareInbox {
    static let maximumItems = 8
    static let maximumBytes = 20 * 1024 * 1024
    static let maximumTextBytes = 16_000
    static let maximumDrafts = 10
    static let maximumManifestBytes = 6 * maximumItems * maximumTextBytes + 16_384

    struct Draft: Codable, Identifiable, Sendable {
        let id: UUID
        let createdAt: Date
        let items: [Item]
    }

    struct Item: Codable, Sendable {
        enum Kind: String, Codable, Sendable { case text, url, file }

        let kind: Kind
        /// Text, URL string, or original display filename, depending on kind.
        let value: String
        let byteCount: Int?
        let mimeType: String?
    }

    enum Failure: Error, Sendable {
        case unavailable, invalid, tooLarge, tooMany, full

        var userMessage: String {
            switch self {
            case .unavailable: "Der gemeinsame Speicher ist nicht verfügbar."
            case .invalid: "Mindestens ein Inhalt konnte nicht gelesen werden."
            case .tooLarge: "Die geteilten Inhalte sind zu groß (maximal 20 MB insgesamt)."
            case .tooMany: "Du kannst höchstens acht Inhalte auf einmal teilen."
            case .full: "Der Eingang ist voll. Öffne MatoLoop und bearbeite einen Entwurf."
            }
        }
    }

    static func root() throws -> URL {
        guard let group = Bundle.main.object(forInfoDictionaryKey: "MatoLoopAppGroup") as? String,
              let container = FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: group) else {
            throw Failure.unavailable
        }
        let root = container.appendingPathComponent("ShareInbox-v1", isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true,
                                                attributes: [.protectionKey: FileProtectionType.complete])
        try checkDirectory(root)
        var excluded = root
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try excluded.setResourceValues(values)
        return root
    }

    static func folders(in root: URL) throws -> [URL] {
        try FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil,
                                                    options: .skipsHiddenFiles)
            .filter { UUID(uuidString: $0.lastPathComponent) != nil }
    }

    static func list() throws -> [Draft] {
        try folders(in: root()).compactMap { folder in
            guard let id = UUID(uuidString: folder.lastPathComponent) else { return nil }
            return try load(id)
        }.sorted { $0.createdAt > $1.createdAt }
    }

    static func load(_ id: UUID) throws -> Draft {
        let folder = try folder(for: id)
        try checkDirectory(folder)
        let metadata = folder.appendingPathComponent("manifest.json")
        let data = try readFile(metadata, maximum: maximumManifestBytes)
        let draft = try JSONDecoder().decode(Draft.self, from: data)
        guard draft.id == id else { throw Failure.invalid }
        try validate(draft, in: folder)
        return draft
    }

    static func remove(_ id: UUID) throws {
        try FileManager.default.removeItem(at: folder(for: id))
    }

    static func folder(for id: UUID) throws -> URL {
        try root().appendingPathComponent(id.uuidString, isDirectory: true)
    }

    static func file(in folder: URL, at index: Int) -> URL {
        folder.appendingPathComponent("\(index).payload", isDirectory: false)
    }

    static func webURL(_ text: String) -> URL? {
        guard let parts = URLComponents(string: text),
              let scheme = parts.scheme?.lowercased(), ["http", "https"].contains(scheme),
              let host = parts.host, !host.isEmpty,
              [parts.rangeOfUser, parts.rangeOfPassword].compactMap({ $0 }).isEmpty else { return nil }
        return parts.url
    }

    static func fileSize(_ url: URL) throws -> Int {
        let values = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey])
        guard values.isRegularFile == true, values.isSymbolicLink == false, let size = values.fileSize else {
            throw Failure.invalid
        }
        return size
    }

    static func readFile(_ url: URL, maximum: Int) throws -> Data {
        guard try fileSize(url) <= maximum else { throw Failure.tooLarge }
        let file = try FileHandle(forReadingFrom: url)
        defer { try? file.close() }
        let data = try file.read(upToCount: maximum + 1) ?? Data()
        guard data.count <= maximum else { throw Failure.tooLarge }
        return data
    }

    private static func checkDirectory(_ folder: URL) throws {
        let directory = try folder.resourceValues(forKeys: [.isDirectoryKey, .isSymbolicLinkKey])
        guard directory.isDirectory == true, directory.isSymbolicLink == false else { throw Failure.invalid }
    }

    static func validate(_ draft: Draft, in folder: URL) throws {
        try checkDirectory(folder)
        guard !draft.items.isEmpty, draft.items.count <= maximumItems else { throw Failure.invalid }
        var total = 0
        for (index, item) in draft.items.enumerated() {
            switch item.kind {
            case .text, .url:
                guard !item.value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
                      item.value.utf8.count <= maximumTextBytes, item.byteCount == nil, item.mimeType == nil,
                      item.kind != .url || webURL(item.value) != nil else { throw Failure.invalid }
            case .file:
                guard let count = item.byteCount, (1...maximumBytes).contains(count),
                      !item.value.isEmpty, item.value.utf8.count <= 1024,
                      try fileSize(file(in: folder, at: index)) == count else { throw Failure.invalid }
                total += count
                guard total <= maximumBytes else { throw Failure.tooLarge }
            }
        }
    }
}
