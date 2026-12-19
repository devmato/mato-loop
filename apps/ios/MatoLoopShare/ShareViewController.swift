import SwiftUI
import UIKit
import UniformTypeIdentifiers

final class ShareViewController: UIViewController {
    override func viewDidLoad() {
        super.viewDidLoad()
        let transfer = Transfer(inputs: extensionContext?.inputItems as? [NSExtensionItem] ?? [])
        let host = UIHostingController(rootView: ShareForm(transfer: transfer) { [weak self] sent in
            transfer.cleanup()
            if sent {
                self?.extensionContext?.completeRequest(returningItems: nil)
            } else {
                self?.extensionContext?.cancelRequest(withError: CocoaError(.userCancelled))
            }
        })
        addChild(host)
        host.view.frame = view.bounds
        host.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(host.view)
        host.didMove(toParent: self)
        preferredContentSize = CGSize(width: 520, height: 560)
    }
}

private enum ShareError: LocalizedError {
    case invalid, tooLarge, login, rejected, busy, unknown
    var errorDescription: String? {
        switch self {
        case .invalid: "Ein geteilter Inhalt konnte nicht gelesen werden."
        case .tooLarge: "Teile höchstens acht Inhalte, 20 MB an Dateien und 16.000 Byte je Text oder Link."
        case .login: "Öffne MatoLoop, prüfe deine Anmeldung und starte das Teilen erneut."
        case .rejected: "MatoLoop hat die Nachricht abgelehnt. Prüfe Ziel, Nachricht und Anhänge."
        case .busy: "Das Ziel ist gerade nicht verfügbar. Wähle einen anderen Chat oder versuche es später erneut."
        case .unknown: "Versand nicht bestätigt. Prüfe deine Verbindung und versuche dieselbe Sendung erneut."
        }
    }
}

private struct Targets: Decodable {
    struct Chat: Identifiable, Decodable { let id: UUID; let title: String; let projectName: String? }
    struct Project: Identifiable, Decodable { let id: UUID; let name: String }
    let sessions: [Chat]
    let projects: [Project]
}

private struct Submission: Encodable {
    enum Destination: String, Encodable { case new, personal, session }
    let runId = UUID()
    let target: Destination
    let sessionId: UUID?
    let projectId: UUID?
    let message: String
    let sharedText: String
}

private struct ShareForm: View {
    let transfer: Transfer
    let finish: (Bool) -> Void
    @State private var items: [Transfer.Item] = []
    @State private var destination = Submission.Destination.new
    @State private var chat: Targets.Chat?
    @State private var project: Targets.Project?
    @State private var message = ""
    @State private var problem: String?
    @State private var loading = true
    @State private var sending = false
    @State private var pending: Submission?
    @State private var loadID = UUID()

    var body: some View {
        NavigationStack {
            Form {
                if let access = transfer.access {
                    Section {
                        if loading { ProgressView("Inhalte werden geladen …") }
                        ForEach(items.indices, id: \.self) { index in
                            let item = items[index]
                            Label(item.value, systemImage: item.isFile ? "doc" : "text.alignleft").lineLimit(3)
                        }
                    } footer: { Text("\(access.grant.username) · \(access.origin.absoluteString)") }
                    Section("Ziel") {
                        Picker("Chat", selection: $destination) {
                            Text("Neuer Chat").tag(Submission.Destination.new)
                            Text("Persönlicher Chat").tag(Submission.Destination.personal)
                            Text("Bestehende Session").tag(Submission.Destination.session)
                        }
                        if destination != .personal {
                            NavigationLink {
                                TargetList(access: access, projects: destination == .new, chat: $chat, project: $project)
                            } label: {
                                if destination == .new {
                                    LabeledContent("Projekt", value: project?.name ?? "Ohne Projekt")
                                } else {
                                    LabeledContent("Session", value: chat?.title ?? "Auswählen")
                                }
                            }
                        }
                    }.disabled(sending || pending != nil)
                    Section {
                        TextField("Nachricht hinzufügen (optional)", text: $message, axis: .vertical)
                            .lineLimit(2...6).disabled(sending || pending != nil)
                    }
                }
                if let problem {
                    Section {
                        Text(problem).foregroundStyle(.red)
                        if items.isEmpty && transfer.access != nil && !loading {
                            Button("Erneut laden") { loadID = UUID() }
                        }
                    }
                }
            }
            .navigationTitle("An MatoLoop senden")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Abbrechen") { finish(false) }.disabled(sending)
                }
                ToolbarItem(placement: .confirmationAction) {
                    if sending { ProgressView() }
                    else {
                        Button(pending == nil ? "Senden" : "Erneut senden") { send() }
                            .disabled(items.isEmpty || loading || (destination == .session && chat == nil))
                    }
                }
            }
            .interactiveDismissDisabled(sending)
            .task(id: loadID) {
                loading = true
                problem = nil
                defer { loading = false }
                do { items = try await transfer.load() }
                catch { problem = ((error as? ShareError) ?? .invalid).localizedDescription }
            }
        }
    }

    private func send() {
        guard !sending, !items.isEmpty else { return }
        let submission = pending ?? Submission(target: destination,
            sessionId: destination == .session ? chat?.id : nil, projectId: destination == .new ? project?.id : nil,
            message: message, sharedText: items.filter { !$0.isFile }.map(\.value).joined(separator: "\n\n"))
        let retry = pending != nil
        pending = submission
        sending = true
        problem = nil
        Task { @MainActor in
            do {
                try await transfer.send(submission, items: items)
                finish(true)
            } catch {
                let failure = error as? ShareError ?? .unknown
                // Do not change the destination, message or run ID after an ambiguous acknowledgement.
                if !retry && (failure == .rejected || failure == .busy || failure == .tooLarge) { pending = nil }
                problem = retry && failure != .login ? ShareError.unknown.localizedDescription : failure.localizedDescription
                sending = false
            }
        }
    }
}

