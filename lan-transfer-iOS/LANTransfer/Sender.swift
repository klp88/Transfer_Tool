import CryptoKit
import Foundation

actor Sender {
    private let session: URLSession

    init() {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.allowsCellularAccess = false
        configuration.timeoutIntervalForRequest = 20
        configuration.timeoutIntervalForResource = 90
        configuration.connectionProxyDictionary = ["HTTPEnable": 0, "HTTPSEnable": 0, "ProxyAutoConfigEnable": 0]
        session = URLSession(configuration: configuration, delegate: DirectConnection(), delegateQueue: nil)
    }

    func probe(host: String, port: UInt16) async throws -> Peer {
        let endpoint = Peer(id: "", name: "", host: host, port: port)
        let info: PeerInfo = try await request(endpoint, path: "/", method: "GET")
        guard !info.id.isEmpty, !info.name.isEmpty else { throw TransferError.message("对方设备信息无效。") }
        return Peer(id: info.id, name: info.name, host: host, port: port)
    }

    func sendText(_ text: String, to peer: Peer, from identity: PeerInfo) async throws {
        guard text.unicodeScalars.count <= LANProtocol.maximumText else { throw TransferError.message("文本过长。") }
        let body = try JSONEncoder().encode(TextPayload(text: text, fromName: identity.name))
        let reply: Acknowledgement = try await request(peer, path: "/text", method: "POST", body: body)
        guard reply.ok else { throw TransferError.message("对方没有接受文本。") }
    }

    func send(_ selections: [URL], to peer: Peer, from identity: PeerInfo,
              progress: @MainActor (String, Double) -> Void) async throws {
        for selection in selections {
            let access = selection.startAccessingSecurityScopedResource()
            defer { if access { selection.stopAccessingSecurityScopedResource() } }
            let entries = try entries(at: selection)
            guard !entries.isEmpty else { throw TransferError.message("所选文件夹内没有可发送的文件。") }
            for (url, name) in entries {
                try Task.checkCancellation()
                await progress(name, 0)
                try await sendFile(url, name: name, to: peer, from: identity) { fraction in
                    await progress(name, fraction)
                }
            }
        }
    }

    private func entries(at url: URL) throws -> [(URL, String)] {
        let keys: Set<URLResourceKey> = [.isDirectoryKey, .isRegularFileKey, .isSymbolicLinkKey]
        let type = try url.resourceValues(forKeys: keys)
        guard type.isSymbolicLink != true else { throw TransferError.message("请选择文件本身。") }
        if type.isRegularFile == true { return [(url, url.lastPathComponent)] }
        guard type.isDirectory == true else {
            throw TransferError.message("无法读取所选项目。")
        }
        var result: [(URL, String)] = []
        try collect(url, name: url.lastPathComponent, keys: keys, into: &result)
        return result
    }

    private func collect(_ directory: URL, name: String, keys: Set<URLResourceKey>,
                         into result: inout [(URL, String)]) throws {
        for url in try FileManager.default.contentsOfDirectory(at: directory, includingPropertiesForKeys: Array(keys),
                                                               options: [.skipsHiddenFiles]) {
            let type = try url.resourceValues(forKeys: keys)
            if type.isSymbolicLink == true { continue }
            let path = name + "/" + url.lastPathComponent
            if type.isDirectory == true {
                try collect(url, name: path, keys: keys, into: &result)
            } else if type.isRegularFile == true {
                result.append((url, path))
            }
        }
    }

    private func sendFile(_ url: URL, name: String, to peer: Peer, from identity: PeerInfo,
                          progress: (Double) async -> Void) async throws {
        let handle = try FileHandle(forReadingFrom: url)
        defer { try? handle.close() }
        let size = try handle.seekToEnd()
        let modified = try url.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate
        var hash = SHA256()
        hash.update(data: Data("\(identity.id)\0\(name)\0\(size)\0\(modified?.timeIntervalSince1970 ?? 0)\0".utf8))
        let sample = 64 * 1024
        try handle.seek(toOffset: 0)
        hash.update(data: try handle.read(upToCount: sample) ?? Data())
        if size > UInt64(sample) {
            try handle.seek(toOffset: size - UInt64(sample))
            hash.update(data: try handle.read(upToCount: sample) ?? Data())
        }
        let id = hash.finalize().map { String(format: "%02x", $0) }.joined()
        let metadata = OpenUpload(uploadID: id, name: name, size: size, block: LANProtocol.blockSize, sender: identity.name)
        let state: UploadStatus = try await request(peer, path: "/upload/open", method: "POST", body: JSONEncoder().encode(metadata))
        guard state.ok, (65_536...LANProtocol.maximumBlock).contains(state.block) else {
            throw TransferError.message("对方返回了无效的分块信息。")
        }
        if state.complete { await progress(1); return }

        let length = UInt64(state.block)
        let count = size / length + (size % length == 0 ? 0 : 1)
        let existing = Set(state.received.compactMap { UInt64(exactly: $0) })
        var complete = false
        for index in 0..<count {
            try Task.checkCancellation()
            let offset = index * length
            let bytes = Int(min(length, size - offset))
            if !existing.contains(index) {
                try handle.seek(toOffset: offset)
                guard let block = try handle.read(upToCount: bytes), block.count == bytes else {
                    throw TransferError.message("传输期间文件已改变。")
                }
                let reply: Acknowledgement = try await request(
                    peer, path: "/upload/block", method: "PUT", body: block,
                    type: "application/octet-stream", query: [URLQueryItem(name: "id", value: id),
                                                             URLQueryItem(name: "index", value: String(index))])
                guard reply.ok else { throw TransferError.message("对方没有接受文件分块。") }
                complete = reply.complete == true
            }
            await progress(Double(offset + UInt64(bytes)) / Double(size))
        }
        guard complete else { throw TransferError.message("对方尚未确认保存文件，请重新选择同一文件续传。") }
    }

    private func request<Response: Decodable>(_ peer: Peer, path: String, method: String, body: Data? = nil,
                                               type: String = "application/json", query: [URLQueryItem] = []) async throws -> Response {
        guard LANProtocol.localIPv4(peer.host), peer.port != 0 else {
            throw TransferError.message("请输入有效的局域网 IPv4 地址和端口。")
        }
        var address = URLComponents()
        address.scheme = "http"
        address.host = peer.host
        address.port = Int(peer.port)
        address.path = path
        if !query.isEmpty { address.queryItems = query }
        guard let url = address.url else { throw TransferError.message("设备地址无效。") }
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
        request.httpMethod = method
        request.httpBody = body
        if body != nil { request.setValue(type, forHTTPHeaderField: "Content-Type") }

        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw TransferError.message("设备响应无效。") }
        guard (200..<300).contains(http.statusCode) else {
            let error = try? JSONDecoder().decode(RemoteError.self, from: data)
            throw TransferError.message(error?.error ?? "对方返回 HTTP \(http.statusCode)。")
        }
        return try JSONDecoder().decode(Response.self, from: data)
    }
}

private struct RemoteError: Decodable { let error: String }

private final class DirectConnection: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}
