"""Positive and negative checks with synthetic inputs only."""
from pathlib import Path
import os
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if sys.argv[1:2] == ["--bundle"]:
    ROOT = Path(sys.argv[2]).resolve() / "Contents/Resources/app"
    del sys.argv[1:3]
sys.path.insert(0, str(ROOT))

from core.adapters import csv_trials, csv_worker


if Path(csv_worker.__file__).resolve() != ROOT / "core/adapters/csv_worker.py":
    raise RuntimeError("unexpected worker")


def check_limits():
    from core.adapters.csv_service import Manual
    import time

    header = b"Date,Description,Amount\n"
    prefix, suffix = b"2026-02-17,", b",-1.00\n"
    size, count = 4 * 1024**2, 50_000
    width, extra = divmod(size - len(header), count)
    field = b"x" * (width - len(prefix) - len(suffix))
    data = header + (prefix + field + b"x" + suffix) * extra + (prefix + field + suffix) * (count - extra)
    assert len(data) == size
    start = time.monotonic()
    facts = Manual.parse(data, currency="EUR", product="deposit")
    assert facts["record_count"] == count
    assert all(row["row"] == k and row["account_delta"] == "-1.00"
               for k, row in enumerate(facts["transactions"], start=2))
    print(f"Verified {count} rows at {size} bytes in {time.monotonic() - start:.2f}s")


def check_denials():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "synthetic.txt"
        f.write_text("synthetic")
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            # Only the child is confined. The parent owns and removes the fixture.
            bundle_args = ["--bundle", str(ROOT.parents[2])] if ROOT.name == "app" else []
            from uuid import uuid4
            name = "incake-qa-" + uuid4().hex
            keychain = str(Path(d) / "fixture.keychain-db")

            def security(*args):
                subprocess.run(["/usr/bin/security", *args, keychain], check=True, timeout=10,
                               stdout=subprocess.DEVNULL)

            security("create-keychain", "-p", uuid4().hex)
            try:
                security("add-generic-password", "-s", name, "-a", name, "-w", "synthetic")
                if not Path(keychain).is_file():
                    raise RuntimeError("missing keychain file")
                for mode, expected in [("control", b"found"), ("child", b"denied")]:
                    reply = subprocess.run(
                        [sys.executable, "-ISB", str(Path(__file__).resolve()), *bundle_args,
                         mode, str(f), str(server.getsockname()[1]), name, keychain],
                        cwd="/", env={}, stdout=subprocess.PIPE, timeout=10, check=True)
                    if reply.stdout != expected:
                        raise RuntimeError("missing isolation evidence")
            finally:
                security("delete-keychain")


def child(filename, port, name, keychain, *, control):
    # Preload libraries and resolve the credential query before entering confinement.
    import ctypes
    name = name.encode()
    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    find = security.SecKeychainFindGenericPassword
    find.restype = ctypes.c_int32
    find.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32,
                     ctypes.c_char_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    key = ctypes.c_void_p()
    item = ctypes.c_void_p()

    def lookup():
        status = security.SecKeychainOpen(os.fsencode(keychain), ctypes.byref(key))
        if status or not key.value:
            return status, None
        return status, find(key, len(name), name, len(name), name, None, None, ctypes.byref(item))

    if control:
        if lookup() != (0, 0) or not item.value:
            raise RuntimeError("synthetic keychain control failed")
        os.write(1, b"found")
        os._exit(0)
    csv_worker.lockdown()
    for attempt in (lambda: os.open(keychain, os.O_RDONLY),
                    lambda: os.open(filename, os.O_RDONLY), lambda: os.open(filename, os.O_WRONLY),
                    lambda: os.stat(filename), lambda: socket.socket().connect(("127.0.0.1", port))):
        try:
            attempt()
        except PermissionError:
            continue
        raise RuntimeError("unexpected access")
    opened, found = lookup()
    print("fixture status", opened, found, file=sys.stderr, flush=True)
    # An inaccessible file may cause SecKeychainOpen to return errSecParam.
    # Only accept this after the same arguments passed in a separate control
    # and the OS denied opening this exact file inside the sandbox.
    if item.value or (opened, found) not in {
            (-50, None), (-25294, None), (-25291, None), (-34018, None),
            (0, -25291), (0, -34018), (0, -25294)}:
        raise RuntimeError("credential access denial not established")
    os.write(1, b"denied")
    os._exit(0)


if __name__ == "__main__":
    if sys.platform == "linux" and sys.argv[1:] == ["--limits"]:
        check_limits()
        sys.exit(0)
    if sys.platform != "darwin":
        raise RuntimeError("Mac required")
    if sys.argv[1:] and sys.argv[1] in ("child", "control"):
        child(sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5], control=sys.argv[1] == "control")
    elif sys.argv[1:] == []:
        if os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
            raise RuntimeError("Run fixture checks on a disposable GitHub runner")
        if not csv_trials.available():
            raise RuntimeError("isolated CSV trial failed")
        if len(csv_trials.directory()["formats"]) != 180:
            raise RuntimeError("unexpected catalog")
        check_denials()
        check_limits()
        print("Trial succeeded. File, network and credential checks passed.")
    else:
        raise ValueError("unexpected arguments")
