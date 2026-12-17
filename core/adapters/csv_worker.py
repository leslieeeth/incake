"""One request over anonymous pipes. Load the bundled reader before locking down."""
import base64
import csv
import ctypes
import encodings.cp1252
import encodings.utf_8_sig
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import re
import resource
import socket
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import incake_connectors
from incake_connectors import check, manual_csv


def _linux():
    # All descriptors except the three standard ones have already been closed.
    # No open, connect, socket, fork, exec, ptrace, process_vm*, IPC or filesystem.
    lib = ctypes.CDLL("libseccomp.so.2")
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes = (ctypes.c_char_p,)
    lib.seccomp_rule_add.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int, ctypes.c_uint)
    lib.seccomp_load.argtypes = (ctypes.c_void_p,)
    ctx = lib.seccomp_init(0x00050000 | errno.EPERM)
    if not ctx:
        raise RuntimeError
    for name in (b"read write close exit exit_group brk mmap munmap mremap madvise mprotect "
                 b"clock_gettime getpid gettid futex rt_sigaction rt_sigprocmask rt_sigreturn "
                 b"sigaltstack getrandom sched_yield").split():
        number = lib.seccomp_syscall_resolve_name(name)
        if number >= 0 and lib.seccomp_rule_add(ctx, 0x7fff0000, number, 0):
            raise RuntimeError
    if lib.seccomp_load(ctx):
        raise RuntimeError


def _darwin():
    # No user paths, mach services (including securityd), exec or network grants.
    lib = ctypes.CDLL("/usr/lib/libsandbox.1.dylib")
    error = ctypes.c_char_p()
    if lib.sandbox_init(b"(version 1)(deny default)", 0, ctypes.byref(error)):
        raise RuntimeError


def _network_probe():
    # Darwin allows creating a socket under deny-default. A UDP connect checks
    # the outbound policy without sending any bytes or contacting a remote host.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(("127.0.0.1", 9))


def lockdown():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_CPU, (6, 7))
    memory = 256 * 1024**2
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
        _linux()
    elif sys.platform == "darwin":
        # Darwin does not implement a reliable RLIMIT_DATA. The host watches resident bytes.
        _darwin()
    else:
        raise RuntimeError
    for probe in (lambda: os.open(__file__, os.O_RDONLY), _network_probe, lambda: os.stat("/")):
        try:
            probe()
        except PermissionError:
            continue
        raise RuntimeError


def _definition(raw):
    m = check.mapping(raw)
    columns = m['columns']
    # A positional draft can otherwise silently skip explicit account or
    # settlement evidence. Never infer ownership from a counterparty field.
    header = m.get('layout', {}).get('header') or []
    unverified = False
    for index, name in enumerate(header):
        label = re.sub(r'[\s_-]', '', name.casefold())
        if label in {'account', 'accountnumber', 'accountid', 'iban', '账号', '本方账号', '本方账户', '卡号'}:
            unverified |= index not in (columns.get('identity'), columns.get('identity_check'))
        if label in {'currency', 'currencycode', 'settlementcurrency', 'accountcurrency', '币种', '结算币种', '账户币种'}:
            unverified |= index != columns.get('currency')
    return dict(id=m['id'], revision=m['revision'], product=m.get('product', 'deposit'),
                unverified_scope=unverified, date_protocol=check.date_protocol(m['date']),
                identity_required='identity' in columns, currency_required='currency' not in columns,
                secondary_identity='identity_check' in columns, positional='layout' in m)


def _trial(raw, data, currency, product):
    # The host supplies a pinned layout. An observed header is valid for this read only.
    template = json.loads(raw)
    layout = template['layout']
    header = layout.pop('has_header')
    layout['header'] = None
    template['product'] = product
    check.mapping(json.dumps(template).encode())
    if header:
        try:
            reader = csv.reader(io.StringIO(data.decode(template['encoding']), newline=''),
                                delimiter=template['delimiter'], strict=True)
            for _ in range(layout['skip']):
                next(reader)
            names = next(reader)
        except UnicodeError:
            raise check.Invalid('encoding') from None
        except (csv.Error, StopIteration):
            raise check.Invalid('header') from None
        check.require(len(names) == layout['width'], 'column_count')
        # Reject missing headers even when the first transaction has unique, non-empty cells.
        fields = template['columns']
        date = names[fields['booking_date']]
        check.check_margin([date], layout['skip'] + 1, {'booking_date': 0}, template['date'])
        for role in ('delta', 'debit', 'credit'):
            if role in fields:
                check.require(not re.fullmatch(r'[+−0-9.,() -]+', names[fields[role]].strip()), 'header')
        layout['header'] = names
    return check.parse(json.dumps(template, ensure_ascii=False).encode(), data, currency_hint=currency)


def dispatch(request):
    op, encoded, body, currency, product = request
    raw = base64.b64decode(encoded, validate=True)
    data = base64.b64decode(body, validate=True)
    if op == 'describe':
        return _definition(raw)
    if op == 'statement':
        return check.parse(raw, data, currency_hint=currency)
    if op == 'trial':
        return _trial(raw, data, currency, product)
    if op == 'manual':
        return manual_csv.parse(data, currency=currency, product=product)
    raise RuntimeError


def main():
    # Pin the loaded components and negotiate the interface before receiving any input.
    digest = hashlib.sha256()
    for filename in (__file__, incake_connectors.__file__, check.__file__, manual_csv.__file__):
        digest.update(hashlib.sha256(Path(filename).read_bytes()).digest())
    lockdown()
    print("incake-csv/1", digest.hexdigest(), flush=True)
    data = sys.stdin.buffer.read(6 * 1024**2 + 1)
    if len(data) > 6 * 1024**2:
        raise RuntimeError
    try:
        result = dispatch(json.loads(data))
        reply = {"result": result}
    except (check.Invalid, manual_csv.Invalid) as exc:
        text = str(exc)
        if not re.fullmatch(r"[a-z_]{1,48}(?: \(row [1-9][0-9]{0,5}\))?", text):
            raise RuntimeError from None
        reply = {"error": text}
    reply["request"] = hashlib.sha256(data).hexdigest()
    sys.stdout.buffer.write(json.dumps(reply, ensure_ascii=False, separators=(',', ':')).encode())


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(70)
