# filelink

[![CI](https://github.com/wang14721529-wq/filelink/actions/workflows/ci.yml/badge.svg)](https://github.com/wang14721529-wq/filelink/actions)
[![PyPI](https://img.shields.io/pypi/v/filelink.svg)](https://pypi.org/project/filelink/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

[English](README.md) | **简体中文**

跨平台局域网文件互传工具：支持 **UDP 自动发现**（默认端口 `51200`）、**可断点续传的分块 TCP 传输**（默认端口 `51201`）与 **端到端 SHA-256 校验**。

核心协议与命令行工具仅依赖 Python 标准库；同时提供可选的 PyQt6 桌面图形界面。

## 特点与设计

针对局域网传输大视频、相册或嵌套目录时容易中断或出现半截损坏文件的问题，`filelink` 采用简洁透明的 v1 协议（详见 [`docs/PROTOCOL.md`](docs/PROTOCOL.md)）：

- **1 MiB 分块 TCP 流式传输** + 滑动窗口速率统计
- **断点续传**：接收方写入 `<接收目录>/.filelink/<file_id>.part`，重连时通过 `go` 消息协商已接收偏移量
- **带外暂停与取消**：暂停直接断开连接以保留 `.part`，绝不向文件字节流中插入控制消息；取消则另开短连接发送 `cancel` 删除半截文件
- **双端 SHA-256 校验**：发送方与接收方各自计算摘要，传输完成后比对，不一致明确报错
- **路径穿越防护**与同名冲突自动重命名（`file_1.ext`、`file_2.ext` …）
- **核心零第三方依赖**：CLI 和 Python 库仅用标准库；桌面 GUI 可选安装 PyQt6（含二维码展示、托盘通知、收发记录与图片/视频内嵌预览）

## 运行要求

- Python **3.9+**
- 桌面 GUI 可选依赖：`PyQt6>=6.5`、`qrcode>=7.4`
- 跨设备局域网互传需在防火墙放行 **UDP 51200**（发现）与 **TCP 51201**（传输）

## 安装

```bash
# 核心库 + 命令行工具（零第三方依赖）
pip install filelink

# 安装含 PyQt6 桌面端与二维码支持
pip install "filelink[gui]"

# 或从本地源码安装
pip install .
```

## 用法

### 命令行（CLI）

```bash
# 1. 在接收端启动监听（默认 TCP 51201 + UDP 51200 广播发现）
filelink receive --dir ./received

# 2. 在发送端扫描局域网内的 FileLink 设备（或查看本机全部局域网/VPN 地址）
filelink discover --timeout 5
filelink discover --local

# 3. 发送单文件、多文件或整个目录（支持 host 或 host:port）
filelink send 10.0.0.20 photo.jpg ./vacation_folder
filelink send 10.0.0.20:51201 movie.mp4

# 4. 指定端口单次会话接收（不开启 UDP 发现，适合脚本自动化）
filelink receive --host 127.0.0.1 --port 51291 --dir ./out --no-discover --max-sessions 1
```

### 桌面端（GUI）

```bash
# 需先安装：pip install ".[gui]"
filelink gui --dir ./received

# 自动构建界面并自检端口监听后退出
filelink gui --selftest
```

### 作为 Python 库使用

```python
from filelink import Receiver, Sender, Discovery

with Receiver("./received", port=51201) as recv:
    result = Sender("127.0.0.1", recv.actual_port, [("local.bin", "local.bin")]).run()
    print(result.ok, result.sent_bytes)
```

## 配置项

支持通过命令行参数或环境变量配置：

| 环境变量 | 命令行参数 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `FILELINK_SAVE_DIR` | `--dir` | `~/FileLink` | 接收文件保存目录 |
| `FILELINK_PORT` | `--port` | `51201` | TCP 文件传输端口 |
| `FILELINK_DISCOVER_PORT` | `--discover-port` | `51200` | UDP 设备发现端口 |
| `FILELINK_NAME` | `--name` | 本机主机名 | 向局域网广播的设备名称 |
| `FILELINK_KIND` | — | 系统标识（`win`/`macos`/`linux`） | 发现包中的设备类型字段 |
| `FILELINK_ID_FILE` | — | `~/.filelink_id` | 持久化 16 位设备 ID 的文件路径 |

## 已知限制

- **仅限可信局域网**：协议 v1 为明文 TCP/UDP 传输，无 TLS 加密与身份鉴权，请勿将 `51201` 端口直接暴露到公网或不可信网络。
- **自动发现限同网段**：UDP 广播无法跨越路由器或开启了 AP 隔离的 Wi-Fi；跨网段请手动指定 `host[:port]`。
- **视频预览依赖系统编解码器**：PyQt6 桌面端的视频预览依赖 `PyQt6.QtMultimedia`，若环境不支持则回退为提示文件保存路径。
- **桌面端仅展示二维码**：桌面端生成本机地址二维码供手机扫描，不提供摄像头扫码。

## 开发与测试

```bash
pip install -e .[dev]
pytest -q
```

测试套件涵盖帧编解码、路径穿越防护、本机回环 UDP 双端发现、多文件/目录 TCP 传输、暂停与断点续传、带外取消、SHA-256 篡改检测、重名处理及 CLI 端到端测试。

## 路线图（Roadmap）

对应追踪于 [GitHub Issues](https://github.com/wang14721529-wq/filelink/issues)：

- [#1](https://github.com/wang14721529-wq/filelink/issues/1) — 可选配对码（PIN）与 TLS 加密的 v2 握手协议（用于非可信网络）
- [#2](https://github.com/wang14721529-wq/filelink/issues/2) — 通过 GitHub Actions 自动打包发布免安装 Windows EXE

## 许可证

[MIT](LICENSE)
