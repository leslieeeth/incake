"""Single-use CSV child. No in-process fallback, registry access or inherited environment."""
import base64
from collections import OrderedDict
import ctypes
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
from threading import Lock
import time

from core.adapters import csv_facts as facts

WORKER = Path(__file__).resolve().with_name("csv_worker.py")
ROOT = WORKER.parents[2]
COMPONENTS = (WORKER.relative_to(ROOT), Path("incake_connectors/__init__.py"),
              Path("incake_connectors/check.py"),
              Path("incake_connectors/manual_csv.py"))
MAX_REPLY = 32 * 1024**2
TIMEOUT = 10


def digest(root):
    value = sha256()
    for filename in COMPONENTS:
        file = root / filename
        facts.require(file.resolve() == file and file.is_file())
        value.update(sha256(file.read_bytes()).digest())
    return value.hexdigest()


@lru_cache(maxsize=1)
def _expected():
    expected = digest(ROOT)
    resources = ROOT.parent
    if resources.name == 'Resources' and resources.parent.name == 'Contents':
        subprocess.run(['/usr/bin/codesign', '--verify', '--strict', '--deep', str(resources.parents[1])],
                       check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, env={}, timeout=15)
        stamp = json.loads((resources / 'csv-service.json').read_bytes())
        version = json.loads((resources / 'installation.json').read_bytes())['version']
        facts.require(stamp == {"version": version, "sha256": expected, "ipc": 1})
    return b"incake-csv/1 " + expected.encode() + b"\n"


def _memory(pid):
    # proc_pidinfo(PROC_PIDTASKINFO), first two uint64 fields are virtual/resident bytes.
    buf = (ctypes.c_uint64 * 12)()
    size = ctypes.CDLL('/usr/lib/libproc.dylib').proc_pidinfo(pid, 4, 0, buf, ctypes.sizeof(buf))
    if size < 16:
        raise OSError
    return buf[1]


def _check_memory(child):
    if child.poll() is not None:
        return
    try:
        resident = _memory(child.pid)
    except OSError:
        # Darwin can drop task information just before waitpid reports exit.
        # Do not resume IPC with an unobservable live child. The caller still
        # checks the exit code and complete reply before accepting any data.
        child.wait(timeout=.05)
        return
    if resident > 256 * 1024**2:
        raise MemoryError


def _exchange(payload):
    hello = _expected()
    facts.require(hello == b'incake-csv/1 ' + digest(ROOT).encode() + b'\n')
    command = [sys.executable, '-ISB', '-X', 'pycache_prefix=/dev/null', str(WORKER)]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
                          stderr=subprocess.DEVNULL, env={}, cwd='/', close_fds=True) as child:
        try:
            deadline = time.monotonic() + TIMEOUT
            with selectors.DefaultSelector() as poll:
                for stream in (child.stdin, child.stdout):
                    os.set_blocking(stream.fileno(), False)
                poll.register(child.stdout, selectors.EVENT_READ)
                pending = memoryview(payload)
                ready, output = False, bytearray()
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    if sys.platform == "darwin":
                        _check_memory(child)
                    for key, _ in poll.select(.05):
                        if key.fileobj is child.stdin:
                            pending = pending[os.write(child.stdin.fileno(), pending[:4096]):]
                            if not pending:
                                poll.unregister(child.stdin)
                                child.stdin.close()
                            continue
                        block = os.read(child.stdout.fileno(), 65536)
                        if not block:
                            if not ready or pending or child.wait(timeout=1) != 0:
                                raise ValueError
                            return output
                        output.extend(block)
                        if not ready:
                            facts.require(hello.startswith(output))
                            if output == hello:
                                ready = True
                                output.clear()
                                poll.register(child.stdin, selectors.EVENT_WRITE)
                        elif len(output) > MAX_REPLY:
                            raise ValueError
        finally:
            if child.poll() is None:
                child.kill()


def _unique(pairs):
    obj = dict(pairs)
    facts.require(len(obj) == len(pairs))
    return obj


def _call(op, raw=b'', data=b'', currency=None, product=None):
    if type(raw) is not bytes or len(raw) > 16384:
        raise ValueError('mapping_size')
    if type(data) is not bytes or len(data) > 4194304:
        raise ValueError('input_size')
    if currency is not None and (type(currency) is not str or not re.fullmatch('[A-Z]{3}', currency)):
        raise ValueError('currency')
    if product is not None and product not in ('deposit', 'credit_card'):
        raise ValueError('product')
    try:
        payload = json.dumps([op, base64.b64encode(raw).decode(), base64.b64encode(data).decode(),
                              currency, product], separators=(',', ':')).encode()
        reply = json.loads(_exchange(payload), object_pairs_hook=_unique)
        facts.require(type(reply) is dict and reply.pop("request", None) == sha256(payload).hexdigest())
        if set(reply) == {"result"}:
            return reply["result"]
        facts.shape(reply, 'error')
        facts.require(re.fullmatch(r'[a-z_]{1,48}(?: \(row [1-9][0-9]{0,5}\))?', reply["error"]))
    except (OSError, ValueError, TypeError, subprocess.SubprocessError, RecursionError, MemoryError,
            KeyError, OverflowError):
        raise ValueError('service_unavailable') from None
    raise ValueError(reply['error'])


@lru_cache(maxsize=256)
def public_definition(raw):
    """Only catalog data. Local mappings, credentials and statements never enter this cache."""
    return describe(raw)


_local = OrderedDict()
_lock = Lock()


def bound_definition(raw, binding_id):
    """Cache validated flags only, keyed by the random binding and exact mapping bytes."""
    if not binding_id:
        return describe(raw)
    key = (binding_id, sha256(raw).digest())
    with _lock:
        if key in _local:
            _local.move_to_end(key)
            return dict(_local[key])
    meta = describe(raw)
    with _lock:
        _local[key] = dict(meta)
        if len(_local) > 256:
            _local.popitem(last=False)
    return meta


def trial(template, data, *, currency, product):
    raw = json.dumps(template, separators=(',', ':')).encode()
    return facts.validate(_call('trial', raw, data, currency, product), currency,
                          identity_required='identity' in template['columns'])


def describe(raw):
    return facts.definition(_call('describe', raw))


def parse(raw, data, *, currency_hint, identity_required):
    return facts.validate(_call('statement', raw, data, currency_hint), currency_hint,
                          identity_required=identity_required)


class Manual:
    from incake_connectors.manual_csv import Invalid, template

    @classmethod
    def parse(cls, data, *, currency, product):
        try:
            return facts.validate(_call('manual', data=data, currency=currency, product=product),
                                  currency, manual=True)
        except ValueError as exc:
            match = re.fullmatch(r'([a-z_]+)(?: \(row ([0-9]+)\))?', str(exc))
            code, row = match.groups() if match else ('invalid_response', None)
            raise cls.Invalid(code, int(row) if row else None) from None
