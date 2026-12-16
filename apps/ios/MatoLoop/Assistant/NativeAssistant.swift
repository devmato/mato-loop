import Foundation

@MainActor
struct NativeAssistant {
    struct Scope: Codable, Equatable, Sendable {
        let origin: URL
        let userId: UUID
    }

    struct Session: Decodable, Identifiable, Sendable {
        let id: UUID
        let title: String?

        var label: String { title.flatMap { $0.isEmpty ? nil : $0 } ?? "Unbenannte Session" }
    }

    struct Request: Codable, Equatable, Sendable {
        let scope: Scope
        let sessionId: UUID
        let runId: UUID
    }

    enum Delivery { case preview, question, task }

    enum Outcome: Sendable {
        case accepted, statusUnknown
        case answer(String), longAnswer, continuing, approval, input, failed, cancelled, notConfirmed

        var text: String {
            switch self {
            case let .answer(text): text
            case .accepted: "Aufgabe angenommen. Das Ergebnis findest du im Chat."
            case .statusUnknown: "Die Anfrage wurde angenommen. Der aktuelle Stand ist nicht abrufbar. Prüfe den Chat, bevor du sie erneut sendest."
            case .longAnswer: "Die Antwort ist fertig. Öffne die Session, um sie zu lesen."
            case .continuing: "Die Anfrage läuft auf dem Server weiter. Öffne die Session für den aktuellen Stand."
            case .approval: "Eine Freigabe ist erforderlich. Öffne die Session, um sie zu prüfen."
            case .input: "MatoLoop braucht eine Rückmeldung. Öffne die Session, um zu antworten."
            case .failed: "Die Anfrage ist fehlgeschlagen. Details findest du in der Session."
            case .cancelled: "Die Anfrage wurde abgebrochen."
            case .notConfirmed: "Das Senden konnte nicht bestätigt werden. Prüfe die Session oder versuche es mit derselben Anfrage erneut."
            }
        }
    }

    enum Failure: LocalizedError {
        case noInstance, changedScope, invalidResponse, empty, tooLong

        var errorDescription: String? {
            switch self {
            case .noInstance: "Wähle zuerst in MatoLoop eine HTTPS-Instanz aus."
            case .changedScope: "Die Instanz oder das angemeldete Konto hat sich geändert."
            case .invalidResponse: "MatoLoop hat die Anfrage nicht bestätigt."
            case .empty: "Gib zuerst eine Frage ein."
            case .tooLong: "Die Nachricht ist zu lang."
            }
        }
    }

    private struct Identity: Decodable { let userId: UUID }
    private struct PersonalChat: Decodable { let sessionId: UUID? }
    private struct SessionPage: Decodable { let items: [Session]; let nextCursor: String? }
    private struct Accepted: Decodable { let runId: UUID }
    private struct Run: Decodable { let id: UUID; let sessionId: UUID; let status: String }
    private struct MessagePage: Decodable {
        struct Message: Decodable {
            struct ToolCall: Decodable {} // Only the presence of calls matters here.
            let role: String
            let runId: UUID?
            let state: String
            let generationStatus: String
            let toolCalls: [ToolCall]?
            let content: String
        }
        let items: [Message]
    }

    let scope: Scope
    private let api: APIClient

    static func connect() async throws -> Self {
        guard let origin = InstanceStore.currentURL, origin.scheme?.lowercased() == "https" else {
            throw Failure.noInstance
        }
        let api = APIClient(origin: origin)
        let identity = try JSONDecoder().decode(Identity.self, from: await api.get("/api/auth/me"))
        guard InstanceStore.currentURL == origin else { throw Failure.changedScope }
        return Self(scope: .init(origin: origin, userId: identity.userId), api: api)
    }

    func recentSessions() async throws -> [Session] {
        let result = try JSONDecoder().decode(SessionPage.self, from: await api.get("/api/sessions?pageSize=30&sort=recent&view=status"))
        try checkOrigin()
        return result.items
    }

