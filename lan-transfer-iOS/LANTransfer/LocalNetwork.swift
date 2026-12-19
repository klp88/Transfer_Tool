import Darwin
import Foundation
import Network

final class PeerDiscovery: NSObject, NetServiceBrowserDelegate, NetServiceDelegate {
    private let localID: String
    private let onPeers: ([Peer]) -> Void
    private let onError: (String) -> Void
    private var browser: NetServiceBrowser?
    private var services: [String: NetService] = [:]
    private var peers: [String: Peer] = [:]

    init(localID: String, onPeers: @escaping ([Peer]) -> Void, onError: @escaping (String) -> Void) {
        self.localID = localID
        self.onPeers = onPeers
        self.onError = onError
    }

    func start() {
        guard browser == nil else { return }
        let search = NetServiceBrowser()
        browser = search
        search.delegate = self
        search.searchForServices(ofType: LANProtocol.service + ".", inDomain: "local.")
    }

    func stop() {
        browser?.stop()
        browser = nil
        for service in services.values { service.stopMonitoring(); service.stop() }
        services.removeAll()
        peers.removeAll()
        onPeers([])
    }

    func netServiceBrowser(_ browser: NetServiceBrowser, didFind service: NetService, moreComing: Bool) {
        guard browser === self.browser, service.name != localID else { return }
        services[service.name]?.stopMonitoring()
        services[service.name]?.stop()
        services[service.name] = service
        service.delegate = self
        service.resolve(withTimeout: 8)
    }

    func netServiceBrowser(_ browser: NetServiceBrowser, didRemove service: NetService, moreComing: Bool) {
        guard browser === self.browser else { return }
        let removed = services.removeValue(forKey: service.name)
        removed?.stopMonitoring()
        removed?.stop()
        peers.removeValue(forKey: service.name)
        onPeers(Array(peers.values))
    }

    func netServiceBrowser(_ browser: NetServiceBrowser, didNotSearch errorDict: [String: NSNumber]) {
        guard browser === self.browser else { return }
        stop()
        onError("无法搜索设备。请检查 iOS 的本地网络权限，再刷新列表。")
    }

    func netServiceDidResolveAddress(_ service: NetService) {
        guard services[service.name] === service else { return }
        publishPeer(service)
        service.startMonitoring()
    }

    func netService(_ service: NetService, didUpdateTXTRecord data: Data) {
        guard services[service.name] === service else { return }
        publishPeer(service, txtRecord: data)
    }

    private func publishPeer(_ service: NetService, txtRecord: Data? = nil) {
        let values = (txtRecord ?? service.txtRecordData()).map(NetService.dictionary(fromTXTRecord:)) ?? [:]
        func value(_ key: String) -> String? { values[key].flatMap { String(data: $0, encoding: .utf8) } }
        let id = value("id") ?? service.name
        let ips = (service.addresses ?? []).compactMap(IPv4Address.from)
        guard id != localID, let port = UInt16(exactly: service.port), port != 0,
              let host = ips.first(where: { $0 == value("host") }) ?? ips.first else { return }
        peers[service.name] = Peer(id: id, name: value("name") ?? service.name, host: host, port: port)
        onPeers(Array(peers.values))
    }
}

enum IPv4Address {
    static func from(_ data: Data) -> String? {
        guard data.count >= MemoryLayout<sockaddr_in>.size else { return nil }
        var address = sockaddr_in()
        _ = withUnsafeMutableBytes(of: &address) { data.copyBytes(to: $0) }
        guard address.sin_family == sa_family_t(AF_INET) else { return nil }
        return render(&address.sin_addr)
    }

    static func onDevice() -> String? {
        var first: UnsafeMutablePointer<ifaddrs>?
        guard getifaddrs(&first) == 0, let first else { return nil }
        defer { freeifaddrs(first) }
        var candidate: String?
        for entry in sequence(first: first, next: { $0.pointee.ifa_next }) {
            let interface = entry.pointee
            guard let address = interface.ifa_addr, address.pointee.sa_family == sa_family_t(AF_INET),
                  (interface.ifa_flags & UInt32(IFF_UP)) != 0,
                  (interface.ifa_flags & UInt32(IFF_LOOPBACK)) == 0 else { continue }
            var ipv4 = address.withMemoryRebound(to: sockaddr_in.self, capacity: 1) { $0.pointee.sin_addr }
            guard let host = render(&ipv4) else { continue }
            if String(cString: interface.ifa_name) == "en0" { return host }
            if candidate == nil { candidate = host }
        }
        return candidate
    }

