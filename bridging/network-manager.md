# Bridged networking with NetworkManager

NetworkManager owns the bridge and its slaves, re-enslaves a slave
automatically when it comes back (USB adapters, docks), and can provide NAT
and DHCP for an isolated bridge by itself. Run the commands as root.

The examples use `br0` for the LAN bridge, `vboxbr0` for the isolated bridge,
and `enp1s0` for the physical NIC. Replace `enp1s0` with your interface name
(`ip -br link`). Interface names that encode a USB or PCIe path change when
the hardware moves, so the slave profile below is bound to the **MAC address**
instead of the name, which is what makes re-plugging work without extra rules.

## Recipe A: LAN bridge

The physical NIC becomes a slave of `br0`; the IP address, DHCP client and
default route move from the NIC to the bridge. The host keeps its LAN
connectivity through the bridge, and VMs attached to `br0` are members of the
LAN.

```shell
# 1. The bridge, with the address configuration the NIC used to have.
nmcli con add type bridge ifname br0 con-name br0 ipv4.method auto bridge.stp no

# 2. The NIC as a bridge port.  "*" plus the MAC binds the profile to the
#    device regardless of its current interface name.
nmcli con add type bridge-slave ifname "*" con-name br0-port-nic master br0 \
  802-3-ethernet.mac-address 00:e0:4c:30:19:70

# 3. Activate the port; NetworkManager activates the bridge with it.
nmcli con up br0-port-nic
```

Verification:

```shell
nmcli -t -f NAME,TYPE,DEVICE con show --active | grep -E 'br0'
bridge link                       # "<nic> ... master br0 state forwarding"
ip -br addr show br0              # the LAN address now lives on br0
```

Notes:

- If the NIC had a standalone connection profile (typical: a profile named
  after the interface), activating the port profile replaces it. Do not
  activate both; a device can have only one active connection.
- After a **manual** `nmcli con down <profile>` NetworkManager does not
  reactivate that profile on its own; use `nmcli con up <profile>` (or
  unplug/replug the device). Physical unplug/replug is handled automatically.
- A static IP setup replaces `ipv4.method auto` by
  `ipv4.method manual ipv4.addresses 192.168.1.10/24 ipv4.gateway 192.168.1.1`
  plus `ipv4.dns`.
- Both the bridge and a second host interface (e.g. Wi-Fi) can be on the same
  LAN; NetworkManager prefers the bridge (lower metric). This is harmless.

## Recipe B: isolated bridge with NAT and DHCP

A bridge without slaves, with a static host address. `ipv4.method shared`
makes NetworkManager start a DHCP and DNS server on the bridge and set up
NAT, so guests get a private address and outbound access. Nothing on the host
needs to be reconfigured beyond this bridge.

```shell
nmcli con add type bridge ifname vboxbr0 con-name vboxbr0 \
  ipv4.method shared ipv4.addresses 192.168.56.1/24 bridge.stp no
nmcli con up vboxbr0
```

The bridge reports `NO-CARRIER` until the first VM attaches its TAP port;
that is expected. Guests receive addresses from the rest of the
`192.168.56.0/24` subnet from the DHCP server NetworkManager starts, and
reach other networks through the NAT rules it installs. This needs `dnsmasq`
and `iptables` or `nftables` installed on the host.

Use `vboxbr<N>` names for isolated bridges: `VBoxManage list bridgedifs` and
the GUI list them first, so they become the default choice for VMs.

## Pointing a VM at the bridge

```shell
VBoxManage modifyvm <vm> --nic1 bridged --bridgeadapter1 br0
VBoxManage list bridgedifs        # shows br0, vboxbr0, ... and no physical NICs
```

## Wireless slaves

NetworkManager accepts a Wi-Fi device as a bridge port, but in station mode
the access point discards frames with a source MAC other than the station's
own. The VM starts, its link is up, and DHCP never gets an answer. Use a wired
slave or the isolated bridge.
