package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"net"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"
)

const defaultWindowsUA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

type statsTracker struct {
	startedAt int64
	listen    string
	targetUA  string
	fffMode   bool

	connsTotal    atomic.Int64
	connsActive   atomic.Int64
	httpRewritten atomic.Int64
	passthrough   atomic.Int64
	errors        atomic.Int64

	mu         sync.Mutex
	families   map[string]int64
	uniqueSeen map[string]struct{}
}

func newStatsTracker(listen, targetUA string, fffMode bool) *statsTracker {
	return &statsTracker{
		startedAt:  time.Now().Unix(),
		listen:     listen,
		targetUA:   targetUA,
		fffMode:    fffMode,
		families:   map[string]int64{"Windows": 0, "Android": 0, "iOS": 0, "macOS": 0, "Linux": 0, "Other": 0},
		uniqueSeen: make(map[string]struct{}),
	}
}

func (s *statsTracker) recordRewrite(origUA string) {
	s.httpRewritten.Add(1)
	fam := classifyUAFamily(origUA)
	s.mu.Lock()
	s.families[fam]++
	if trimmed := strings.TrimSpace(origUA); trimmed != "" && len(s.uniqueSeen) < 256 {
		s.uniqueSeen[trimmed] = struct{}{}
	}
	s.mu.Unlock()
}

type statsSnapshot struct {
	Running       bool             `json:"running"`
	PID           int              `json:"pid"`
	StartedAt     int64            `json:"started_at"`
	UpdatedAt     int64            `json:"updated_at"`
	Listen        string           `json:"listen"`
	TargetUA      string           `json:"target_ua"`
	FFFMode       bool             `json:"fff_mode"`
	ConnsTotal    int64            `json:"conns_total"`
	ConnsActive   int64            `json:"conns_active"`
	HTTPRewritten int64            `json:"http_rewritten"`
	Passthrough   int64            `json:"passthrough"`
	Errors        int64            `json:"errors"`
	UniqueUAs     int              `json:"unique_uas"`
	UAFamilies    map[string]int64 `json:"ua_families"`
}

func (s *statsTracker) snapshot(running bool) statsSnapshot {
	s.mu.Lock()
	fams := make(map[string]int64, len(s.families))
	for k, v := range s.families {
		fams[k] = v
	}
	uniq := len(s.uniqueSeen)
	s.mu.Unlock()

	return statsSnapshot{
		Running:       running,
		PID:           os.Getpid(),
		StartedAt:     s.startedAt,
		UpdatedAt:     time.Now().Unix(),
		Listen:        s.listen,
		TargetUA:      s.targetUA,
		FFFMode:       s.fffMode,
		ConnsTotal:    s.connsTotal.Load(),
		ConnsActive:   s.connsActive.Load(),
		HTTPRewritten: s.httpRewritten.Load(),
		Passthrough:   s.passthrough.Load(),
		Errors:        s.errors.Load(),
		UniqueUAs:     uniq,
		UAFamilies:    fams,
	}
}

