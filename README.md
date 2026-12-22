# RM2100 campus-fix 固件

红米 RM AC2100（MediaTek MT7621A，128MB RAM / 16MB flash）专用 OpenWrt 固件，
内置**校园网多设备检测规避**套件，通过 GitHub Actions 云端构建，本机无需 Linux 环境。

**当前固件版本：v2.19.0**（刷入后 `cat /etc/campus-fix-version` 查询；LuCI 页脚也显示 `campus-fix vX.Y.Z`）

**防检测与诊断中心**：LuCI「网络 → 防检测与诊断」统一开关各层多设备反检测规则（TTL/IP-ID/TCP Timestamp 剥离/IPv6 显式阻断/DoH 拦截/上游加密 DNS/明文 HTTP User-Agent 透明改写/流卸载检查），支持一键切换兼容/平衡/严格档位、查看实时规则命中与原始多系统 UA 统计，便于在未知检测机制下逐层排查。详见 [防检测中心说明](docs/campus-antidetect.md)。

**内网文件互传「邻传」**：连在这台路由器上的手机、电脑用浏览器打开 `http://路由器LAN地址:8080/`（默认 [192.168.1.1:8080](http://192.168.1.1:8080/)）就能互相看到，直接发文件和文字，不用装应用、不用登录后台、不经过外网。详见下方「内网文件互传」一节和 [使用、安装与验证说明](docs/lan-transfer.md)。

**WiFi 仅内网**：LuCI「网络 → WiFi 仅内网」一键让某个 WiFi 只能访问内网、不能上外网，网线设备不受影响。详见 [说明](docs/wifi-lanonly.md)。

**WiFi 加密隧道（WireGuard）**：LuCI「网络 → WiFi 加密隧道」按 SSID 一键将手机/平板 Wi-Fi 全部外网流量与 DNS 透明封装进 WireGuard 加密隧道（例如国内轻量云或家里宽带），自带断隧防泄漏 Kill-Switch、密钥生成与 `wg0.conf` 导入；有线网口电脑继续直连校园网不占服务器流量，内网互访与邻传不受影响。详见 [WiFi 加密隧道说明](docs/wifi-wgtunnel.md)。

**远程开机**：路由器没有公网 IP 也能用手机（巴法云 App / 小程序 / 小爱同学）远程唤醒网线连接的电脑。详见下方「远程开机」一节和 [设置说明](docs/remote-wol.md)。

## 功能总览

| 检测手段 | 对策 | 位置 / 操作 |
|---|---|---|
| TTL 检测 | WAN 出方向（排除 lo/br-lan）IPv4 TTL / IPv6 hoplimit 强制 128（LuCI 可一键切 64 或关闭） | `10-campus-antidetect.nft` `campus_ttl_postrouting` |
| TCP 时钟偏移 | 路由器自身原生关闭 `net.ipv4.tcp_timestamps=0`（与 Windows 一致，无 NOP 填充）；转发流 SYN 剥离默认关闭，可在 LuCI 按需作为实验项开启 | `97-campus-wan-hygiene` / `campus_tcpts_strip` |
| IP-ID 熵 / 分片 | WAN 出向且仅对未分片包（`ip frag-off & 0x3fff == 0`）全局递增（可选 RFC 6864 DF=1 原子置零），不破坏分片重组且不被 LAN 回包污染步进 | 同文件 `campus_ipid_postrouting` |
| DSCP/QoS 相关性 | WAN 出方向 DSCP 归一 CS0（ECN 保留） | 同文件 `campus_dscp_postrouting` |
| 流卸载旁路 | 强制关闭软件/硬件 `flow_offloading` 与 `flow_offloading_hw`，并在 LuCI 自检告警 | `87-campus-antidetect` / `ctl` |
| QUIC/HTTP3 逃逸 | 转发层 REJECT `br-lan → WAN` UDP/443，强制浏览器毫秒级回退 TCP TLS | `10-campus-antidetect.nft` `campus_quic_block` |
| DNS 旁路与 DoH | LAN 53 重定向到 dnsmasq；客户端 DoH 拦截默认关闭（兼容代理/VPN，避免重试风暴），可按需在严格档或单项开关启用公共 DoH 域名/443 IP 拦截及禁用金丝雀 | `campus_dns_redirect` / `campus_doh_block` / `90-campus-antidetect.conf` |
| 上游明文 DNS 多系统特征 | 默认直连校园网 DHCP DNS（避免无校内 DNS 解析被判代理）；内置 `https-dns-proxy`（默认单上游阿里 DNS，可选双上游）供 LuCI 按需开启，校内例外域名（`edu.cn` 等）自动直连 WAN DNS | `campus-antidetect/ctl` / `60-campus-antidetect` |
| 明文 HTTP UA 混杂 | 默认关闭（避免透明代理在单设备下暴露路由器 Linux 协议栈）；内置零依赖 Go 透明代理 `campus-uaproxy` 供 LuCI 按需开启，改写外网 80/8080 明文 HTTP `User-Agent` 并剥离 `Sec-CH-UA*`/`X-Requested-With`，非 HTTP 自动透传，尊重「WiFi 仅内网」 | `cmd/campus-uaproxy` / `campus_uaproxy_redirect` |
| DoT 与网络发现泄漏 | DoT(853)、NetBIOS/SMB/SSDP/WS-Disc/mDNS/LLMNR、ICMP 时间戳 13/14 出方向 DROP（严格档含 IGMP/STUN） | `10-campus-antidetect.nft` `campus_leak_block` |
| NTP 指纹 | LAN 123 端口重定向到路由器自身 ntpd | 同上 `campus_ntp_redirect` |
| DHCP 指纹 | WAN 伪装 `DESKTOP-CAMPUS`；LAN vendor-class 统一 | `98-campus-dhcp-fingerprint` |
| WAN MAC | 默认出厂 MAC（不随机化）；LuCI 页面可查/改/克隆/轮换/复原（存 uci） | `95-campus-mac-luci` |
| IPv6 泄漏 | 关闭 LAN RA/DHCPv6 并在转发链显式 DROP `br-lan → WAN` IPv6 流量 | `campus_ipv6_block` / `ctl` |
| MSS 指纹混合 | WAN 出向 SYN 的 TCP MSS 统一 clamp 到路径 MTU | `campus_mss_clamp` |
| 聚合 SYN 速率 / 流数上限 | LAN 聚合新建连接速率上限 40/s（burst 100，可调）；严格档支持每主机并发连接数上限（300，内核不支持时自动降级） | `campus_synrate` / `campus_flowcap` |
| 随机 MAC 追踪 | AC 有 randomMacTrace/macChange 字段+macAuth 长效 cookie，专项追踪本地管理地址（LAA）与 MAC 变更史。v2.10 起 rotate 生成真实厂商 OUI 全球单播 MAC（Intel/Realtek/Dell/VMware 池），LuCI 页面红字警告「被封后勿换 MAC 重试」 | `95-campus-mac-luci` |
| 校园网等待期 | 服务器限制重试时暂停自动和手动请求，保存截止时间 | `campus-portal/worker.uc` |
| DNS 并发查询 | dnsmasq 并发查询上限 500，负缓存 10 秒 | `98-campus-dhcp-fingerprint` |
| 栈配置 | 路由器自身 `tcp_timestamps=0`（对齐 Windows，无 NOP 填充）、`window_scaling=1`、`rp_filter=2` | `97-campus-wan-hygiene` |
| IP-MAC 绑定 / 客户端数 | NAT 天然只暴露路由器单 MAC + 单认证会话 | 无需配置 |
| HTTPS UA / TLS 指纹 | 路由器层已覆盖明文 HTTP UA；对手机等移动设备，可直接用内置「WiFi 加密隧道（WireGuard）」按 SSID 透明封装全部外网与 DNS，从物理上隐藏设备指纹，有线电脑仍直连校园网 | LuCI「WiFi 加密隧道」 / `docs/wifi-wgtunnel.md` |
| Portal 认证 | 从 3.3.3.3 检测会话，支持自动登录、手动下线及按星期和时间段重连 | LuCI「校园网认证」页面 |

### 防检测参考与后续改进

新增参考：[dc17c1a/campus-device-bypass](https://github.com/dc17c1a/campus-device-bypass)。该项目以 `wxdet-gate` 首包判流，配合下游代理、加密隧道和 UA3F，补充私有协议与应用层特征的处理思路。

当前固件已内置按 SSID 分流的 WireGuard 加密隧道（见 [WiFi 加密隧道说明](docs/wifi-wgtunnel.md)），尚未集成 `wxdet-gate` 或 UA3F。历史方案评估见 [v2.12.0 参考对照](docs/anti-detection-reference.md)，防检测诊断功能以 [诊断中心说明](docs/campus-antidetect.md) 为准。

### 可选开关（默认关，按需开）

在 LuCI「网络 → 防检测与诊断」中调整单项开关并保存。IGMP 阻断会影响校园 IPTV，每主机并发连接上限可能影响多连接下载。两项在平衡档默认关闭。

### LuCI 页面「校园网 MAC」（网络菜单）

- **查看**：显示 WAN 口实际生效的 MAC（实时读网卡，页面为简体中文）
- **手动设置**：填任意合法 MAC。典型用法是**克隆你电脑网卡的 MAC**——
  校园网把认证绑到电脑 MAC 时，克隆后路由器无缝顶替，无需重新注册
- **Rotate**：一键生成新随机 MAC（本地管理位自动处理），生成后填入框内，点 **Save & Apply** 持久化
- **Reset / 留空保存**：恢复出厂 WAN MAC
- 改完 `ifup wan` 或重启生效；**除克隆场景外，改 MAC 后要在校园网认证页
  重新登录**（认证会话绑定 MAC）
- 自定义 MAC 直接存 uci（`network.wan.macaddr`），重启不丢；**默认即出厂 MAC**（v2.6 起不再首刷随机）

### LuCI 主题与语言

- **主题**：Argon（v2.4.7，第三方 [jerrykuku/luci-theme-argon](https://github.com/jerrykuku/luci-theme-argon)，
  构建时从 GitHub Releases 拉取 `_all` 包——官方 24.10 feed 没有收录此主题）
- **语言**：默认简体中文（`luci.main.lang='zh_cn'`，浏览器语言优先级失效；
  想跟随浏览器就改回 `auto`）
- `include_luci=false` 构建时不含主题与语言包（纯 CLI）

### 校园网认证（LuCI「网络 → 校园网认证」）

从 v2.16.2 起，手动和自动登录均请求电脑端门户。如原会话仍显示手机，升级后需下线再登录，期间会短暂断网。

点 **仅检测** 确认当前连接，填写学号和密码后点 **保存并登录**。启用自动认证后默认每 90 秒检测一次。可设置运行星期和跨午夜时段。手动下线成功或密码被拒时暂停自动重试，重新保存或登录后恢复。

默认在次日为普通周一至周五时，于 23:30 暂停自动认证，次日 06:30 恢复检测。周五、周六和放假前一晚照常运行。可在 LuCI 调整恢复时间、补充校历假期，详见[夜间断网规则](docs/campus-portal.md#夜间断网规则)。

每次从 [http://3.3.3.3/](http://3.3.3.3/) 进入，根据学校的跳转区分登录页和已有会话。已在线时不重复提交凭据。登录地址限定为校内 `10.1.110.2`。学校的认证协议使用明文 HTTP，请仅在可信校园网中使用。密码保存在路由器的 `/etc/config/campusauth`，权限 0600。

新固件已内置该模块。已有设备可使用独立安装包替换旧认证程序，见[安装与排查说明](docs/campus-portal.md)。

### 内网文件互传「邻传」（LuCI「服务 → 内网文件互传」）

- **打开即用**：同一路由器下的设备用浏览器打开 `http://路由器LAN地址:8080/`，自动出现在彼此的「附近的设备」里（随机名字，可改名）。电脑上点「邀请设备」显示二维码，手机扫码即可打开
- **发文件 / 发文字**：点设备卡片上的按钮或把文件拖上去；对方确认后开始传输，双方都能看到进度、速度、剩余时间，随时可取消。收到的多个文件可「全部保存」或「打包 ZIP」
- **LocalSend 文件互传**。用路由器 IPv4 地址打开邻传，可向默认 HTTPS 端口的 LocalSend v2 设备发送文件。要从客户端接收，先点网页上的「接收 LocalSend」，再在客户端选择「邻传 OpenWrt」。
- **大文件传输**。新版网页默认对含 8 MiB 及以上文件的批次优先采用流式中转，网页到路由器为明文 HTTP。关闭该选项或发小文件时优先用 WebRTC 在设备之间直传（加密，不占路由器 CPU）；路由器 LAN 口上的内网 STUN 应答器帮浏览器拿到真实内网地址，解决部分安卓 / Windows 解析不了 `.local` 地址导致连不上的问题。浏览器不支持 WebRTC 或 9 秒内连不通（如 AP 隔离）时优先通过路由器逐文件流式转发；旧网页仍可使用原分块中转
- **内网服务**：独立的常驻 HTTP 服务只绑定 LAN 口 IPv4，缺少 socket 模块时回退到 uhttpd；会话与信令只放内存盘，中转块留在进程内存中，重启需重新发送；不改 LuCI 的 uhttpd 和网络规则
- **文件大小**：v2.11.1 不设固定接收上限，实际容量取决于浏览器和设备剩余空间；ZIP 打包使用 ZIP32，约 4 GiB 以上请逐个保存。不支持断点续传。微信 / QQ 内打开时会提示改用系统浏览器
- LuCI 页面可开关功能、改端口；命令行：`uci set lan-transfer.main.enabled='0'; uci commit lan-transfer`

### 内网测速（LuCI「服务 → 内网测速」）

打开 `http://路由器LAN地址:8080/speed.html`，直接测**当前手机或电脑 ↔ 路由器**的下载、上传速度和 HTTP 往返延迟，不需要另一台设备，也不访问外网测速服务器。可选每个方向 3 / 5 / 10 / 15 秒，支持停止；同时显示 Mbps、MB/s 和实际数据量。测速使用常驻服务、复用连接及 4 MiB 流水线，减少 CGI 启动开销；路由器仅使用 64 KiB 流式缓冲，不写闪存、不保存文件。原入口自动跳转到仅监听 LAN 的测速端口，与邻传共用开关，邻传页面右上角也可进入。

结果包含路由器 HTTP 服务和 CPU 的处理开销，反映当前设备到路由器的实际传输能力；不能当作端口标称速率或宽带速度。测速时请保持页面在前台，并暂停其他传输。

### 远程开机（LuCI「服务 → 远程开机」）

路由器没有公网 IP 也能远程开电脑：路由器主动连到巴法云（bemfa.com，国内免费物联网平台）并订阅主题。手机在巴法云 App、微信小程序或米家（小爱同学：「打开电脑」）里向主题发 `on`，路由器收到后用 `etherwake` 向 LAN 广播网络唤醒魔术包。

- **只有出站连接**：一条到 `bemfa.com:8344` 的 TCP 长连接，30 秒心跳，断网时指数退避（最长 2 分钟），不开端口、不改防火墙
- **防误开机**：只认 `on`；订阅不拉历史消息，断线重连不会补触发；同一台电脑 5 秒内的重复指令只执行一次
- 最多 8 台电脑（每台一个主题，以 `001` 结尾可接入米家）；每行有「立即唤醒」按钮，可以不经云端先在本地测试
- **米家接入**：米家 App 绑定「巴法」后电脑显示为插座，可点开关或对小爱同学说「打开电脑」。路由器每 30 秒用 ARP 探测电脑是否开机（不受 Windows 防火墙影响），把真实状态写回巴法云，米家里的开关状态跟着电脑走；「关闭」指令不会关机
- 电脑需**网线连接**路由器，并在 BIOS 和网卡里开启网络唤醒、关闭 Windows 快速启动
- 默认关闭；私钥存 `/etc/config/remote-wol`（0600），状态在 `/tmp/remote-wol/status.json`

- **开机入口**：LuCI 页面顶部的「开机」卡片（局域网直接发魔术包）；固件自带手机网页 `http://路由器LAN地址/remote-wol/`；iPhone App「远程开机」（`ios/`，Actions 输出未签名 IPA，自签安装，支持 Siri「用远程开机打开电脑」）
- **米家里看不到设备**：LuCI、网页和 App 都有「检查巴法云」，逐条指出主题命名、未建主题、建错云、昵称、路由器未订阅等原因

设置步骤、小爱同学接入、iOS App 安装和排查见 [远程开机说明](docs/remote-wol.md)。

### WiFi 仅内网（LuCI「网络 → WiFi 仅内网」）

每个 WiFi 一个「禁止上网 / 恢复上网」按钮，点击立即生效：连这个 WiFi 的设备仍能访问路由器、网线设备和同网段其他设备（邻传、共享、投屏），但不能上外网；网线设备和其他 WiFi 不受影响。

- **原理**：WiFi 与网线同在 br-lan，路由层分不出来源；网桥层（`bridge` prerouting）给选中 WiFi 网口的流量打 `0x40000000` 标记，`inet fw4` 转发链（优先级 -20）拒绝带标记且出口不是 br-lan 的包。新增 `kmod-nft-bridge`（约 7KB）
- **可靠性**：写入前 `nft -c` 校验，失败不启用、不拖垮防火墙；WiFi 重启后 hotplug 等 SSID 就绪再重建规则，未就绪时不解除限制；按 WiFi 名称生效，双频同名一起限制
- 命令行：`/usr/libexec/wifi-lanonly/ctl set <SSID> 1|0`、`ctl status`

详见 [WiFi 仅内网说明](docs/wifi-lanonly.md)。

### WiFi 加密隧道（LuCI「网络 → WiFi 加密隧道」）

当单台有线电脑可稳定在线、但手机连 Wi-Fi 容易触发校园网「代理行为」封禁时，可将手机所连 Wi-Fi SSID 的全部外网流量与 DNS 透明走 WireGuard 加密隧道（对接国内轻量云 VPS 或家里公网宽带）：

- **按 SSID 透明分流**：手机无需装任何代理软件，网桥层打 `0x10000000` 标记走独立策略路由表 `210` 进入 `wgtunnel`；有线电脑和未选中的 Wi-Fi 继续直连校园网，不消耗服务器流量
- **零泄漏 DNS + Kill-Switch**：选中 Wi-Fi 的 53 端口 DNS 在 `dstnat + 2` 直接 DNAT 到隧道内 DNS（默认 `223.5.5.5`），不经过校园网 DNS；断隧防泄漏默认开启，隧道未通时阻止回退裸连校园网，同时保留 `192.168.1.1`、邻传与局域网互访
- **开箱即用**：内置 `kmod-wireguard`、`wireguard-tools`、`ip-tiny`，支持一键生成密钥对、粘贴导入 `wg0.conf`、在线探测隧道 RTT 与自动填入本机公钥的国内 VPS 3 分钟部署模板
- 命令行：`/usr/libexec/wifi-wgtunnel/ctl status`、`ctl genkey`、`ctl configure ...`、`ctl set <SSID> 1|0`、`ctl test`

详见 [WiFi 加密隧道说明](docs/wifi-wgtunnel.md)。

### 刻意不做的（及理由）

- **客户端 DoH 拦截范围**由内置域名和 IPv4 地址名单决定，未列出的服务仍可能可用。共享地址也可能影响正常 HTTPS 访问。QUIC 开关单独管理 UDP/443。
- **IP-ID 保留当前递增策略**：v2.10 起已不再用 flow-hash；固定值对原子包未必异常，
  不能直接推广到可分片包。参考方案的置零条件与本项目的分片改写边界见 [对照说明](docs/anti-detection-reference.md)
- **不做 LAN 侧 MAC 随机化**：NAT 已隐藏 LAN MAC，多此一举

## 使用方法

1. **构建**：本仓库已配好 Actions。进 **Actions → Build RM AC2100 OpenWrt
   firmware → Run workflow**，默认参数（24.10.2 + LuCI + Argon 主题 + 简体中文 + v2.19.0）直接 Run，
   约 3-5 分钟出包。可调输入：
   - `openwrt_version`：OpenWrt 底包版本
   - `include_luci`：是否带 LuCI（false = 纯 CLI，省内存）
   - `fw_version`：版本戳（写进固件 + artifact 名
     `rm2100-firmware-v<版本>-openwrt-<OpenWrt 版本>`）
2. **下载校验**：从 run 页面下载 artifact，解压得到三个 .bin + `sha256sums`。
   本地 `sha256sum -c sha256sums` 全 OK 再刷。
   > RM AC2100 是 NAND 闪存，OpenWrt 官方**不产出 factory.bin**，
   > breed 刷机用 kernel1.bin + rootfs0.bin 两个文件分别刷。

3. **首次刷机**（stock MiWiFi 固件，经 breed）：
   1. 断电 → 针按住 reset → 插电约 5 秒松开 → 电脑接 LAN 口开
      `192.168.1.1` 进 breed（RM AC2100 出厂即带 breed，无需先刷）
   2. breed 里**先备份编程器固件**（含所有分区），存好
   3. 固件更新，分两步：
      - `*-squashfs-kernel1.bin` → 闪存布局选 **Kernel**
      - `*-squashfs-rootfs0.bin` → 闪存布局选 **RootFS**
      - 都刷完后断电重启
   4. 约 2 分钟后 LAN 口访问 `192.168.1.1` 进 LuCI

4. **升级**（已在 OpenWrt 上）：LuCI → System → Backup/Flash Firmware 上传
   `*-squashfs-sysupgrade.bin`。**任何 campus-fix 版本间升级都不要保留配置**
   （uci-defaults 的 DHCP/IPv6/MAC 逻辑需要重新应用）。

5. **上网**：LuCI → Network → Interfaces → wan。DHCP 认证门户保持 dhcp；
   宿舍 PPPoE 拨号就切 pppoe。网线插面板丝印 WAN 口
   （OpenWrt 24.10 DSA 映射：WAN 口设备名 `wan`，LAN1-3 为 `lan1`-`lan3`；基接口同为 `eth0`，`ip link` 可见 `eth0` 上的 VLAN 子接口）。

## 首次进系统检查清单

```
cat /etc/campus-fix-version        # 默认应显示 2.19.0
/usr/libexec/campus-antidetect/ctl status          # 当前配置、运行状态和告警
/usr/libexec/wifi-wgtunnel/ctl status              # WiFi 加密隧道运行状态与计数
nft list chain inet fw4 campus_ttl_postrouting     # counter 在涨 = TTL 归一生效
nft list chain inet fw4 campus_quic_block          # reject 计数记录 UDP/443 请求
nft list chain inet fw4 campus_leak_block          # 发现协议封锁生效
logread -e campus-fw4guard                         # 应有 dry-run OK（无输出=无 drop-in 或未跑）
nft list chain inet fw4 campus_mss_clamp           # counter 在涨 = MSS 归一生效
nft list chain inet fw4 campus_synrate             # counter 在涨 = 聚合 SYN 限速在丢突发
ubus call campus.portal status                     # 最近一次校园网认证状态
uci -q get network.wan.macaddr     # 自定义 WAN MAC（若通过 LuCI 设置过；出厂 MAC 时为空）
```

## 调整与维护

- 在 LuCI「网络 → 防检测与诊断」调整 TTL、DNS 和协议限制。控制器会重新生成 `10-campus-antidetect.nft` 和 `90-campus-antidetect.conf`，直接编辑这两个文件的改动会被覆盖。
- VPN 需要指定 DNS 时，检查「强制 LAN DNS 重定向」和「拦截客户端 DoH」的设置。校内域名解析异常时，核对 WAN DNS 和「校园网直连例外域名」。
- 校园网 SMB 共享受「发现协议与 DoT 853 封锁」影响。此开关也管理其他协议，调整前请评估影响范围。
- 健康检查每轮间隔 15 秒。代理退出后可能有短暂中断，恢复情况和排查步骤见[诊断中心说明](docs/campus-antidetect.md)。

## 副作用（均为预期行为）

- LAN 设备 outbound traceroute 第 2 跳以后不可见（TTL 归一化）
- 依赖 QUIC 的应用（YouTube 部分流量、WhatsApp 通话）自动回退 TCP
- 硬编码公共 DNS 的设备被静默重定向到路由器
- LAN 设备 NTP 由路由器代答，时间来源统一
- 校园网内的 SMB/发现类广播出不去（如需访问校园共享见上节）

## 故障排查

| 症状 | 处理 |
|---|---|
| TTL 改过仍被踢 | 不能仅凭被踢就断定是 JA3/JA4。先确认规则生效、卸载状态与封禁日志，再排查 TCP/TLS 指纹、私有协议、UDP 会话及行为统计；浏览器扩展改 UA 不会统一 TLS ClientHello，也不覆盖其他 App。见 [防检测参考对照](docs/anti-detection-reference.md) |
| 日志刷 "Maximum number of concurrent DNS queries reached" | 上游 DNS 瘫痪时 LAN 客户端重试堆积。v2.7.2 已调 dnsforwardmax=500 + 负缓存 10s 缓解；若仍频繁出现，检查上游 DNS 是否长期不可用（换 223.5.5.5 等公共 DNS 做转发）
| 校园网认证未启动或检测失败 | 查看 `ubus call campus.portal status`，确认服务运行、WAN 接入校园网，点击「仅检测」。详见[认证状态说明](docs/campus-portal.md)。 |
| 服务器限制重试 | 等待页面显示的截止时间，期间手动和自动认证均暂停。 |
| 刷后 LAN 不通 / 拿不到 IP | `logread -e campus-fw4guard` —— v2.7.1 起规则集加载失败会自动隔离 `/etc/nftables.d/` 下全部 drop-in 并按原厂防火墙起网（日志可见），LAN 永不再因规则挂掉 |
| 改 MAC 后无法上网 | 认证会话绑旧 MAC——认证页重新登录 |
| 「校园网 MAC」页点「生成」报 MAC 生成失败（Network 面板看 rpcd 应答正常） | v2.8.1 已修：前端 rpc.declare 的 `expect:{'mac':''}` 把应答解包成裸字符串，`ret.mac` 为 undefined 走了失败分支（livemac 同因致「实际 MAC」恒显未知）。改 `expect:{}` 取完整对象 |
| 某应用异常 | 先查 `nft list chain inet fw4 campus_leak_block` 的 drop 计数是否在涨，确认是否被卫生规则误伤 |
| 内存告急 | 128MB 上限：别装 docker/大插件；或构建时 `include_luci=false` |
| 刷砖 | breed 不死引导兜底：重进 breed 重刷即可，之前备份的编程器固件也能救回 |

## 固件文件清单

```
files/
├── etc/nftables.d/10-campus-antidetect.nft  # 首次启动使用的防火墙规则
├── etc/dnsmasq.d/90-campus-antidetect.conf  # 初始 DNS 配置
├── etc/config/campus-antidetect     # 诊断中心配置
├── etc/init.d/campus-antidetect     # 代理健康检查
├── etc/init.d/campus-uaproxy        # 明文 HTTP 代理
├── etc/hotplug.d/iface/60-campus-antidetect  # WAN DNS 变化时刷新
├── usr/libexec/campus-antidetect/ctl  # 配置、回退和诊断
├── www/luci-static/resources/view/campus-antidetect-v4.js  # LuCI 诊断页
├── etc/init.d/campus-portal         # 校园网认证服务
├── etc/config/campusauth            # 本机凭据与运行计划
├── usr/share/campus-portal/         # 门户协议、HTTP 会话与调度
├── usr/share/rpcd/ucode/campus-portal  # 设置与异步操作
├── www/luci-static/resources/view/campus-portal-v3.js  # 校园网认证页
├── etc/init.d/lan-transfer          # 邻传：常驻 HTTP（仅 LAN IPv4）+ 测速 + 内网 STUN；缺少 socket 时回退 CGI
├── etc/config/lan-transfer          # 邻传开关与端口
├── usr/share/lan-transfer/          # 页面（www/）、共享 API（api.uc）、HTTP（transfer.uc）、STUN（stun.uc）
├── usr/share/luci/menu.d/ usr/share/rpcd/acl.d/ www/luci-static/resources/view/  # 邻传 LuCI 设置页
├── etc/init.d/remote-wol            # 远程开机：校验配置后常驻巴法云长连接（procd）
├── etc/config/remote-wol            # 远程开机：巴法云私钥与电脑列表（默认关闭）
├── usr/share/remote-wol/            # 巴法云客户端（bemfa.uc）、魔术包发送脚本（wake）
├── www/remote-wol/                  # 远程开机手机网页（巴法云接口与诊断 bemfa.js 与 LuCI 共用）
├── usr/libexec/wifi-lanonly/ctl     # WiFi 仅内网：按 SSID 开关、生成网桥标记规则、JSON 状态
├── etc/nftables.d/40-wifi-lanonly.nft  # WiFi 仅内网：转发链拒绝带标记的外网流量
├── etc/hotplug.d/net/60-wifi-lanonly   # WiFi 网口重建后重新生成规则
├── etc/config/wifi-wgtunnel         # WiFi 加密隧道：WireGuard 密钥、端点与策略路由配置（0600）
├── usr/libexec/wifi-wgtunnel/ctl    # WiFi 加密隧道：密钥生成、netifd/fw4/nftables 联动与探测
├── etc/nftables.d/45-wifi-wgtunnel.nft  # WiFi 加密隧道：DNS DNAT 与 Kill-Switch 防泄漏链
├── etc/hotplug.d/net/65-wifi-wgtunnel   # WiFi 网口就绪后同步网桥标记
├── etc/hotplug.d/iface/65-wifi-wgtunnel # WAN 恢复后刷新域名型 WireGuard 端点
├── www/luci-static/resources/view/wifi-wgtunnel-v1.js  # LuCI WiFi 加密隧道管理页
└── etc/uci-defaults/
    ├── 86-wifi-wgtunnel             # WiFi 加密隧道首刷：0600 权限、fw4 include、升级保留
    ├── 87-campus-antidetect         # 初始化规则和服务
    ├── 88-wifi-lanonly              # WiFi 仅内网首刷：fw4 include、升级保留
    ├── 89-campus-fw4guard           # fw4 规则集自检：加载失败自动隔离 drop-in（保 LAN 永不死）
    ├── 90-remote-wol                # 远程开机首刷：配置权限并注册服务
    ├── 92-lan-transfer              # 邻传首刷：注册并当场启动服务
    ├── 93-campus-portal             # 设置认证配置权限并启用服务
    ├── 94-campus-luci-i18n          # LuCI 默认简体中文
    ├── 95-campus-mac-luci           # LuCI「Campus MAC」页面（v2.10 起生成全球单播 OUI MAC）
    ├── 96-campus-ntp-server         # 路由器自身 ntpd 开 LAN 监听
    ├── 97-campus-wan-hygiene        # TCP 栈参数（WAN MAC 走 uci，无需重放）
    ├── 98-campus-dhcp-fingerprint   # DHCP 指纹伪装
    └── 99-campus-fix-banner         # 版本戳 + IPv6 RA 关闭 + 登录横幅
```

代码仓库：[jamesu4bweems6/rm2100-firmware](https://github.com/jamesu4bweems6/rm2100-firmware)；固件下载：[Releases](https://github.com/jamesu4bweems6/rm2100-firmware/releases)。

## 版本历史

| 版本 | 内容 |
|---|---|
| v1.0.0 | TTL/hoplimit 归一化（fw4 drop-in） |
| v2.0.0 | + IP-ID flow-hash、DSCP 归一、QUIC 封锁、DNS 重定向、DHCP 指纹、LAN IPv6 关闭；版本戳进固件 |
| v2.1.0 | + DoT/发现协议/ICMP-ts 封锁、NTP 重定向、WAN MAC 随机化、栈参数；IGMP/流数上限可选开关 |
| v2.2.0 | + LuCI「Campus MAC」页面（查/设/克隆/轮换/复原），MAC 三模式持久化 |
| v2.3.0 | 修复：IP-ID 规则 `hash`→`jhash`（v2.0 起语法错误导致 fw4 整表加载失败、首刷断网）；MAC 随机化 `od`→`hexdump`（busybox 无 od，原 fallback 会让所有设备同 MAC）；Campus MAC 页面重写为 ucode 实现（24.10 luci-base 无 Lua 运行时，原 Lua CBI 页面静默失效）；NTP interface list→option；CI 增加 nft 语法校验步骤 |
| v2.3.1 | TTL/hoplimit 默认基准 64 → 128（Windows 指纹；校园认证通常面向 PC，128 亦是更保守的默认） |
| v2.4.0 | + LuCI Argon 主题（第三方包，构建时自动拉取）+ 界面默认简体中文 |
| v2.4.1 | 「校园网 MAC」页面全部界面文本改为简体中文（菜单/表单/按钮/通知） |
| v2.5.0 | + 校园网 Portal 自动认证：quickauth 协议自动登录/掉线重连守护进程 + LuCI「校园网认证」页面（凭据/间隔/Portal 地址可配，手动登录/下线） |
| v2.6.0 | WAN MAC 默认改回出厂（取消首刷随机化）；修复「校园网 MAC」页面显示「未知」——rpcd 只在启动时扫描 ucode 插件，首刷脚本落盘后未重启 rpcd 导致 ubus 调用失败；livemac 增加 uci 回退与 l3_device 解析 |
| v2.6.1 | 修复两个 rpcd ucode 插件加载失败（这才是「未知/Object not found」的真正根因）：95 的 `import { pclose }`——fs 模块并无此导出（close 是 popen 句柄方法）；93 的 `new RegExp(...)`——ucode 语言没有 `new` 关键字，动态正则须用 `regexp()` 内置函数。两处均对齐官方 LuCI rpcd 插件写法 |
| v2.6.2 | 真正根因修复：rpcd ucode 插件的返回值结构错误。rpcd 要求 `return { <对象名>: { <方法名>: { call: fn } } }`（顶层 key 即 ubus 对象名，官方 luci 插件即 `return { luci: methods }`），而 93/95 写成了 `return { status: {call:fn}, ... }`——rpcd 把方法名当对象名校验，报 "Invalid method definition: expected dictionary, got function" 后跳过注册，ubus 上永远没有 campusauth/campusmac 对象，于是 LuCI 报 Object not found / MAC 显示未知（v2.6.1 修的两处确实是 bug 但不是这个症状的根因）。附带修复：rotate 中 hex2dec→hexdec（libucode 内建名）；rpcd restart 改为仅在 rpcd 已运行时执行（首刷时 rpcd 尚未启动，S12 自然加载插件） |
| v2.6.3 | 修两个状态显示问题。①「校园网认证」状态恒为 unknown：服务从未被 enable/启动（uci-defaults 只写 init 脚本不 enable），且 procd 触发器只在服务首次 start 后才注册——首刷后用户勾选「启用自动认证」保存也不会拉起 daemon。修复：首刷 enable+start 一次（注册 procd 条目与 reload 触发器）+ 写 ucitrack campusauth.json（LuCI 保存即 reload）+ daemon 每轮重读 uci（enabled/凭据/间隔，reload 链全失效也能自愈）+ status() 增加运行中检测（procd pidfile + kill -0，注意 sh 脚本 comm 是 sh 故不能用 pgrep -x）②「校园网 MAC」WAN 口实际 MAC 恒为未知：rpc.js 的 expect 类型校验陷阱——`expect { 'mac': null }` 会在返回值类型（String）与默认值类型（Null）不一致时把真实 MAC 覆盖成 null！改为 `expect { 'mac': '' }`。附：daemon enabled=0/无凭据时写入明确状态文案而非静默 |
| v2.6.4 | 修复「已在线免认证被误报 probe-failed」：MAC 无感知认证场景（上次认证过+同 MAC），AC 不再劫持 10.0.0.1，daemon 探测拿不到 portal.do 跳转，而 AUTH_OK 是内存态（重启归零）→ 旧逻辑直接报 probe-failed。修复：无劫持跳转时先 ping 公网 DNS（223.5.5.5/119.29.29.29，IP 直连不受 DNS 劫持影响）——通则判定 online(mac-auth/免认证)；不通再按「网关是否应答过 HTTP」细分 offline/probe-failed 文案。真正掉线时 AC 会恢复劫持，主认证路径不受影响 |
| v2.6.5 | 清理 v2.6.0 MAC 三模式残留死代码：97-campus-wan-hygiene 的 /etc/campus-fix-macmode + /etc/campus-fix-wanmac 开机重放逻辑自 v2.6.0 起无任何代码写入这两个文件，分支永不可达——custom MAC 实际经 LuCI 直存 uci（network.wan.macaddr），netifd 每次 ifup 自动重放。删除不可达分支并同步更正 95 注释与 README（首检清单改 `uci -q get network.wan.macaddr`）。无行为变化，纯清理 |
| v2.6.6 | 「校园网认证」页学号输入框增加掩码显示（∗ 显隐切换按钮），与密码框交互一致。仅 UI 层，uci 明文存储与 daemon/rpcd 读取路径不变 |
| v2.6.7 | 在线检测从 ICMP 换为 HTTP generate_204 双探测点（connect.rom.miui.com / 204.ustclug.org）：该校工作日 23:30 强制断网时 HTTP+DNS 全断、仅 ICMP 放行（ping 223.5.5.5 通但 ping qq.com 不通），纯 ping 检测会把停机误判为在线。新方案：真在线=204 空正文；未认证=劫持页含 portal.do；停机=DNS/连接失败。ICMP 降级为纯诊断信号（区分「停机断网」与「完全断网」文案）；check_online 每轮执行（原来 AUTH_OK=1 时跳过），停机即时感知、AUTH_OK 归零、恢复后 AC 重新劫持即自动重认证；新增 portal-transition 状态（探测到劫持页但 10.0.0.1 未恢复劫持跳转的 AC 过渡态）；停机期间启动路由器不再误报 probe-failed/offline |
| v2.6.8 | 自动认证调度：新增运行时间区间（active_start/active_end，HH:MM，支持跨午夜如 22:00-06:00，留空=全天）与运行星期开关（day_1~day_6/day_0 复选框，默认每天）。两层闸门独立组合：时段外/未勾选当天暂停一切探测与登录（状态显示 paused 及原因）；配置畸形 fail-open（视为全天/每天，手误不至于让认证哑火）；跨午夜窗口 00:00 后按新一天判断。LuCI 无 'time' datatype（未注册类型会让 Validator 抛错毁表单），HH:MM 校验用自定义 validate；shell test 无 >= 操作符用 NOT(小于) 组合（20+11 单测用例全过） |
| v2.6.9 | LuCI 界面显示固件版本号：99-campus-fix-banner 首刷时向主题 footer 模板（argon 的 footer/footer_login、bootstrap 的 footer）注入「campus-fix vX.Y.Z」，登录页与所有管理页页脚可见，不再需要 ssh 查 `/etc/campus-fix-version`。注入带 grep 幂等保护（重复运行不叠加）；sed BRE 陷阱记录：`\(...\)` 是分组、裸 `)` 是字面括号，bootstrap 的 `(distrevision }})</a>` 匹配不能给右括号加转义 |
| v2.6.10 | 修复「校园网认证」页保存报错：运行开始/结束时间填任何合法 HH:MM（如 07:00）都被拒——自定义 validate 签名写错。LuCI 框架经 `getValidator()` 做 `L.bind(this.validate, this, section_id)`，`validation.js` 再以 `vfunc(value)` 调用，实际展开为 `f(section_id, value)`——单参数 `f(value)` 接到的是 section id（'login'）而非输入值，正则永远不匹配。改为官方签名 `f(section_id, value)`（对齐 firewall/ipsets 等官方视图写法）。13 个边界用例（合法 HH:MM×4、空/null、`7:00`/`24:00`/`07:0`/`07:60`/`07:00:00` 等非法值×7）模拟完整绑定链全部通过 |
| v2.7.0 | 反检测升级（响应「发现您当前网络环境存在代理行为,禁用认证30分钟」触发）：①新增 `25-campus-connlimit.nft`——WAN 出向 SYN 的 TCP MSS 统一 clamp 到路径 MTU（消除 Windows 1460 / iOS 1440 / Android 1400-1460 的多设备混合指纹）、每 LAN 主机 SYN 速率限制（meter limit 40/s 突发 100，消除 N 设备聚合突发）、持续新建连接速率上限 600/分钟（meter 形态；ct-count-in-set 在部分环境不可用，meter 为等价可移植写法），替代旧可选块，默认启用②守护进程行为人性化：探测间隔 ±20% 随机抖动（消除固定 90s 秒表签名；busybox 无 $RANDOM，用 PID×7+秒数×13 混合散布）；非校园网环境（网关静默 3 轮起）指数退避至 10 倍间隔并完全停止外部 generate_204 探测——路由器挂在移动 WiFi 等外部网络时不再周期性戳探测点（正是被判定「代理行为」的流量形态）；检测到校园网关应答立即复位③uclient-fetch 请求头补齐 Accept/Accept-Language（对齐 HAR 实测浏览器头集，消除「Chrome UA + 极简头」的脚本签名），daemon 与 rpcd ucode 插件三处 fetch 全部生效 |
| v2.7.1 | 事故修复：v2.7.0 新增的 `25-campus-connlimit.nft`（MSS clamp/SYN 速率/新流速率三链）导致部分设备首刷后 LAN 完全不通（DHCP 无应答、169.254、ping 不通，breed 重刷无效）——fw4 对 nftables.d drop-in 的 include 是原子加载，规则集在目标内核上失败会让整个 fw4 表起不来，且故障模式超出预期波及了网络面。处置：①整文件回滚（恢复 v2.6.10 已验证规则集）②新增 `89-campus-fw4guard`：S18（先于 fw4 的 S19）启动前用 `fw4 print \| nft -c` 干跑校验完整规则集，失败则把 `/etc/nftables.d/*.nft` 全部隔离到 `/etc/nftables.d.disabled/` 再让 fw4 按原厂配置起网——今后任何规则问题最多损失反检测特性，LAN 永不死；daemon 侧 v2.7.0 的抖动/退避/请求头改动保留（不碰网络面） |
| v2.7.2 | 三项修复：①页脚 campus-fix 版本号着色（#5e72e4 蓝色加粗 span，与主题链接灰区分；sed 分隔符因颜色值含 # 改用 \|）②自动认证误判修复——18:19 日志复盘：dnsmasq 报 concurrent DNS queries 满（max:150）时 uclient-fetch 域名解析排队超时 → check_online 误报「HTTP dead, ICMP alive（停机）」，且周五非停机时段文案误导；修复：dnsmasq dnsforwardmax 500 + negcachettl 10s（上游 DNS 瘫痪时重试退避）；daemon 状态/日志区分停机（23:00-06:59 粗判）与非停机时段（明确提示疑似上游 DNS 故障且持续探测）；新增 tcp_ok()（nc -z / uclient-fetch 退出码映射）作无 DNS 的 TCP 直连探测；关键漏洞：10.0.0.1 有应答即复位 OFFCAMPUS_STRIKES——移动 WiFi 上级路由常占用 10.0.0.1 管理地址，导致退避永不生效、daemon 永远全速探测外网；现在仅「劫持跳转」或「公网 TCP 真实可达」才复位退避 ③页脚注入幂等测试改用临时目录端到端验证（注入产物/二次运行不叠加均过） |
| v2.7.3 | 致命 bug 修复：**uclient-fetch 没有 --header 选项**。v2.7.0 为「请求头一致性」给全部 4 处 uclient-fetch 调用加了 --header（daemon fetch/check_online + rpcd fetch/logout），未知长选项使 uclient-fetch 打 usage 并非 0 退出，而 2>/dev/null 把报错吞掉——于是：探测不到 10.0.0.1 劫持跳转（REDIRECT 恒空）→ 永远不走认证路径；check_online 恒失败 → 日志误报「HTTP dead, ICMP alive（停机?）」；LuCI「立即认证」也报「无法获取认证参数」。用户 18:19 日志的真实根因即此（非 DNS 故障——dnsmasq 告警是独立的上游问题，已由 v2.7.2 的 dnsforwardmax=500 缓解）。v2.7.3 移除全部 --header 用法恢复 UA-only 请求；教训入册：uclient-fetch ≠ GNU wget，选项集以 uclient-fetch.c 的 long_opts 为准 |
| v2.7.4 | 用户实测反馈驱动的三处修复：①劫持探测点改为 3.3.3.3 优先（校方公告的 portal 入口；未认证时 DNS 死→generate_204 域名解析失败→check_online 恒败，且 10.0.0.1 不再保证被劫持，daemon 拿不到跳转就永远进不了认证路径——探测序列改为 3.3.3.3→10.0.0.1，daemon 与 rpcd 手动认证两处同步）②在线判定第一信号改为 ping qq.com（域名解析通=DNS+ICMP 全通=真在线；用户实测未认证时 ping 223.5.5.5 也通——ICMP 对 IP 在未认证/停机两种状态下都放行，绝不能当在线依据；generate_204 降为兜底，保留 HTTP 层信号）③手动下线 code=1 修复：对照 HAR 与 portalUtil.js，官方下线请求 portaltype 是空串（getParam 取不到 logout.html URL 里不存在的参数），v2.7.3 硬编码 '0' 被 AC 拒绝；改为空串并让 LuCI 失败通知附带服务端 message |
| v2.7.5 | 用户实测补充：**认证后访问 3.3.3.3 也会跳转**（到 portalLogout.do「认证成功」页）——v2.7.4 的劫持探测会把该跳转当成「需要认证」，导致已在线状态每 90s 发一次 quickauth（201 already-online 循环），正是要避免的行为异常。两层修复：①probe_params 提取跳转后排除 URL 含 logout 的（portalLogout.do/logout.html 均命中，大小写不敏感；未认证的 portal.do 登录跳转不含该词不受影响）——daemon 与 rpcd 手动认证两处同步②拿到登录跳转后先 check_online（ping qq.com 优先）：外网可达则直接判定已在线、跳过认证请求，杜绝任何边缘状态下的重复认证循环 |
| v2.7.6 | 用户实测补全三态矩阵：**停机时 3.3.3.3 也会应答**——返回「该时间段不在可用区间」类拒绝文案（非劫持跳转）。v2.7.5 会把这种情况误报为 probe-failed（网关应答但无劫持跳转）。修复：probe_params 捕获 AC 拒绝页关键词（不在可用/可用区间/时间段/暂停/停机/维护，UTF-8 字节级 grep）到 PROBE_NOTE；主循环无劫持分支优先识别为 maintenance 状态（校园网在但夜间关闭，静默等待到点自动恢复认证）而非 probe-failed；off-campus 计分同步——命中拒绝文案=确凿在校园网（除校园网外无人会应答这种文本），退避计数复位永不误退避 |
| v2.8.0 | 三项功能：①「校园网 MAC」页 MAC 生成失败修复——rotate 的 popen 未做 null 防护（popen 失败即整个 rpcd 方法抛异常→LuCI 永远显示「MAC 生成失败」），且 hexdump -e 格式在部分环境产出为空；改为 /proc/sys/kernel/random/uuid 为主随机源（procfs 纯读取零依赖，去 - 后取 12 hex），hexdump 兜底，popen 全防护②MSS clamp 灰度回归（`25-campus-mss.nft`，单文件单链）——v2.7.0 三条规则齐上导致 LAN 全死后回滚，现按「一次一条+守卫兜底」策略重启：MSS clamp 与 fw4 官方 mtu_fix 输出同款内核表达式，fw4guard（S18）boot 干跑失败自动隔离 drop-in，最坏情况=该特性静默失效而非断网③代理行为封禁识别——quickauth 应答 message 命中「禁用/禁止/代理行为/封禁」关键词即解析「N分钟」（无数字默认 30），进入 banned 状态：显示到期时刻、静默等待（封禁期间同 MAC 重复认证会加重标记）、每 5 分钟分片睡眠保持 uci 可即时停用；LuCI 认证页状态显示全面增强（状态前缀→中文标签+颜色：在线绿/封禁红/其他蓝，原始状态串小字展示，封禁时红字警示勿手动重试） |
| v2.8.1 | 「MAC 生成失败」真正根因修复：v2.8.0 修的是后端随机源（popen 防护/uuid 主源），但用户实测 Network 面板显示 rpcd 应答完全正常（`[0,{"mac":"02eeef99817f"}]`）仍报失败——问题在前端。rpc.js 的 `expect:{'mac':''}` 会把应答**解包**成裸字符串（handleCallReply 里 `ret=ret[key]`），前端 `ret.mac` 取值 undefined→永远走失败分支（livemac 同链路，「WAN 口当前实际 MAC」也因此恒显未知）。改 `expect:{}` 保留完整对象（campusauth 页 2026-09-17 起就是这么写的，MAC 页漏改）；失败通知附带后端 error 原因。教训：rpc.declare 的 expect 每个 key 都是一次解包+类型校验，取对象字段必须空 expect 拿整包 |
| v2.9.0 | 反「代理行为」检测第二波（v2.8.x 仍触发封禁、普通浏览场景、保守灰度策略）：①新增 `30-campus-synrate.nft` 单条灰度——LAN 聚合 SYN 速率上限 40/s（burst 100），多设备突发叠加是 NAT 后最主要的速率类签名；刻意用 stateless `limit`（全桥单令牌桶=校方看到的聚合形态，per-host meter 管不住聚合）而非 meter/ct-count-in-set（v2.7.0 内核兼容事故教训），超限丢包 TCP 1s 重传，最坏=轻微延迟永不断连②daemon 稳态快速路径——已在线时每周期只 ping qq.com 一次即过（此前每轮 2 次劫持探测 HTTP + 1 次重复 check_online，全是非人类流量签名）；劫持探测只在掉线/首认时跑③check_online 单周期缓存（PRECHECK_RAN/PRECHECK_RC）消除同轮重复探测④封禁截止时间持久化到 /etc/campus-auth.banuntil：AC 封禁是 MAC 级且比 daemon 活得久，v2.8.0 的 BAN_UNTIL 只在内存——procd respawn/重启即撞回封禁期继续 quickauth 加重标记；现在启动即恢复、到期自动清档，主循环顶端零探测静默门 + rpcd「立即认证」按钮封禁期直接拒绝（ucode 无 time() 内建，走 popen date；int('')=null 参与比较恒真的陷阱已防护）⑤抖动 ±20%→±35% 并修复单侧钳位 bug（v2.7.0 起 `[ $s -lt 0 ] && s=0` 把负半轴砍掉，抖动只剩 +0~+20%、基准 90s 仍可预测；混合源补 date +%M）⑥LuCI 新增 ban-expired 状态标签 |
| v2.9.1 | 两项首刷体验修复（v2.9.0 实测反馈）：①默认时区 UTC→Asia/Shanghai（CST-8，写 zonename+timezone 双字段对齐 LuCI 手动选时区的落盘方式；镜像无 tzdata 故用 posix TZ 串），并首刷当场生效（重写 /etc/TZ + 重启 sysntpd）；NTP 服务器改国内源（ntp.aliyun.com/ntp1.aliyun.com/ntp.tencent.com/time.apple.com）——openwrt.pool.ntp.org 在校园线刚上线时刻（DNS 未通）常同步失败，导致时钟停在 RTC 旧值（实测首刷后慢了 15 个月），错误墙钟会让运行时段/星期闸门与封禁到期 epoch 计算全部失真②fw4guard 首刷缺口：uci-defaults（S10）里 enable 创建的 S18 软链赶不上本次开机的启动序列——守卫实际从第二次开机才在岗，最危险的首刷那次 fw4 裸加载 drop-in 无人看守（v2.7.0 正是首刷炸的）；现在同款干跑校验内联进 S10 当场执行（fw4 print 不依赖 fw4 已启动），失败当场隔离，S19 的 fw4 拿到的要么是已验证规则集要么是原厂规则集 |
| v2.9.2 | 代码审查修复波（纯缺陷/安全，不动网络面规则）：①**fw4guard 的 S18 守卫从未执行过**——生成的 init 只定义了 `start_service()` 却没 `USE_PROCD=1`，而 rc.common 第 11 行自带默认 `start() { return 0 }`、只在 `[ -n "$USE_PROCD" ]` 块（第 121 行）里才被覆盖 → `S18campus-fw4guard boot` 全程空转；叠加 `/etc/init.d/boot` 的 `( . "$file" ) && rm -f "$file"` 会在首刷后删掉 uci-defaults，v2.9.1 的内联检查也只跑一次——整套 v2.7.0 事故建立的安全网实际上只存在过一次开机（已用实机 rootfs 的 rc.common 搭测试台复现：旧版 fw4/nft/logger 调用次数 0，新版 3 次且失败时正确隔离）；改为直接定义 `start()`（sysfixtime/sysctl/led 同款非-procd 惯例），并让首刷内联检查直接 `campus-fw4guard start` 调用同一份代码——两份重复逻辑正是 S18 那份默默烂掉的原因②**rpcd ucode root 命令注入**：`login`/`logout` 用字符串拼接造 `popen` 命令行，而 `enc()` 不编码 `'`、portal 返回的 `wlanuserip/wlanacname/mac/vlan/serverip` 完全未编码、`logout` 里 `userid` 裸拼，`jget()` 的 `[^"]*` 又允许单引号——portal 是明文 HTTP，宿舍 ARP 欺骗/恶意上游即可控制这些字节，管理员点一次「立即认证」就在 rpcd 里以 root 执行任意命令（负向对照已实测：修复前 `/tmp/PWNED_root_shell` 被创建，修复后整个 URL 成为单个 argv）；新增 `shq()`（与 stock `usr/share/rpcd/ucode/luci` 的 `shellquote` 同形），所有插值统一过 `shq`/`enc`，`popen` 收敛到 `run()` 做 null 防护（旧 `exec.read()` 未防护，与 v2.8.0 修 rotate 同类）③**LuCI 存储型 XSS**：状态串里嵌的 portal `message/wlanuserip/wlanacname` 与 notification 里的 `code/message` 未转义就进了 `innerHTML`（已核实：luci.js `DOM.append` 对**单个字符串** children 走 `node.innerHTML`、数组才走 `createTextNode`；ui.js `addNotification` 把 children 不包数组直接传给 `dom.append`）；新增 `esc()` 在全部 sink 转义（`stat.label` 也需要：raw 不以 `[a-z-]` 开头时正则失配，head 会退化成整个 raw）④**`json_get` 贪婪冒号导致封禁检测可能失效**：`s/.*://` 吃到最后一个冒号，AC 文案如「代理行为检测:请联系网络中心」会被截成「请联系网络中心」→ 关键词丢失 → `BAN_SECONDS=0` → 守护进程在整个封禁期继续打 quickauth、每轮重新标记 MAC（正是封禁逻辑要防的）；改为锚定第一个冒号 + 只剥尾部分隔符（附带修好值内逗号被 `s/[\",}]//g` 删光）⑤**sysctl 全部不持久化**：uci-defaults 首刷后自删，`sysctl -qw` 只作用于当次运行、重启即回退；而且 4 条里 3 条本就是内核/`10-default.conf` 默认值（已比对实机：icmp_echo_ignore_broadcasts、tcp_timestamps 在 stock conf 里）；改写 `/etc/sysctl.d/99-campus.conf`（S11sysctl 每次开机加载，99- 排在 stock 10-/11- 之后故能覆盖），唯一真正偏离 stock 的 `rp_filter` 从 1（strict）降为 2（loose）——Linux 取 `max(all, <iface>)`，all=1 会把严格模式强加到包括 WAN 的每个接口，而非对称路由/PPPoE 拨号/会话中途默认路由翻转正是它要丢包的场景⑥**INTERVAL 未校验导致忙等死循环**：`uci get` 对「选项存在但值为空」输出空串且退出码 0，`\|\| echo 90` 兜底不触发 → disabled/paused 分支的裸 `sleep "$INTERVAL"` 变成 `sleep ""` 立即失败 → 单核 100% 空转；LuCI 的 range(30,3600) 挡不住 `uci set ... ''`；现在 `read_config` 统一校验并钳到 ≥30⑦**`/etc/init.d/sysntpd started` 不是合法 rc.common 动作**：ALL_COMMANDS 里没有 `started`，rc.common 末尾 `list_contains ... \|\| action=help` 把它变成打印用法并返回 0 → `&&` 恒真，restart 无条件执行且 help 文本污染 uci-defaults 输出；sysntpd 有 `USE_PROCD=1`，正确探活是 `running`⑧**`.gitattributes` 首行 `*. text eol=lf` 是笔误**：`*.` 匹配的是「以点结尾」的文件名（已验证：`git check-attr` 对 `foo.` 命中、对 `foo` 返回 unspecified），所有无扩展名的 uci-defaults 脚本和 `.nft` 都拿不到 eol 属性，在 Windows 上退回 `core.autocrlf=true` 被写成 CRLF（实测 93/98 已中招，仅因 git 归一化而在 `git status` 里看不出）——uci-defaults 是被 `. "$file"` sourced 的，行尾 `\r` 会并入 token（`mkdir -p /etc/init.d\r` 会建出带回车的目录），heredoc 产物也会带 CRLF 导致 `#!/bin/sh\r` bad interpreter；目前未出事只因为 CI 跑在 ubuntu；改为 `* text=auto eol=lf` + 按扩展名兜底 + 二进制显式标记，并把工作区规范回 LF⑨零碎：`jget()` 改 `-?[0-9]+`（旧正则匹配不到 `code=-1`，手动认证失败时 LuCI 显示 `code=null`）；`enc()`/`shq()`/MAC 的 `:` 改写全部改用 `/g` 正则（ucode 的 `replace()` 在 pattern 为字符串时只换第一个，所以旧代码把 MAC 编成了 `AA%3ABB:CC:DD:EE:FF`、密码含两个相同特殊字符时只编码一半）；`status` 里 pidfile 内容先验数字再插值；`is_active_day` 去掉 `${DAYS// /}` bashism（等价于 `[ -z "$DAYS" ]`，已逐取值验证） |
| v2.10.0 | 反「代理行为」检测第三波（v2.9.0 实测仍被封 + HAR/portal JS 深挖，锁定**认证客户端签名**为主向量）：①**镜像内置 curl，认证流量改为完整浏览器会话形态**——HAR 证据显示 AC 侧是 S-GDPI 类 DPI 系统，portal 流程为：劫持 JS → GET portal.do（`Set-Cookie: ABMS=<uuid>`，HttpOnly）→ 加载 20+ 静态资产（全部带 ABMS cookie + Referer=portal.do）→ XHR `PortalJsonAction.do?viewStatus=1`（Accept: application/json + X-Requested-With）→ 人填表 ~10s → XHR quickauth（同 XHR 头集 + Cookie）。v2.9.x 的 daemon 用 uclient-fetch（**无 --header/--cookie 能力**，v2.7.0 事故已证明）裸打 PortalJsonAction+quickauth：零页面浏览、零 cookie、零 Referer、Accept: \*/\*、UA 还停在过期的 Chrome/126——五项全是「第三方认证客户端」判据，正是 NAT 指纹全部归一后仍被封的最合理解释。现在：`cf_fetch()` 按 nav/xhr/css/js/img 五种模式发 HAR 逐条对齐的头集，`-c/-b` 同一 jar 还原 ABMS cookie 语义，`--compressed` 透明解压 gzip 应答（本机已验证），UA 统一 Chrome/152；`portal_prelude()` 在认证前 GET portal.do 并拉取前 8 个 css/js 资产（0~2s 间隔），`pre_auth_pause()` 模拟填表间隔（三段 1~3s 抖动，对应 HAR 的 10s）；PortalJsonAction 查询串改为 portal.do 的 `location.search` 原样 + `&viewStatus=1`（与页面 JS 完全一致）；rpcd「立即认证」走同一套（cookie jar 共享），「手动下线」也补 XHR 头集 + Referer=logout.html；无 curl 时全部回退 uclient-fetch 旧形态（绝不传 --header，v2.7.0 防回归有单测锁死）②**IP-ID 改 Windows 式全局递增**——旧 jhash(saddr.daddr) 让每个 (源,目标) 对的 IP-ID **永久恒定**，真实主机绝无此形态，被动 OS 分类器（p0f/S-GDPI）把「IP-ID 恒定」直接判为中间盒改写，与 TTL=128 的 Windows 人设自相矛盾；改 `numgen inc mod 65536`（Windows 全局计数器语义，nft 4.9 起核心表达式，无 set/meter，不涉 v2.7.0 内核兼容雷）③**MAC 策略纠偏**——HAR 显示 AC 返回 `randomMacTrace` 文案、`macChange` 字段，quickauth 应答种 `macAuth=<mac>` 两年期 cookie：随机 MAC 与 MAC 变更史被专项追踪。实测会话 MAC `56:0e:46:...` 是 LAA（rotate 产物），且用户「被封后换 MAC 重试」= 每次变更都重新标记。rotate 改为真实厂商 OUI 池（Intel/Realtek/Dell/VMware/Hyper-V，全部全球单播）+ 随机后 3 字节，首字节强制清 LAA/组播位；MAC 页加红字警告（被封勿换 MAC、建议固定克隆真实 PC MAC）④修复 `Q=$(sed 's/.*portal\..do?//')` 潜伏 bug（v2.7 起）：`\..do?` 在 `\.` 与 `do?` 之间多要求一个字符，对 "portal.do?" 永不匹配 → PortalJsonAction 的 query 被整段双重嵌入、/tmp/campus-auth.params 污染（logout 解析不出 wlanuserip）⑤`read_config` 补 PORTAL_IP 空值兜底（与 INTERVAL 同款 `uci get` 空串陷阱：选项存在但为空时 `\|\| echo` 不触发 → 所有 URL 变 `http:///`）⑥验证：daemon 单元 harness 26 断言 + 集成 harness 22 断言全过（请求序列/头集/cookie jar/封禁持久化/零探测门/回退形态），ucode 经 node --check 等价校验，nft 走 CI dry-run |
| v2.10.1 | MAC rotate 输出格式修复（v2.10.0 引入的回归）：v2.10.0 把 rotate 改成 OUI 池时，`sprintf('%02x%s%s', b1, oui[2:6], hex[0:6])` 拼出的是 **12 位连续十六进制**（如 `001b21a1b2c3`，**无冒号分隔**），与页面「6 组冒号分隔」的说明矛盾。后果比外观严重：填进 `datatype='macaddr'` 输入框会被校验拒绝，即便强行写入 uci `network.wan.macaddr`，netifd 经 sysfs 下发的自定义 MAC 也因缺分隔符而**静默不生效**——rotate 看似成功、实际 WAN 仍是出厂 MAC（形同虚设）。改为 `sprintf('%02x:%s:%s:%s:%s:%s', ...)` 输出标准 `xx:xx:xx:xx:xx:xx`；500 次采样全部通过 `macaddr` 正则且首字节全球单播（无 LAA/组播位） |
| v2.10.2 | 合并保留 v2.10.1 的认证会话、curl、IP-ID 与 MAC OUI 策略；修复计时函数分秒前导零、封禁记录跨重启保存（原子写入 /etc，兼容旧 /tmp 记录）、防火墙渲染失败检查与查询参数提取；修正 curl 输出参数为 -o -、修复 ucode 全局正则匹配调用及 MAC 十六进制整数转换；新增构建前回归测试及同版本原生 ucode 冒烟测试。 |
| v2.10.3 | 手动认证收到封禁时保存冷却截止时间，自动服务关闭时也阻止冷却期间重复认证；原子写入及临时记录回退，手动/自动认证共享较晚的截止时间；增加不含凭据的认证结果日志，修正冷却到期及自动恢复提示，并修复状态接口使用不受 ucode 支持的数组 .filter() 导致的报错；新增回归与原生 ucode 测试。此次更新不代表已解决首次偶发代理行为封禁，尚需真机与认证端证据定位。 |

| v2.11.0 | 新增内网文件互传「邻传」：同一路由器下的设备用浏览器打开 `http://路由器LAN地址:8080/`（默认 192.168.1.1:8080）即可互相发现并直传文件与文字，无需登录后台。独立 uhttpd 仅监听 LAN 口 IPv4（不改 LuCI 的 uhttpd、不加防火墙规则），页面/信令/中转后端全部为 ucode CGI，状态只存内存盘 /tmp/lan-transfer；优先 WebRTC DataChannel 直连（LAN 口内置 STUN 应答器解决 mDNS 候选解析失败），不支持 WebRTC 或 9 秒连不通时自动降级为路由器 1 MiB 分块中转（全局上限 12 MiB 内存、4 个并发），CRC32+字节数双重校验拒收损坏文件；单文件上限按设备 512 MiB~2 GiB（浏览器内存），支持多文件、ZIP 打包、文字消息、二维码邀请与 LuCI 开关/改端口设置页。附增量安装包（不刷机可装）。CI 新增：与固件同版本的原生 ucode/libubox/uhttpd 构建并在其上复测全部后端与浏览器端到端测试（含 STUN 实战）、二维码编码器对 Nayuki 参考实现逐模块比对、镜像内容/权限/依赖包逐文件核对。尚未在 RM2100 真机验证。 |

| v2.11.1 | 取消邻传按设备设置的 512 MiB / 1 GiB / 2 GiB 文件大小上限；实际接收能力仍受浏览器临时存储与设备剩余空间约束。路由器中转采用两块并行上传，并在输出下载正文前释放共享状态锁，减少上传、下载和设备发现互相排队；扩展分块序号范围，修正 ZIP32 边界判断。后端与浏览器端到端增加慢下载、乱序上传、丢失应答重试、取消及 5 GiB 文件元数据测试。尚未在 RM2100 真机测量传输速度。 |

| v2.12.0 | 新增当前设备与路由器之间的内网测速：下载、上传与 HTTP 往返延迟；LuCI「服务 → 内网测速」和邻传右上角入口；3 / 5 / 10 / 15 秒可选、预热与停止、实际收到/确认的字节计数；仅 LAN 同源短请求，64 KiB 流式处理且不写入存储。保留原有邻传文件/文字互传功能，修复中转取消信令晚于分块清理到达时误显示失败的竞态；包含增量安装包、原生 ucode 与真实浏览器测试及镜像内容/权限核验。 |
| v2.13.0 | 新增远程开机：路由器无公网 IP 时主动连巴法云 TCP 长连接订阅主题，收到 `on` 用 etherwake 向 LAN 广播魔术包；支持巴法云 App/小程序与米家（小爱同学「打开电脑」），最多 8 台电脑；米家状态同步：每 30 秒 ARP 探测电脑是否在线，经 `/up` 把真实开关状态写回云端（指令后 3 分钟宽限期）；订阅不拉历史消息防误开机、5 秒去重、心跳/超时/指数退避重连；LuCI「服务 → 远程开机」含本地「立即唤醒」与运行状态，ACL 只放行唤醒脚本；新增 etherwake 包。邻传中转改为常驻 ucode HTTP 服务（缺 socket 时回退 CGI）。init/唤醒脚本 shell 实跑，守护进程在 CI 原生 ucode 对假巴法云服务器测试；尚未在真机与真实巴法云服务上验证。 |
| v2.14.0 | 远程开机：LuCI 页面顶部新增「开机」卡片，每台电脑显示开/关机状态与 IP，一键从路由器发魔术包；新增手机网页 `/remote-wol/`（直接调用巴法云接口，查看状态、发送开机指令）；新增 iOS App「远程开机」（SwiftUI，钥匙串存私钥，Siri「用远程开机打开电脑」，Actions 在模拟器跑单元测试后输出未签名 IPA）；LuCI、网页、App 都有「检查巴法云」，排查米家里看不到设备的原因（主题后缀、未建主题、建错云、昵称、路由器未订阅）。修复网页发送开机后提示被刷新清掉的问题。网页与 LuCI 卡片经真实 Chromium 测试；尚未在真机、真实巴法云与 iPhone 上验证。 |
| v2.14.1 | 修复远程开机网页、LuCI「检查巴法云」与 iOS App（1.0.1）解析巴法云主题列表的错误：接口实际返回 `{"code":0,"data":{"data":[…]}}`，比官方文档示例多包一层，旧版把列表当成空的，导致误报「路由器里填的主题在巴法云里不存在」，网页和 App 里也看不到电脑。测试改用真实返回格式（2026-11-05 实测）；诊断结论补充「米家里绑定的巴法账号须与私钥是同一账号」。 |
| v2.14.2 | 修复升级到 v2.14.1 后「检查巴法云」仍误报「主题不存在」：固件内文件的修改时间固定为 OpenWrt 发布日期，uhttpd 也不发 Cache-Control，浏览器会长期使用缓存里的旧诊断脚本和旧 LuCI 视图。诊断脚本改为每次带时间戳加载并校验脚本版本（旧脚本提示 Ctrl+F5）；LuCI 视图改名为 `remote-wol-v3.js`、网页脚本与链接带版本号；路由器里填的主题不在列表里时再用 `getmsg` 单独复核，列表查询失败如实显示原因，不再当成「没有主题」。 |
| v2.15.0 | 新增「WiFi 仅内网」：LuCI「网络 → WiFi 仅内网」按 SSID 一键禁止上网，连该 WiFi 的设备只能访问路由器和同网段设备，网线设备与其他 WiFi 不受影响；网桥层标记 + fw4 转发链拒绝出外网，新增 kmod-nft-bridge；写入前内核校验、WiFi 重启后自动重建、未就绪不解除限制、设置随升级保留。已在 RM2100 真机部署验证规则、有线与路由器外网正常、WiFi 重启后恢复；真实 WiFi 设备拦截效果待确认。 |
| v2.15.1 | 远程开机：修复 App / 网页发出开机指令后立即显示「已开机」（那只是指令本身的 on）。路由器收到指令后立即探测、宽限期由 3 分钟缩短为约 20 秒，宽限期结束总会带新时间戳重写真实状态；App 1.0.2 与网页按服务器时间区分「指令」与「路由器确认」，显示「开机中…」直到确认，3 分钟无响应给出网卡排查提示。唤醒脚本每次发 3 轮广播 + 直发 MAC 的魔术包。文档补充「路由器发了唤醒包、电脑没开」的排查（链路状态判断、MAC 被改、网卡高级属性）。LuCI 视图改名 `remote-wol-v4.js`。 |
| v2.16.0 | 重写校园网认证。手动与自动登录共用一个后台，支持 3.3.3.3 的 HTTP 与页面跳转、在线账号核对、按计划重连和单独安装。 |
| v2.16.1 | 增加校园网夜间暂停规则，按次日判断周末和节假日，支持校历补充日期和自定义恢复时间。 |
| v2.16.2 | 修复默认请求被分配到手机门户的问题。登录前检查电脑模板，保留已有会话的下线功能。 |
| v2.17.0 | 反检测体系全面升级（纯路由器全套反检测 + 未知检测排查）：①将 5 个静态 nft 规则文件合并为可配置控制引擎 `campus-antidetect`（`/etc/config/campus-antidetect` + `/usr/libexec/campus-antidetect/ctl`），修复旧规则未排除 `br-lan` 导致的 IP-ID 跳变与内网干扰，修复 IP-ID 改写未跳过分片包的问题；②新增 WAN 出向 SYN 的 TCP Timestamp 选项剥离（对抗多设备时钟偏移检测）、显式 LAN→WAN IPv6 转发阻断、强制关闭 `flow_offloading` / `flow_offloading_hw`、QUIC `reject` 毫秒级回退、公共 DoH 域名/443 IP 拦截及 Firefox/iCloud/DDR 金丝雀；③集成路由器上游加密 DNS（`https-dns-proxy`，默认阿里 DNS + 腾讯 DNSPod，校内例外域名如 `edu.cn` 随 WAN DHCP 自动直连，代理未就绪时自动回退普通 DNS 防断网）；④新增零外部依赖 Go 透明明文 HTTP User-Agent 改写守护进程 `campus-uaproxy`（交叉编译 `linux/mipsle`，支持 Keep-Alive/chunked、非 HTTP 自动零修改透传、绕过内网与认证 IP、尊重「WiFi 仅内网」、实时统计原始多系统 UA 分布，服务未运行时绝不写入 80 重定向）；⑤新增 LuCI「网络 → 防检测与诊断」页面（兼容/平衡/严格三档一键切换、分层开关、实时规则命中计数与漏网自检），所有规则写入前自动 `nft -c` 校验并在内核不支持可选特性时安全降级。Go 单测、控制脚本单测、`mipsle` 交叉编译与 CI 规则校验已覆盖，尚待 RM2100 真机与实际校园网验证。 |
| v2.17.1 | 修复开机死锁、DNS 回退和防火墙重载失败，完善代理健康检查、分块上传、WiFi 仅内网隔离和 LuCI 诊断，新增回归测试。 |
| v2.17.2 | 修复默认模式下单设备即触发校园网「代理行为」封禁的问题：①默认「平衡推荐」收敛为纯网络层安全基线，将透明代理 `campus-uaproxy`（单机易暴露双 OS 协议栈）、上游 `https-dns-proxy` DoH（绕过校园 DNS）与 `tcpts_strip`（SYN 注入 10+ 连续 NOP）改为按需开启的实验项，且默认关闭时在首刷阶段即清除原厂 `https-dns-proxy` 自启与劫持钩子；②路由器自身改用 `net.ipv4.tcp_timestamps=0` 原生对齐 Windows 且不产生 NOP 填充；③取消 `ctl watch` 每 15 秒固定节拍 DoH 远程探测，改为仅在启用 DoH 时按 8～12 分钟随机抖动复核、进程退出时本地立即回退；④恢复 `campus-portal` v2.16 重写时缺失的反检测能力：替换 `CampusPortal/1.0` 为真实桌面 Chrome UA 并补齐导航/XHR/CSS/JS 浏览器头集、登录前拉取同源 `portal.do` 静态资源与 3～7 秒拟人停顿、已在线稳态走域名连通性保活不再每 90 秒戳 `3.3.3.3` 并附加 ±35% 随机抖动；LuCI 诊断页升级至 `campus-antidetect-v2.js`。 |
| v2.17.3 | 门户在线缓存 10 分钟后重新核对会话，自动登录前复查运行时段和星期，重试间隔最长一小时。DoH 巡检逐端口核对监听进程，按开机时长调度，关闭服务失败时报告具体原因。补充六项回归测试。 |
| v2.17.4 | 修复校园网「代理行为、禁用认证」应答含非标准返回码或非 JSON 正文时被误判为 `bad_reply` 导致封禁期继续重试的问题（入口页直出封禁提示亦进入静默冷却）；在线门户复核改为 45～75 分钟随机有效期以降低稳态探测频次；诊断页升级至 `campus-antidetect-v3.js` 补齐全部认证状态中文提示并修正异常状态配色（不再将 `bad_reply` 标绿）；默认 NTP 列表移除 `time.apple.com` 改用 `ntp1.tencent.com`。 |
| v2.17.5 | 校园网认证按服务器提示完整等待，支持复合时长、超过 24 小时的限制和 HTTP 403 中的转义消息。维护提示和页面倒计时不再误触发冷却。临时服务故障会自动重试，明确的账号密码错误仍暂停。诊断页按路由器时间显示冷却是否到期。 |
| v2.17.6 | 默认档（`balanced`）与初始规则关闭客户端 DoH 拦截（`doh_block=0`，仅严格档或手动开启），避免终端使用代理/VPN 时因 DoH 被拒引发重试与校园 DNS 风暴；修复 `fw4 reload` 后已移除的 `campus_*` 空链/空集合残留在内核表导致「重定向仍在，代理未监听」红字误报的 Bug；诊断页升级至 `campus-antidetect-v4.js`。 |
| v2.18.0 | 新增「WiFi 加密隧道（WireGuard）」模块：LuCI「网络 → WiFi 加密隧道」（`wifi-wgtunnel-v1.js`）按 SSID 一键将选中 Wi-Fi 的全部外网流量与 DNS 透明封装进 WireGuard 隧道（支持国内 VPS / 家里宽带，有线电脑继续直连校园网且局域网互访与邻传不受影响）。核心包含：网桥层 `0x10000000` 标记与 `netifd` 独立策略路由表 `210`、`dstnat + 2` 强制隧道 DNS DNAT、`filter - 19` 断隧防泄漏 Kill-Switch（含 IPv6 阻断）、一键生成密钥对、粘贴导入 `wg0.conf`、在线连通性测试与自动填入本机公钥的服务端部署模板；同步更新 `campus-antidetect` 规则跳过 `wgtunnel` 内层包与隧道标记，避免双重递增 IP-ID 或劫持隧道 DNS；`fw4guard` 开机守卫覆盖 `/etc/wifi-wgtunnel.nft`；镜像新增 `kmod-wireguard`、`wireguard-tools`、`ip-tiny`。离线控制引擎、前端解析与 CI 真实 `nft -c` 合并规则校验已覆盖，尚待 RM2100 真机与实际 VPS 联调确认。 |
| v2.19.0 | 邻传支持 LocalSend v2 客户端。新版网页默认对含 8 MiB 及以上文件的批次优先使用流式中转，网页到路由器使用明文 HTTP。关闭该选项可优先加密直连。优化文件校验、预读和缓冲区复用，增加浏览器吞吐量测试。 |

## 源码回归验证

诊断中心的本地测试包括 `go -C cmd/campus-uaproxy test ./...` 和 `python3 tests/test_campus_antidetect.py`。前者测试分块上传与本机 DNS 探测，后者覆盖服务启停、配置回滚、运行时恢复和 LuCI 提示。

运行 `python3 tests/test_review_fixes.py` 检查启动脚本、规则保护和 MAC 页面，依赖 Python、Node.js、BusyBox ash 或 dash。校园网认证的协议、调度、RPC 和页面测试见[认证模块验证](docs/campus-portal.md#验证)。CI 还使用固件同版本的 ucode 运行原生测试。

邻传：`python3 tests/test_lan_transfer.py` 跑后端、二维码、启动脚本、STUN 与文件卫生测试；`python3 tests/test_lan_transfer_daemon.py` 覆盖常驻 HTTP 的真实 TCP、背压及内存配额；浏览器端到端测试见 [docs/lan-transfer.md](docs/lan-transfer.md#验证)。CI 在原生 ucode、常驻 HTTP 和 CGI 回退入口上运行同一组浏览器测试。2026-10-12 已在 RM2100 真机验证常驻中转，三轮 32 MiB 对比的速度中位数从 4.17 MB/s 提升至 6.96 MB/s（约 67%）；尚未实测多台物理 Wi-Fi 设备组合。

远程开机：`python3 tests/test_remote_wol.py` 用 ash/dash 实跑 init 与唤醒脚本；CI 另用原生 ucode 对着本机假巴法云服务器跑真实 TCP，覆盖订阅、指令过滤、心跳、重连与超时。`node tests/test_remote_wol_web.cjs` 在真实 Chromium 中测试手机网页与 LuCI 开机卡片；WiFi 仅内网见 `python3 tests/test_wifi_lanonly.py` 与 [docs/wifi-lanonly.md](docs/wifi-lanonly.md#验证)；WiFi 加密隧道见 `python3 tests/test_wifi_wgtunnel.py`、`node tests/test_wifi_wgtunnel_web.cjs` 与 [docs/wifi-wgtunnel.md](docs/wifi-wgtunnel.md#验证)；iOS App 单元测试在 Actions 的模拟器上运行。尚未在真机、真实巴法云服务和 iPhone 上验证，见 [docs/remote-wol.md](docs/remote-wol.md#验证)。
