# Device access and mutation ledger

This file covers how to reach the speaker, what may be run on it, and every change made to it so far, with how to revert each one. Origin: `work/device/*/device-commands.tsv` and `result.json` (gitignored), `scripts/device/*.sh`, `scripts/device/win-portproxy.ps1`, `.specbase/events.sqlite`, and `plans/cloud_server-replica/design.md` DD-14..DD-16.

## 1. Endpoint and identity

| Item | Value | Evidence |
|---|---|---|
| LAN address | `192.168.50.64/24` on `wlan0`, gateway `192.168.50.1` | preflight 20261130T111912Z §5, §7 |
| ADB | TCP `192.168.50.64:9876`, no authentication (`ro.adb.secure=0`) | `service.adb.tcp.port=9876`, set at boot by bcinit |
| ADB client | Windows platform-tools 37.0.1, invoked from WSL | README |
| Shell identity | uid 2000 `shell` | `docs/system-recon-and-dev-analysis.md` §1 |
| Root | `/system/xbin/su` (`-rwsr-x--- root shell`) gives uid 0 at once, with no prompt and no adbd restart | preflight 20261130T111912Z §3 |
| Speaker app | `com.cmcm.xiaobao.speaker.taiwan`, uid 10012 (`u0_a12`), 4 processes: main, `:other`, `:asr`, `:media` | preflight §7 |
| Stock APK | `/system/app/xiaobaoTWSpeaker/xiaobaoTWSpeaker.apk`, 36,218,925 B, versionCode 10408; on-device md5 matches the host backup | preflight §1 |
| Baseline listeners | tcp 0.0.0.0:9876 (adbd), tcp 127.0.0.1:54332, tcp6 :::9090, udp 0.0.0.0:54321 (the last three are uid 10012) | preflight §7 |
| SELinux | Permissive | system recon §1 |
| `/system` | ext4, mounted ro, no dm-verity | preflight §6 |

## 2. Access rules

1. **Read-only by default.** Commands that only observe (`getprop`, `ps`, `cat /proc/*`, `ls -lZ`, `md5`, `dumpsys`, `logcat -d`) need no approval.
2. **Every write needs an explicit user approval** that is recorded as an event (gate G-DEV / G1). Router changes need G-NET. Windows admin changes (portproxy, firewall) are run by the user, not by an agent (DD-15).
3. **`adb root` is FORBIDDEN.** It restarts adbd, and the only proven recovery path is a power-cycle (DD-14). Use `su` instead.
4. **su syntax.** This AOSP debug su treats `-c` as a user name and runs argv directly. Use `su 0 <cmd> <args>`, one command per call, with no shell syntax and no redirection. `su -c id` happens to work, but `su -c '<compound>'` fails (event "R1 step 1").
5. **Missing tools.** The device has no `sed`, `wc`, `head`, `sha256sum` or `md5sum`. Use toolbox `md5`, and post-process on the host.
6. **Secrets.** Raw device outputs that may hold identifiers (serials, DNS addresses, Wi-Fi config, prefs) go only under `work/recon/secret/device/<run>/` (0700/0600). Never read or store a Wi-Fi psk.
7. **Recovery.** A power-cycle restores ADB on 9876 (proven 2026-11-30). No USB data path is known: the OTG gadget is configured in software, but whether a physical connector carries D+/D- is unknown (`work/device/usb-hw-probe.md`). There is no proven UART or mask-ROM route yet.
8. **Backups.** Partition images are in `backups/partitions/` (gitignored), including `mmcblk0p14` (system) and `mmcblk0p5` (resource). Use them as the restore source of last resort.

## 3. Mutation ledger (every device-side change)

