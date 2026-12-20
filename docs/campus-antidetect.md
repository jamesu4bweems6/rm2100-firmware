# 校园网反检测与多设备伪装（campus-antidetect）

对应固件版本：v2.18.0。管理入口：LuCI **「网络 → 防检测与诊断」**；命令行：`/usr/libexec/campus-antidetect/ctl`。

## 为什么需要分层开关与实时诊断

不同学校和运营商的「防代理 / 多设备数量限制」检测手段差异很大，在尚未确认具体检测方式时，一味硬改或写死规则既难定位问题，也容易误伤游戏、校园 IPTV 或校内门户。本模块将所有纯路由器可实现的反检测对策收敛到统一配置 `/etc/config/campus-antidetect`，提供**兼容 / 平衡推荐 / 严格**三档预设、单项开关与实时漏网自检。

## 覆盖的检测维度与对策

| 维度 | 典型多设备检测特征 | 本模块对策 | 位置 / 开关 |
|---|---|---|---|
| 跃点数（TTL） | 不同系统（Windows 128 / 手机 64）经 NAT 减 1 后混杂 | WAN 出向（排除 `lo`/`br-lan`）统一改写 IPv4 TTL / IPv6 HopLimit（默认 128，可一键切 64） | `ttl_mode` / `campus_ttl_postrouting` |
| 时钟偏移（TCP Timestamp） | 多台物理设备开机时间与晶振频率不同，`TSval` 出现多时钟域 | 路由器自身通过 `net.ipv4.tcp_timestamps=0` 原生省略 TSopt（与 Windows 10/11 一致，无 NOP 填充）；转发流 SYN 剥离（`reset tcp option timestamp`）会填入 10+ 连续 NOP 字节，默认关闭、仅作为实验项按需开启 | `tcpts_strip` / `campus_tcpts_strip` |
| IP-ID 熵 / 分片 | 多设备并发产生多种 IP-ID 算法；旧版未排除分片且混入 LAN 回包 | 限定 WAN 出向且仅对未分片包（`ip frag-off & 0x3fff == 0`）执行全局递增（或 RFC 6864 DF=1 原子置零） | `ipid_mode` / `campus_ipid_postrouting` |
| TCP MSS / DSCP | Windows(1460) / iOS(1440) / Android(1400) 与多类 QoS 标记混杂 | WAN 出向 SYN MSS 统一 clamp 到 `rt mtu`，DSCP 统一 CS0（保留 ECN） | `mss_clamp`、`dscp_normalize` |
| 流卸载旁路 | 开启软/硬件 `flow_offloading` 会使已建立流跳过 nftables 改写 | 默认强制关闭 `flow_offloading` 与 `flow_offloading_hw`，并在 LuCI 自检红字告警 | `disable_offload` |
| IPv6 泄漏 | 仅关 RA/DHCPv6 挡不住终端静态或缓存 IPv6 地址出网 | 转发链显式丢弃 `br-lan → WAN` IPv6 流量，并联动关闭 LAN RA/DHCPv6 | `ipv6_block` / `campus_ipv6_block` |
| 客户端 DNS / DoH 旁路 | 硬编码 8.8.8.8、DoT 853、DoH 443、iCloud 私密中继绕过路由器 | 53 端口重定向到 `dnsmasq`、阻断 853；客户端 DoH 拦截默认关闭（避免阻断代理/VPN 的 DoH 引发重试与明文校园 DNS 风暴），按需或严格档可启用公共 DoH 域名/443 IP 拦截及 Firefox/iCloud/DDR 禁用金丝雀 | `dns_redirect`、`doh_block`、`leak_block` |
| 上游明文 DNS 多系统特征 | 上游 DNS 同时看到 Apple、MIUI/Android、Windows 探测域名 | 默认直连校园网 DHCP DNS（避免「无校内 DNS 解析 + 直连公网 DoH」被防代理网关误判）；内置 `https-dns-proxy`（默认单上游阿里 DNS，可选腾讯/双上游）供按需开启，校内例外域名（如 `edu.cn`）自动随 WAN DHCP 直连校园 DNS | `upstream_doh`、`doh_bypass_domains` |
| 明文 HTTP User-Agent 混杂 | 手机/电脑 App 明文 HTTP 同时出现 Android / iPhone / Windows UA | 默认关闭（避免透明代理以路由器 Linux 协议栈重建 80/8080 连接导致单设备出现双 OS 协议栈）；按需开启零依赖 Go 透明代理 `campus-uaproxy`（监听 `:10880`），改写外网 80/8080 明文 HTTP 的 `User-Agent` 并剥离 `Sec-CH-UA*` / `X-Requested-With`，非 HTTP 自动零修改透传，自动绕过内网段与认证地址，尊重「WiFi 仅内网」 | `ua_rewrite`、`ua_preset`、`ua_ports` |
| QUIC / 发现协议 / NTP | UDP/443 QUIC、NetBIOS/SMB/SSDP/mDNS/LLMNR、ICMP 时间戳、多设备 NTP | QUIC 用 `reject` 触发浏览器毫秒级回退 TCP；封锁局域网发现协议与 ICMP 13/14；123 重定向到本机 `ntpd` | `quic_block`、`leak_block`、`ntp_redirect` |
| 并发突发与严格排查项 | 多设备叠加 SYN 突发、单机高并发流、STUN/WebRTC 探测、IGMP 多播 | 聚合 SYN 限速（默认 40/s 突发 100）；严格档追加每主机并发流上限（300）、STUN UDP 3478/5349/19302 阻断与 IGMP 阻断 | `synrate_*`、`flowcap_*`、`stun_block`、`igmp_block` |

