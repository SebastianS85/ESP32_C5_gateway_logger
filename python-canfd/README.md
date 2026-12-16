# Smuqdev C5 CAN FD Python client

A standalone, standard-library TCP client for the firmware in this repository.
It does not require the Qt CAN analyser or `python-can`.

Install from a checkout:

```powershell
python -m pip install .\python-canfd
```

The package is not published to PyPI; install it from this directory or build
and distribute it separately.

```python
import socket
from smuqdev_c5_canfd import Board, Frame, Mode

with Board("192.168.1.100") as board:
    status = board.mode()
    print(status.mode, status.remote_enabled)
    if status.remote_enabled:
        board.set_mode(Mode.TCP_SERVER)

    board.configure(node_id=1, arbitration_bitrate=500_000,
                    data_bitrate=2_000_000)
    board.send(Frame(node_id=1, arbitration_id=0x123, data=b"\x01\x02"))

    while True:
        try:
            frame = board.receive()
        except socket.timeout:
            continue
        print(frame.timestamp_ms, frame.node_id, hex(frame.arbitration_id),
              frame.extended, frame.data.hex(" "))
```

The board must have Wi-Fi/TCP services enabled. The frame stream defaults to
port 3333 and the command connection to port 3334; both can be overridden in
`Board`. Connections open on first use and close on exit. Only one client per
port is served at a time by the firmware. Frames stream only in TCP server
mode. Frame timestamps are milliseconds since board startup and wrap at 32 bits.
With the current firmware, PCF8574 P0 low (DIP4/A4) or all four mode inputs
high enables remote control; it starts in `Mode.NONE` until a mode is selected.
Otherwise P2 low selects fixed TCP server mode.

`receive()` and control operations can run in separate threads. Socket errors,
including `TimeoutError`, propagate to the caller. A receive timeout retains a
partially received frame, so `receive()` can be called again. After a command
timeout or disconnect the connection is discarded; the command may already
have been executed, so retry only if appropriate. Close the board after workers
have stopped.

`send()` only sends the request to the board: the firmware does **not**
acknowledge frame injection or guarantee CAN delivery. Control commands raise
`CommandRejected` if rejected. Configuration changes are saved by the
firmware; `data_bitrate=0` selects classical CAN. Changing the mode requires
remote control enabled on the board, and may stop the frame stream.

CAN FD payloads of lengths 9, 10, 11, 13-15, etc. are padded with zeroes to
the next legal CAN FD length. Receiving returns all bytes indicated by the
DLC. Extended IDs must be selected explicitly, e.g.
`Frame(1, 0x18DAF110, b"\x01", extended=True)`.

For the optional CAN 1 to CAN 2 bridge replacement:

```python
board.configure_bridge_replacement(
    enabled=True, replacement=Frame(1, 0x456, b"\x11\x22"),
    filter_id=0x123,  # omit to replace every bridged frame
)
```

The replacement frame's node and timestamp are not used; the filter matches
the numeric ID regardless of standard/extended format. This modifies live
bridge traffic. Disable it explicitly with `enabled=False` when finished.
