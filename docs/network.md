# Network and firewall

Enable LAN Control in Govee Home. Reserve the strip address on the router to avoid waiting for rediscovery after a DHCP change.

Discovery and status replies use local UDP 4002. With firewalld, allow only the strip MAC address. Do not open the port zone-wide. Replace the placeholder with the strip MAC.

```sh
rule='rule source mac="<strip-mac>" port port="4002" protocol="udp" accept'
sudo firewall-cmd --permanent --zone=public --add-rich-rule="$rule"
sudo firewall-cmd --zone=public --add-rich-rule="$rule"
```

To roll back, run both commands with `--remove-rich-rule` instead of `--add-rich-rule`.

An IP-based alternative is `rule family="ipv4" source address="<strip-ipv4>/32" port port="4002" protocol="udp" accept`. Update it when the address changes.

Check `journalctl --user -u govee-backlight.service -b -n 20`. If discovery fails, check LAN Control, multicast routing, power, Wi-Fi, and the UDP 4002 rule. If status replies stop, the service keeps streaming until five minutes of silence. If monitor restoration fails, choose the monitor again.
