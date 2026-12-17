import SwiftUI

@main struct MatoLoopApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var delegate

    var body: some Scene {
        WindowGroup { MatoLoopRoot() }
    }
}

@MainActor private struct MatoLoopRoot: View {
    enum Sheet: String, Identifiable { case settings, voice, inbox; var id: String { rawValue } }

    @Environment(\.scenePhase) private var scenePhase
    @ObservedObject private var assistant = AssistantIntentRouter.shared
    @ObservedObject private var push = Push.shared
    @State private var instance = InstanceStore.current
    @State private var sheet: Sheet?
    @State private var destination: WebDestination?

    var body: some View {
        VStack(spacing: 0) {
            if let instance {
                InstanceContent(instance: instance, destination: $destination) { name in
                    sheet = Sheet(rawValue: name)
                }.id(instance.storeID)
            } else {
                NavigationStack { ConnectionForm(instance: nil, connect: replace) }
            }
        }
        .sheet(item: $sheet) { destination in
            NavigationStack {
                Group {
                    switch destination {
                    case .settings: ConnectionForm(instance: instance, connect: replace)
                    case .voice: VoiceView(onOpenSession: openSession)
                    case .inbox: ShareInboxView(onOpenSession: openSession)
                    }
                }
                .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Schließen") { sheet = nil } } }
            }
        }
        .task(id: scenePhase) { if scenePhase == .active { await push.activate() } }
        .onChange(of: scenePhase) { _, phase in
            guard phase == .background else { return }
            assistant.cancelConversation()
            if case .conversation = destination { destination = nil }
        }
        .onChange(of: assistant.pending, initial: true) { _, route in
            guard let route else { return }
            switch route.destination {
            case .voice: sheet = .voice
            case let .session(id): openSession(id)
            case .newChat:
                sheet = nil
                destination = .page("/?new")
            case let .conversation(request):
                guard assistant.conversationID == request.runId else { assistant.acknowledge(route.id); return }
                sheet = nil
                destination = .conversation(request, expires: Date().addingTimeInterval(15))
            }
            assistant.acknowledge(route.id)
        }
        .onChange(of: push.pending, initial: true) { _, route in
            guard let route else { return }
            sheet = nil
            destination = .page(route.path)
            push.acknowledge(route.id)
        }
    }

    private func openSession(_ id: UUID) {
        sheet = nil
        destination = .page("/?session=\(id.uuidString.lowercased())")
    }

    private func replace(_ next: Instance) async {
        if let old = instance {
            CarPlayAccess.disable()
            await push.disconnect()
            _ = try? await APIClient(origin: old.origin).post("/api/auth/logout", body: [:])
            SessionCookie.save(nil, for: old)
        }
        destination = nil
        InstanceStore.current = next
        instance = next
        sheet = nil
    }
}

@MainActor private struct InstanceContent: View {
    @StateObject private var client: WebClient
    @Binding private var destination: WebDestination?
    private let present: (String) -> Void

    init(instance: Instance, destination: Binding<WebDestination?>, present: @escaping (String) -> Void) {
        _client = StateObject(wrappedValue: WebClient(instance))
        _destination = destination
        self.present = present
    }

    var body: some View {
        ZStack {
            webContent
                .opacity(client.failed ? 0 : 1)
                .accessibilityHidden(client.failed)
            if client.failed {
                ContentUnavailableView {
                    Label("Server nicht erreichbar", systemImage: "wifi.slash")
                } description: {
                    Text("Prüfe deine Verbindung oder deine Serveradresse.")
                } actions: {
                    Button("Erneut versuchen") { client.retry() }.buttonStyle(.borderedProminent)
                    Button("Serveradresse ändern") { present("settings") }
                }
            }
        }
        .onAppear { client.present = present }
        .onChange(of: destination, initial: true) { _, target in
            if let target { client.load(target); destination = nil }
        }
        .onDisappear { if InstanceStore.current != client.instance { client.detach() } }
    }

    @ViewBuilder private var webContent: some View {
        if UIDevice.current.userInterfaceIdiom == .pad {
            GeometryReader { available in
                GeometryReader { full in
                    let keyboardInset = full.size.height - available.size.height
                    // Treat a shallow keyboard inset as an overlay rather than resizing the whole web UI.
                    // Keep the normal layout for the docked onscreen keyboard.
                    WebPane(client: client)
                        .frame(height: keyboardInset <= 80 ? full.size.height : available.size.height)
                }
                .ignoresSafeArea(.keyboard, edges: .bottom)
            }
        } else {
            WebPane(client: client)
        }
    }
}

@MainActor private struct ConnectionForm: View {
    let instance: Instance?
    let connect: (Instance) async -> Void
    @ObservedObject private var push = Push.shared
    @State private var address: String
    @State private var checking = false
    @State private var error = ""
    @State private var confirmChange = false
    @State private var carPlayEnabled = CarPlayAccess.isEnabled
    @State private var carPlayError = ""
    @State private var authorizing = false

