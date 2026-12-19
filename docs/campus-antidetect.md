# 校园网反检测与多设备伪装（campus-antidetect）

对应固件版本：v2.17.0。管理入口：LuCI **「网络 → 防检测与诊断」**；命令行：`/usr/libexec/campus-antidetect/ctl`。

## 为什么需要分层开关与实时诊断

不同学校和运营商的「防代理 / 多设备数量限制」检测手段差异很大，在尚未确认具体检测方式时，一味硬改或写死规则既难定位问题，也容易误伤游戏、校园 IPTV 或校内门户。本模块将所有纯路由器可实现的反检测对策收敛到统一配置 `/etc/config/campus-antidetect`，提供**兼容 / 平衡推荐 / 严格**三档预设、单项开关与实时漏网自检。

## 覆盖的检测维度与对策

| 维度 | 典型多设备检测特征 | 本模块对策 | 位置 / 开关 |
|---|---|---|---|
| 跃点数（TTL） | 不同系统（Windows 128 / 手机 64）经 NAT 减 1 后混杂 | WAN 出向（排除 `lo`/`br-lan`）统一改写 IPv4 TTL / IPv6 HopLimit（默认 128，可一键切 64） | `ttl_mode` / `campus_ttl_postrouting` |
| 时钟偏移（TCP Timestamp） | 多台物理设备开机时间与晶振频率不同，`TSval` 出现多时钟域 | WAN 出向 SYN 剥离 TCP Timestamp 选项（与 Windows 10/11 默认关闭时间戳一致，零外置依赖） | `tcpts_strip` / `campus_tcpts_strip` |
| IP-ID 熵 / 分片 | 多设备并发产生多种 IP-ID 算法；旧版未排除分片且混入 LAN 回包 | 限定 WAN 出向且仅对未分片包（`ip frag-off & 0x3fff == 0`）执行全局递增（或 RFC 6864 DF=1 原子置零） | `ipid_mode` / `campus_ipid_postrouting` |
| TCP MSS / DSCP | Windows(1460) / iOS(1440) / Android(1400) 与多类 QoS 标记混杂 | WAN 出向 SYN MSS 统一 clamp 到 `rt mtu`，DSCP 统一 CS0（保留 ECN） | `mss_clamp`、`dscp_normalize` |
| 流卸载旁路 | 开启软/硬件 `flow_offloading` 会使已建立流跳过 nftables 改写 | 默认强制关闭 `flow_offloading` 与 `flow_offloading_hw`，并在 LuCI 自检红字告警 | `disable_offload` |
| IPv6 泄漏 | 仅关 RA/DHCPv6 挡不住终端静态或缓存 IPv6 地址出网 | 转发链显式丢弃 `br-lan → WAN` IPv6 流量，并联动关闭 LAN RA/DHCPv6 | `ipv6_block` / `campus_ipv6_block` |
| 客户端 DNS / DoH 旁路 | 硬编码 8.8.8.8、DoT 853、DoH 443、iCloud 私密中继绕过路由器 | 53 端口重定向到 `dnsmasq`、阻断 853、阻断公共 DoH 域名与解析器 443 IP、下发 Firefox/iCloud/DDR 禁用金丝雀 | `dns_redirect`、`doh_block`、`leak_block` |
| 上游明文 DNS 多系统特征 | 上游 DNS 同时看到 Apple、MIUI/Android、Windows 探测域名 | 内置 `https-dns-proxy`（默认阿里 DNS + 腾讯 DNSPod 双上游 DoH）加密路由器出站 DNS；校内例外域名（如 `edu.cn`）自动随 WAN DHCP 刷新直连校园 DNS | `upstream_doh`、`doh_bypass_domains` |
| 明文 HTTP User-Agent 混杂 | 手机/电脑 App 明文 HTTP 同时出现 Android / iPhone / Windows UA | 新增零依赖 Go 透明代理 `campus-uaproxy`（监听 `:10880`），改写外网 80/8080 明文 HTTP 的 `User-Agent` 并剥离 `Sec-CH-UA*` / `X-Requested-With`；非 HTTP（TLS/二进制/服务器先发包）自动零修改透传；自动绕过内网段与 `3.3.3.3` / `10.1.110.2` 认证地址；尊重「WiFi 仅内网」标记位 | `ua_rewrite`、`ua_preset`、`ua_ports` |
| QUIC / 发现协议 / NTP | UDP/443 QUIC、NetBIOS/SMB/SSDP/mDNS/LLMNR、ICMP 时间戳、多设备 NTP | QUIC 用 `reject` 触发浏览器毫秒级回退 TCP；封锁局域网发现协议与 ICMP 13/14；123 重定向到本机 `ntpd` | `quic_block`、`leak_block`、`ntp_redirect` |
| 并发突发与严格排查项 | 多设备叠加 SYN 突发、单机高并发流、STUN/WebRTC 探测、IGMP 多播 | 聚合 SYN 限速（默认 40/s 突发 100）；严格档追加每主机并发流上限（300）、STUN UDP 3478/5349/19302 阻断与 IGMP 阻断 | `synrate_*`、`flowcap_*`、`stun_block`、`igmp_block` |

