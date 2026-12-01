# BAOBAO system reconnaissance and secondary-development analysis

Inspection date: 2026-11-29. The device was inspected over Wi-Fi ADB at `192.168.50.64:9876`. Every device command used was observational. No remount, package operation, setting change, file transfer to the device, service restart, reboot, or partition write was performed.

## 1. Measured hardware, OS and partition inventory

### Device identity and software platform

| Property | Directly observed value |
| --- | --- |
| ADB product and device | `rk322x_echo` |
| Model | `rk3229` |
| Manufacturer | `rockchip` |
| Board and hardware | `rk30sdk`, `rk30board` |
| Android release and API | Android 5.1.1, API 22 |
| Build type | `userdebug`, signed with test keys |
| Build fingerprint | `Android/rk322x_echo/rk322x_echo:5.1.1/LMY49F/ziqiang11212142:userdebug/test-keys` |
| ABI | `armeabi-v7a`, with `armeabi` compatibility |
| Debug properties | `ro.debuggable=1`, `ro.secure=1`, `ro.adb.secure=0` |
| Shell identity | UID 2000 `shell` |
| SELinux | Permissive |
| Kernel | Linux 3.10.0, SMP PREEMPT, build number 83, built 2018-11-21 |

The ADB daemon was running as the unprivileged `shell` account. `adb root` was deliberately not run because it would restart the daemon and violate the read-only inspection rule. The build properties and permissive SELinux configuration make privileged development plausible, but root access remains unverified.

### Processor and memory

`/proc/cpuinfo` reports a Rockchip RK3229 with 4 ARMv7 Cortex-A7-class cores and NEON, VFPv3 and VFPv4 support. `/proc/meminfo` reports 502,212 kB of RAM, approximately 490 MiB. At one sample, only 21,328 kB was immediately free; Android's memory accounting reported 109,638 kB available when cached process and kernel memory were included.

The device has a 65,532 kB zram swap device. The sample showed 872 kB used in `/proc/swaps`; Android's memory service reported about 956 kB of physical zram backing for 1,224 kB of swapped pages. `lmkd` is running. Android reported an out-of-memory threshold of 103,219 kB and classified the platform as a large 512 MiB device. The kernel exposes low-memory-killer parameters, but the shell account could not retrieve useful `adj` or `minfree` values.

### Flash and partitions

The primary eMMC block device contains 3,866,624 KiB, approximately 3.69 GiB. The named layout is directly visible under the Rockchip eMMC controller.

| Partition | Block node | Size from `/proc/partitions` |
| --- | --- | --- |
| uboot | `mmcblk0p1` | 4 MiB |
| trust | `mmcblk0p2` | 8 MiB |
| misc | `mmcblk0p3` | 4 MiB |
| baseparamer | `mmcblk0p4` | 1 MiB |
| resource | `mmcblk0p5` | 15 MiB |
| kernel | `mmcblk0p6` | 12 MiB |
| boot | `mmcblk0p7` | 12 MiB |
| recovery | `mmcblk0p8` | 32 MiB |
| backup | `mmcblk0p9` | 512 MiB |
| cache | `mmcblk0p10` | 128 MiB |
| userdata | `mmcblk0p11` | 1,020 MiB |
| metadata | `mmcblk0p12` | 16 MiB |
| kpanic | `mmcblk0p13` | 4 MiB |
| system | `mmcblk0p14` | 768 MiB |
| systemflags | `mmcblk0p15` | 4 MiB |
| user | `mmcblk0p16` | 1,224 MiB |

`/system` is mounted read-only. At inspection time it used 298.2 MiB of 743.9 MiB. `/data` used 263.9 MiB of 988.0 MiB, leaving 724.2 MiB. The FAT internal media volume used 141.1 MiB of 1.2 GiB, leaving about 1.1 GiB. The root filesystem is read-only; cache, metadata and data are writable in the normal running system, but this inspection did not write to them.

### Audio, controls and radios

ALSA reports an NTP8824 codec with one playback and one capture PCM, plus Rockchip HDMI I2S playback. Android exposes speaker, Bluetooth A2DP and HDMI output routes. The audio service reports no vibrator. This confirms a usable microphone and speaker path for local voice and media work.

