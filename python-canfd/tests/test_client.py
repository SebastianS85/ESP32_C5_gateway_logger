import socket
import struct
import unittest
from unittest.mock import patch

from smuqdev_c5_canfd import Board, CommandRejected, Frame, Mode, ProtocolError


class FakeSocket:
    def __init__(self, chunks=()):
        self.chunks = list(chunks)
        self.sent = []
        self.closed = False

    def setsockopt(self, *args):
        pass

    def sendall(self, data):
        self.sent.append(data)

    def recv(self, size):
        chunk = self.chunks.pop(0)
        if isinstance(chunk, BaseException):
            raise chunk
        if len(chunk) > size:
            self.chunks.insert(0, chunk[size:])
        return chunk[:size]

    def close(self):
        self.closed = True


class ClientTests(unittest.TestCase):
    def test_fragmented_frame_survives_timeout(self):
        raw = struct.pack("<IBIB64s", 123, 2, 0x80000000 | 0x18DAF110,
                          9, b"abcdefghijkl")
        stream = FakeSocket([raw[:7], socket.timeout(), raw[7:]])
        with patch("smuqdev_c5_canfd.socket.create_connection", return_value=stream):
            with Board("board") as board:
                with self.assertRaises(socket.timeout):
                    board.receive()
                frame = board.receive()
                self.assertEqual(frame, Frame(2, 0x18DAF110, b"abcdefghijkl", True, 123))
        self.assertTrue(stream.closed)

    def test_frame_injection_and_controls(self):
        command = FakeSocket([b"\x00", b"\x00", b"\x00", b"\x82"])
        with patch("smuqdev_c5_canfd.socket.create_connection", return_value=command):
            with Board("board") as board:
                board.send(Frame(1, 0x123, bytes(range(9))))
                board.configure(2, 500000, 0, True)
                board.configure_bridge_replacement(True, Frame(1, 0x123, b"\xaa"), 0x456)
                status = board.mode()
        packet = command.sent[0]
        self.assertEqual(struct.unpack_from("<BH", packet), (1, 74))
        timestamp, node, can_id, dlc, data = struct.unpack_from("<IBIB64s", packet, 3)
        self.assertEqual((timestamp, node, can_id, dlc), (0, 1, 0x123, 9))
        self.assertEqual(data[:12], bytes(range(9)) + b"\x00" * 3)
        self.assertEqual(command.sent[1], struct.pack("<BHIBIIB", 2, 14, 0x314E4143,
                                                       2, 500000, 0, 1))
        self.assertEqual(command.sent[2], struct.pack("<BHIBBIIB64s", 5, 79, 0x314E4143,
                                                       1, 1, 0x456, 0x123, 1, b"\xaa"))
        self.assertEqual(command.sent[3], b"\x04\x01\x00\xff")
        self.assertEqual((status.mode, status.remote_enabled), (Mode.TCP_SERVER, True))

    def test_command_timeout_discards_connection(self):
        first = FakeSocket([socket.timeout()])
        second = FakeSocket([b"\x00", b"\x80"])
        with patch("smuqdev_c5_canfd.socket.create_connection", side_effect=[first, second]):
            with Board("board") as board:
                with self.assertRaises(socket.timeout):
                    board.mode()
                self.assertEqual(board.mode().mode, Mode.BRIDGE)
        self.assertTrue(first.closed)
        self.assertTrue(second.closed)

    def test_rejection_and_invalid_input(self):
        command = FakeSocket([b"\x01", b"\x00"])
        with patch("smuqdev_c5_canfd.socket.create_connection", return_value=command):
            with Board("board") as board:
                with self.assertRaises(CommandRejected):
                    board.set_mode(Mode.BRIDGE)
                with self.assertRaises(ValueError):
                    board.set_mode(Mode.NONE)
                with self.assertRaises(ValueError):
                    board.send(Frame(1, 0x800))
                with self.assertRaises(ValueError):
                    board.send(Frame(1, 0x123, b"x" * 65))

    def test_bad_frame_and_closed_stream(self):
        raw = struct.pack("<IBIB64s", 0, 1, 0x123, 16, b"")
        stream = FakeSocket([raw, b""])
        with patch("smuqdev_c5_canfd.socket.create_connection", return_value=stream):
            with Board("board") as board:
                with self.assertRaises(ProtocolError):
                    board.receive()
                with self.assertRaises(ConnectionError):
                    board.receive()
        self.assertTrue(stream.closed)


if __name__ == "__main__":
    unittest.main()
