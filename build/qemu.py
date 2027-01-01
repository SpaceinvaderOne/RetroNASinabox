"""Booting a disk under KVM with a bounded deadline, capturing its console."""

from enum import StrEnum
from pathlib import Path

from app.proc import NOT_EXECUTABLE_EXIT_CODE, run

# Debian 13's ovmf package ships the 4M variants; there is no OVMF_CODE.fd.
# Naming that one makes QEMU refuse to start at all.
OVMF_CODE = "/usr/share/OVMF/OVMF_CODE_4M.fd"
OVMF_VARS = "/usr/share/OVMF/OVMF_VARS_4M.fd"


class Firmware(StrEnum):
    BIOS = "bios"
    UEFI = "uefi"


class QemuError(Exception):
    """QEMU could not be started."""


class DidNotPowerOff(QemuError):
    """The VM was still running at the deadline. Carries what it printed."""

    def __init__(self, message: str, console: str):
        super().__init__(message)
        self.console = console


def boot_argv(
    disk: str | Path,
    seed: str | Path | None = None,
    *,
    firmware: Firmware = Firmware.BIOS,
    nvram: str | Path | None = None,
    memory_mib: int = 2048,
    vcpus: int = 2,
    network: bool = True,
) -> list[str]:
    argv = [
        "qemu-system-x86_64",
        # Never optional: QEMU would otherwise emulate the CPU, far too slowly
        # to finish a build.
        "-enable-kvm",
        "-m",
        str(memory_mib),
        "-smp",
        str(vcpus),
        "-nographic",
        "-drive",
        f"file={disk},if=virtio,format=qcow2",
    ]
    if seed is not None:
        argv += ["-drive", f"file={seed},if=virtio,format=raw,readonly=on"]
    if firmware is Firmware.UEFI:
        # OVMF is a pflash pair, not a -bios blob: read-only firmware plus a
        # writable variable store. `-bios OVMF_CODE...` fails to start QEMU.
        if nvram is None:
            raise QemuError("a UEFI boot needs a writable NVRAM copy; none was given")
        argv += ["-drive", f"if=pflash,format=raw,readonly=on,file={OVMF_CODE}"]
        argv += ["-drive", f"if=pflash,format=raw,file={nvram}"]
    if network:
        argv += ["-netdev", "user,id=n0", "-device", "virtio-net-pci,netdev=n0"]
    else:
        argv += ["-net", "none"]
    return argv


def boot(
    disk: str | Path,
    seed: str | Path | None = None,
    *,
    firmware: Firmware = Firmware.BIOS,
    timeout: float,
    must_power_off: bool = False,
    runner=run,
    **kwargs,
) -> str:
    """Boot `disk` and return whatever it printed to the console.

    A boot that hits the deadline still returns its log -- a partial console is
    evidence, and build.milestones decides what it proves. Only a QEMU that
    could not start at all raises, because then there is nothing to judge.

    `must_power_off` is for a boot whose disk is kept: one killed part-way
    through shutting down can leave the filesystem unwritten.
    """
    argv = boot_argv(disk, seed, firmware=firmware, **kwargs)
    code, out, err = runner(argv, timeout=timeout)
    if code == NOT_EXECUTABLE_EXIT_CODE:
        raise QemuError(err.strip() or "qemu-system-x86_64 could not be run")
    if must_power_off and code != 0:
        raise DidNotPowerOff(f"the VM did not power itself off (exit {code}): {err.strip()}", out)
    return out
