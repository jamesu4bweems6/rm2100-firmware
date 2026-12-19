# 防检测参考对照（v2.12.0 历史基线）

核对日期：2026-10-12。本地基线：campus-fix v2.12.0。
参考：[dc17c1a/campus-device-bypass](https://github.com/dc17c1a/campus-device-bypass)，
固定版本：[117cb6f38e36bcb5f5265be78430e73d61ae9e56](https://github.com/dc17c1a/campus-device-bypass/tree/117cb6f38e36bcb5f5265be78430e73d61ae9e56)。

下文的“当前固件”和“当前源码”均指核对时的 v2.12.0。v2.17.0 已调整防火墙、DNS 和 HTTP 代理，现行功能及验证方法见[诊断中心说明](campus-antidetect.md)。参考文档中描述的检测能力尚未在本校验证。

## v2.12.0 覆盖与缺口

| 项目 | 当前固件 | 参考方案 / 可借鉴内容 |
|---|---|---|
| TTL、IP-ID、DSCP | `10-campus-ttl-fix.nft` 统一 TTL=128、递增 IP-ID、DSCP=CS0 | 参考出口采用 TTL=64、部分包 IP-ID=0；应按出口整体特征评估，不能只替换两个数值 |
| DNS、NTP | 53 重定向到 dnsmasq，123 到本机 ntpd，853 阻断 | 参考还采用 DoH 上游和客户端 DoH 名单；当前普通上游 DNS 的查询域名仍可被上游观察 |
| QUIC、IPv6 | 转发链阻断 UDP/443，LAN 关闭 RA/DHCPv6 | 参考对受管网段显式阻断 IPv6；停止下发 IPv6 配置不等同于阻断已有或手动配置的 IPv6 转发 |
| TCP 指纹、时间戳 | MSS clamp；sysctl 只配置路由器自身 TCP 栈 | 参考经 UA3F/代理重建 TCP；目前转发终端的窗口、选项、时间戳没有完整归一 |
| HTTP UA | 认证请求采用统一 UA；不改写 LAN 应用请求 | UA3F 示例针对明文 HTTP，可单独评估；HTTPS UA 与 App 流量不由浏览器扩展全量覆盖 |
| TLS ClientHello | 没有归一或隧道遮蔽 | 参考通过分流和隧道减少校园侧可见的应用特征；TCP 重建不自动改变 TLS 握手 |
| 微信、QQ 私有协议 | 没有首包协议分类 | gate 检查 MMTLS/OICQ/MSF 等首包特征，解决仅靠域名规则难以匹配的流量 |
| UDP、STUN | 没有应用级分流；SYN 限速只约束 TCP 新建连接 | 参考 gate 提供 UDP 分类与 SOCKS5-UDP 中继，应验证隧道 UDP 能力及失败行为 |
| Portal 与封禁冷却 | 已有认证浏览器会话形态、冷却持久化和重试闸门 | 参考 gate 属于数据面，不能替代本校 Portal 认证与冷却处理 |

依据：[参考 README](https://github.com/dc17c1a/campus-device-bypass/blob/117cb6f38e36bcb5f5265be78430e73d61ae9e56/README.md)、
[下游代理接入说明](https://github.com/dc17c1a/campus-device-bypass/blob/117cb6f38e36bcb5f5265be78430e73d61ae9e56/deploy/sing-box/README.md)。

## 接入时必须区分的边界

1. **拓扑需要改写**：参考使用 `br-iot` 作为受管接口、`br-lan` 作为上游，本项目 `br-lan` 是内网桥。不能原样复制接口、网段和网关；需按实际 WAN/PPPoE 设备限定规则，并保留 LAN 管理、邻传和内网测速路径。
2. **先验证出口，再接管流量**：gate 依赖普通与强制代理两个下游入口，以及可用的加密隧道。`proxy` 失败不回退直连；`pass` 表示交给下游决定去向，不能解读成最终直连。重定向到未启动的监听端口会断流。
3. **UDP TPROXY 有额外依赖**：需要内核模块、mark、策略路由和代理入站配套；检查与现有 fw4 规则的优先级、DNS/NTP 重定向及代理自身出口的防环条件。
4. **检查流量卸载**：本地 overlay 未显式设置软件/硬件 flow offloading。flowtable 快速路径会绕过后续常规转发 hook；先检查实机设置和计数器，再评估关闭卸载的吞吐代价。参考：[nft 接入说明](https://github.com/dc17c1a/campus-device-bypass/blob/117cb6f38e36bcb5f5265be78430e73d61ae9e56/deploy/nftables/README.md)、[Linux flowtable 文档](https://docs.kernel.org/networking/nf_flowtable.html)。
5. **TCP、TLS、HTTP 分开验证**：路由器的 `tcp_timestamps` sysctl 不会改写转发终端的 TCP 时间戳。SOCKS5 重建 TCP 但原样转发 TLS 字节时，终端 ClientHello 仍被保留；代理自身外层 TLS 指纹设置不统一内层 HTTPS 指纹。UA 扩展也只改 HTTP 头。依据：[Linux IP sysctl](https://docs.kernel.org/networking/ip-sysctl.html)、[TLS 1.3 握手与记录协议](https://www.rfc-editor.org/rfc/rfc8446.html)。
6. **IP-ID 不能忽略分片**：RFC 6864 的原子包是 DF=1、MF=0、offset=0，此时固定 ID 可以合法。参考规则 `ip frag-off & 0x3fff == 0` 仅检查 MF/offset，没有要求 DF=1，仍包含后续可分片的包；当前递增规则也未显式排除已有分片。两种实现都需要专项验证，不能宣称任意置零安全或递增必然模拟 Windows。依据：[参考规则源码](https://github.com/dc17c1a/campus-device-bypass/blob/117cb6f38e36bcb5f5265be78430e73d61ae9e56/deploy/nftables/32-egress-fingerprint.nft)、[RFC 6864 §4、§5.3.1](https://www.rfc-editor.org/rfc/rfc6864.html)。
7. **UA3F 示例需要裁剪**：示例包含具体 App UA、NFQUEUE 和 desync 相关设置，应逐项评估，不能直接当成本固件默认配置；它关闭 MITM，不能据此声称能改写 HTTPS UA。见 [ua3f.example](https://github.com/dc17c1a/campus-device-bypass/blob/117cb6f38e36bcb5f5265be78430e73d61ae9e56/deploy/ua3f/ua3f.example)。

RM2100 只有 128 MB RAM / 16 MB flash，参考的 gate、UA3F、代理核心及隧道需测量总内存、二进制大小和吞吐。交叉编译需针对 MT7621 的 Linux MIPS little-endian 目标核对工具链与 ABI，参考提供的 arm64 产物不能直接运行。

## 后续实施与验证顺序

1. **建立实机基线**：记录 `uci show firewall`、`fw4 print`、现有链计数、出口抓包和认证/封禁时间；保留卸载状态及流量类型，避免仅凭“代理行为”文案推定检测算法。可用下面的只读命令起步：

   ```sh
   uci -q get firewall.@defaults[0].flow_offloading
   uci -q get firewall.@defaults[0].flow_offloading_hw
   nft list chain inet fw4 campus_ttl_postrouting
   nft list chain inet fw4 campus_ipid_postrouting
   nft list chain inet fw4 campus_synrate
   logread -e campus-auth
   ```

   UCI 返回空值时还需核对实际加载的规则，不能据此确认卸载关闭。

2. **先验证现有网络层规则**：确认真实出口范围、卸载、分片及 IPv6 路径；fw4guard 的 dry-run 能检查加载错误，不能证明转发语义正确或防检测有效。
3. **应用层作为可选组件试接入**：先独立验证下游出口，再只接管一个测试终端；补齐无域名 TCP、短读/静默首包、UDP 中继、代理失败不直连、服务重启和名单更新的验证。DoH 名单先观察命中，避免直接全封 443。
4. **回归局域网与资源占用**：测试 Portal 认证、LAN DHCP、邻传 WebRTC/STUN、内网测速及路由器管理；故障回滚须覆盖代理、策略路由和 nft 规则，而非只停 gate。扩展前记录内存峰值、吞吐和失败率。

当前文档未提供可直接部署的完整配置；上述内容是实施条件与待验证项。隧道仍有可观察的流量大小、时序与并发形态，不能承诺避免所有封禁。
