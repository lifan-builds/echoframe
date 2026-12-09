# Echo Show "Sponsored" Ads (Vega OS & Fire OS)

Static analysis of Echo Show 5 Gen 3 **Vega OS 1.3** (`com.amazon.hypnos.kepler.os`: `homelauncher.vpkg`, `ambienthomekepler_armv7.vpkg`, `vegaspotlight_armv7.vpkg`, `KeplerSettingsApp.vpkg`, `SlateEcho.vpkg`) and Echo Show Gen 1 **Fire OS 5.5** (`com.amazon.knight.android.os`).

## 1. Two-Stage `Juno` Ad Loop

In `ambienthomekepler_armv7/bundle/index.hermes.bundle` (Hermes v94) and `homelauncher/lib/armv7/libhomelauncher.so`:

1. **Inbound ads share Alexa channels:** `JunoAhsAdCard` (`contentType: "ADS"`, `providerId: "AlexaJunoSafariContentProvider"`) arrives over encrypted AVS (`avs-alexa-*.amazon.com`) into `DataStoreDaemon` (`keyNameSpace: "ADS"`). Creatives load from `m.media-amazon.com` (shared with Amazon Photos + weather). Do not block either.
2. **Outbound beacons are sinkholeable:** `ambientStore.sendUnservedImpression` (`junoAdUnservedImpression`, `displayState=NEAR|FAR`) beacons to `trck.ahs.*.turntable.sonic.advertising.amazon.dev` and `prod.na.jet.amazon` (`*.jet.amazon`). DNS-sinkholing 4 domains to `0.0.0.0` starves Juno while keeping AVS, timers, Spotify, NTP (`ntp-g7g.amazon.com`), and Amazon Photos working:
   `advertising.amazon.dev`, `jet.amazon`, `amazon-adsystem.com`, `unagi-na.amazon.com`

## 2. Broken Workarounds

| Workaround | Firmware Behavior |
| :--- | :--- |
| **Amazon Kids (`CHILD_DIRECTED`)** | `filterKidsContent` keeps only `ClockCardV2`/`AplClockCard`, dropping `PhotoCard-AmazonPhotos` with `ADS`. |
| **24/7 Night Mode** | `screensaver.json` (`ToggleNightMode`) sets `backgroundImage.opacity=0`, hiding photos. |
| **Silk Browser 24/7** | `SlateEcho/manifest.toml` (`com.amazon.cloud9.main`) sets `timeout-secs=600`; voice/timers/OTA return to launcher. |
| **Router HTTP Site Block** | Only RSTs port 80; Juno beacons use HTTPS (`443`), requiring DNS (`0.0.0.0`/`NXDOMAIN`). |
| **Single Photo Routine** | `"Start Photo Frame"` caps at 3h; `"shuffle my photos"` opens interactive browse mode. |

## 3. Mitigation

- **Layer A (DNS Sinkhole):** `KeplerSettingsApp/assets/raw/network-doc.json` (`saveWifiConfiguration` -> `Network:SaveToConnect`) exposes `dns1Entered`/`dns2Entered`. Add only those 4 domains to NextDNS / Pi-hole / AdGuard Home (no generic blocklists), set DNS on router or Echo Wi-Fi (*Settings -> Network -> Forget -> Rejoin -> See Advanced Options -> IP Settings: Static -> DNS 1/2*), then reboot Echo Show to flush `DataStoreDaemon`.
- **Layer B (Routines):** Schedule 5 routines (`07:30`, `10:35`, `13:40`, `16:45`, `19:50`) with `"start photo frame"` in Alexa app or via `python3 -m echoframe.configure_alexa_ad_free --apply-routines`.
- **Verify:** `uvx --from git+https://github.com/lifan-builds/echoframe echoframe ad-check --dns <DNS_IP>`