func (s *statsTracker) writeFile(path string, running bool) error {
	if path == "" {
		return nil
	}
	data, err := json.Marshal(s.snapshot(running))
	if err != nil {
		return err
	}
	data = append(data, '\n')
	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0755); err != nil {
		return err
	}
	tmp := fmt.Sprintf("%s.%d.tmp", path, os.Getpid())
	if err := os.WriteFile(tmp, data, 0644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func sanitizeUA(ua string) string {
	ua = strings.TrimSpace(ua)
	var b strings.Builder
	for i := 0; i < len(ua); i++ {
		c := ua[i]
		if c >= 0x20 && c <= 0x7e {
			b.WriteByte(c)
		}
	}
	res := strings.TrimSpace(b.String())
	if res == "" {
		return defaultWindowsUA
	}
	if len(res) > 512 {
		res = res[:512]
	}
	return res
}

// isBlockedTarget guards against redirect loops, local services, and campus portal IPs.
func isBlockedTarget(ip net.IP) bool {
	ip4 := ip.To4()
	if ip4 == nil {
		return true
	}
	if ip4.IsLoopback() || ip4.IsPrivate() || ip4.IsLinkLocalUnicast() ||
		ip4.IsLinkLocalMulticast() || ip4.IsMulticast() || ip4.IsUnspecified() {
		return true
	}
	// RFC 6598 CGNAT 100.64.0.0/10
	if ip4[0] == 100 && ip4[1] >= 64 && ip4[1] <= 127 {
		return true
	}
	// Campus portal entry IP 3.3.3.3
	if ip4[0] == 3 && ip4[1] == 3 && ip4[2] == 3 && ip4[3] == 3 {
		return true
	}
	// Reserved 240.0.0.0/4
	if ip4[0] >= 240 {
		return true
	}
	return false
}

type proxyServer struct {
	cfg        rewriteConfig
	dialer     net.Dialer
	stats      *statsTracker
	sem        chan struct{}
	resolveDst func(*net.TCPConn) (net.IP, int, error)
	allowLocal bool
}

func (p *proxyServer) handleConn(c *net.TCPConn) {
	defer c.Close()
	select {
	case p.sem <- struct{}{}:
		defer func() { <-p.sem }()
	default:
		p.stats.errors.Add(1)
		return
	}

	p.stats.connsTotal.Add(1)
	p.stats.connsActive.Add(1)
	defer p.stats.connsActive.Add(-1)

	ip, port, err := p.resolveDst(c)
	if err != nil {
		p.stats.errors.Add(1)
		return
	}
	if !p.allowLocal && isBlockedTarget(ip) {
		p.stats.errors.Add(1)
		return
	}

	dst := net.JoinHostPort(ip.String(), fmt.Sprintf("%d", port))
	upstream, err := p.dialer.Dial("tcp4", dst)
	if err != nil {
		p.stats.errors.Add(1)
		return
	}
	defer upstream.Close()

	_ = c.SetNoDelay(true)
	if ut, ok := upstream.(*net.TCPConn); ok {
		_ = ut.SetNoDelay(true)
	}

	proxyStream(c, upstream, p.cfg, rewriteHooks{
		onRewrite:     p.stats.recordRewrite,
		onPassthrough: func() { p.stats.passthrough.Add(1) },
	})
}

func main() {
	listen := flag.String("listen", "0.0.0.0:10880", "TCP listen address for redirected HTTP traffic")
	ua := flag.String("ua", defaultWindowsUA, "Target User-Agent header value")
	fff := flag.Bool("fff", false, "Use UA2F-compatible same-length F-mask instead of fixed UA")
	stripCH := flag.Bool("strip-ch", true, "Strip Sec-CH-UA* and X-Requested-With headers on cleartext HTTP")
	statsPath := flag.String("stats", "/tmp/campus-uaproxy.json", "Path to atomic JSON stats file")
	maxConns := flag.Int("max-conns", 512, "Maximum concurrent proxied connections")
	dialTimeout := flag.Duration("dial-timeout", 8*time.Second, "Upstream TCP dial timeout")
	mark := flag.Int("mark", 0, "Optional SO_MARK on upstream sockets (reserved for tunnel routing)")
	checkDNS := flag.String("check-dns", "", "Check local DNS proxy ports and print the working ports, then exit")
	flag.Parse()

	if *checkDNS != "" {
		ports := healthyDNSPorts(*checkDNS, 2*time.Second)
		if len(ports) == 0 {
			os.Exit(1)
		}
		fmt.Println(strings.Join(ports, " "))
		return
	}

	targetUA := sanitizeUA(*ua)
	if *maxConns < 16 {
		*maxConns = 16
	}

	ln, err := net.Listen("tcp4", *listen)
	if err != nil {
		log.Fatalf("listen %s: %v", *listen, err)
	}

	stats := newStatsTracker(*listen, targetUA, *fff)
	_ = stats.writeFile(*statsPath, true)

	srv := &proxyServer{
		cfg: rewriteConfig{
			targetUA: targetUA,
			fffMode:  *fff,
			stripCH:  *stripCH,
			idleWait: 60 * time.Second,
			peekWait: peekTimeout,
		},
		dialer: net.Dialer{
			Timeout:   *dialTimeout,
			KeepAlive: 30 * time.Second,
			Control:   makeDialControl(*mark),
		},
		stats:      stats,
		sem:        make(chan struct{}, *maxConns),
		resolveDst: getOriginalDst,
	}

	stopCh := make(chan os.Signal, 2)
	signal.Notify(stopCh, syscall.SIGINT, syscall.SIGTERM)
	flushCh := make(chan os.Signal, 2)
	notifyFlushSignal(flushCh)

	doneStats := make(chan struct{})
	go func() {
		ticker := time.NewTicker(5 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ticker.C:
				_ = stats.writeFile(*statsPath, true)
			case <-flushCh:
				_ = stats.writeFile(*statsPath, true)
			case <-doneStats:
				return
			}
		}
	}()

	go func() {
		<-stopCh
		_ = ln.Close()
	}()

	log.Printf("campus-uaproxy listening on %s (fff=%v strip_ch=%v max_conns=%d)", *listen, *fff, *stripCH, *maxConns)

	for {
		conn, err := ln.Accept()
		if err != nil {
			if strings.Contains(err.Error(), "use of closed") {
				break
			}
			time.Sleep(50 * time.Millisecond)
			continue
		}
		if tc, ok := conn.(*net.TCPConn); ok {
			go srv.handleConn(tc)
		} else {
			_ = conn.Close()
		}
	}

	close(doneStats)
	_ = stats.writeFile(*statsPath, false)
}
