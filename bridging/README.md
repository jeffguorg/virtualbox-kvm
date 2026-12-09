# Bridged networking over Linux host bridges

This build is driverless: it runs guests through KVM and ships no VirtualBox
kernel modules. Upstream bridged networking relies on the `vboxnetflt` module
to filter frames on a physical interface, which is not available here. The
**Bridged Adapter** therefore has a different mechanics in this build: the VM
is attached to an existing **Linux bridge** on the host.

## How it works

1. The VM's adapter is configured as `Bridged Adapter` and names a **bridge**
   (`br0`, `vboxbr0`, ...), not a physical interface:
   ```shell
   VBoxManage modifyvm <vm> --nic1 bridged --bridgeadapter1 br0
   ```
   `VBoxManage list bridgedifs` lists the bridges the host currently has
   (`vboxbr0`, `vboxbr1`, ... first). The GUI shows the same list.
2. When the VM starts, the `HostBridge` driver creates a non-persistent TAP
   port named `vboxtapN` and enslaves it to the bridge. The two steps that
   need `CAP_NET_ADMIN` are done by the setuid-root helper `VBoxNetBrCtl`.
3. When the VM powers off (or crashes), the TAP port disappears together with
   its bridge membership. Nothing is left behind and no bridge is modified.

The bridge itself is **host-side setup** and must exist when the VM starts.
VirtualBox never creates, addresses or reconfigures bridges. Pick one of the
two recipes below and configure it with your network management tool:

| Recipe | Bridge ports | Host side | Guest gets |
| --- | --- | --- | --- |
| **LAN bridge** | the physical NIC as a slave; the host's IP moves to the bridge | nothing else | an address from the LAN, reachable from the LAN |
| **Isolated bridge** | no slave; a static host address plus NAT and DHCP on the host | NAT + DHCP server | a private address with outbound access through the host |

The isolated recipe is also the replacement for upstream's "NAT Network"
mode, which does not work without kernel modules.

### NAT on the isolated bridge

NAT is ordinary host forwarding plus one masquerade rule for the bridge
subnet, configured by whatever manages the bridge:

- NetworkManager: `ipv4.method shared` installs the DHCP server and the NAT
  rule together.
- systemd-networkd: `IPMasquerade=ipv4` on the bridge's network unit.
- NixOS: `IPMasquerade = "ipv4"` with networkd, or `networking.nat.enable`
  with the scripted backend.
- No network manager: enable `net.ipv4.ip_forward=1` and add a masquerade rule
  for the bridge subnet with `nft` or `iptables` (see [ip-route2.md](ip-route2.md)).

VirtualBox takes no part in this: once the host forwards and masquerades the
bridge subnet, guests reach other networks through their default route.
Checking the rule itself needs root (`nft list ruleset`, `iptables -t nat -S`);
from a guest, a ping to an address outside the bridge subnet is the
end-to-end check.

Per-tool instructions:

- [NetworkManager](network-manager.md)
- [ip-route2 (manual, no network manager)](ip-route2.md)
- [systemd-networkd](systemd-networkd.md)
- [NixOS](nixos.md)

## Constraints

- **Only bridges are accepted.** A physical interface name is rejected at VM
  start with `VERR_HOSTIF_INIT_FAILED` and a message naming the bridge
  requirement. Migrated VMs and OVF appliances that bridge to a physical
  interface must be pointed at a bridge.
- **No wireless bridging.** A bridge with a wireless slave in station mode is
  accepted by the kernel and by VirtualBox, but the access point drops frames
  with a source MAC other than the authenticated station's: the guest link is
  up, DHCP never answers. Use the LAN bridge with a wired slave, or the
  isolated bridge.
- **Bridge names should be stable.** The VM configuration stores the bridge
  name, so do not rename bridges. Keep physical interface names out of VM
  configurations; they may change with hardware topology.
- **Any bridge is offered.** Container bridges (`docker0`, `incusbr0`, ...)
  are bridges too. VMs can attach to them, but most of them run no DHCP
  server; prefer a dedicated bridge.
- **Hot-plug.** A bridge persists when its slave disappears, so VMs keep
  running; connectivity returns when the slave is back and re-enslaved. The
  network manager decides whether re-enslavement is automatic (see the
  per-tool documents).
- **Setuid helper.** `VBoxNetBrCtl` only touches interfaces named `vboxtap*`
  and only hands a TAP device to the calling user. It cannot attach host
  interfaces to a bridge.

## Troubleshooting

| Symptom | Meaning |
| --- | --- |
| `Bridged adapter N: no bridge selected` | the adapter is bridged but has no interface; select a bridge |
| `Bridged adapter N: 'X' is not a Linux bridge` | `X` is a physical or virtual interface, not a bridge; see `VBoxManage list bridgedifs` |
| `Failed to attach 'vboxtapN' to bridge 'X': VBoxNetBrCtl: bridge 'X' does not exist` | the bridge was removed since the VM was configured |
| `VBoxNetBrCtl: must be installed setuid root` | the helper lost its setuid bit (package reinstall) |
| VM starts, link up, no DHCP | the bridge has no path to a DHCP server: a slave is missing or down, or the isolated bridge lacks a DHCP server |

Useful host-side checks:

```shell
VBoxManage list bridgedifs
bridge link                      # which interfaces are slaves of which bridge
ip -br addr show <bridge>        # the bridge's own address
```
