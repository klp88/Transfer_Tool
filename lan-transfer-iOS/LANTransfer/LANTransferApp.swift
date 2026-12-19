import SwiftUI
import UniformTypeIdentifiers
import UIKit

@main
struct LANTransferApp: App {
    var body: some Scene {
        WindowGroup { ContentView() }
    }
}

@MainActor
final class TransferModel: ObservableObject {
    struct InboxEntry: Identifiable {
        let id = UUID()
        let item: ReceivedItem
    }

    @Published private(set) var peers: [Peer] = []
    @Published private(set) var inbox: [InboxEntry] = []
    @Published private(set) var address = ""
    @Published private(set) var searching = false
    @Published private(set) var sending = false
    @Published private(set) var progress: Double?
    @Published private(set) var status = ""
    @Published var error: String?
    @Published var receiving = false {
        didSet { updateReceiver() }
    }

    let identity: PeerInfo
    private let sender = Sender()
    private let store: ReceiveStore
    private var receiver: ReceiveServer?
    private var receiverToken = UUID()
    private var discovered: [Peer] = []
    private var manual: [String: Peer] = [:]
    private var foreground = false
    private var sendTask: Task<Void, Never>?

    private lazy var discovery = PeerDiscovery(localID: identity.id, onPeers: { [weak self] peers in
        self?.discovered = peers
        self?.refreshPeers()
    }, onError: { [weak self] message in
        self?.searching = false
        self?.error = message
    })

    init() {
        let preferences = UserDefaults.standard
        let id = preferences.string(forKey: "deviceID") ?? UUID().uuidString.lowercased()
        preferences.set(id, forKey: "deviceID")
        identity = PeerInfo(id: id, name: UIDevice.current.userInterfaceIdiom == .pad ? "iPad" : "iPhone")
        let folder = URL.documentsDirectory.appendingPathComponent("received", isDirectory: true)
        let partials = URL.temporaryDirectory.appendingPathComponent("LANTransferIncoming", isDirectory: true)
        if FileManager.default.fileExists(atPath: partials.path) { try? FileManager.default.removeItem(at: partials) }
        store = ReceiveStore(inbox: folder, scratch: partials)
    }

    func setForeground(_ value: Bool) {
        guard foreground != value else { return }
        foreground = value
        if value {
            searching = true
            discovery.start()
        } else {
            searching = false
            discovery.stop()
            cancelSend()
        }
        updateReceiver()
    }

    func refreshDiscovery() {
        discovery.stop()
        searching = true
        discovery.start()
    }

    func addPeer(host: String, port: String) async throws {
        let cleaned = host.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let number = UInt16(port), number != 0, LANProtocol.localIPv4(cleaned) else {
            throw TransferError.message("请输入有效的局域网 IPv4 地址和端口。")
        }
        let peer = try await sender.probe(host: cleaned, port: number)
        guard peer.id != identity.id else { throw TransferError.message("这是本机地址。") }
        manual[peer.id] = peer
        refreshPeers()
    }

    func sendText(_ text: String, to peer: Peer) {
        beginSend {
            try await self.sender.sendText(text, to: peer, from: self.identity)
            return "已发送文本给 \(peer.name)"
        }
    }

    func sendFiles(_ urls: [URL], to peer: Peer) {
        guard !urls.isEmpty else { return }
        beginSend {
            try await self.sender.send(urls, to: peer, from: self.identity) { [weak self] filename, fraction in
                self?.status = filename
                self?.progress = fraction
            }
            return "已发送所选项目给 \(peer.name)"
        }
    }

    func cancelSend() { sendTask?.cancel() }

    private func beginSend(_ operation: @escaping @MainActor () async throws -> String) {
        guard !sending else { return }
        sending = true
        status = "正在发送…"
        sendTask = Task {
            defer { sending = false; progress = nil; sendTask = nil }
            do {
                status = try await operation()
            } catch {
                status = Task.isCancelled ? "已取消发送" : "发送失败"
                if !Task.isCancelled { self.error = error.localizedDescription }
            }
        }
    }

