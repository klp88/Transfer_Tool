import Foundation

enum LANProtocol {
    static let service = "_lanshare._tcp"
    static let blockSize = 4 * 1024 * 1024
    static let maximumBlock = 16 * 1024 * 1024
    static let maximumText = 1_000_000

    static func localIPv4(_ host: String) -> Bool {
        let fields = host.split(separator: ".", omittingEmptySubsequences: false)
        let bytes = fields.compactMap { UInt8($0) }
        guard fields.count == 4, bytes.count == 4,
              zip(fields, bytes).allSatisfy({ $0.0 == String($0.1) }) else { return false }
        return bytes[0] == 10 || (bytes[0] == 172 && (16...31).contains(bytes[1]))
            || (bytes[0] == 192 && bytes[1] == 168) || (bytes[0] == 169 && bytes[1] == 254)
    }
}

struct PeerInfo: Codable {
    let id: String
    let name: String
}

struct Peer: Identifiable {
    let id: String
    let name: String
    let host: String
    let port: UInt16
    var address: String { "\(host):\(port)" }
}

struct TextPayload: Codable {
    let text: String
    let fromName: String?

    enum CodingKeys: String, CodingKey {
        case text
        case fromName = "from_name"
    }
}

struct OpenUpload: Codable {
    let uploadID: String
    let name: String
    let size: UInt64
    let block: Int
    let sender: String

    enum CodingKeys: String, CodingKey {
        case uploadID = "upload_id"
        case name, size, block
        case sender = "from"
    }
}

struct UploadStatus: Decodable {
    let ok: Bool
    let complete: Bool
    let block: Int
    let received: [Int]
}

struct Acknowledgement: Decodable {
    let ok: Bool
    let complete: Bool?
}

enum TransferError: LocalizedError {
    case message(String)

    var errorDescription: String? {
        switch self {
        case .message(let message): return message
        }
    }
}

struct HTTPRequest {
    let method: String
    let target: URLComponents
    let body: Data

    func parameter(_ name: String) -> String? {
        target.queryItems?.first(where: { $0.name == name })?.value
    }
}

struct HTTPRequestReader {
    enum ReadingError: Error { case invalid, tooLarge }

    private static let delimiter = Data("\r\n\r\n".utf8)
    private static let maximumHeader = 16 * 1024
    private var buffer = Data()
    private var headers: (method: String, target: URLComponents, end: Int, size: Int)?

    mutating func append(_ data: Data) throws -> HTTPRequest? {
        guard buffer.count + data.count <= LANProtocol.maximumBlock + Self.maximumHeader else {
            throw ReadingError.tooLarge
        }
        buffer.append(data)
        if headers == nil, let separator = buffer.range(of: Self.delimiter) {
            guard separator.upperBound <= Self.maximumHeader,
                  let header = String(data: buffer[..<separator.lowerBound], encoding: .utf8) else {
                throw ReadingError.invalid
            }
            headers = try parse(header, end: separator.upperBound)
        }
        guard let headers else {
            if buffer.count >= Self.maximumHeader { throw ReadingError.tooLarge }
            return nil
        }
        let end = headers.end + headers.size
        guard buffer.count >= end else { return nil }
        return HTTPRequest(method: headers.method, target: headers.target,
                           body: buffer.subdata(in: headers.end..<end))
    }

    private func parse(_ header: String, end: Int) throws -> (String, URLComponents, Int, Int) {
        let lines = header.components(separatedBy: "\r\n")
        let first = lines[0].split(separator: " ")
        guard first.count == 3, ["HTTP/1.0", "HTTP/1.1"].contains(first[2]),
              first[1].hasPrefix("/"), !first[1].hasPrefix("//"),
              let target = URLComponents(string: String(first[1])), target.fragment == nil else {
            throw ReadingError.invalid
        }
        var length: Int?
        for line in lines.dropFirst() {
            let parts = line.split(separator: ":", maxSplits: 1, omittingEmptySubsequences: false)
            guard parts.count == 2, !parts[0].isEmpty,
                  parts[0] == parts[0].trimmingCharacters(in: .whitespaces) else {
                throw ReadingError.invalid
            }
            switch parts[0].lowercased() {
            case "transfer-encoding": throw ReadingError.invalid
            case "content-length":
                let value = parts[1].trimmingCharacters(in: .whitespaces)
                guard length == nil, !value.isEmpty, value.utf8.allSatisfy({ (48...57).contains($0) }),
                      let count = Int(value) else { throw ReadingError.invalid }
                guard count <= LANProtocol.maximumBlock else { throw ReadingError.tooLarge }
                length = count
            default: break
            }
        }
        return (String(first[0]), target, end, length ?? 0)
    }
}
