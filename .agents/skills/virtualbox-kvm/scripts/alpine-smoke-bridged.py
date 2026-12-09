#!/usr/bin/env python3
"""Pinned-ISO headless KVM smoke with the Bridged attachment (driverless Linux).

usage: alpine-smoke-bridged.py BUILT_BIN_DIR ISO_PATH TEST_ROOT

Boots the pinned Alpine `virt` ISO on a disposable VM whose first adapter is
attached to an existing Linux host bridge through the upstream Bridged
attachment:

    --nic1 bridged --bridgeadapter1 <SMOKE_BRIDGE, default br0>

logs in over a serial console, and checks boot, DHCP, optional reachability checks
(SMOKE_PING=<ip>: the guest pings an address such as the upstream gateway;
SMOKE_HOST_PING=1: the host pings the guest's address through the bridge), disk
IO, reboot, savestate/restore and power-off.  VM construction exercises Console's
bridge validation and the HostBridge driver chain (TAP creation via the setuid
VBoxNetBrCtl helper, bridge enslavement, teardown).  Host-side evidence is
recorded next to the guest evidence: the bridge must gain a vboxtap* port while
the VM runs and must lose it after power-off.

The bridge must already exist; the harness never changes host networking.
It runs with a private VBOX_USER_HOME and IPC socket under TEST_ROOT, so it
neither sees nor disturbs the user's registered VMs or running VBoxSVC.
TEST_ROOT must be new or empty.  Pass marker: ALPINE_KVM_SMOKE_BRIDGED_PASS.
"""
import os
import re
from pathlib import Path
import select
import shutil
import socket
import subprocess
import sys
import time

if len(sys.argv) != 4:
    raise SystemExit("usage: alpine-smoke-bridged.py BUILT_BIN_DIR ISO_PATH TEST_ROOT")

bin_dir = Path(sys.argv[1]).resolve()
iso = Path(sys.argv[2]).resolve()
test_root = Path(sys.argv[3]).resolve()
if test_root.exists() and any(test_root.iterdir()):
    raise SystemExit(f"test root is not empty: {test_root}")
test_root.mkdir(parents=True, exist_ok=True)

bridge = os.environ.get("SMOKE_BRIDGE", "br0")
ping_target = os.environ.get("SMOKE_PING")          # optional: an IP to ping from the guest
host_ping = os.environ.get("SMOKE_HOST_PING") == "1"  # optional: the host pings the guest via the bridge
env = dict(os.environ)
env["VBOX_USER_HOME"] = str(test_root / "vboxhome")
# A dedicated IPC socket makes the clients start their own VBoxSVC (from BIN_DIR)
# instead of talking to the user's already running instance.
env["VBOX_IPC_SOCKETID"] = f"vbox-smoke-{os.getpid()}"

manage = str(bin_dir / "VBoxManage")
headless_bin = str(bin_dir / "VBoxHeadless")
name = f"vbox-kvm-smoke-bridged-{os.getpid()}"
vm_root = test_root / "vm"
vdi = test_root / "scratch.vdi"
serial_port = 47000 + (os.getpid() % 10000)
succeeded = False
headless = None
test_tap = None
serial = None
console_log = (test_root / "serial.log").open("wb")
command_log = (test_root / "commands.log").open("w")


