"""Start a TPM-equipped Dakota test VM with QEMU's epoll fallback."""
import errno
import os
import sys

import seccomp


def main(arguments):
    # QEMU 10.2 can lose a firmware TPM command in its io_uring main loop.
    # Set this before the first AioContext. Disk aio=threads alone won't do it.
    # https://gitlab.com/qemu-project/qemu/-/work_items/4581
    policy = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    policy.add_rule(seccomp.ERRNO(errno.EPERM), 'io_uring_setup')
    policy.load()
    os.execvp('qemu-system-x86_64', ['qemu-system-x86_64', *arguments])


if __name__ == '__main__':
    main(sys.argv[1:])
