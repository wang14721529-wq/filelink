# FileLink Wire Protocol v1

All FileLink peers share the same protocol and may act as either sender or receiver.
Default ports: **UDP 51200** (LAN discovery) and **TCP 51201** (file transfer).

## 1. Peer Discovery (UDP 51200)

Peers broadcast a JSON `hello` beacon every 3 seconds; receivers reply with a unicast `hi` datagram:

```json
{"t":"hello","v":1,"id":"<peer-id>","name":"<device-name>","port":51201,"kind":"win|linux|macos|android"}
{"t":"hi","v":1,"id":"<peer-id>","name":"<device-name>","port":51201,"kind":"win"}
```

- Broadcast targets include `255.255.255.255` and per-interface subnet broadcast addresses.
- Peers not seen within 12 seconds (`PEER_TTL`) expire from the active device list.
- Packets with the local peer's own `id` or a non-matching `v` are ignored.

## 2. File Transfer (TCP 51201)

The **sender** connects to the **receiver** on TCP port 51201. One connection runs one session containing one or more files in sequence.

- **Control messages**: one UTF-8 JSON object followed by `\n` (read byte-by-byte so trailing file bytes are never over-buffered).
- **File payloads**: raw byte stream of exact length `size - off`.

### 2.1 Session Handshake

```json
C->S {"t":"begin","v":1,"sid":"<session-id>","name":"<sender-name>",
      "items":[{"id":"<file-id>","path":"relative/path.bin","size":123456,"mtime":1700000000}]}
S->C {"t":"begin_ok","sid":"<session-id>"}
```

- `path` uses `/` separators and is sanitized on the receiver against directory traversal.
- `id` is `sha1(f"{basename}|{size}|{int(mtime)}")[:20]`, allowing resumption across reconnects.

### 2.2 Per-File Exchange & Resume

```json
C->S {"t":"file","id":"<file-id>","size":123456,"sha":"<sender-sha256-hex>"}
S->C {"t":"go","off":0}
C->S <raw bytes from offset `off` to `size`, streamed in 1 MiB chunks>
S->C {"t":"done","id":"<file-id>","sha":"<receiver-sha256-hex>"}
```

- Incoming data is written to `<save_dir>/.filelink/<file-id>.part`.
- If `.part` already exists with `0 < len <= size`, the receiver responds with `"off": len`, hashes the existing prefix, and appends the remaining bytes.
- Both sides independently compute SHA-256 over the full file and compare digests.

### 2.3 Session End, Pause, Cancel, and Errors

```json
C->S {"t":"end"}
S->C {"t":"ended","sent":1,"bytes":123456}

C->S {"t":"pause"}
C->S {"t":"cancel","id":"<file-id>"}
S->C {"t":"err","msg":"<reason>"}
```

- **Pause during data stream**: the sender closes the TCP socket without writing control JSON into the raw file stream; the receiver retains `.part` for later resumption.
- **Cancel during data stream**: the sender closes the data connection and opens a separate short TCP connection sending `{"t":"cancel","id":"<file-id>"}` so the receiver deletes `.part`.
- On `end`, the receiver moves each completed `.part` file to `<save_dir>/<path>` (auto-renaming on collision as `<name>_1<ext>`, `<name>_2<ext>`, ...).