def run(*args, timeout=120, check=True):
    command_log.write("$ " + " ".join(map(str, args)) + "\n")
    command_log.flush()
    result = subprocess.run(
        [str(arg) for arg in args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        env=env,
    )
    command_log.write(result.stdout + f"[exit {result.returncode}]\n")
    command_log.flush()
    if check and result.returncode:
        raise RuntimeError(f"command failed: {args}\n{result.stdout}")
    return result.stdout


def vb(*args, timeout=120, check=True):
    return run(manage, *args, timeout=timeout, check=check)


def host_bridge_ports():
    """Bridge ports of the test bridge, as reported by the kernel."""
    out = run("bridge", "link", check=False)
    # "<ifindex>: <port>[@<peer>]: <flags> ... master <bridge> state <state> ..."
    return [line.split(":")[1].split("@")[0].strip() for line in out.splitlines()
            if f"master {bridge} " in line]


def wait_vm_state(wanted, timeout=90):
    """Wait until the VM reports `wanted` in showvminfo (Starting -> Paused takes a while)."""
    deadline = time.monotonic() + timeout
    while True:
        out = vb("showvminfo", name, "--machinereadable", timeout=30)
        state = re.search(r'^VMState="([^"]+)"', out, re.M)
        if state and state.group(1) == wanted:
            return wanted
        if time.monotonic() >= deadline:
            raise RuntimeError(f"machine did not reach state '{wanted}' (now {state.group(1) if state else '?'})")
        time.sleep(0.2)

def wait_attached_tap(timeout=60):
    """The driver logs the TAP port it created and the bridge it joined; wait for that line.

    Other VMs may hold their own vboxtap* ports on the same bridge, so the test must
    track its own port by name instead of looking for any vboxtap*."""
    global test_tap
    vm_log = vm_root / name / "Logs" / "VBox.log"
    deadline = time.monotonic() + timeout
    while True:
        if vm_log.exists():
            m = re.search(r"HostBridge#\d+: attached '([^']+)' to bridge '([^']+)'",
                          vm_log.read_text(errors="replace"))
            if m:
                if m.group(2) != bridge:
                    raise RuntimeError(f"driver attached to bridge '{m.group(2)}', expected '{bridge}'")
                test_tap = m.group(1)
                return test_tap
        if time.monotonic() >= deadline:
            raise RuntimeError(f"no HostBridge 'attached' line in {vm_log}")
        time.sleep(0.5)

def wait_ports(predicate, what, timeout=30):
    deadline = time.monotonic() + timeout
    ports = host_bridge_ports()
    while not predicate(ports):
        if time.monotonic() >= deadline:
            raise RuntimeError(f"{what}: bridge '{bridge}' ports = {ports}")
        time.sleep(0.5)
        ports = host_bridge_ports()
    return ports


def connect_serial(timeout=30):
    deadline = time.monotonic() + timeout
    while True:
        try:
            connection = socket.create_connection(("127.0.0.1", serial_port), timeout=2)
            connection.setblocking(False)
            return connection
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)


def read_until(token, timeout=120):
    deadline = time.monotonic() + timeout
    data = bytearray()
    while token not in data:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"did not receive {token!r}; tail={bytes(data[-2000:])!r}")
        readable, _, _ = select.select([serial], [], [], min(1, remaining))
        if not readable:
            continue
        chunk = serial.recv(65536)
        if not chunk:
            raise EOFError(f"serial closed while waiting for {token!r}; tail={bytes(data[-2000:])!r}")
        data.extend(chunk)
        console_log.write(chunk)
        console_log.flush()
    return bytes(data)


def send(line):
    serial.sendall(line.encode() + b"\n")


def guest(command, marker):
    send(f"{command}; rc=$?; echo {marker}:$rc")
    return read_until(f"{marker}:0".encode(), 120).decode(errors="replace")


def start(paused=False):
    global headless, serial
    output = (test_root / ("headless-resume.log" if headless else "headless.log")).open("ab")
    args = [headless_bin, "--startvm", name]
    if paused:
        args.append("--start-paused")
    headless = subprocess.Popen(args, stdout=output, stderr=subprocess.STDOUT, env=env)
    serial = connect_serial()
    if paused:
        wait_vm_state("paused")
        vb("controlvm", name, "resume")


def boot_and_login():
    read_until(b"boot:", 30)
    send("virt console=ttyS0,115200")
    read_until(b"login:", 180)
    send("root")
    read_until(b":~#", 30)