    private func refreshPeers() {
        var all = manual
        for peer in discovered { all[peer.id] = peer }
        peers = all.values.sorted {
            $0.name == $1.name ? $0.address < $1.address : $0.name.localizedStandardCompare($1.name) == .orderedAscending
        }
    }

    private func updateReceiver() {
        guard foreground, receiving else {
            receiverToken = UUID()
            receiver?.stop()
            receiver = nil
            address = ""
            return
        }
        guard receiver == nil else { return }
        do {
            let server = try ReceiveServer(identity: identity, store: store)
            receiver = server
            let token = UUID()
            receiverToken = token
            server.start(onAddress: { [weak self] address in
                DispatchQueue.main.async {
                    guard let self, self.receiverToken == token else { return }
                    self.address = address
                }
            }, onError: { [weak self] message in
                DispatchQueue.main.async {
                    guard let self, self.receiverToken == token else { return }
                    self.receiving = false
                    self.error = message
                }
            }, onItem: { [weak self] item in
                DispatchQueue.main.async {
                    guard let self else { return }
                    self.inbox.insert(InboxEntry(item: item), at: 0)
                    if self.inbox.count > 30 { self.inbox.removeLast() }
                }
            })
        } catch {
            receiving = false
            self.error = error.localizedDescription
        }
    }
}

@MainActor
private struct ContentView: View {
    @Environment(\.scenePhase) private var phase
    @StateObject private var model = TransferModel()
    @State private var selected: String?
    @State private var filePeer: Peer?
    @State private var choosingFiles = false
    @State private var sheet: Sheet?

    private enum Sheet: Identifiable {
        case address, text(Peer), received(UUID, String, String)

        var id: String {
            switch self {
            case .address: return "address"
            case .text: return "text"
            case .received(let id, _, _): return id.uuidString
            }
        }
    }

