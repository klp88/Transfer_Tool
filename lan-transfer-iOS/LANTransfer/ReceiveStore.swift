import Foundation

enum ReceivedItem {
    case text(sender: String, text: String)
    case file(sender: String, url: URL)
}

struct HTTPResponse {
    let status: Int
    let json: [String: Any]

    var wireData: Data {
        let body = (try? JSONSerialization.data(withJSONObject: json)) ?? Data("{}".utf8)
        let phrases = [200: "OK", 400: "Bad Request", 404: "Not Found", 409: "Conflict",
                       413: "Content Too Large", 429: "Too Many Requests", 500: "Internal Server Error"]
        var result = Data("HTTP/1.1 \(status) \(phrases[status] ?? "Error")\r\nContent-Type: application/json\r\nContent-Length: \(body.count)\r\nConnection: close\r\n\r\n".utf8)
        result.append(body)
        return result
    }

    static func error(_ status: Int, _ message: String) -> Self {
        Self(status: status, json: ["ok": false, "error": message])
    }
}

// All reads and writes run on the listener's serial queue.
final class ReceiveStore {
    private struct Upload {
        let metadata: OpenUpload
        let path: [String]
        var blocks = Set<Int>()
        var lastActivity = Date()
        var saved: URL?

        var blockCount: Int {
            Int((metadata.size + UInt64(metadata.block) - 1) / UInt64(metadata.block))
        }
    }

    private let files = FileManager.default
    private let inbox: URL
    private let scratch: URL
    private var uploads: [String: Upload] = [:]

    init(inbox: URL, scratch: URL) {
        self.inbox = inbox
        self.scratch = scratch
    }

    func handle(_ request: HTTPRequest, identity: PeerInfo, onItem: (ReceivedItem) -> Void) -> HTTPResponse {
        do {
            switch (request.method, request.target.path) {
            case ("GET", "/"):
                return HTTPResponse(status: 200, json: ["id": identity.id, "name": identity.name])
            case ("POST", "/text"):
                let payload = try JSONDecoder().decode(TextPayload.self, from: request.body)
                let text = String(payload.text.unicodeScalars.prefix(LANProtocol.maximumText))
                onItem(.text(sender: String((payload.fromName ?? "未知设备").prefix(200)), text: text))
                return HTTPResponse(status: 200, json: ["ok": true])
            case ("POST", "/upload/open"):
                let metadata = try JSONDecoder().decode(OpenUpload.self, from: request.body)
                return try open(metadata, onItem: onItem)
            case ("PUT", "/upload/block"):
                return try write(request, onItem: onItem)
            case ("POST", "/upload/batch/done"):
                // Files are committed individually as soon as their last block arrives.
                return HTTPResponse(status: 200, json: ["ok": true, "files": 0])
            default:
                return .error(404, "接口不存在。")
            }
        } catch is DecodingError {
            return .error(400, "无效的请求数据。")
        } catch {
            return .error(500, "无法保存文件，请检查 iPhone 的可用存储空间。")
        }
    }

    private func open(_ metadata: OpenUpload, onItem: (ReceivedItem) -> Void) throws -> HTTPResponse {
        let id = metadata.uploadID
        guard id.utf8.count == 64, id.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
              (65_536...LANProtocol.maximumBlock).contains(metadata.block),
              let path = safePath(metadata.name) else { return .error(400, "无效的上传参数。") }
        guard metadata.size <= 32 * 1024 * 1024 * 1024 else { return .error(413, "单个文件最多 32 GB。") }

        prune()
        if let previous = uploads[id] {
            guard previous.metadata.name == metadata.name, previous.metadata.size == metadata.size,
                  previous.metadata.block == metadata.block else { return .error(409, "上传参数已改变。") }
            uploads[id]?.lastActivity = Date()
            if previous.saved == nil, previous.blocks.count == previous.blockCount {
                try finish(id, onItem: onItem)
            }
        } else {
            guard uploads.values.lazy.filter({ $0.saved == nil }).count < 128 else {
                return .error(429, "未完成的上传过多，请稍后重试。")
            }
            try files.createDirectory(at: scratch, withIntermediateDirectories: true)
            try Data().write(to: partial(id), options: .atomic)
            uploads[id] = Upload(metadata: metadata, path: path)
            if metadata.size == 0 { try finish(id, onItem: onItem) }
        }
        guard let upload = uploads[id] else { return .error(500, "找不到上传状态。") }
        var response: [String: Any] = ["ok": true, "block": upload.metadata.block,
                                      "size": upload.metadata.size, "received": upload.blocks.sorted(),
                                      "total": upload.blockCount, "complete": upload.saved != nil]
        if let saved = upload.saved { response["saved"] = savedInfo(saved, upload: upload) }
        return HTTPResponse(status: 200, json: response)
    }