    init(instance: Instance?, connect: @escaping (Instance) async -> Void) {
        self.instance = instance
        self.connect = connect
        _address = State(initialValue: instance?.origin.absoluteString ?? "")
    }

    var body: some View {
        Form {
            Section {
                TextField("https://matoloop.example", text: $address)
                    .textContentType(.URL).keyboardType(.URL).textInputAutocapitalization(.never).autocorrectionDisabled()
                    .accessibilityLabel("Serveradresse")
                Button(instance == nil ? "Verbinden" : "Server wechseln") {
                    if instance == nil { validate() } else { confirmChange = true }
                }
                .disabled(checking || authorizing || address.isEmpty || (instance != nil && Instance.origin(from: address) == instance?.origin))
                if checking { ProgressView("Verbindung wird geprüft …") }
                if !error.isEmpty { Text(error).foregroundStyle(.red) }
            } header: { Text("Eigene MatoLoop-Instanz") } footer: {
                Text("Gib die HTTPS-Adresse ohne zusätzlichen Pfad ein. Die Instanz darf im Heimnetz oder per VPN erreichbar sein.")
            }
            if instance != nil {
                Section("Mitteilungen") {
                    Toggle("Apple Push auf diesem Gerät", isOn: Binding(get: { push.enabled }, set: { value in
                        Task { await push.setEnabled(value) }
                    })).disabled(checking)
                    if push.enabled {
                        Toggle("Vorschauen und Direktaktionen", isOn: Binding(get: { push.previews }, set: { push.setPreviews($0) }))
                        Text("Chattexte und Details können auf dem Sperrbildschirm und der Apple Watch erscheinen. Wähle in iOS für Vorschauen am besten „Wenn entsperrt“. Aktionen erfordern ein entsperrtes Gerät.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                    if !push.status.isEmpty { Text(push.status).font(.footnote) }
                }
                if #available(iOS 26.4, *), UIDevice.current.userInterfaceIdiom == .phone {
                    Section {
                        Toggle("CarPlay erlauben", isOn: Binding(get: { carPlayEnabled }, set: { setCarPlay($0) }))
                            .disabled(checking || authorizing)
                        if authorizing { ProgressView("Zugang wird eingerichtet …") }
                        if !carPlayError.isEmpty { Text(carPlayError).foregroundStyle(.red) }
                    } header: { Text("Sprachassistent im Auto") } footer: {
                        Text("Mit deiner Anmeldung kann jeder im Auto auch bei gesperrtem iPhone mit deinem persönlichen Chat sprechen und Aufgaben auslösen. Antworten sind für Mitfahrende hörbar. Der Zugang gilt bis zur Abmeldung, höchstens sieben Tage.")
                    }
                    .onReceive(NotificationCenter.default.publisher(for: CarPlayAccess.changed)) { _ in
                        carPlayEnabled = CarPlayAccess.isEnabled
                    }
                }
            }
        }
        .navigationTitle("Serververbindung")
        .interactiveDismissDisabled(checking || authorizing)
        .confirmationDialog("Server wechseln?", isPresented: $confirmChange, titleVisibility: .visible) {
            Button("Server wechseln") { validate() }
        } message: { Text("Du meldest dich an der neuen Instanz neu an.") }
    }

    private func setCarPlay(_ enabled: Bool) {
        carPlayError = ""
        guard enabled else { CarPlayAccess.disable(); carPlayEnabled = false; return }
        guard let instance, SessionCookie.read(instance) != nil else {
            carPlayError = "Melde dich zuerst bei MatoLoop an."
            return
        }
        authorizing = true
        Task {
            defer { authorizing = false; carPlayEnabled = CarPlayAccess.isEnabled }
            do { try await CarPlayAccess.enable() }
            catch { carPlayError = (error as? CarPlayAccess.Failure)?.errorDescription ?? "CarPlay konnte nicht aktiviert werden." }
        }
    }

    private func validate() {
        guard !checking else { return }
        guard let origin = Instance.origin(from: address) else {
            error = "Gib eine gültige HTTPS-Serveradresse ohne Pfad und Zugangsdaten ein."
            return
        }
        error = ""
        checking = true
        Task {
            defer { checking = false }
            do { await connect(try await APIClient.connect(to: origin)) }
            catch APIClient.Failure.incompatible, APIClient.Failure.http(404) {
                self.error = "Hier wurde keine kompatible MatoLoop-Instanz gefunden. Prüfe die Adresse und die Serverversion."
            } catch {
                self.error = "Der Server ist über diese Adresse nicht erreichbar. Prüfe Netzwerk, VPN und HTTPS-Zertifikat."
            }
        }
    }
}
