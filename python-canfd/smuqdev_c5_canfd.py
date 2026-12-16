"""TCP client for the Smuqdev ESP32-C5 dual CAN FD board."""

import socket
import struct
import threading
from dataclasses import dataclass
from enum import IntEnum
from typing import Optional

_FRAME = struct.Struct("<IBIB64s")
_HEADER = struct.Struct("<BH")
_CONTROL = struct.Struct("<IBIIB")
_BRIDGE = struct.Struct("<IBBIIB64s")
_MAGIC = 0x314E4143
_LENGTHS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64)


class ProtocolError(Exception):
    """The board returned an invalid response or frame."""


class CommandRejected(ProtocolError):
    """The board rejected a control command."""


class Mode(IntEnum):
    BRIDGE = 0
    SD_LOGGER = 1
    TCP_SERVER = 2
    NONE = 3


@dataclass(frozen=True)
class ModeStatus:
    mode: Mode
    remote_enabled: bool


@dataclass(frozen=True)
class Frame:
    node_id: int
    arbitration_id: int
    data: bytes = b""
    extended: bool = False
    timestamp_ms: int = 0

    def __post_init__(self):
        if self.node_id not in (1, 2):
            raise ValueError("node_id must be 1 or 2")
        if not 0 <= self.arbitration_id <= (0x1FFFFFFF if self.extended else 0x7FF):
            raise ValueError("CAN identifier out of range")
        if not isinstance(self.data, bytes):
            raise TypeError("data must be bytes")
        if len(self.data) > 64:
            raise ValueError("CAN FD payload cannot exceed 64 bytes")
        if not 0 <= self.timestamp_ms <= 0xFFFFFFFF:
            raise ValueError("timestamp_ms must fit in 32 bits")


def _dlc_for_length(length: int) -> int:
    return next(dlc for dlc, size in enumerate(_LENGTHS) if length <= size)


def _encode_frame(frame: Frame) -> bytes:
    dlc = _dlc_for_length(len(frame.data))
    can_id = frame.arbitration_id | (0x80000000 if frame.extended else 0)
    return _FRAME.pack(frame.timestamp_ms, frame.node_id, can_id, dlc, frame.data)


def _decode_frame(raw: bytes) -> Frame:
    timestamp, node_id, can_id, dlc, data = _FRAME.unpack(raw)
    if dlc >= len(_LENGTHS) or can_id & 0x60000000:
        raise ProtocolError("Invalid frame received from board")
    try:
        return Frame(node_id, can_id & 0x1FFFFFFF, data[:_LENGTHS[dlc]],
                     bool(can_id & 0x80000000), timestamp)
    except ValueError as error:
        raise ProtocolError("Invalid frame received from board") from error


class Board:
    """Synchronous client. Frame reception and commands may run in separate threads."""

    def __init__(self, host: str, stream_port: int = 3333,
                 command_port: int = 3334, timeout: Optional[float] = 2.0):
        self.host = host
        self.stream_port = stream_port
        self.command_port = command_port
        self.timeout = timeout
        self._stream: Optional[socket.socket] = None
        self._command: Optional[socket.socket] = None
        self._receive_buffer = bytearray()
        self._receive_lock = threading.Lock()
        self._command_lock = threading.Lock()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def close(self):
        """Close both connections. Do not call concurrently with other methods."""
        for sock in (self._stream, self._command):
            if sock is not None:
                sock.close()
        self._stream = None
        self._command = None
        self._receive_buffer.clear()

    def receive(self) -> Frame:
        """Receive one frame. A socket.timeout leaves partial frame data intact."""
        with self._receive_lock:
            if self._stream is None:
                self._stream = socket.create_connection(
                    (self.host, self.stream_port), self.timeout)
            try:
                while len(self._receive_buffer) < _FRAME.size:
                    chunk = self._stream.recv(_FRAME.size - len(self._receive_buffer))
                    if not chunk:
                        raise ConnectionError("Board closed the frame stream")
                    self._receive_buffer.extend(chunk)
            except socket.timeout:
                raise
            except OSError:
                self._stream.close()
                self._stream = None
                self._receive_buffer.clear()
                raise
            raw = bytes(self._receive_buffer)
            self._receive_buffer.clear()
            return _decode_frame(raw)

    def _send(self, packet_type: int, payload: bytes, response_size: int) -> bytes:
        with self._command_lock:
            try:
                if self._command is None:
                    self._command = socket.create_connection(
                        (self.host, self.command_port), self.timeout)
                    self._command.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._command.sendall(_HEADER.pack(packet_type, len(payload)) + payload)
                response = bytearray()
                while len(response) < response_size:
                    chunk = self._command.recv(response_size - len(response))
                    if not chunk:
                        raise ConnectionError("Board closed the command connection")
                    response.extend(chunk)
                return bytes(response)
            except OSError:
                if self._command is not None:
                    self._command.close()
                    self._command = None
                raise

    def send(self, frame: Frame):
        """Queue a CAN frame; firmware provides no delivery acknowledgement."""
        self._send(1, _encode_frame(frame), 0)

    def configure(self, node_id: int, arbitration_bitrate: int,
                  data_bitrate: int, listen_only: bool = False):
        """Configure a channel; data_bitrate=0 selects classical CAN."""
        if node_id not in (1, 2):
            raise ValueError("node_id must be 1 or 2")
        if not 0 < arbitration_bitrate <= 0xFFFFFFFF or not 0 <= data_bitrate <= 0xFFFFFFFF:
            raise ValueError("bitrates must fit in 32 bits and arbitration bitrate must be positive")
        payload = _CONTROL.pack(_MAGIC, node_id, arbitration_bitrate, data_bitrate, listen_only)
        self._check_ack(self._send(2, payload, 1))

    def mode(self) -> ModeStatus:
        """Query the current mode and whether remote mode control is enabled."""
        return self._mode_command(0xFF)

    def set_mode(self, mode: Mode) -> ModeStatus:
        """Request a mode; remote control must be enabled on the board."""
        mode = Mode(mode)
        if mode == Mode.NONE:
            raise ValueError("NONE is a status, not a selectable mode")
        return self._mode_command(mode)

    def _mode_command(self, requested: int) -> ModeStatus:
        response = self._send(4, bytes([requested]), 2)
        self._check_ack(response)
        if response[1] & 0x70:
            raise ProtocolError("Invalid mode status from board")
        try:
            return ModeStatus(Mode(response[1] & 0x0F), bool(response[1] & 0x80))
        except ValueError as error:
            raise ProtocolError("Unknown mode from board") from error

    def configure_bridge_replacement(self, enabled: bool, replacement: Frame,
                                     filter_id: Optional[int] = None):
        """Replace CAN 1 to CAN 2 bridge frames, optionally matching an ID."""
        if filter_id is not None and not 0 <= filter_id <= 0x1FFFFFFF:
            raise ValueError("filter_id must be a 29-bit CAN identifier")
        can_id = replacement.arbitration_id | (0x80000000 if replacement.extended else 0)
        payload = _BRIDGE.pack(_MAGIC, enabled, filter_id is not None,
                               filter_id if filter_id is not None else 0,
                               can_id, _dlc_for_length(len(replacement.data)), replacement.data)
        self._check_ack(self._send(5, payload, 1))

    @staticmethod
    def _check_ack(response: bytes):
        if response[0] == 1:
            raise CommandRejected("Board rejected the control command")
        if response[0] != 0:
            raise ProtocolError("Invalid acknowledgement from board")