private struct TargetList: View {
    let access: ShareAccess
    let projects: Bool
    @Binding var chat: Targets.Chat?
    @Binding var project: Targets.Project?
    @Environment(\.dismiss) private var dismiss
    @State private var query = ""
    @State private var result: Targets?
    @State private var problem: String?
    @State private var retry = UUID()

    var body: some View {
        List {
            if projects { Button("Ohne Projekt") { project = nil; dismiss() } }
            if let result {
                if projects {
                    ForEach(result.projects) { item in
                        Button(item.name) { project = item; dismiss() }
                    }
                } else {
                    ForEach(result.sessions) { item in
                        Button { chat = item; dismiss() } label: {
                            VStack(alignment: .leading) {
                                Text(item.title).lineLimit(2)
                                if let name = item.projectName { Text(name).font(.caption).foregroundStyle(.secondary) }
                            }
                        }
                    }
                }
                if projects ? result.projects.isEmpty : result.sessions.isEmpty { Text("Keine passenden Ziele.") }
            } else if let problem {
                Text(problem)
                Button("Erneut versuchen") { retry = UUID() }
            } else { ProgressView("Ziele werden geladen …") }
        }
        .navigationTitle(projects ? "Projekt" : "Session")
        .searchable(text: $query, prompt: projects ? "Projekt suchen" : "Session oder Projekt suchen")
        .task(id: retry.uuidString + query) {
            result = nil
            problem = nil
            do {
                if !query.isEmpty { try await Task.sleep(for: .milliseconds(300)) }
                let targets = try await Transfer.targets(access, query: String(query.prefix(240)))
                try Task.checkCancellation()
                result = targets
            } catch {
                if !Task.isCancelled { problem = (error as? ShareError)?.localizedDescription ?? "Ziele nicht erreichbar." }
            }
        }
    }
}

@MainActor private final class Transfer {
    struct Item: Sendable {
        let value: String
        var file: URL?
        var size = 0
        var mimeType: String?
        var isFile: Bool { file != nil }
    }
    private struct Receipt: Decodable { let sessionId: UUID; let runId: UUID }
    private let inputs: [NSExtensionItem]
    let access = ShareAccess.current
    private let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    private static let transport: URLSession = {
        let options = URLSessionConfiguration.ephemeral
        options.httpCookieStorage = nil
        options.httpShouldSetCookies = false
        options.urlCredentialStorage = nil
        options.urlCache = nil
        options.timeoutIntervalForRequest = 15
        options.timeoutIntervalForResource = 90
        return URLSession(configuration: options, delegate: NoRedirects(), delegateQueue: nil)
    }()

    init(inputs: [NSExtensionItem]) { self.inputs = inputs }
    deinit { try? FileManager.default.removeItem(at: folder) }
    func cleanup() { try? FileManager.default.removeItem(at: folder) }

