import csv
import struct
import time
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from .constants import FRAME_SIZE, HEADER_FORMAT, dlc_to_len

def _pack_frame(timestamp_ms, node_id, can_id, dlc, payload):
    return struct.pack(
        HEADER_FORMAT,
        timestamp_ms,
        node_id,
        can_id,
        dlc,
    ) + payload[:64].ljust(64, b"\x00")


def iter_esp_binary_frames(path):
    with open(path, "rb") as log_file:
        while True:
            chunk = log_file.read(FRAME_SIZE * 1000)
            if not chunk:
                return

            usable_size = len(chunk) - (len(chunk) % FRAME_SIZE)
            for offset in range(0, usable_size, FRAME_SIZE):
                yield chunk[offset:offset + FRAME_SIZE]


def iter_savvycan_asc_frames(path):
    with open(path, "r", encoding="utf-8", errors="replace") as log_file:
        for line in log_file:
            fields = line.split()
            if len(fields) < 9 or fields[1] not in ("CAN", "CANFD") or fields[3] not in ("Rx", "Tx"):
                continue

            try:
                timestamp_ms = int(float(fields[0]) * 1000)
                node_id = int(fields[2])
                can_id = int(fields[4], 16)
                dlc = min(int(fields[7], 16), 15)
                byte_count = int(fields[8])
                payload_len = min(dlc_to_len(dlc), byte_count, 64)
                payload = bytes(int(value, 16) for value in fields[9:9 + payload_len])
            except ValueError:
                continue
            if len(payload) != payload_len:
                continue

            yield _pack_frame(
                timestamp_ms,
                node_id,
                can_id,
                dlc,
                payload,
            )


def iter_analyzer_csv_frames(path):
    required_columns = {
        "No",
        "Time",
        "Node_ID",
        "CAN_ID_Hex",
        "DLC",
        "Data_Hex",
        "Decoded",
    }
    timestamp_ms = 0

    with open(path, "r", encoding="utf-8-sig", newline="") as log_file:
        reader = csv.DictReader(log_file)
        if not reader.fieldnames or not required_columns.issubset(reader.fieldnames):
            raise ValueError(
                "invalid CSV columns; expected an Analyzer CSV export"
            )

        for line_number, row in enumerate(reader, start=2):
            try:
                time_text = row["Time"].strip().removesuffix("ms").strip()
                row_time_ms = int(time_text)
                if time_text.startswith(("+", "-")):
                    timestamp_ms += row_time_ms
                else:
                    timestamp_ms = row_time_ms

                can_id = int(row["CAN_ID_Hex"].strip(), 16)
                node_id = int(row["Node_ID"].strip())
                length = int(row["DLC"].strip())
                raw_data = tuple(bytes.fromhex(row["Data_Hex"].strip()))
                if not 0 <= can_id <= 0x1FFFFFFF:
                    raise ValueError("CAN ID is outside the 29-bit range")
                if node_id not in (1, 2):
                    raise ValueError("Node_ID must be 1 or 2")
                if not 0 <= length <= 64:
                    raise ValueError("DLC payload length is outside 0..64")
                if len(raw_data) != length:
                    raise ValueError("Data_Hex length does not match DLC")

                yield {
                    "no": int(row["No"].strip()),
                    "timestamp": timestamp_ms,
                    "time": row["Time"].strip(),
                    "node_id": node_id,
                    "id_str": f"0x{can_id:X}",
                    "len": length,
                    "hex_str": row["Data_Hex"].strip(),
                    "dbc_str": row["Decoded"],
                    "clean_id": can_id,
                    "raw_data": raw_data,
                }
            except (TypeError, ValueError) as error:
                raise ValueError(f"line {line_number}: {error}") from error


class LogFileLoaderThread(QThread):
    frames_loaded = pyqtSignal(list)
    records_loaded = pyqtSignal(list)
    load_finished = pyqtSignal(int)
    load_failed = pyqtSignal(str)

    def __init__(self, filename):
        super().__init__()
        self.filename = filename
        self.running = True

    def stop(self):
        self.running = False
        self.wait()

    def run(self):
        try:
            path = Path(self.filename)
            if path.suffix.lower() == ".bin":
                frame_iterator = iter_esp_binary_frames(path)
            elif path.suffix.lower() == ".csv":
                frame_iterator = iter_analyzer_csv_frames(path)
            else:
                frame_iterator = iter_savvycan_asc_frames(path)
                
            frame_batch = []
            frame_count = 0

            for frame in frame_iterator:
                if not self.running:
                    return
                
                frame_batch.append(frame)
                frame_count += 1
                
                # Zoptymalizowany podział: paczki po 2500 ramek zapobiegają dławieniu RAMu
                if len(frame_batch) >= 2500:
                    if path.suffix.lower() == ".csv":
                        self.records_loaded.emit(frame_batch)
                    else:
                        self.frames_loaded.emit(frame_batch)
                    frame_batch = []
                    
                    # Wymuszenie 10 ms pauzy, aby system odrysował okno ładowania (QProgressDialog)
                    self.msleep(10)

            # Wysłanie ostatnich ramek, które nie dobiły do 2500
            if frame_batch:
                if path.suffix.lower() == ".csv":
                    self.records_loaded.emit(frame_batch)
                else:
                    self.frames_loaded.emit(frame_batch)
                self.msleep(10)
                
            self.load_finished.emit(frame_count)
        except OSError as error:
            self.load_failed.emit(str(error))
        except (ValueError, struct.error) as error:
            self.load_failed.emit(f"Invalid CAN log: {error}")