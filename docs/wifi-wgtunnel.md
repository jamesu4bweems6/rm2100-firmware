# WiFi 加密隧道（wifi-wgtunnel）

对应固件版本：v2.18.0。管理入口：LuCI **「网络 → WiFi 加密隧道」**；命令行：`/usr/libexec/wifi-wgtunnel/ctl`。

## 为什么做 Wi-Fi 独立加密隧道

在部分高校校园网环境中，仅用单台电脑（哪怕配合代理/VPN）可长期稳定在线，但只要手机连入同一路由器 Wi-Fi 并产生国内直连流量（系统探测、微信/小米/iOS 后台心跳、App TLS 指纹或移动行为画像），就容易触发「发现您当前网络环境存在代理行为，禁用认证 30 分钟」。

路由器本地改包（TTL/IP-ID/MSS）无法遮蔽 HTTPS 加密载荷与 TLS ClientHello（JA3/JA4）中的手机应用特征，而手机端又往往不想开启全局代理或反复配置规则。本模块直接在路由器内核层解决该问题：

- **有线电脑继续直连校园网**：保持已验证的单机稳定路径，打游戏、下大文件不经过中转服务器、不消耗服务器流量与带宽。
- **选中的 Wi-Fi 透明走 WireGuard 加密隧道**：连上该 SSID 的手机、平板等无线设备无需装任何 App 或配置代理，所有外网流量与 DNS 在路由器内核被封装进一条发往国内中转机（如国内轻量云 VPS 或家里公网宽带）的 WireGuard 加密 UDP 流。
- **校园网侧视角彻底收敛**：校园网出口只看到「一台有线电脑 + 一条标准 WireGuard UDP 隧道」，完全看不到任何手机 DNS、SNI、TLS 指纹或移动应用心跳；外层 WireGuard UDP 包同样受 `campus-antidetect` 统一为 `TTL=128`、顺序递增 `IP-ID` 与 `DSCP=CS0`。
- **内网互访与零泄漏保障**：访问路由器管理后台（`192.168.1.1`）、邻传（`:8080`）和同网段设备互访照常直通；默认开启 **Kill-Switch（断隧防泄漏）**，隧道断开或尚未握手时直接阻断选中 Wi-Fi 出校园网，绝不回退裸奔泄漏手机指纹。

## 服务端带宽与配置建议

- 仅转发手机、平板 Wi-Fi 流量，有线电脑完全不走隧道：
  - **2～5 Mbps**：满足 1～2 台手机日常聊天、刷短视频、浏览网页。
  - **10～30 Mbps（国内轻量云常见 200G～1T 月流量或峰值带宽）**：可流畅观看 1080P/4K 与快速下载 App 更新。
- 若家里已有带公网 IPv4（或 DDNS）的宽带与路由/NAS，也可直接用家里宽带做 WireGuard 服务端，零额外月费且天然国内家宽出口。

## 快速上手（约 3 分钟）

### 1. 在国内 VPS（Ubuntu / Debian）部署 WireGuard 服务端

```bash
apt update && apt install -y wireguard iptables
umask 077
wg genkey | tee /etc/wireguard/server.key | wg pubkey > /etc/wireguard/server.pub
cat /etc/wireguard/server.pub   # 记下服务端公钥，待会填到路由器
```

在云服务商控制台（安全组 / 防火墙）放行 **UDP 51820**（若校园网对 51820 限速或阻断，可改为 **UDP 443 / 1194 / 4500**）。

### 2. 在路由器 LuCI 配置并先测通隧道

1. 打开 LuCI **「网络 → WiFi 加密隧道」**。
2. 点击 **「生成新密钥对」**，复制生成的 **本机公钥**（或在下方展开「国内 VPS 服务端 3 分钟部署模板」，页面已自动填入路由器公钥）。
3. 把模板内容写入 VPS 的 `/etc/wireguard/wg0.conf`（把 `<服务端私钥...>` 替换为 `/etc/wireguard/server.key` 内容），然后启动服务端：

   ```bash
   wg-quick up wg0
   systemctl enable wg-quick@wg0
   ```

4. 回到路由器 LuCI 页面，填写 **服务端公钥**、**服务端地址（公网 IP 或 DDNS 域名）**、**服务端端口**（或直接粘贴现成客户端 `wg0.conf` 点「解析并填入下方表单」）。
5. 勾选 **「启用 WiFi WireGuard 隧道」** 与 **「断隧防泄漏（Kill-Switch）」**，点击 **「保存并应用」**。
6. 先不要急着切 Wi-Fi，点击页面顶部的 **「测试隧道连通性」**：看到绿色 **「隧道通畅（RTT xx ms）」** 后，再在 **「按 Wi-Fi 名称（SSID）分流」** 中开启手机所连 Wi-Fi 的开关。

> 建议：若希望电脑也接 Wi-Fi 且不走隧道，可在「网络 → 无线」里额外开一个专门给手机连的 SSID（例如 `MyWiFi-Phone`），只对手机专用 SSID 开启加密隧道。

## 技术架构与防冲突设计