| # | Date (UTC) | Run / script | Change | State now | Revert |
|---|---|---|---|---|---|
| M1 | 2026-11-30 11:58 | `scripts/device/r1-step1.sh`, run 20261130T115824Z | Created `/data/local/baobao-failover/` and `/data/local/baobao-failover/orig/` (root:root 0700). Copied the original `/system/etc/hosts` to `orig/hosts` (md5 `655229278d7cfeb89681ab8a9348abdd`, read back equal). Remount test: `/system` rw, then ro at once, with no write | **Kept on purpose**: it is the rollback source for M2 | `su 0 rm /data/local/baobao-failover/orig/hosts`, then `su 0 rmdir` both dirs. Do this only after M2 has been reverted |
| M2 | 2026-11-30 15:54 | `scripts/device/r1-step2.sh`, run 20261130T155442Z (`result.json`: `outcome ok`, `touched.hosts=1`, `touched.ca=1`, `system_mode_final ro`) | `/system/etc/hosts` replaced by `work/device/r1-step2/hosts.new`: the original `localhost` line plus six lines that map `jp-ovs`, `jp-passport`, `jp-xiaobaoapispeaker`, `jp-h2asr`, `jp-h2tts` and `jp-api.update` `.ainirobot.com` to `192.168.50.10`. root:root 0644, `u:object_r:system_file:s0` | **Active** | `ROLLBACK=1 scripts/device/r1-step2.sh` (acts only if hosts equals hosts.new and the CA md5 is ours; otherwise it refuses). Manual: `su 0 mount -o remount,rw /system`; `su 0 cp /data/local/baobao-failover/orig/hosts /system/etc/hosts`; chown/chmod/chcon as in the M2 column; `su 0 mount -o remount,ro /system`; check that md5 equals `655229278d7cfeb89681ab8a9348abdd` |
| M3 | 2026-11-30 15:54 | same run | Added the replica CA as system trust anchor `/system/etc/security/cacerts/1bbc61a8.0` (subject_hash_old name; file sha256 `e6b876cb…` per `work/device/r1-step2/SHA256SUMS-ca.txt`). root:root 0644, `system_file` label. The CA private key stays in `work/recon/secret/replica-ca/` (0700/0600) | **Active** | Same rollback script; manual: remount rw, `su 0 rm /system/etc/security/cacerts/1bbc61a8.0`, remount ro. The CA count must return to 161 |
| M4 | 2026-11-30 15:54 | same run | Temporary staging dirs `/data/local/tmp/baobao-r1/` and `/data/local/baobao-failover/new/` | **Removed** in the same run (commands 42-48, `ls -ld` rc 1 afterwards) | none needed |
| M5 | 2026-11-30 | power-cycles (R0 recovery proof, R1 voice attempts) | Reboots only; no persistent change | — | — |
| M6 | 2026-12-01 10:23 | `scripts/device/hosts-repoint.sh`, run 20261201T102321Z (`result.json`: `outcome ok`, `touched.hosts=1`, `system_mode_final ro`) | Cutover B: backed up `.10` hosts (`c19ca77a208bbd11aeaadba3eca6d615`) to `/data/local/baobao-failover/pre-112/hosts`, then updated `/system/etc/hosts` to point the six `*.ainirobot.com` names to `192.168.50.12` (CT 510 `baoserver`; 277 B, md5 `f5fa6214f0aa03c144866c12786da54a`, `root:root 0644`, `u:object_r:system_file:s0`). CA `1bbc61a8.0` and `orig/hosts` untouched | **Active** | `ROLLBACK=1 scripts/device/hosts-repoint.sh` (acts only if `/system/etc/hosts` equals the `.112` file and `pre-112/hosts` equals `c19ca77a208bbd11aeaadba3eca6d615`). Manual: `su 0 mount -o remount,rw /system`; `su 0 cp /data/local/baobao-failover/pre-112/hosts /system/etc/hosts`; chown/chmod/chcon; `su 0 mount -o remount,ro /system`; verify md5 `c19ca77a208bbd11aeaadba3eca6d615`. For full stock revert after that, run `ROLLBACK=1 scripts/device/r1-step2.sh` |
| M7 | 2026-12-02 15:17 | `scripts/device/oem-iptables-init.sh` (G-DEV phase 2, `wo=DEV-deploy-oem-iptables-failsafe`) | Created `/system/bin/oem-iptables-init.sh` (3,534 B, sha256 `1b5f0d565e416503fbd86de1a07e3d2db825711714ec11a72ce0862c2c360d22`, md5 `d14ffe1f0b51148717e4aef63ee21455`, `root:shell 0755`, `u:object_r:system_file:s0`, `/system` remounted `ro`), invoked at boot by `netd` after chain setup. Idempotently inserts `ip6tables` drops on `wlan0` for ICMPv6 RA (`134` `INPUT`) and RS (`133` `OUTPUT`), keeping `lo` `::1/128` and IPv4 intact, with dual-layer self-healing in `/data/local/baobao-failover/`: Layer 1 double-forked 90 s watchdog checks `wlan0` IPv4 + `ping` to gateway (`table wlan0` / `dhcp.wlan0.gateway`) and auto-removes rules + creates `ipv6-drop.disabled` + bounces Wi-Fi on failure; Layer 2 cross-boot dead-man's switch auto-disables if `ipv6-drop.armed` remains from an unvalidated boot. Verified across pre-reboot failsafe tests and real reboot (`24s` back online, `watchdog_ok`, IPv4-only DNS `[168.95.1.1, 8.8.8.8]`). `bcinit.sh`, `install-recovery.sh`, and `/init*.rc` untouched | **Active** | **Emergency disable (no `/system` write)**: `su 0 touch /data/local/baobao-failover/ipv6-drop.disabled` + delete the two `ip6tables` rules (or power-cycle). **Full revert**: `su 0 mount -o remount,rw /system`; `su 0 rm -f /system/bin/oem-iptables-init.sh`; `su 0 mount -o remount,ro /system`; `su 0 rm -f /data/local/baobao-failover/ipv6-drop.armed /data/local/baobao-failover/ipv6-drop.disabled /data/local/baobao-failover/oem-iptables.log`; `su 0 ip6tables -D INPUT -i wlan0 -p icmpv6 --icmpv6-type 134 -j DROP`; `su 0 ip6tables -D OUTPUT -o wlan0 -p icmpv6 --icmpv6-type 133 -j DROP` |