    private func write(_ request: HTTPRequest, onItem: (ReceivedItem) -> Void) throws -> HTTPResponse {
        guard let id = request.parameter("id"), let index = request.parameter("index").flatMap(Int.init) else {
            return .error(400, "缺少分块参数。")
        }
        guard let upload = uploads[id] else { return .error(404, "没有这次上传的断点。") }
        if let saved = upload.saved {
            return HTTPResponse(status: 200, json: ["ok": true, "complete": true, "saved": savedInfo(saved, upload: upload)])
        }
        guard (0..<upload.blockCount).contains(index) else { return .error(400, "分块序号超出范围。") }
        let offset = UInt64(index) * UInt64(upload.metadata.block)
        guard UInt64(request.body.count) == min(UInt64(upload.metadata.block), upload.metadata.size - offset) else {
            return .error(400, "分块长度不匹配。")
        }
        if !upload.blocks.contains(index) {
            let handle = try FileHandle(forWritingTo: partial(id))
            defer { try? handle.close() }
            try handle.seek(toOffset: offset)
            try handle.write(contentsOf: request.body)
            try handle.synchronize()
            uploads[id]?.blocks.insert(index)
        }
        uploads[id]?.lastActivity = Date()
        if uploads[id]?.blocks.count == upload.blockCount {
            try finish(id, onItem: onItem)
        }
        if let saved = uploads[id]?.saved {
            return HTTPResponse(status: 200, json: ["ok": true, "complete": true, "saved": savedInfo(saved, upload: upload)])
        }
        return HTTPResponse(status: 200, json: ["ok": true, "complete": false,
                                                "received": uploads[id]?.blocks.count ?? 0, "total": upload.blockCount])
    }

    private func finish(_ id: String, onItem: (ReceivedItem) -> Void) throws {
        guard let upload = uploads[id], upload.saved == nil, let name = upload.path.last else { return }
        if (try? inbox.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == true {
            throw TransferError.message("接收目录是符号链接。")
        }
        try files.createDirectory(at: inbox, withIntermediateDirectories: true)
        var directory = inbox
        for component in upload.path.dropLast() {
            directory.appendPathComponent(component, isDirectory: true)
            if (try? directory.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink) == true {
                throw TransferError.message("接收目录包含符号链接。")
            }
            try files.createDirectory(at: directory, withIntermediateDirectories: true)
        }
        let original = directory.appendingPathComponent(name)
        let stem = original.deletingPathExtension().lastPathComponent
        let suffix = original.pathExtension.isEmpty ? "" : ".\(original.pathExtension)"
        var destination = original
        var number = 1
        while files.fileExists(atPath: destination.path) || (try? files.destinationOfSymbolicLink(atPath: destination.path)) != nil {
            destination = directory.appendingPathComponent("\(stem) (\(number))\(suffix)")
            number += 1
        }
        try files.moveItem(at: partial(id), to: destination)
        uploads[id]?.saved = destination
        onItem(.file(sender: String(upload.metadata.sender.prefix(200)), url: destination))
    }

    private func savedInfo(_ url: URL, upload: Upload) -> [String: Any] {
        let relative = (upload.path.dropLast() + [url.lastPathComponent]).joined(separator: "/")
        return ["name": url.lastPathComponent, "path": relative, "size": upload.metadata.size]
    }

    private func safePath(_ name: String) -> [String]? {
        let parts = name.replacingOccurrences(of: "\\", with: "/").components(separatedBy: "/")
        guard parts.count <= 32, parts.allSatisfy({ part in
            !part.isEmpty && part != "." && part != ".." && part.utf8.count <= 225
                && !part.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) || $0 == ":" })
        }) else { return nil }
        return parts
    }

    private func partial(_ id: String) -> URL { scratch.appendingPathComponent(id) }

    private func prune() {
        let now = Date()
        let expired = uploads.filter { now.timeIntervalSince($0.value.lastActivity) > ($0.value.saved == nil ? 3600 : 180) }
        for (id, upload) in expired {
            if upload.saved == nil { try? files.removeItem(at: partial(id)) }
            uploads.removeValue(forKey: id)
        }
    }
}
