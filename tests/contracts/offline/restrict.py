"""Test-only Linux syscall restrictions inherited across exec and child processes."""
import ctypes
import errno
import os
import sys

lib = ctypes.CDLL("libseccomp.so.2")
lib.seccomp_init.restype = ctypes.c_void_p
allow = 0x7fff0000
deny = 0x00050000 | errno.EPERM
ctx = ctypes.c_void_p(lib.seccomp_init(allow))
if not ctx:
    raise RuntimeError("seccomp initialization failed")
try:
    for name in ("socket", "socketpair", "connect", "bind", "listen", "accept", "accept4",
                 "sendto", "sendmsg", "sendmmsg", "io_uring_setup"):
        number = lib.seccomp_syscall_resolve_name(name.encode())
        if number < 0 or lib.seccomp_rule_add(ctx, deny, number, 0):
            raise RuntimeError(f"cannot restrict {name}")
    if lib.seccomp_load(ctx):
        raise RuntimeError("cannot apply filter")
finally:
    lib.seccomp_release(ctx)
os.execvp(sys.argv[1], sys.argv[1:])