## 故障处理与恢复

1. 开机时，S18 防火墙守卫在校验前清理上次运行遗留的 HTTP 重定向和本机 DoH 上游。S55 由 procd 启动后台检查，首次执行 `ctl apply`。默认档关闭透明代理和上游 DoH，后台巡检不发外部探测流量。关闭上游 DoH 时，如果写入或提交配置、停止服务、禁用自启失败，控制器会记录具体告警并返回错误。首刷阶段只配置和禁用自启，不执行停止操作。
2. HTTP 重定向要求代理进程实际持有配置的监听端口。正常停止会撤销重定向，异常退出和重新监听由后台检查处理。检查间隔内可能短暂断流，已中断的连接需要重试。
3. 启用 DoH 时，后台每轮间隔 15 秒检查 dnsmasq 正在使用的各个 UDP 端口是否仍由代理进程监听。任一监听消失时，立即复核剩余上游。正常运行时按开机时长每 8～12 分钟复核一次，系统校时不改变计划。也可手动执行 `ctl check-health`。复核时通过本地代理查询 `example.com.` 的 A 记录，两路共用 2 秒超时。仅使用解析成功的上游，没有可用上游时回退普通 WAN DNS，恢复后自动切回。回退期间 DNS 查询可能以明文发往 WAN。
4. DNS 片段先通过 `dnsmasq --test` 校验，随后更新文件和 UCI。上游或 WAN 例外发生变化时重启 dnsmasq，短暂影响解析。提交或启动失败时尝试恢复原文件、原选项并重启。请在 LuCI 查看回滚失败提示。
5. 防火墙配置先经 `nft -c` 校验。不支持的流数上限和时间戳规则会降级。重载失败时恢复原文件，保留待重试标记。仅流卸载开关变化也需要重载。控制器使用随进程释放的文件锁，主动重启代理时由外层统一应用规则。
6. HTTP 分块上传按 60 秒读取空闲时间处理。分块长度行和每个尾部字段最多 8 KiB，尾部字段合计最多 64 KiB，均含换行。超过限制或格式错误时终止请求。

## 未知检测方式的排查顺序

1. 进入 LuCI **「网络 → 防检测与诊断」**，确认自检表正常（重点核对流卸载关闭、`fw4guard` 正常、TTL/IP-ID 计数在增长）。
2. 默认「平衡推荐」仅启用纯网络层防检测基线；先用单台常用电脑稳定验证，再逐步接入第二台设备。
3. 若仅多设备在线时触发限制，再逐项单独试开「透明 HTTP UA 改写」「上游加密 DNS」或「TCP Timestamp 剥离」（避免一次全开导致单设备就暴露双协议栈或连续 NOP 特征）；若校园网绑定单机 MAC，可在「网络 → 校园网 MAC」克隆常用电脑 MAC（**注意：进入封禁冷却期后切勿反复重试或频繁换 MAC**）。
4. 若严格档下纯 HTTPS/微信或手机连 Wi-Fi 仍被踢，说明检测点可能已上升到 TLS ClientHello（JA3/JA4）或移动应用私有协议层，纯路由器本地改包无法遮蔽加密载荷内部特征；此时推荐直接启用固件内置的 **「网络 → WiFi 加密隧道」**（WireGuard 按 SSID 透明分流，详见 [wifi-wgtunnel.md](wifi-wgtunnel.md)），让手机 Wi-Fi 全走国内加密隧道而有线电脑继续直连校园网。

## 验证

- 在仓库根目录执行 `go -C cmd/campus-uaproxy test ./...`。交叉编译由构建工作流单独执行。
- 执行 `python3 tests/test_campus_antidetect.py`，检查服务停止回调、双上游端口失效和恢复、校时后的巡检、关闭 DoH 失败告警、UCI 与文件回滚、冷启动清理、LuCI 提示。Linux 下还会验证真实 `flock` 竞争。
- CI 在 Linux 网络命名空间中用 `nft -c` 校验默认与严格规则，用 `tests/test_proxy_isolation.py` 验证已建立的代理连接和同端口内网连接的隔离行为。构建阶段用 `unsquashfs` 核对代理架构与软件包。

> 实机验证边界：上述单元测试、交叉编译与 CI 规则校验已覆盖离线逻辑与语法；在 RM AC2100 真机与具体校园网环境上的实际拦截率、吞吐开销和反封禁效果仍需刷机实测确认。