    func sessions(matching title: String) async throws -> [Session] {
        var matches: [Session] = []
        var cursor: String?
        repeat {
            try Task.checkCancellation()
            var path = "/api/sessions?pageSize=100&sort=recent&view=status"
            if let cursor, let encoded = cursor.addingPercentEncoding(withAllowedCharacters: .alphanumerics) {
                path += "&cursor=\(encoded)"
            }
            let page = try JSONDecoder().decode(SessionPage.self, from: await api.get(path))
            try checkOrigin()
            matches += page.items.filter { $0.label.localizedStandardContains(title) }
            cursor = page.nextCursor
        } while cursor != nil && matches.count < 30
        return Array(matches.prefix(30))
    }

    func sessions(with ids: [UUID]) async throws -> [Session] {
        guard !ids.isEmpty else { return [] }
        let filters = ids.map { "sessionIds=\($0.uuidString.lowercased())" }.joined(separator: "&")
        let result = try JSONDecoder().decode(SessionPage.self, from: await api.get("/api/sessions?pageSize=30&includeArchived=true&\(filters)"))
        try checkOrigin()
        return result.items
    }

    func session(with id: UUID) async throws -> Session {
        let result = try JSONDecoder().decode(Session.self, from: await api.get("/api/sessions/\(id.uuidString.lowercased())"))
        try checkOrigin()
        guard result.id == id else { throw Failure.invalidResponse }
        return result
    }

    func existingPersonalSession() async throws -> UUID? {
        let result = try JSONDecoder().decode(PersonalChat.self, from: await api.get("/api/assistant"))
        try checkOrigin()
        return result.sessionId
    }

    func prepare(sessionId: UUID? = nil, runId: UUID = UUID()) async throws -> Request {
        try checkOrigin()
        if let sessionId { return Request(scope: scope, sessionId: sessionId, runId: runId) }
        // This endpoint ensures the personal chat only. Never call /assistant/setup here.
        let chat = try JSONDecoder().decode(PersonalChat.self, from: await api.post("/api/assistant/chat", body: [:]))
        guard let sessionId = chat.sessionId else { throw Failure.invalidResponse }
        try checkOrigin()
        return Request(scope: scope, sessionId: sessionId, runId: runId)
    }

    func send(_ request: Request, text: String, draft: ShareInbox.Draft? = nil, retry: Bool = false,
              delivery: Delivery = .preview, onAccepted: () -> Void = {}) async throws -> Outcome {
        try Task.checkCancellation()
        guard scope == request.scope else { throw Failure.changedScope }
        try checkOrigin()
        let content = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let hasFiles = draft?.items.contains { $0.kind == .file } ?? false
        guard !content.isEmpty || hasFiles else { throw Failure.empty }
        guard content.utf8.count <= 200_000 else { throw Failure.tooLong }
        let path = "/api/sessions/\(request.sessionId.uuidString.lowercased())"
        let runPath = "\(path)/runs/\(request.runId.uuidString.lowercased())"
        let payload: [String: Any] = ["content": content, "run_id": request.runId.uuidString.lowercased()]
        if retry, (try? await readRun(runPath, request)) != nil {
            onAccepted()
            return await outcome(runPath, sessionPath: path, request: request, delivery: delivery)
        }
        let upload = try hasFiles ? draft.map { try Self.multipart($0, payload: payload) } : nil
        try Task.checkCancellation()
        try checkOrigin()
        do {
            let data: Data
            if let upload {
                data = try await api.post("\(path)/messages/with-attachments", multipartBody: upload.body, boundary: upload.boundary)
            } else {
                data = try await api.post("\(path)/messages", body: payload)
            }
            let accepted = try JSONDecoder().decode(Accepted.self, from: data)
            guard accepted.runId == request.runId else { throw Failure.invalidResponse }
        } catch let error as APIClient.Failure where error.isRejection {
            throw error
        } catch {
            // The POST might have committed even if its response was lost. Never replay it automatically.
            guard !Task.isCancelled, (try? await readRun(runPath, request)) != nil else { return .notConfirmed }
        }
        onAccepted()
        return await outcome(runPath, sessionPath: path, request: request, delivery: delivery)
    }

    private func checkOrigin() throws {
        guard InstanceStore.currentURL == scope.origin else { throw Failure.changedScope }
    }

    private func readRun(_ path: String, _ request: Request) async throws -> Run {
        try checkOrigin()
        let run = try JSONDecoder().decode(Run.self, from: await api.get(path))
        try checkOrigin()
        guard run.id == request.runId, run.sessionId == request.sessionId else { throw Failure.invalidResponse }
        return run
    }