    private static func render(_ address: inout in_addr) -> String? {
        var buffer = [CChar](repeating: 0, count: Int(INET_ADDRSTRLEN))
        guard inet_ntop(AF_INET, &address, &buffer, socklen_t(INET_ADDRSTRLEN)) != nil else { return nil }
        let host = String(cString: buffer)
        return LANProtocol.localIPv4(host) ? host : nil
    }
}

final class ReceiveServer {
    private static let queue = DispatchQueue(label: "local.lan-transfer.receiver", qos: .userInitiated)
    private let listener: NWListener
    private let store: ReceiveStore
    private let identity: PeerInfo
    private var connections: [UUID: HTTPConnection] = [:]

    init(identity: PeerInfo, store: ReceiveStore) throws {
        self.store = store
        self.identity = identity
        let parameters = NWParameters.tcp
        parameters.prohibitedInterfaceTypes = [.cellular]
        listener = try NWListener(using: parameters, on: .any)
        let record = ["id": Data(identity.id.utf8), "name": Data(identity.name.utf8)]
        listener.service = NWListener.Service(name: identity.id, type: LANProtocol.service,
                                              txtRecord: NetService.data(fromTXTRecord: record))
    }

    func start(onAddress: @escaping (String) -> Void, onError: @escaping (String) -> Void,
               onItem: @escaping (ReceivedItem) -> Void) {
        listener.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            switch state {
            case .ready:
                guard let port = self.listener.port else { return }
                let ip = IPv4Address.onDevice()
                onAddress(ip.map { "\($0):\(port.rawValue)" } ?? "端口 \(port.rawValue)")
            case .failed(let error): onError(error.localizedDescription)
            default: break
            }
        }
        listener.newConnectionHandler = { [weak self] connection in
            guard let self, self.connections.count < 8,
                  case .hostPort(let host, _) = connection.endpoint,
                  LANProtocol.localIPv4(String(describing: host).replacingOccurrences(of: "::ffff:", with: "")) else {
                connection.cancel()
                return
            }
            let id = UUID()
            let handler = HTTPConnection(connection: connection, queue: Self.queue, respond: { [weak self] request in
                guard let self else { return .error(500, "接收已停止。") }
                return self.store.handle(request, identity: self.identity, onItem: onItem)
            }, onClose: { [weak self] in self?.connections.removeValue(forKey: id) })
            self.connections[id] = handler
            handler.start()
        }
        listener.start(queue: Self.queue)
    }

    func stop() {
        Self.queue.async {
            self.listener.cancel()
            for connection in Array(self.connections.values) { connection.close() }
        }
    }
}

private final class HTTPConnection {
    private let connection: NWConnection
    private let queue: DispatchQueue
    private let respond: (HTTPRequest) -> HTTPResponse
    private let onClose: () -> Void
    private var reader = HTTPRequestReader()
    private var closed = false

    init(connection: NWConnection, queue: DispatchQueue, respond: @escaping (HTTPRequest) -> HTTPResponse,
         onClose: @escaping () -> Void) {
        self.connection = connection
        self.queue = queue
        self.respond = respond
        self.onClose = onClose
    }

    func start() {
        connection.start(queue: queue)
        receive()
        queue.asyncAfter(deadline: .now() + 45) { [weak self] in self?.close() }
    }

    func close() {
        guard !closed else { return }
        closed = true
        connection.cancel()
        onClose()
    }

    private func receive() {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 64 * 1024) { [weak self] data, _, end, error in
            guard let self, !self.closed else { return }
            do {
                if let data, let request = try self.reader.append(data) {
                    self.send(self.respond(request))
                } else if end || error != nil {
                    self.close()
                } else {
                    self.receive()
                }
            } catch HTTPRequestReader.ReadingError.tooLarge {
                self.send(.error(413, "请求过大。"))
            } catch {
                self.send(.error(400, "无效的 HTTP 请求。"))
            }
        }
    }

    private func send(_ response: HTTPResponse) {
        connection.send(content: response.wireData, completion: .contentProcessed { [weak self] _ in self?.close() })
    }
}