try:
    command_log.write(f"# bridge under test: {bridge}\n")
    run("ip", "-br", "addr", "show", bridge)
    ports_before = host_bridge_ports()
    command_log.write(f"# ports before start: {ports_before}\n")

    vb("createvm", "--name", name, "--basefolder", vm_root, "--register")
    vb(
        "modifyvm", name,
        "--ostype", "Linux26_64",
        "--memory", "512",
        "--cpus", "2",
        "--boot1", "dvd",
        "--nic1", "bridged", "--bridgeadapter1", bridge,
        "--uart1", "0x3f8", "4",
        "--uart-mode1", "tcpserver", str(serial_port),
    )
    vb("showvminfo", name, "--machinereadable")

    vb("createmedium", "disk", "--filename", vdi, "--size", "64", "--format", "VDI")
    vb("storagectl", name, "--name", "IDE", "--add", "ide")
    vb("storageattach", name, "--storagectl", "IDE", "--port", "0", "--device", "0",
       "--type", "dvddrive", "--medium", iso)
    vb("storageattach", name, "--storagectl", "IDE", "--port", "1", "--device", "0",
       "--type", "hdd", "--medium", vdi)

    command_log.write(f"# ports at start (other VMs may hold their own): {sorted(ports_before)}\n")
    start(paused=True)
    tap = wait_attached_tap()
    tap_ports = wait_ports(lambda ports: tap in ports, f"'{tap}' did not appear on the bridge")
    command_log.write(f"# ports while running: {tap_ports} (test port: {tap})\n")

    boot_and_login()
    guest("uname -a; nproc", "BOOT_OK")
    network_output = guest("ip link set eth0 up && udhcpc -i eth0 -n -q && ip -4 addr show eth0 && ip route",
                           "NETWORK_OK")
    if host_ping:
        # Host side of the bridge: ping the guest's leased address through the bridge
        # interface.  This proves the bridge path; the wire is proven by the guest's
        # lease from the LAN DHCP server and its own ping.
        lease = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/", network_output)
        if not lease:
            raise RuntimeError(f"no guest address in the serial output:\n{network_output[-600:]}")
        run("ping", "-c", "3", "-W", "2", "-I", bridge, lease.group(1), timeout=30)
        command_log.write(f"# host -> guest {lease.group(1)} via {bridge}: ok\n")
    if ping_target:
        guest(f"ping -c 3 -W 2 {ping_target}", "PING_OK")
    guest("dd if=/dev/zero of=/dev/sda bs=1M count=8 && dd if=/dev/sda of=/dev/null bs=1M count=8", "DISK_OK")

    send("reboot")
    boot_and_login()
    guest("echo rebooted", "REBOOT_OK")

    if os.environ.get("SMOKE_SKIP_SAVE") != "1":
        vb("controlvm", name, "savestate", timeout=120)
        headless.wait(timeout=120)
        serial.close()
        serial = None
        headless = None

        start()
        guest("echo restored", "RESTORE_OK")
    send("poweroff")
    headless.wait(timeout=120)
    headless = None

    wait_ports(lambda ports: tap not in ports, f"'{tap}' still on the bridge after power-off")
    command_log.write(f"# ports after power-off: {host_bridge_ports()}\n")
    succeeded = True
    print("ALPINE_KVM_SMOKE_BRIDGED_PASS")
finally:
    if serial is not None:
        serial.close()
    console_log.close()
    command_log.close()
    for candidate in (test_root / "vm" / name / "Logs" / "VBox.log",):
        if candidate.exists():
            shutil.copy2(candidate, test_root / "VBox.log")
    if headless is not None and headless.poll() is None:
        if not succeeded:
            subprocess.run([manage, "controlvm", name, "screenshotpng", test_root / "failure.png"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, env=env)
        for _ in range(3):
            subprocess.run([manage, "controlvm", name, "poweroff"], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=60, env=env)
            try:
                headless.wait(timeout=60)
                break
            except subprocess.TimeoutExpired:
                continue
        else:
            headless.kill()
            headless.wait(timeout=30)
    for _ in range(3):
        unregistered = subprocess.run([manage, "unregistervm", name, "--delete"], stdout=subprocess.DEVNULL,
                                      stderr=subprocess.PIPE, timeout=60, env=env)
        if unregistered.returncode == 0:
            break
        time.sleep(2)
    else:
        print(f"CLEANUP_FAILED: could not unregister {name}: {unregistered.stderr.decode(errors='replace').strip()}")
    if test_tap is not None:
        gone = subprocess.run(["ip", "-br", "link", "show", test_tap], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=30).returncode != 0
        print(f"HOST_TAP_AFTER_TEST {test_tap} {'gone' if gone else 'STILL PRESENT'}")
