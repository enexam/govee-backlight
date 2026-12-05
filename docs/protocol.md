# H6609 LAN protocol

```mermaid
flowchart LR
    A[Bottom 33 to 22] --> B[Right 22 to 17]
    B --> C[Top 17 to 6]
    C --> D[Left 6 to 1]
```

The H6609 has 36 groups of three LEDs: 12 on each long edge and six on each short edge. Three corners share one color, so the strip takes 33 colors.

| Edge, walking from bottom-left | Slots |
| --- | --- |
| Bottom, left → right | 33 to 22 |
| Right, bottom → top | 22 to 17 |
| Top, right → left | 17 to 6 |
| Left, top → bottom | 6 to 1 |

Slots 22, 17 and 6 are the shared corners. The map was derived from a repeated color pattern, not from a one-slot-at-a-time test.

The protocol was decoded from Govee Desktop's DreamView traffic and confirmed against the strip. Firmware tested: Wi-Fi `1.06.24`, BLE `3.00.05`.

- **Transport:** JSON over UDP to the strip's port 4003. Status replies arrive on local port 4002. Color and mode commands use `{"msg":{"cmd":"razer","data":{"pt":"<base64>"}}}`.
- **Mode:** `B1 01` (`bb0001b1010a`) enables streaming and `B1 00` (`bb0001b1000b`) disables it. `B4` frames alone do nothing until streaming is enabled.
- **Colors:** `BB 00 86 B4 00 21` followed by 33 records of `R G B flag` and a checksum. The XOR of the whole frame is zero. The flag is `02` for records 6, 17 and 22 and `01` otherwise; its meaning is unknown, so it is preserved.
- **Status:** `{"msg":{"cmd":"devStatus","data":{}}}` returns `onOff` and the color temperature. The strip drops some status replies while it streams.

The community [Govee LAN protocol notes](https://github.com/damient/govee-toolkit/blob/main/docs/protocol/lan.md) also document `B4`.

```mermaid
sequenceDiagram
    participant App
    participant Strip
    App->>Strip: scan multicast UDP 4001
    Strip-->>App: scan reply UDP 4002
    App->>Strip: devStatus UDP 4003
    Strip-->>App: status UDP 4002
    App->>Strip: B1 enable UDP 4003
    App->>Strip: B4 colors UDP 4003
    App->>Strip: B1 disable UDP 4003
```

Scan sends `{"msg":{"cmd":"scan","data":{"account_topic":"reserve"}}}` to `239.255.255.250:4001`. Replies contain `ip`, `sku`, and `device`. Only private IPv4 H6609 replies are accepted. Multiple matches are selected deterministically by device ID and address. The socket joins the multicast group on UDP 4002.
