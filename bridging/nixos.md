# Bridged networking on NixOS

NixOS has two back ends for host networking: the default scripted one
(`networking.bridges`, `networking.interfaces`) and systemd-networkd
(`networking.useNetworkd = true`). The scripted back end applies `ip`
commands once at activation and does not re-enslave a hot-plugged NIC; the
networkd back end does. Prefer networkd for LAN bridges on hosts where the
NIC can disappear (USB adapters, docks).

The examples use `br0` for the LAN bridge, `vboxbr0` for the isolated bridge
and the NIC's MAC address `00:e0:4c:30:19:70` instead of its name, because
path based names such as `enp0s20f0u1u4u1` change when the device moves to
another port. Apply with `nixos-rebuild switch`.

## Recipe A: LAN bridge with systemd-networkd

```nix
networking.useNetworkd = true;

# The bridge gets the host's address configuration (DHCP here).
systemd.network.netdevs."10-br0" = {
  netdevConfig = {
    Name = "br0";
    Kind = "bridge";
  };
  bridgeConfig = { STP = false; };
};
systemd.network.networks."10-br0" = {
  matchConfig.Name = "br0";
  networkConfig = {
    DHCP = "yes";
    # or static addressing:
    # Address = [ "192.168.1.10/24" ];
    # Gateway = "192.168.1.1";
    # DNS = [ "192.168.1.1" ];
  };
};

# The NIC is a bridge port, matched by MAC address.
systemd.network.networks."20-br0-port" = {
  matchConfig.MACAddress = "00:e0:4c:30:19:70";
  networkConfig.Bridge = "br0";
};
```

Do not let another `.network` match the same NIC: remove the interface from
`networking.interfaces` and keep `networking.useDHCP` from also matching it,
for example `networking.interfaces."enp1s0".useDHCP = false`. Check with
`networkctl status br0` and `bridge link`.

## Recipe A (alternative): LAN bridge with the scripted back end

```nix
networking.bridges."br0".interfaces = [ "enp1s0" ];
networking.interfaces."br0".useDHCP = true;
networking.interfaces."enp1s0".useDHCP = false;
```

The bridge and its port are created at activation. This variant is bound to
the interface name and does not survive a name change or re-plug without an
additional mechanism (see [ip-route2](ip-route2.md) for a udev rule).

## Recipe B: isolated bridge with NAT and DHCP

With networkd, one bridge definition provides the host address, NAT and a DHCP
server:

```nix
networking.useNetworkd = true;

systemd.network.netdevs."10-vboxbr0" = {
  netdevConfig = {
    Name = "vboxbr0";
    Kind = "bridge";
  };
  bridgeConfig = { STP = false; };
};
systemd.network.networks."10-vboxbr0" = {
  matchConfig.Name = "vboxbr0";
  networkConfig = {
    Address = [ "192.168.56.1/24" ];
    IPMasquerade = "ipv4";
    DHCPServer = true;
    ConfigureWithoutCarrier = true;
  };
  dhcpServerConfig = {
    PoolOffset = 10;
    PoolSize = 200;
    DNS = "192.168.56.1";
  };
};

networking.firewall.trustedInterfaces = [ "vboxbr0" ];
```

`IPMasquerade = "ipv4"` enables forwarding for the link and installs the NAT
rule; `ConfigureWithoutCarrier = true` configures the bridge before its first
port (the first VM) attaches. Guests get addresses from `192.168.56.10`
upward with the host as router and DNS server. Without networkd, use the
scripted bridge plus `networking.nat` and a DHCP server instead:

```nix
networking.bridges."vboxbr0".interfaces = [ ];
networking.interfaces."vboxbr0" = {
  ipv4.addresses = [{ address = "192.168.56.1"; prefixLength = 24; }];
  useDHCP = false;
};
networking.nat = {
  enable = true;
  internalInterfaces = [ "vboxbr0" ];
};
networking.firewall.trustedInterfaces = [ "vboxbr0" ];
services.dnsmasq = {
  enable = true;
  settings = {
    interface-name = "vboxbr0";
    bind-interfaces = true;
    dhcp-range = [ "192.168.56.10,192.168.56.254,255.255.255.0,12h" ];
    dhcp-option = [ "option:router,192.168.56.1" ];
  };
};
```

Use `vboxbr<N>` names for isolated bridges: `VBoxManage list bridgedifs` and
the GUI list them first, so they become the default choice for VMs.

## Pointing a VM at the bridge

```shell
VBoxManage modifyvm <vm> --nic1 bridged --bridgeadapter1 br0
```

## Wireless slaves

A Wi-Fi interface in station mode cannot carry frames with other source MACs:
the access point drops them, so the VM's link is up while DHCP never gets an
answer. Use a wired slave or the isolated bridge.