    var body: some View {
        NavigationStack {
            List {
                Section("本机接收") {
                    Toggle("允许接收", isOn: $model.receiving)
                    if model.receiving {
                        LabeledContent("本机地址", value: model.address.isEmpty ? "正在启动…" : model.address)
                    }
                }
                Section {
                    if model.peers.isEmpty {
                        Text(model.searching ? "等待同一 Wi-Fi 上的设备出现" : "没有找到设备")
                            .foregroundStyle(.secondary)
                    }
                    ForEach(model.peers) { peer in
                        Button {
                            selected = peer.id
                        } label: {
                            HStack {
                                Image(systemName: "network")
                                    .foregroundStyle(Color.accentColor)
                                    .frame(width: 28)
                                VStack(alignment: .leading, spacing: 4) {
                                    Text(peer.name).foregroundStyle(.primary)
                                    Text(peer.address).font(.caption.monospaced()).foregroundStyle(.secondary)
                                }
                                Spacer()
                                if selected == peer.id { Image(systemName: "checkmark.circle.fill") }
                            }
                            .padding(.vertical, 4)
                        }
                        .accessibilityAddTraits(selected == peer.id ? .isSelected : [])
                    }
                } header: {
                    HStack {
                        Text("局域网设备")
                        Spacer()
                        Button("刷新", action: model.refreshDiscovery).buttonStyle(.borderless)
                    }
                }
                if let peer = model.peers.first(where: { $0.id == selected }) {
                    Section("发送给 \(peer.name)") {
                        Button {
                            filePeer = peer
                            choosingFiles = true
                        } label: { Label("选择文件或文件夹", systemImage: "folder") }
                        Button { sheet = .text(peer) } label: { Label("发送文本", systemImage: "text.bubble") }
                    }
                    .disabled(model.sending)
                }
                if !model.status.isEmpty {
                    Section("传输状态") {
                        if let fraction = model.progress {
                            ProgressView(value: fraction) { Text(model.status) } currentValueLabel: {
                                Text(fraction, format: .percent.precision(.fractionLength(0)))
                            }
                        } else {
                            Text(model.status)
                        }
                        if model.sending { Button("取消发送", role: .cancel, action: model.cancelSend) }
                    }
                }
                Section {
                    ForEach(model.inbox) { entry in inboxRow(entry) }
                    if model.inbox.isEmpty { Text("还没有收到文件或文本").foregroundStyle(.secondary) }
                } header: {
                    Text("本次收到")
                } footer: {
                    Text("文件保存在「文件」App 的「在我的 iPhone 上」或「在我的 iPad 上」→「局域网互传」→ received。")
                }
            }
            .navigationTitle("局域网互传")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { sheet = .address } label: { Label("手动添加设备", systemImage: "plus") }
                }
            }
        }
        .onAppear { model.setForeground(phase == .active) }
        .onChange(of: phase) { _, value in
            if value == .active { model.setForeground(true) }
            if value == .background { model.setForeground(false) }
        }
        .fileImporter(isPresented: $choosingFiles, allowedContentTypes: [.item, .folder], allowsMultipleSelection: true) { result in
            switch result {
            case .success(let urls): if let peer = filePeer { model.sendFiles(urls, to: peer) }
            case .failure(let error): model.error = error.localizedDescription
            }
            filePeer = nil
        }
        .sheet(item: $sheet) { item in
            switch item {
            case .address: AddPeerView(model: model)
            case .text(let peer): ComposeView(peer: peer, model: model)
            case .received(_, let sender, let text):
                NavigationStack {
                    ScrollView { Text(text).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading).padding() }
                        .navigationTitle(sender)
                        .toolbar {
                            ToolbarItem(placement: .topBarTrailing) {
                                Button("复制") { UIPasteboard.general.string = text }
                            }
                        }
                }
            }
        }
        .alert("操作未完成", isPresented: Binding(get: { model.error != nil }, set: { if !$0 { model.error = nil } })) {
            Button("好", role: .cancel) { model.error = nil }
        } message: { Text(model.error ?? "") }
    }

    @ViewBuilder
    private func inboxRow(_ entry: TransferModel.InboxEntry) -> some View {
        switch entry.item {
        case .file(let sender, let url):
            ShareLink(item: url) {
                VStack(alignment: .leading) {
                    Label(url.lastPathComponent, systemImage: "doc")
                    Text(sender).font(.caption).foregroundStyle(.secondary)
                }
            }
        case .text(let sender, let text):
            Button { sheet = .received(entry.id, sender, text) } label: {
                VStack(alignment: .leading) {
                    Label(sender, systemImage: "text.bubble")
                    Text(text).lineLimit(2).font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }
}

private struct AddPeerView: View {
    @Environment(\.dismiss) private var dismiss
    @ObservedObject var model: TransferModel
    @State private var host = ""
    @State private var port = ""
    @State private var checking = false
    @State private var failure: String?

    var body: some View {
        NavigationStack {
            Form {
                TextField("IPv4 地址", text: $host).keyboardType(.numbersAndPunctuation).autocorrectionDisabled()
                TextField("端口", text: $port).keyboardType(.numberPad)
                if checking { ProgressView("正在连接…") }
                if let failure { Text(failure).foregroundStyle(.red) }
            }
            .navigationTitle("手动添加设备")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("添加") {
                        checking = true
                        failure = nil
                        Task {
                            defer { checking = false }
                            do {
                                try await model.addPeer(host: host, port: port)
                                dismiss()
                            } catch {
                                failure = error.localizedDescription
                            }
                        }
                    }
                    .disabled(checking || host.isEmpty || port.isEmpty)
                }
            }
        }
    }
}

private struct ComposeView: View {
    @Environment(\.dismiss) private var dismiss
    let peer: Peer
    @ObservedObject var model: TransferModel
    @State private var text = ""

    var body: some View {
        NavigationStack {
            TextEditor(text: $text).padding().accessibilityLabel("要发送的文本")
                .navigationTitle("发给 \(peer.name)")
                .toolbar {
                    ToolbarItem(placement: .cancellationAction) { Button("取消") { dismiss() } }
                    ToolbarItem(placement: .confirmationAction) {
                        Button("发送") {
                            model.sendText(text, to: peer)
                            dismiss()
                        }
                        .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || model.sending)
                    }
                }
        }
    }
}
