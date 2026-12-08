"""Capture only local UU responses addressed to the installed Epic Seven client."""

import argparse
import base64
import ctypes
from ctypes import wintypes
import io
import json
import msvcrt
import os
from pathlib import Path
import socket
import struct
import sys
import threading
import time


LOOPBACK_ADDRESS = 0x0100007F
MAX_CAPTURE_BYTES = 32 * 1024 * 1024
TCP_ROW = struct.Struct("<6I")


class GameConnections:
    def __init__(self, executable, port):
        self.executable = os.path.normcase(os.path.abspath(executable))
        self.port = port
        native = ctypes.WinDLL("kernel32")
        self.open_process = native.OpenProcess
        self.open_process.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.open_process.restype = wintypes.HANDLE
        self.query_executable = native.QueryFullProcessImageNameW
        self.query_executable.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self.close_handle = native.CloseHandle
        self.close_handle.argtypes = [wintypes.HANDLE]
        self.get_table = ctypes.WinDLL("iphlpapi").GetExtendedTcpTable
        self.get_table.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
            wintypes.ULONG, ctypes.c_int, wintypes.ULONG,
        ]

    def owns_process(self, pid):
        handle = self.open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            length = wintypes.DWORD(1024)
            name = ctypes.create_unicode_buffer(length.value)
            if not self.query_executable(handle, 0, name, ctypes.byref(length)):
                return False
            return os.path.normcase(name.value) == self.executable
        finally:
            self.close_handle(handle)

    def local_ports(self):
        size = wintypes.DWORD()
        # AF_INET and TCP_TABLE_OWNER_PID_ALL, including sockets still connecting.
        self.get_table(None, ctypes.byref(size), False, socket.AF_INET, 5, 0)
        for _ in range(3):
            table = ctypes.create_string_buffer(size.value)
            status = self.get_table(table, ctypes.byref(size), False, socket.AF_INET, 5, 0)
            if status == 0:
                break
            if status != 122:  # ERROR_INSUFFICIENT_BUFFER
                return set()
        else:
            return set()

        count = struct.unpack_from("<I", table)[0]
        pids = {}
        ports = set()
        for offset in range(4, 4 + count * TCP_ROW.size, TCP_ROW.size):
            _, local_ip, local_port, remote_ip, remote_port, pid = TCP_ROW.unpack_from(table, offset)
            if local_ip != LOOPBACK_ADDRESS or remote_ip != LOOPBACK_ADDRESS:
                continue
            if socket.ntohs(remote_port & 0xFFFF) != self.port:
                continue
            if pid not in pids:
                pids[pid] = self.owns_process(pid)
            if pids[pid]:
                ports.add(socket.ntohs(local_port & 0xFFFF))
        return ports


def pcapng_block(kind, body):
    padding = b"\0" * (-len(body) % 4)
    length = len(body) + len(padding) + 12
    return struct.pack("<II", kind, length) + body + padding + struct.pack("<I", length)


def capture(args):
    sys.dont_write_bytecode = True
    sys.path.insert(0, args.scapy_root)
    from scapy.all import AsyncSniffer, IP, TCP, get_working_ifaces, sniff

    interface = next(
        (device for device in get_working_ifaces()
         if "loopback" in str(device.description).casefold()
         or str(device.network_name).casefold().endswith("npf_loopback")),
        None,
    )
    if interface is None:
        raise RuntimeError("找不到 Npcap 回环接口。")
    match = f"ip and tcp and src host 127.0.0.1 and dst host 127.0.0.1 and src port {args.port}"
    if args.check:
        sniff(iface=interface, filter=match, timeout=0.2, store=False)
        return

    connections = GameConnections(args.game_path, args.port)
    buffer = io.BytesIO()
    buffer.write(pcapng_block(0x0A0D0D0A, struct.pack("<IHHq", 0x1A2B3C4D, 1, 0, -1)))
    buffer.write(pcapng_block(1, struct.pack("<HHI", 101, 0, 65535)))  # Raw IPv4
    count = 0
    ports = set()
    last_lookup = 0.0
    ready = threading.Event()
    size_limit = threading.Event()
    command = None
    control = Path(args.control_file) if args.control_file else None

    def record(packet):
        nonlocal count, ports, last_lookup
        tcp = packet[TCP]
        if not tcp.payload or size_limit.is_set():
            return
        now = time.monotonic()
        if now - last_lookup > 0.1 or (tcp.dport not in ports and now - last_lookup > 0.02):
            ports = connections.local_ports()
            last_lookup = now
        if tcp.dport not in ports:
            return
        ip = bytes(packet[IP])
        timestamp = int(float(packet.time) * 1_000_000)
        header = struct.pack("<IIIII", 0, timestamp >> 32, timestamp & 0xFFFFFFFF, len(ip), len(ip))
        block = pcapng_block(6, header + ip)
        if buffer.tell() + len(block) > MAX_CAPTURE_BYTES:
            size_limit.set()
            return
        buffer.write(block)
        count += 1

    sniffer = AsyncSniffer(iface=interface, filter=match, prn=record, store=False,
                           started_callback=ready.set)
    sniffer.start()
    try:
        if not ready.wait(5):
            raise RuntimeError("Npcap 回环监听未能启动。")
        print("扫描已就绪。保持电脑端 UU 加速，启动 Windows 原生版并进入大厅。",
              file=sys.stderr, flush=True)
        print(f"进大厅后回到此窗口按 Enter 导出。等待 {args.wait_seconds} 秒后会自动结束扫描。",
              file=sys.stderr, flush=True)
        deadline = time.monotonic() + args.wait_seconds
        while sniffer.running and not size_limit.is_set() and time.monotonic() < deadline:
            if control and control.is_file():
                command = control.read_text(encoding="ascii").strip()
                break
            if sys.stdin.isatty() and msvcrt.kbhit() and msvcrt.getwch() == "\r":
                break
            time.sleep(0.1)
    finally:
        if ready.is_set() and sniffer.running:
            sniffer.stop()
        elif sniffer.thread is not None:
            sniffer.join(timeout=1)
    if size_limit.is_set():
        raise RuntimeError("扫描超过内存上限。请完全退出游戏后重试，并在进入大厅后结束扫描。")
    if command == "cancel":
        raise SystemExit(2)
    print(json.dumps({"count": count, "capture": base64.b64encode(buffer.getvalue()).decode("ascii")}))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("scapy_root")
    cli.add_argument("game_path")
    cli.add_argument("port", type=int)
    cli.add_argument("wait_seconds", type=int)
    cli.add_argument("--check", action="store_true")
    cli.add_argument("--control-file")
    try:
        capture(cli.parse_args())
    except (OSError, RuntimeError, ImportError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