Input devices include a Rockchip power key, a Rockchip keypad with volume, wake and play-pause controls, a PWM input device with media and navigation keys, and an AVRCP input device. These are suitable candidates for button remapping after exact event codes are measured interactively. No entries were present under `/sys/class/leds`, so LED control is probably implemented through a vendor service, GPIO, PWM or another private interface. That control path remains to be identified.

Bluetooth was enabled. The framework exposes headset, A2DP source, A2DP sink, AVRCP, PAN, HID and GATT services. An A2DP sink connection was active during inspection, which confirms that Bluetooth-speaker use works in the current software image. Hardware radio chipset details were not measured.

### Network exposure and Wi-Fi configuration

The speaker used `wlan0` at `192.168.50.64/24`. TCP port 9876 listened on all IPv4 interfaces for ADB. TCP port 9090 also listened on IPv6 or dual-stack; its owning process was not identified. A local service listened on TCP 54332 and UDP 54321.

Wi-Fi configuration files exist at `/data/misc/wifi/wpa_supplicant.conf` and `/system/etc/wifi/wpa_supplicant.conf`. Only file existence and the presence of an `autoconnect` setting were checked. No network keys or credentials were read. No explicit `autoconnect` line was visible to the shell account, so boot-time reconnection behavior needs a controlled reboot test before any configuration decision.

### Installed software

The image contains only 26 Android packages. The principal vendor packages are `com.cmcm.xiaobao.speaker.taiwan`, `com.lanbao.rk3229.service`, `com.lanbao.bcdiag`, `com.lanbao.update` and `com.lanbao.factory`. The main speaker APK is stored in `/system/app/xiaobaoTWSpeaker/`. Vendor helper binaries include `enable_xiaobao`, `disable_xiaobao`, `audioplayer`, `bootaudio` and `rk_store_keybox`.

## 2. Current runtime behavior, cloud dependencies and resource pressure

The original speaker application runs 4 processes. One memory snapshot attributed approximately 87 MiB PSS to the main process, 45 MiB to the ASR process, 33 MiB to the other process and 19 MiB to the media process. Together they consumed about 185 MiB PSS, roughly 38 percent of physical RAM. The main process alone had a 64 MiB Dalvik heap with about 59 MiB allocated.

One CPU sample showed `mediaserver` at 25 percent and the XiaoBao ASR process at 9 percent. This is a single observation, not a sustained benchmark. It does show that the original audio and speech stack can consume meaningful CPU while the device is idle from the operator's perspective.

At inspection time the device maintained several outbound public-network connections, including HTTP, HTTPS, TCP 5222 and TCP 8088 sessions. Some HTTP sockets were in `CLOSE_WAIT`, one HTTPS connection was in `SYN_SENT`, and other sessions were established. The owning processes and domain names were not proven. Therefore the inspection confirms continuing cloud-oriented network behavior, but it does not prove which official services are dead or which process owns each connection. A credential-safe packet or DNS log collected at the router is the preferred next measurement.

The memory findings make the original cloud application the largest immediate resource target. Removing or disabling it without a backup would be unsafe because it may also own audio routing, button handling, LEDs, Bluetooth policy or boot completion. The vendor helpers named `enable_xiaobao` and `disable_xiaobao` suggest an intended control path that should be reverse-engineered before package changes.

## 3. Secondary-development directions

### Local media endpoint

The confirmed NTP8824 playback path and working Bluetooth A2DP sink make a local media endpoint the lowest-risk first result. A lightweight ARMv7 daemon could provide AirPlay, DLNA, Snapcast or Squeezelite playback. Each candidate must be tested against Android 5.1 libraries, the 32-bit ARM ABI and the 490 MiB RAM ceiling. Running one service at a time is preferable to installing a general-purpose server stack.

### Home Assistant and MQTT appliance

A small native or Java bridge can expose volume, playback state, buttons and health metrics to Home Assistant through MQTT. The existing keypad and AVRCP devices provide event sources. The first prototype should log events without consuming them, then map only confirmed codes. This path can coexist with the stock application during discovery and does not require replacing the boot image.

### Local voice satellite

The codec provides both capture and playback, so the hardware can serve as a Wyoming voice satellite or a local wake-word and text-to-speech endpoint. The main constraints are the old 32-bit Android userspace and limited memory. Heavy speech recognition and language-model inference should run on another LAN host; the speaker should capture audio, detect a lightweight wake word if feasible, stream audio, and play returned speech. A process budget below about 50 MiB is a sensible initial target until sustained measurements are available.

