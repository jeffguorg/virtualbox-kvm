# Bridged networking with ip-route2 (manual setup)

Bridges created with `ip` live until reboot and nothing re-enslaves a
hot-plugged NIC for you. Use this path for a quick setup, for a host without
a network manager, or when another tool runs `ip` for you. For automatic
persistence and hot-plug handling prefer [NetworkManager](network-manager.md)
or [systemd-networkd](systemd-networkd.md).

The examples use `br0` for the LAN bridge, `vboxbr0` for the isolated bridge
and `enp1s0` for the physical NIC; replace the name and addresses with yours.
Run the commands as root.

## Recipe A: LAN bridge

The NIC becomes a bridge port and carries no IP address of its own; the
address configuration moves to the bridge.

```shell
ip link add name br0 type bridge
ip link set enp1s0 master br0
ip link set br0 up
ip link set enp1s0 up

# Static addressing on the bridge:
ip addr add 192.168.1.10/24 dev br0
ip route add default via 192.168.1.1 dev br0
# or, for DHCP, stop the DHCP client on enp1s0 and run it on br0 instead:
dhclient -v br0
```

Doing this over SSH through the same NIC drops the session; run it from the
console or as one detached script (`nohup sh -c '...'`), and check with:

```shell
bridge link            # "enp1s0 ... master br0 state forwarding"
ip -br addr show br0
```

Persistence and hot-plug need help from elsewhere:

- Re-run the commands at boot (init script, configuration management, or move
  the bridge to systemd-networkd/NetworkManager).
- When the NIC is unplugged and replugged, the bridge stays up without its
  port until it is re-enslaved. A udev rule restores it on add:

  ```shell
  # /etc/udev/rules.d/70-br0-port.rules  (adjust "ip" path: command -v ip)
  ACTION=="add", SUBSYSTEM=="net", ATTR{address}=="00:e0:4c:30:19:70", \
    RUN+="/usr/bin/ip link set %k master br0", RUN+="/usr/bin/ip link set %k up"
  ```

  The rule matches the device by MAC address, so it keeps working when the
  interface name changes (USB and PCIe path based names such as
  `enp0s20f0u1u4u1` do change with the port).
- To rename an interface to something stable, prefer a systemd `.link` file
  (`/etc/systemd/network/10-nic.link` with `[Match] MACAddress=...` and
  `[Link] Name=...`) over udev `NAME=` rules, which systemd discourages for
  network devices.

## Recipe B: isolated bridge with NAT and DHCP

A bridge without slaves, a host address on it, NAT for the subnet, and a DHCP
server bound to the bridge.

```shell
ip link add name vboxbr0 type bridge
ip addr add 192.168.56.1/24 dev vboxbr0
ip link set vboxbr0 up

# NAT (nftables):
sysctl -w net.ipv4.ip_forward=1
nft add table nat
nft 'add chain nat postrouting { type nat hook postrouting priority 100; }'
nft add rule nat postrouting ip saddr 192.168.56.0/24 oifname != "vboxbr0" masquerade
# or with iptables:
#   iptables -t nat -A POSTROUTING -s 192.168.56.0/24 ! -o vboxbr0 -j MASQUERADE

# DHCP and DNS with dnsmasq, bound to the bridge only:
dnsmasq --interface=vboxbr0 --bind-interfaces \
  --dhcp-range=192.168.56.10,192.168.56.254,255.255.255.0,12h \
  --dhcp-option=option:router,192.168.56.1
```

Make it persistent with `net.ipv4.ip_forward=1` in `/etc/sysctl.d/`, the nft
rule in the firewall configuration, and the dnsmasq options in
`/etc/dnsmasq.d/vboxbr0.conf` if dnsmasq runs as a system service. A host
firewall must accept DHCP (UDP 67) and DNS (UDP 53) on `vboxbr0`.

Use `vboxbr<N>` names for isolated bridges: `VBoxManage list bridgedifs` and
the GUI list them first, so they become the default choice for VMs.

## Pointing a VM at the bridge

```shell
VBoxManage modifyvm <vm> --nic1 bridged --bridgeadapter1 br0
```

The bridge must exist when the VM starts; a reboot that has not recreated it
yet makes the VM fail with `VERR_HOSTIF_INIT_FAILED` and a message naming the
bridge.
