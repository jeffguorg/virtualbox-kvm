#!/usr/bin/env python3
"""Negative cases and listing checks for the Bridged attachment (driverless Linux).

usage: bridged-negative.py BUILT_BIN_DIR TEST_ROOT

Checks, against a private VBOX_USER_HOME so the user's VMs are untouched:
  1. "VBoxManage list bridgedifs" lists exactly the host's Linux bridges
     (/sys/class/net/<name>/bridge), "vboxbr<N>" names first in ascending order,
     and no other interface.
  2. A bridged adapter with no interface fails at VM start with
     "no bridge selected" and VERR_HOSTIF_INIT_FAILED.
  3. A bridged adapter naming a non-bridge interface ("lo") fails with
     "is not a Linux bridge".
  4. A bridged adapter naming a non-existent bridge fails the same way.
Each failed start must leave no vboxtap* interface behind.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

if len(sys.argv) != 3:
    raise SystemExit("usage: bridged-negative.py BUILT_BIN_DIR TEST_ROOT")

bin_dir = Path(sys.argv[1]).resolve()
test_root = Path(sys.argv[2]).resolve()
if test_root.exists() and any(test_root.iterdir()):
    raise SystemExit(f"test root is not empty: {test_root}")
test_root.mkdir(parents=True, exist_ok=True)

env = dict(os.environ)
env["VBOX_USER_HOME"] = str(test_root / "vboxhome")
# A dedicated IPC socket makes the clients start their own VBoxSVC (from BIN_DIR)
# instead of talking to the user's already running instance.
env["VBOX_IPC_SOCKETID"] = f"vbox-smoke-{os.getpid()}"
manage = str(bin_dir / "VBoxManage")
headless_bin = str(bin_dir / "VBoxHeadless")
name = f"vbox-kvm-neg-{os.getpid()}"
log = (test_root / "run.log").open("w")


def run(*args, timeout=120, check=True):
    log.write("$ " + " ".join(map(str, args)) + "\n")
    log.flush()
    result = subprocess.run([str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, timeout=timeout, env=env)
    log.write(result.stdout + f"[exit {result.returncode}]\n")
    log.flush()
    if check and result.returncode:
        raise RuntimeError(f"command failed: {args}\n{result.stdout}")
    return result.stdout


def vb(*args, **kw):
    return run(manage, *args, **kw)


def host_taps():
    """Names of the vboxtap* interfaces present now (other VMs may own some)."""
    return set(re.findall(r"^\d+: (vboxtap\S*):", run("ip", "-o", "link", "show", check=False), re.M))
def sysfs_bridges():
    return sorted(n for n in os.listdir("/sys/class/net") if os.path.exists(f"/sys/class/net/{n}/bridge"))


def vboxbr_rank(n):
    m = re.fullmatch(r"vboxbr([1-9][0-9]*)", n)
    return (0, int(m.group(1))) if m else (1, 0)


def check_listing():
    listed = [m.group(1) for m in re.finditer(r"^Name:\s+(\S+)$", vb("list", "bridgedifs"), re.M)]
    expected = sysfs_bridges()
    log.write(f"# listed: {listed}\n# expected (sysfs): {expected}\n")
    if sorted(listed) != sorted(expected):
        raise RuntimeError(f"bridgedifs mismatch: listed {listed} vs sysfs bridges {expected}")
    if [vboxbr_rank(n) for n in listed] != sorted(vboxbr_rank(n) for n in listed):
        raise RuntimeError(f"bridgedifs order wrong (vboxbrN must come first): {listed}")
    print("LISTING_OK", listed)


def expect_start_failure(label, pattern):
    taps_before = host_taps()
    run(headless_bin, "--startvm", name, timeout=180, check=False)
    time.sleep(1)
    logs = sorted((test_root / "vm" / name / "Logs").glob("VBox.log*"), key=lambda p: p.stat().st_mtime)
    if not logs:
        raise RuntimeError(f"{label}: no VBox.log produced")
    shutil.copy2(logs[-1], test_root / f"VBox-{label}.log")
    text = logs[-1].read_text(errors="replace")
    # VBoxHeadless exits 0 even when power-up fails; the VBox.log and the VM state are the evidence.
    if pattern not in text:
        raise RuntimeError(f"{label}: expected {pattern!r} in VBox.log:\n" + "\n".join(
            l for l in text.splitlines() if "ERROR" in l or "VMSetError" in l or "vrc=" in l))
    if "VERR_HOSTIF_INIT_FAILED" not in text:
        raise RuntimeError(f"{label}: expected VERR_HOSTIF_INIT_FAILED in VBox.log")
    state = vb("showvminfo", name, "--machinereadable")
    if not re.search(r'^VMState="(aborted|poweroff)"$', state, re.M):
        raise RuntimeError(f"{label}: unexpected VM state:\n{state}")
    new_taps = host_taps() - taps_before
    if new_taps:
        raise RuntimeError(f"{label}: vboxtap interface left behind: {sorted(new_taps)}")
    print(f"{label}_OK:", [l for l in text.splitlines() if "VMSetError" in l][1:2])


try:
    check_listing()

    vb("createvm", "--name", name, "--basefolder", test_root / "vm", "--register")
    vb("modifyvm", name, "--ostype", "Linux26_64", "--memory", "128", "--boot1", "disk")

    vb("modifyvm", name, "--nic1", "bridged")
    expect_start_failure("NO_BRIDGE", "no bridge selected")

    vb("modifyvm", name, "--nic1", "bridged", "--bridgeadapter1", "lo")
    expect_start_failure("NOT_A_BRIDGE", "'lo' is not a Linux bridge")

    vb("modifyvm", name, "--nic1", "bridged", "--bridgeadapter1", "nosuchbr0")
    expect_start_failure("NO_SUCH_BRIDGE", "'nosuchbr0' is not a Linux bridge")

    vb("modifyvm", name, "--nic1", "bridged", "--bridgeadapter1", "bad/name")
    expect_start_failure("BAD_NAME", "'bad/name' is not a Linux bridge")

    print("BRIDGED_NEGATIVE_PASS")
finally:
    log.close()
    subprocess.run([manage, "unregistervm", name, "--delete"], stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=60, env=env)