    private func outcome(_ runPath: String, sessionPath: String, request: Request, delivery: Delivery) async -> Outcome {
        if delivery == .task { return .accepted }
        let clock = ContinuousClock()
        let deadline = clock.now + .seconds(delivery == .question ? 15 : 5)
        while clock.now < deadline, !Task.isCancelled {
            do {
                switch try await readRun(runPath, request).status {
                case "completed":
                    try checkOrigin()
                    let page = try JSONDecoder().decode(MessagePage.self, from: await api.get("\(sessionPath)/messages?pageSize=20"))
                    try checkOrigin()
                    guard let text = page.items.last(where: {
                        $0.role == "assistant" && $0.runId == request.runId && $0.state == "normal"
                            && $0.generationStatus == "completed" && ($0.toolCalls?.isEmpty ?? true)
                            && !$0.content.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    })?.content else { return .longAnswer }
                    return delivery == .question || text.count <= 500 ? .answer(text) : .longAnswer
                case "waiting_approval": return .approval
                case "waiting_input": return .input
                case "failed": return .failed
                case "cancelled": return .cancelled
                case "queued", "running": try await Task.sleep(for: .milliseconds(650))
                default: return .statusUnknown
                }
            } catch { return .statusUnknown }
        }
        return .continuing
    }

    private static func multipart(_ draft: ShareInbox.Draft, payload: [String: Any]) throws -> (body: Data, boundary: String) {
        let folder = try ShareInbox.folder(for: draft.id)
        try ShareInbox.validate(draft, in: folder)
        let boundary = "MatoLoop-\(UUID().uuidString)"
        var data = Data()
        func line(_ value: String) { data.append(contentsOf: value.utf8); data.append(contentsOf: [13, 10]) }
        line("--\(boundary)")
        line("Content-Disposition: form-data; name=\"payload\"")
        line("")
        data.append(try JSONSerialization.data(withJSONObject: payload))
        line("")
        for (index, item) in draft.items.enumerated() where item.kind == .file {
            let safe = item.value.components(separatedBy: CharacterSet.controlCharacters.union(CharacterSet(charactersIn: "\"/\\"))).joined(separator: "_")
            let mime = item.mimeType ?? "application/octet-stream"
            let safeMime = mime.range(of: #"\A[a-zA-Z0-9.+_-]+/[a-zA-Z0-9.+_-]+\z"#, options: .regularExpression) == nil
                ? "application/octet-stream" : mime
            let dataPart = try ShareInbox.readFile(ShareInbox.file(in: folder, at: index), maximum: item.byteCount ?? 0)
            guard dataPart.count == item.byteCount else { throw ShareInbox.Failure.invalid }
            line("--\(boundary)")
            line("Content-Disposition: form-data; name=\"attachments\"; filename=\"\(safe)\"")
            line("Content-Type: \(safeMime)")
            line("")
            data.append(dataPart)
            line("")
        }
        line("--\(boundary)--")
        return (data, boundary)
    }

    static func message(for error: Error) -> String {
        switch error {
        case APIClient.Failure.runActive: return "In diesem Chat läuft bereits eine Anfrage. Die neue Nachricht wurde nicht gesendet."
        case APIClient.Failure.voiceActive: return "Beende zuerst das laufende Sprachgespräch. Die Nachricht wurde nicht gesendet."
        case APIClient.Failure.http(401), APIClient.Failure.changedSession: return "Prüfe deine Anmeldung in MatoLoop."
        case let failure as APIClient.Failure where failure.isRejection: return "Der Server hat die Anfrage abgelehnt. Prüfe den Chat in MatoLoop."
        default: break
        }
        if let failure = error as? Failure, let description = failure.errorDescription { return description }
        if let failure = error as? ShareInbox.Failure { return failure.userMessage }
        return "MatoLoop ist nicht erreichbar oder du bist nicht angemeldet. Prüfe die Verbindung und deine Anmeldung in der App."
    }
}

private extension APIClient.Failure {
    var isRejection: Bool {
        switch self {
        case .voiceActive, .runActive, .http(400), .http(401), .http(403), .http(404), .http(409), .http(413), .http(422): true
        default: false
        }
    }
}
