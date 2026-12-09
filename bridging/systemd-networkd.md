# Bridged networking with systemd-networkd

systemd-networkd creates the bridges at boot, enslaves matched devices
whenever they appear (including hot-plugged USB adapters), and can provide
NAT and a DHCP server for an isolated bridge by itself. Files live in
`/etc/systemd/network/`; apply changes with `networkctl reload` followed by
`networkctl reconfigure <interface>` or a reboot.

The examples use `br0` for the LAN bridge, `vboxbr0` for the isolated bridge,
and the NIC's MAC address `00:e0:4c:30:19:70` in place of its name, because
path based names such as `enp0s20f0u1u4u1` change when the device moves to
another port.

## Recipe A: LAN bridge

The physical NIC becomes a bridge port. The address configuration (here DHCP)
lives on the bridge.

```ini
# /etc/systemd/network/10-br0.netdev
[NetDev]
Name=br0
Kind=bridge
# optional: disable the spanning tree protocol, like the other recipes
[Bridge]
STP=no
```

```ini
# /etc/systemd/network/10-br0.network
[Match]
Name=br0

[Network]
DHCP=yes
# or static addressing:
#Address=192.168.1.10/24
#Gateway=192.168.1.1
#DNS=192.168.1.1
```

```ini
# /etc/systemd/network/20-br0-port.network
[Match]
MACAddress=00:e0:4c:30:19:70

[Network]
Bridge=br0
```

Remove any other `.network` file that matches the NIC, or networkd will pick
one by its own precedence rules. Verification:

```shell
networkctl status br0                 # "Network File: 10-br0.network", "State: routed (configured)"
bridge link                           # "<nic> ... master br0 state forwarding"
```

When the NIC is unplugged, the bridge stays configured without carrier; when
it is plugged back in, the `.network` file matches it again and re-enslaves
it. Unplugging and replugging does not require any manual step.

## Recipe B: isolated bridge with NAT and DHCP

A bridge without ports, a host address, masquerading for the subnet, and the
built-in DHCP server.

```ini
# /etc/systemd/network/10-vboxbr0.netdev
[NetDev]
Name=vboxbr0
Kind=bridge

[Bridge]
STP=no
```

```ini
# /etc/systemd/network/10-vboxbr0.network
[Match]
Name=vboxbr0

[Network]
Address=192.168.56.1/24
IPMasquerade=ipv4
DHCPServer=yes
ConfigureWithoutCarrier=yes

[DHCPServer]
PoolOffset=10
PoolSize=200
DNS=192.168.56.1
```

`IPMasquerade=ipv4` enables packet forwarding for the link and installs the
NAT rule. `ConfigureWithoutCarrier=yes` makes networkd configure the bridge
although it has no port until the first VM attaches; without it the bridge
waits for carrier before it is set up. Guests get addresses from
`192.168.56.10` upward with the host as router and DNS server.

The DHCP server options (`PoolOffset`, `PoolSize`, `DNS`) are documented in
`systemd.network(5)`; `Router=` defaults to the interface address when unset.

Use `vboxbr<N>` names for isolated bridges: `VBoxManage list bridgedifs` and
the GUI list them first, so they become the default choice for VMs.

## Pointing a VM at the bridge

```shell
VBoxManage modifyvm <vm> --nic1 bridged --bridgeadapter1 br0
```

The bridge exists as soon as networkd has started at boot, so VMs can start
independently of whether the physical NIC is currently plugged in.

## Wireless slaves

systemd-networkd accepts a Wi-Fi device as a bridge port when a `.network`
file says `Bridge=`, but a Wi-Fi station needs wpa_supplicant to associate,
and even then the access point discards frames with a source MAC other than
the station's own: the VM's link is up and DHCP never gets an answer. Use a
wired slave or the isolated bridge.
