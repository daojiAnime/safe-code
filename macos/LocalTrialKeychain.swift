import CryptoKit
import Darwin
import Foundation

// Local trial bundles opt in with a sealed hash of their fixed reader.
func readThroughLocalTrialHelper(digest: String, allowPrompt: Bool) throws -> Data {
    func failure(_ message: String) -> NSError {
        NSError(domain: "SafeCode.LocalTrialKeychain", code: 1, userInfo: [NSLocalizedDescriptionKey:message])
    }
    let helper = Bundle.main.resourceURL!.appendingPathComponent("SafeCodeLocalKeychainReader")
    let bytes = try Data(contentsOf: helper)
    let actual = SHA256.hash(data: bytes).map { String(format: "%02x", $0) }.joined()
    guard actual == digest else { throw failure("本机试用钥匙串组件的校验值不符。") }

    var sockets: [Int32] = [-1,-1]
    guard socketpair(AF_UNIX, SOCK_STREAM, 0, &sockets) == 0 else {
        throw failure("无法连接本机试用钥匙串组件。")
    }
    let receiving = FileHandle(fileDescriptor:sockets[0],closeOnDealloc:true)
    let sending = FileHandle(fileDescriptor:sockets[1],closeOnDealloc:true)
    defer { try? receiving.close(); try? sending.close() }
    for descriptor in sockets {
        guard fcntl(descriptor,F_SETFD,FD_CLOEXEC) == 0 else {
            throw failure("无法保护本机钥匙串连接。")
        }
    }
    let process = Process()
    process.executableURL = helper
    process.arguments = [allowPrompt ? "--interactive" : "--quiet"]
    process.environment = [:]
    process.standardInput = FileHandle.nullDevice
    process.standardOutput = sending
    process.standardError = FileHandle.nullDevice
    try process.run()
    try sending.close()
    let material = try receiving.readToEnd() ?? Data()
    process.waitUntilExit()
    guard process.terminationStatus == 0 && material.count == 32 else {
        if process.terminationStatus == 66 {
            throw failure("找不到原来的钥匙串密钥，已保留本机加密数据。")
        }
        throw failure("未获得本机试用钥匙串组件的授权。")
    }
    return material
}
