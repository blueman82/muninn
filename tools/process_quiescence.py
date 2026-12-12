"""Observe Darwin process groups without releasing the owned leader."""

from __future__ import annotations

import ctypes

# Native constants of the Darwin headers <sys/proc_info.h> and <sys/sysctl.h>.
PROC_PGRP_ONLY = 2
CTL_KERN = 1
KERN_PROC = 14
KERN_PROC_PID = 1
# The 64-bit `struct kinfo_proc` and the offset of `kp_proc.p_stat` in it.
KINFO_PROC_SIZE = 648
P_STAT_OFFSET = 36
SZOMB = 5
SPARE_MEMBERS = 16


def group_members(pgid: int) -> tuple[int, ...]:
    """Read the PID of each current member of a process group.

    Args:
        pgid: The ID of the process group.

    Returns:
        The PID of each member, also of each member that has ended but that
        its parent has not reaped.

    Raises:
        OSError: If the native call gives an error.
    """
    library = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
    query = library.proc_listpids
    query.argtypes = [
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    query.restype = ctypes.c_int
    width = ctypes.sizeof(ctypes.c_int)
    needed = query(PROC_PGRP_ONLY, pgid, None, 0)
    while True:
        if needed < 0:
            error = ctypes.get_errno()
            raise OSError(error, f"proc_listpids gave errno {error}")
        # The group can grow between the two calls, so the code keeps spare
        # room and reads again when the answer fills the whole buffer.
        members = (ctypes.c_int * (needed // width + SPARE_MEMBERS))()
        size = query(PROC_PGRP_ONLY, pgid, members, ctypes.sizeof(members))
        if size < 0:
            needed = size
            continue
        if size < ctypes.sizeof(members):
            return tuple(members[: size // width])
        needed = size * 2


def member_ended(pid: int) -> bool:
    """Tell if a process has ended.

    Args:
        pid: The PID of the process.

    Returns:
        True for a zombie that its parent has not reaped. True also for a PID
        that the kernel no longer finds, because a reaped process does no more
        work. False for a process that runs or sleeps.

    Raises:
        OSError: If the native call gives an error.
    """
    library = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 4)(CTL_KERN, KERN_PROC, KERN_PROC_PID, pid)
    record = ctypes.create_string_buffer(KINFO_PROC_SIZE)
    size = ctypes.c_size_t(KINFO_PROC_SIZE)
    result = library.sysctl(
        mib, len(mib), record, ctypes.byref(size), None, ctypes.c_size_t(0)
    )
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, f"sysctl gave errno {error}")
    # The kernel gives an empty record for a PID that it does not find.
    if size.value == 0:
        return True
    return record.raw[P_STAT_OFFSET] == SZOMB


def group_ended(pgid: int) -> bool:
    """Prove that each member of a process group has ended.

    Each call finds `group_members` and `member_ended` in this module, so a
    test can replace them.

    Args:
        pgid: The ID of the group, which is also the PID of its leader.

    Returns:
        True only when the member list holds the leader and each member has
        ended. False when the code cannot read the members.
    """
    try:
        members = group_members(pgid)
        return pgid in members and all(
            member_ended(member) for member in members
        )
    except (OSError, ValueError):
        return False


def group_quiescent(pgid: int) -> bool:
    """Observe the end of a group, and do not reap the owned leader.

    Args:
        pgid: The PID and the group ID of the owned unreaped leader.

    Returns:
        True only when `group_ended` proves that each member has ended. False
        for a group with a member that runs, and for unknown evidence. This
        function sends no signal and reaps no process.
    """
    return pgid > 0 and group_ended(pgid)