## 安全防变砖与回退机制

1. **写入前校验**：`ctl apply-nft` 先用 `nft -c` 校验完整规则；若目标内核拒绝 `ct count` 动态集合或 `reset tcp option timestamp`，会自动逐项安全降级并写入提示到 LuCI，不中断原有防火墙。
2. **80 端口防黑洞**：`campus_uaproxy_redirect` 仅在 `campus-uaproxy` 进程确认在线时才写入 `nftables`；服务停止时自动移除重定向，绝不会导致明文 HTTP 断流。
3. **上游 DoH 防断网**：仅在 `https-dns-proxy` 确认启动运行后才切换 `dnsmasq` `noresolv=1`，并经 `dnsmasq --test` 校验后再重载；代理未就绪时自动保留普通上游 DNS。
4. **开机 `fw4guard` 兜底**：首刷脚本 `87-campus-antidetect` 早于 `89-campus-fw4guard` 执行，开机阶段由 `fw4guard` 做整表干跑验证。

## 未知检测方式的排查顺序

1. 进入 LuCI **「网络 → 防检测与诊断」**，确认自检表全部为绿色（重点核对流卸载关闭、`fw4guard` 正常、`campus-uaproxy` 与上游 DoH 运行中）。
2. 同时用手机与电脑正常上网几分钟，观察「明文 HTTP UA 改写」是否统计到多种系统原始 UA（Android/iOS/Windows）以及各规则链数据包计数增长。
3. 若默认「平衡推荐」仍触发限制：切换「严格档」或在 TTL 128 与 64 之间切换测试；若校园网绑定单机 MAC，可在「网络 → 校园网 MAC」克隆常用电脑 MAC（**注意：进入封禁冷却期后切勿反复重试或频繁换 MAC**）。
4. 若严格档下纯 HTTPS/微信使用仍被踢，说明检测点可能已上升到 TLS ClientHello（JA3/JA4）或微信/QQ/抖音私有协议层，纯路由器本地改包无法遮蔽加密载荷内部特征，需要配合外部加密隧道分流（配置中已预留 `ext_gate_enabled` / `ext_socks_upstream` 字段，参考 [anti-detection-reference.md](anti-detection-reference.md)）。

## 验证

- Go 单元测试与 `mipsle` 交叉编译：`cd cmd/campus-uaproxy && go test -v ./...`
- 控制脚本、配置校验、降级回退、LuCI 视图与镜像核对测试：`python3 tests/test_campus_antidetect.py`
- CI 在真实 Linux 网络命名空间中用 `nft -c` 同时校验默认规则集与严格全开（含 UA 重定向）规则集，并用 `unsquashfs` 核对 `campus-uaproxy` 为 `ELF 32-bit LSB MIPS` 可执行文件且镜像包含 `https-dns-proxy`。

> 实机验证边界：上述单元测试、交叉编译与 CI 规则校验已覆盖离线逻辑与语法；在 RM AC2100 真机与具体校园网环境上的实际拦截率、吞吐开销和反封禁效果仍需刷机实测确认。
