import socket
from smuqdev_c5_canfd import Board, Frame, Mode

with Board("192.168.178.82") as board:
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