Side effects of the app, not our writes: the speaker's own runtime state changed during the voice tests. For example, STREAM_MUSIC moved 3→5 because replica commands told it to (events `R1-voice-fix-3`, `R1-tts-fix-1`). Volume is ordinary user state and needs no revert.

Pre-existing baseline verified read-only (zero device mutation, `wo=DEV-apply-d10-asr-pref-12s`, `2026-12-02 16:18 UTC`): `/data/data/com.cmcm.xiaobao.speaker.taiwan/shared_prefs/asr_prefer.xml` (`2019-03-23 11:27`, `u0_a12:u0_a12 0660`, `u:object_r:app_data_file:s0`) was already set to `<int name="final_time_out" value="12000" />` (`md5` `0760a81828e81458afc2bdcaa188b660`, byte-identical to `scripts/device/asr-pref.sh` target output; dry-run receipt `work/device/asr-pref-20261202T161857Z/result.json`, runtime `init final time out value:12000` previously observed in `logcat-post-voice3.txt`). D-10 therefore required zero device write or `:asr` restart, and CT 510 `device.final_time_out_ms = 12000` safely matches the live device.

Not device changes, but part of the redirect (operator-owned):
- **CT 510 (`baoserver`, `192.168.50.12`)**: primary target after M6 cutover B; binds `443`, `80`, `8888`, and `8003` directly (`deploy/systemd/baoserver.service`), with health admin on `127.0.0.1:8121`.
- **Windows front door** (`scripts/device/win-portproxy.ps1 -Action Add`, run by the user): `netsh portproxy v4tov4` on `192.168.50.10:{443,80,8888,8003}` → `<WSL eth0>:8120`, plus one inbound firewall rule scoped to remote `192.168.50.64`. Now unused on normal traffic after M6; kept untouched as **emergency rollback path A** (after `ROLLBACK=1 scripts/device/hosts-repoint.sh`, restart WSL baoserver on `0.0.0.0:8120`). Revert: `-Action Remove`, which removes owned entries only and verifies they are gone. The WSL IP changes on every WSL restart: re-run `-Action Add` if using path A.
- **Router**: untouched (no G-NET change). The device uses public resolvers (168.95.1.1, 8.8.8.8) and prefers IPv6 RA DNS, which is why the hosts file was chosen over router DNS (DD-14).

## 4. Read-only health check (after any change)

Run these as `shell` and compare with §1: `adb -s 192.168.50.64:9876 get-state` returns `device`; `ps` shows 4 uid-10012 processes; `ip -4 addr show wlan0`; `cat /proc/net/tcp /proc/net/tcp6 /proc/net/udp` shows the four baseline listeners; `cat /proc/mounts` shows `/system` ro; `md5 /system/etc/hosts` equals the hosts.new md5 while M2 is active, or `655229278d7cfeb89681ab8a9348abdd` after a revert.

## 5. Not measured

- Whether the speaker works if `192.168.50.10` is down while M2 is active. Expected: the same "network unavailable" prompt as with the dead cloud. **UNVERIFIED**.
- A factory reset or OTA would overwrite `/system`. OTA is stubbed by the replica (`code:"404"`), but a factory reset path was not examined.
- Wi-Fi persistence was checked read-only (event "wifi-persist-check closeout": the saved network persisted and auto-joined after reboot). The psk was not read.