    private static func request(_ access: ShareAccess, path: String, query: String? = nil) throws -> URLRequest {
        guard ShareAccess.current == access else { throw ShareError.login }
        var url = access.origin.appendingPathComponent("api/ios-share/\(path)")
        if let query, !query.isEmpty { url.append(queryItems: [URLQueryItem(name: "q", value: query)]) }
        var request = URLRequest(url: url)
        request.setValue("MatoShare \(access.grant.token)", forHTTPHeaderField: "Authorization")
        return request
    }

    private static func check(_ response: URLResponse, request: URLRequest, access: ShareAccess) throws {
        guard let http = response as? HTTPURLResponse, http.url == request.url else { throw ShareError.unknown }
        guard ShareAccess.current == access else { throw ShareError.login }
        switch http.statusCode {
        case 200, 202: return
        case 401, 403: throw ShareError.login
        case 409: throw ShareError.busy
        case 413: throw ShareError.tooLarge
        case 400, 404, 422: throw ShareError.rejected
        default: throw ShareError.unknown
        }
    }

    static func targets(_ access: ShareAccess, query: String) async throws -> Targets {
        let request = try request(access, path: "targets", query: query)
        let (data, response) = try await transport.data(for: request)
        try check(response, request: request, access: access)
        return try JSONDecoder().decode(Targets.self, from: data)
    }

    func send(_ submission: Submission, items: [Item]) async throws {
        guard let access else { throw ShareError.login }
        let boundary = "MatoLoop-\(UUID().uuidString)"
        let body = folder.appendingPathComponent("upload")
        defer { try? FileManager.default.removeItem(at: body) }
        try await Self.encode(submission, items: items, boundary: boundary, to: body)
        var request = try Self.request(access, path: "send")
        request.httpMethod = "POST"
        request.setValue("multipart/form-data; boundary=\(boundary)", forHTTPHeaderField: "Content-Type")
        let (data, response) = try await Self.transport.upload(for: request, fromFile: body)
        try Self.check(response, request: request, access: access)
        let receipt = try JSONDecoder().decode(Receipt.self, from: data)
        guard receipt.runId == submission.runId, submission.sessionId == nil || submission.sessionId == receipt.sessionId
        else { throw ShareError.unknown }
    }

    // Stream from protected temporary files; the extension has a small memory budget.
    private nonisolated static func encode(_ submission: Submission, items: [Item], boundary: String, to url: URL) async throws {
        try Data().write(to: url, options: .completeFileProtection)
        let output = try FileHandle(forWritingTo: url)
        defer { try? output.close() }
        func line(_ value: String) throws { try output.write(contentsOf: Data((value + "\r\n").utf8)) }
        try line("--\(boundary)")
        try line("Content-Disposition: form-data; name=\"payload\"")
        try line("")
        try output.write(contentsOf: JSONEncoder().encode(submission))
        try line("")
        for item in items {
            guard let file = item.file else { continue }
            let name = item.value.components(separatedBy: CharacterSet.controlCharacters.union(CharacterSet(charactersIn: "\"/\\"))).joined(separator: "_")
            try line("--\(boundary)")
            try line("Content-Disposition: form-data; name=\"files\"; filename=\"\(name)\"")
            try line("Content-Type: \(item.mimeType ?? "application/octet-stream")")
            try line("")
            let input = try FileHandle(forReadingFrom: file)
            defer { try? input.close() }
            var remaining = item.size
            while remaining > 0 {
                guard let part = try input.read(upToCount: min(remaining, 65536)), !part.isEmpty else { throw ShareError.invalid }
                try output.write(contentsOf: part)
                remaining -= part.count
            }
            try line("")
        }
        try line("--\(boundary)--")
    }

