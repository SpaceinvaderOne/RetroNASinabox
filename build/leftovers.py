"""Checking the finished disk, switched off, for anything it must not carry.

The provisioning script removes the build's own identity, but services write
state back as they stop. Reading the disk after it has powered off is the only
way to see what actually ships. debugfs reads it without mounting, so this needs
no root.
"""

import json
from pathlib import Path

from app.proc import run
from build.payload import RETRONAS_ROOT_LABEL

READ_TIMEOUT = 600.0

# Directory -> filename prefixes that must not be there. Private keys first:
# a published image hands them to anyone who downloads it.
FORBIDDEN = {
    "/etc/ssh": ("ssh_host_",),
    "/etc/cockpit/ws-certs.d": ("0-self-signed",),
    "/var/lib/NetworkManager": ("secret_key", "internal-", "timestamps"),
    "/var/lib/systemd": ("random-seed", "credential.secret"),
    "/var/lib/dbus": ("machine-id",),
    "/etc/netplan": ("50-cloud-init",),
}

MACHINE_ID = "/etc/machine-id"


class InspectError(Exception):
    """The disk could not be read, so nothing about it has been proved."""


def _checked(runner, argv: list[str]) -> str:
    code, out, err = runner(argv, timeout=READ_TIMEOUT)
    if code != 0:
        raise InspectError(f"{argv[0]} failed: {err.strip()}")
    return out


def _root_offset(raw: Path, runner) -> int:
    table = json.loads(_checked(runner, ["sfdisk", "--json", str(raw)]))["partitiontable"]
    for partition in table["partitions"]:
        if partition.get("name") == RETRONAS_ROOT_LABEL:
            return partition["start"] * table.get("sectorsize", 512)
    raise InspectError(f"no partition is named {RETRONAS_ROOT_LABEL}")


def _listing(device: str, directory: str, runner) -> list[tuple[str, int]]:
    """(name, size) for each entry; empty if the directory does not exist."""
    code, out, err = runner(["debugfs", "-R", f"ls -p {directory}", device], timeout=READ_TIMEOUT)
    # debugfs exits 0 even when a read fails part-way, so anything it says beyond
    # its version banner counts as a failure.
    complaints = [
        line for line in err.splitlines() if line.strip() and not line.startswith("debugfs 1.")
    ]
    if len(complaints) == 1 and complaints[0].startswith(f"{directory}: File not found"):
        return []
    entries = []
    for line in out.splitlines():
        # /inode/mode/uid/gid/name/size/
        fields = line.split("/")
        if len(fields) == 8:
            entries.append((fields[5], int(fields[6] or 0)))
    if code != 0 or complaints or not entries:
        # Even an empty directory lists "." and "..", so no entries is a failure.
        raise InspectError(f"could not read {directory}: {err.strip()}")
    return entries


def leftovers(image: Path, workdir: Path, runner=run) -> list[str]:
    """Paths on `image` that would give every VM built from it one identity."""
    raw = Path(workdir) / "inspect.raw"
    try:
        _checked(runner, ["qemu-img", "convert", "-O", "raw", str(image), str(raw)])
        device = f"{raw}?offset={_root_offset(raw, runner)}"
        found = [
            f"{directory}/{name}"
            for directory, prefixes in FORBIDDEN.items()
            for name, _size in _listing(device, directory, runner)
            if name.startswith(prefixes)
        ]
        # The file itself has to exist, empty, for systemd to fill it in.
        sizes = dict(_listing(device, "/etc", runner))
        if sizes.get("machine-id") != 0:
            found.append(MACHINE_ID)
        return found
    finally:
        raw.unlink(missing_ok=True)