### Local audio bridge

A dedicated bridge can connect microphone capture and speaker playback to a LAN service using RTP, WebSocket or a small custom protocol. This creates a reusable audio front end for local TTS, intercom, announcements and LLM voice interaction while keeping computation off-device. Echo cancellation and microphone gain behavior require direct audio tests.

### Button and LED integration

The physical keypad exposes volume, play-pause, wake and vendor button codes. A read-only event-capture session can build an exact control map before remapping. Because `/sys/class/leds` is empty, LED work should begin by observing vendor-service IPC, open file descriptors and GPIO or PWM access while the stock app changes LED states. Direct GPIO experiments should wait until the controlling pins and electrical behavior are known.

### Bluetooth-speaker automation

The active A2DP sink profile provides an immediately useful mode. Home Assistant or MQTT automation could control discoverability, connection policy, volume and source switching. Automation must preserve the working Bluetooth configuration and should avoid replacing the framework Bluetooth stack.

### Selective cloud-app debloating

The XiaoBao processes are the dominant RAM consumers, but full removal is not the first step. Safer stages are baseline measurement, dependency mapping, reversible process disablement, reboot and audio-button-Bluetooth regression tests, then removal only after recovery is proven. Router DNS logs can identify obsolete endpoints without exposing credentials. A reversible firewall or DNS test can measure behavior when selected endpoints are unavailable, but that is a later mutation requiring explicit approval.

### Boot-time Wi-Fi resilience

ADB is reachable only while Wi-Fi and adbd start correctly. Before changing Wi-Fi, capture the current configuration and boot scripts, determine how `autoconnect` is interpreted by this build, and prepare an alternate recovery route. No external USB port is available according to the referenced device history, so a wrong Wi-Fi or adbd change could remove the only practical management path.

## 4. Risks, recovery and pre-mutation backup plan

The highest risk is loss of network access. A broken Wi-Fi configuration, adbd service, firewall rule or boot script could make the speaker unreachable. The second risk is coupling inside the vendor application. Removing a cloud-facing APK may also remove audio policy, Bluetooth behavior, buttons, LEDs or watchdog functions. The third risk is storage damage on an aging eMMC device.

Before any write, the following recovery package should be created and verified.

1. Confirm a root method and record whether it restarts adbd or changes boot state.
2. Read every named partition to a LAN host and hash each image. Priority partitions are uboot, trust, misc, resource, kernel, boot, recovery, backup, system, systemflags, userdata and user.
3. Pull all system and vendor APKs, package metadata, init files, fstab files, audio policy, Bluetooth configuration and Wi-Fi configuration. Credential-bearing files must be encrypted at rest and excluded from normal project history.
4. Record partition sizes, mount options, file ownership, SELinux labels and hashes so restoration preserves metadata.
5. Prove a recovery path before debloating. Suitable proof may require opening the enclosure and identifying UART or internal USB test points because the enclosure has no external USB port.
6. Change one component at a time. Keep an immediately executable rollback command and verify Wi-Fi, ADB, audio capture, playback, physical buttons and Bluetooth after every reboot.

## 5. Items not measured

- Root ADB capability, because `adb root` would restart the daemon.
- Complete init service definitions and fstab contents, because the shell account lacked read permission.
- Exact low-memory-killer `adj` and `minfree` arrays.
- Sustained CPU, thermal, power and memory behavior under controlled workloads.
- Speaker power, microphone count, microphone geometry, echo-cancellation quality and codec sample-rate limits.
- LED controller, GPIO assignments and safe electrical states.
- Exact physical button event sequence during human interaction.
- Ownership and domain names of each outbound network connection.
- A credential-safe logcat or packet-capture analysis of failed cloud requests.
- Boot-time Wi-Fi reconnection and the effect of an `autoconnect` setting.
- Recovery access through UART, internal USB pads, mask ROM or recovery mode.
- Full partition images, APK backups and configuration backups. None were created during this read-only pass.

The practical conclusion is that secondary development is feasible. The device exposes unauthenticated Wi-Fi ADB, runs a debuggable userdebug build with permissive SELinux, has confirmed speaker, microphone, button and Bluetooth paths, and retains ample data storage. The tight RAM budget and uncertain recovery path require a staged approach. The safest first deliverable is a low-memory local media or MQTT bridge that coexists with the stock stack, followed by complete backup and recovery proof before any debloating or boot modification.