    func load() async throws -> [Item] {
        guard let access, ShareAccess.current == access else { throw ShareError.login }
        let providers = inputs.flatMap { $0.attachments ?? [] }
        let fallback = inputs.compactMap { ($0.attachments?.isEmpty ?? true) ? $0.attributedContentText?.string : nil }
        guard !providers.isEmpty || !fallback.isEmpty else { throw ShareError.invalid }
        guard providers.count + fallback.count <= 8 else { throw ShareError.tooLarge }
        cleanup()
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false,
                                                attributes: [.protectionKey: FileProtectionType.complete])
        var items = try fallback.map(Self.text)
        var remaining = 20 * 1024 * 1024
        for (index, provider) in providers.enumerated() {
            try Task.checkCancellation()
            let item = try await Self.load(provider, destination: folder.appendingPathComponent("\(index)"), remaining: remaining)
            remaining -= item.size
            items.append(item)
        }
        return items
    }

    private nonisolated static func text(_ value: String) throws -> Item {
        guard !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { throw ShareError.invalid }
        guard value.utf8.count <= 16_000 else { throw ShareError.tooLarge }
        return Item(value: value)
    }

    private static func load(_ provider: NSItemProvider, destination: URL, remaining: Int) async throws -> Item {
        let types = provider.registeredTypeIdentifiers.compactMap { UTType($0) }
        if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
            return try await withCheckedThrowingContinuation { continuation in
                provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                    do {
                        guard let url = item as? URL, url.isFileURL else { throw ShareError.invalid }
                        let access = url.startAccessingSecurityScopedResource()
                        defer { if access { url.stopAccessingSecurityScopedResource() } }
                        let type = UTType(filenameExtension: url.pathExtension) ?? .data
                        continuation.resume(returning: try copy(url, to: destination, name: url.lastPathComponent,
                                                               type: type, remaining: remaining))
                    } catch { continuation.resume(throwing: error) }
                }
            }
        }
        let media = types.first { $0.conforms(to: .image) || $0.conforms(to: .pdf) }
        if media == nil && provider.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
            return try await withCheckedThrowingContinuation { continuation in
                provider.loadItem(forTypeIdentifier: UTType.url.identifier, options: nil) { item, _ in
                    do {
                        guard let value = (item as? URL)?.absoluteString ?? (item as? String),
                              let parts = URLComponents(string: value), let scheme = parts.scheme?.lowercased(),
                              ["http", "https"].contains(scheme), parts.host?.isEmpty == false,
                              [parts.rangeOfUser, parts.rangeOfPassword].compactMap({ $0 }).isEmpty else {
                            throw ShareError.invalid
                        }
                        continuation.resume(returning: try text(value))
                    } catch { continuation.resume(throwing: error) }
                }
            }
        }
        if media == nil && provider.canLoadObject(ofClass: NSString.self) {
            return try await withCheckedThrowingContinuation { continuation in
                provider.loadObject(ofClass: NSString.self) { item, _ in
                    do {
                        guard let value = item as? String else { throw ShareError.invalid }
                        continuation.resume(returning: try text(value))
                    } catch { continuation.resume(throwing: error) }
                }
            }
        }
        guard let type = media ?? types.first(where: { $0.conforms(to: .data) }) else { throw ShareError.invalid }
        let name = provider.suggestedName
        return try await withCheckedThrowingContinuation { continuation in
            provider.loadFileRepresentation(forTypeIdentifier: type.identifier) { url, _ in
                do {
                    guard let url else { throw ShareError.invalid }
                    var filename = name ?? url.lastPathComponent
                    if (filename as NSString).pathExtension.isEmpty, let ext = type.preferredFilenameExtension {
                        filename += ".\(ext)"
                    }
                    continuation.resume(returning: try copy(url, to: destination, name: filename, type: type, remaining: remaining))
                } catch { continuation.resume(throwing: error) }
            }
        }
    }

    private nonisolated static func copy(_ url: URL, to destination: URL, name: String, type: UTType, remaining: Int) throws -> Item {
        let info = try url.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey])
        guard info.isRegularFile == true, info.isSymbolicLink == false, let size = info.fileSize, size > 0 else { throw ShareError.invalid }
        guard size <= remaining else { throw ShareError.tooLarge }
        let input = try FileHandle(forReadingFrom: url)
        defer { try? input.close() }
        try Data().write(to: destination, options: .completeFileProtection)
        let output = try FileHandle(forWritingTo: destination)
        defer { try? output.close() }
        var left = size
        while left > 0 {
            guard let part = try input.read(upToCount: min(left, 65536)), !part.isEmpty else { throw ShareError.invalid }
            try output.write(contentsOf: part)
            left -= part.count
        }
        let clean = String(name.components(separatedBy: .controlCharacters).joined().prefix(128))
        return Item(value: clean.isEmpty ? "Datei" : clean, file: destination, size: size, mimeType: type.preferredMIMEType)
    }
}
