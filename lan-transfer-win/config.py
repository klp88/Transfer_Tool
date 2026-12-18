"""共享配置：局域网数据互传工具。"""
from __future__ import annotations

# UDP 发现端口（同一局域网内所有节点监听/广播同一个端口）
DISCOVERY_PORT = 45678

# 心跳广播间隔（秒）
HEARTBEAT_INTERVAL = 2.0

# 发现消息中断后，定期直连对端的 HTTP 服务验证在线状态（秒）
PEER_CHECK_INTERVAL = 5.0

# 持续未收到发现消息且直连失败，超过该时间才移除设备（秒）
PEER_TIMEOUT = 30.0

# 发现报文中的类型标记，用于过滤无关 UDP 包
MAGIC = "lan-share"

# 单条文本最大长度（字符）
MAX_TEXT_LEN = 1_000_000

# 接收文件保存目录（相对于程序运行目录）
RECEIVED_DIR = "received"

# 收发 HTTP 超时（秒）：文本等短请求
HTTP_TIMEOUT = 30

# 分块上传。每块传完就记入断点，中断后只重传未完成的块。
UPLOAD_BLOCK_SIZE = 4 * 1024 * 1024

# 同一批数据的并行连接数。局域网里单条 TCP 经常吃不满带宽。
UPLOAD_PARALLEL = 4

# 单个分块在连接中断或超时时的额外重试次数
UPLOAD_BLOCK_RETRIES = 2

# 分块请求超时（连接秒数, 读取秒数）
UPLOAD_CONNECT_TIMEOUT = 5
UPLOAD_READ_TIMEOUT = 90

# 接收端记住“刚刚传完”的结果，最后一次应答丢失时不必整文件重传（秒）
UPLOAD_COMPLETE_GRACE = 180

# 未完成的断点超过该时间就删除（秒）
PARTIAL_TTL = 7 * 24 * 3600

# 套接字发送/接收缓冲（字节）
SOCKET_BUFFER = 1024 * 1024

# 允许的分块大小范围，避免异常参数一次撑满内存
MIN_BLOCK_SIZE = 64 * 1024
MAX_BLOCK_SIZE = 16 * 1024 * 1024


def block_count(size: int, block: int) -> int:
    """文件按 block 切分后的块数。空文件为 0。"""
    if size <= 0:
        return 0
    return (size + block - 1) // block


def block_length(index: int, size: int, block: int) -> int:
    """第 index 块的字节数。最后一块可能更短。"""
    start = index * block
    if start >= size:
        return 0
    remain = size - start
    return remain if remain < block else block