| 层级 | 实现方式 | 说明 |
|---|---|---|
| 网桥入站打标 | `/etc/wifi-wgtunnel.nft` (`table bridge wifi_wgtunnel`, priority `-200`) | 复用 `kmod-nft-bridge`，为选中 SSID 的 AP 网口入站包按位或上标记 `0x10000000` |
| 标记位规划 | `0x40000000`=`wifi-lanonly`，`0x20000000`=`campus-uaproxy`（ct mark），`0x10000000`=`wifi-wgtunnel` | 三者独立互不冲突；若同一 SSID 同时设了「WiFi 仅内网」，仅内网（`filter - 20`）优先于隧道（`filter - 19`） |
| 策略路由 | OpenWrt `netifd` UCI：`network.wgtunnel`（`route_allowed_ips=0`）+ `route`（表 `210`）+ `rule`（`0x10000000/0x10000000 -> 210`, priority `100`） | 路由器本机（priority `0` `local` 表）和同网段二层互访不受影响；有线设备无标记走 `main` 主表直连校园网 |
| 零泄漏 DNS | `45-wifi-wgtunnel.nft` `wifi_wgtunnel_dns_dnat` (`dstnat + 2`) | 早于 `campus_dns_redirect`（`dstnat + 5`），将带 `0x10000000`（且非 `wifi-lanonly`）的 UDP/TCP 53 直接 DNAT 到 `tunnel_dns`（默认 `223.5.5.5`），经表 `210` 走 `wgtunnel` |
| 断隧 Kill-Switch | `45-wifi-wgtunnel.nft` `wifi_wgtunnel_killswitch` (`filter - 19`) | 拒绝带标记的 IPv6 外出，并在开启 Kill-Switch 时拒绝任何出口既不是 `br-lan` 也不是 `wgtunnel` 的转发包 |
| 防检测联动 | `campus-antidetect/ctl` | `postrouting`（TTL/IP-ID/DSCP/TS）与 `forward`（SYN 限速/DoT/QUIC/DoH/STUN）跳过 `oifname "wgtunnel"` 内层包，避免重复递增外层 IP-ID；`campus_dns_redirect` 与 `campus_uaproxy_redirect` 跳过带 `0x10000000` 标记的流量 |
| 安全与自保 | `0600` 权限 + `nft -c` 干跑 + `fw4guard` | 私钥与预共享密钥存 `/etc/config/wifi-wgtunnel`（`0600`），`ctl status` 永不回传明文私钥；写入前先 `nft -c` 校验，`89-campus-fw4guard` 开机校验失败时自动隔离 `/etc/wifi-wgtunnel.nft` 保 LAN 不断网 |

## 常用排障

1. **「测试隧道连通性」报「尚未完成 WireGuard 握手」**：
   - 检查云服务器安全组是否放行了对应的 **UDP** 端口（注意不是 TCP）。
   - 核对路由器「本机公钥」是否已正确写入 VPS `/etc/wireguard/wg0.conf` 的 `[Peer] PublicKey` 并重启了 `wg-quick@wg0`。
   - 若怀疑校园网封禁 UDP 51820，可将 VPS `ListenPort` 与路由器端口改为 `443`、`1194` 或 `4500`。
2. **已握手成功，但测不通 `223.5.5.5` 或手机网页打不开**：
   - 检查 VPS 是否开启了 IPv4 转发（`sysctl net.ipv4.ip_forward` 应为 `1`）及 `POSTROUTING MASQUERADE`、`FORWARD ACCEPT` 规则（注意云主机若使用 `ufw`/`firewalld` 需放行转发）。
   - 若部分 HTTPS 网页加载缓慢或卡住，适当把路由器上的 `MTU` 从 `1380` 调低至 `1320` 或 `1280`。
3. **重启或校园网重连后域名型 Endpoint 断线**：
   - `/etc/hotplug.d/iface/65-wifi-wgtunnel` 会在 WAN 恢复且握手超时（>180 秒）时自动调用 `ctl refresh-endpoint` 刷新域名解析。

## 验证

- 命令行控制引擎测试：`python3 tests/test_wifi_wgtunnel.py`（在 `dash`/`ash` 下以桩环境覆盖密钥生成、参数校验、UCI 网络与防火墙同步、DNS DNAT、Kill-Switch、Wi-Fi 未就绪保护、断隧清理、域名刷新与文件卫生）。
- LuCI 前端逻辑测试：`node tests/test_wifi_wgtunnel_web.cjs`（覆盖 `wg0.conf` 导入解析、状态徽章、SSID 冲突展示与服务端模板公钥自动填充）。
- CI 规则校验：在 Linux 网络命名空间用真实 `nft -c` 校验网桥规则以及 `10-campus-antidetect.nft` + `40-wifi-lanonly.nft` + `45-wifi-wgtunnel.nft` 合并规则集，并用 `unsquashfs` 核对 `kmod-wireguard`、`wireguard-tools`、`ip-tiny`、`usr/bin/wg` 及 `0600` 私钥配置权限。

> 实机验证边界：上述离线测试、规则干跑校验与镜像核验均已在 CI 覆盖；在 RM AC2100 真机连接真实国内 VPS 后的握手稳定性、吞吐率及多设备长期免封禁效果仍需刷机后实测确认。
