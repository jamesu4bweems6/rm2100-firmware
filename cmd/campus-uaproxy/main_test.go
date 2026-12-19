package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func startTestProxy(t *testing.T, targetAddr string, cfg rewriteConfig) (string, *statsTracker, func()) {
	t.Helper()
	host, portStr, err := net.SplitHostPort(targetAddr)
	if err != nil {
		t.Fatal(err)
	}
	var port int
	_, _ = fmt.Sscanf(portStr, "%d", &port)
	targetIP := net.ParseIP(host)

	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	stats := newStatsTracker(ln.Addr().String(), cfg.targetUA, cfg.fffMode)
	srv := &proxyServer{
		cfg:        cfg,
		dialer:     net.Dialer{Timeout: 3 * time.Second},
		stats:      stats,
		sem:        make(chan struct{}, 64),
		resolveDst: func(*net.TCPConn) (net.IP, int, error) { return targetIP, port, nil },
		allowLocal: true,
	}

	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go srv.handleConn(c.(*net.TCPConn))
		}
	}()

	return ln.Addr().String(), stats, func() { _ = ln.Close() }
}

func TestRewriteSingleAndKeepAliveHTTP(t *testing.T) {
	var mu sync.Mutex
	var gotUAs []string
	var gotCH []string
	var gotBodies []string

	backend := http.Server{
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			body, _ := io.ReadAll(r.Body)
			mu.Lock()
			gotUAs = append(gotUAs, r.Header.Get("User-Agent"))
			gotCH = append(gotCH, r.Header.Get("Sec-CH-UA")+"|"+r.Header.Get("X-Requested-With"))
			gotBodies = append(gotBodies, string(body))
			mu.Unlock()
			w.Header().Set("Content-Length", "2")
			_, _ = w.Write([]byte("ok"))
		}),
	}
	bln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer bln.Close()
	go func() { _ = backend.Serve(bln) }()

	targetUA := "Mozilla/5.0 (Windows NT 10.0; Win64; x64) TestBrowser/1.0"
	proxyAddr, stats, stop := startTestProxy(t, bln.Addr().String(), rewriteConfig{
		targetUA: targetUA,
		stripCH:  true,
		peekWait: 200 * time.Millisecond,
		idleWait: 5 * time.Second,
	})
	defer stop()

	conn, err := net.Dial("tcp4", proxyAddr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	br := bufio.NewReader(conn)

	// Request 1: GET from Android UA with Client Hints
	req1 := "GET /one HTTP/1.1\r\n" +
		"Host: example.com\r\n" +
		"User-Agent: Dalvik/2.1.0 (Linux; U; Android 14; Pixel 8)\r\n" +
		"Sec-CH-UA: \"Android WebView\";v=\"130\"\r\n" +
		"X-Requested-With: com.example.app\r\n" +
		"\r\n"
	if _, err := conn.Write([]byte(req1)); err != nil {
		t.Fatal(err)
	}
	resp1, err := http.ReadResponse(br, nil)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = io.ReadAll(resp1.Body)
	resp1.Body.Close()

	// Request 2: POST with Content-Length from iOS UA on SAME keep-alive connection
	req2 := "POST /two HTTP/1.1\r\n" +
		"Host: example.com\r\n" +
		"User-Agent: Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)\r\n" +
		"Content-Length: 11\r\n" +
		"\r\n" +
		"hello-world"
	if _, err := conn.Write([]byte(req2)); err != nil {
		t.Fatal(err)
	}
	resp2, err := http.ReadResponse(br, nil)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = io.ReadAll(resp2.Body)
	resp2.Body.Close()

	// Request 3: POST with Transfer-Encoding: chunked from Windows UA
	req3 := "POST /three HTTP/1.1\r\n" +
		"Host: example.com\r\n" +
		"User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64)\r\n" +
		"Transfer-Encoding: chunked\r\n" +
		"Connection: close\r\n" +
		"\r\n" +
		"5\r\nchunk\r\n" +
		"4\r\n-end\r\n" +
		"0\r\n\r\n"
	if _, err := conn.Write([]byte(req3)); err != nil {
		t.Fatal(err)
	}
	resp3, err := http.ReadResponse(br, nil)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = io.ReadAll(resp3.Body)
	resp3.Body.Close()

	mu.Lock()
	defer mu.Unlock()
	if len(gotUAs) != 3 {
		t.Fatalf("expected 3 requests, got %d", len(gotUAs))
	}
	for i, ua := range gotUAs {
		if ua != targetUA {
			t.Errorf("req %d UA = %q, want %q", i+1, ua, targetUA)
		}
	}
	if gotCH[0] != "|" {
		t.Errorf("expected Sec-CH-UA and X-Requested-With stripped, got %q", gotCH[0])
	}
	if gotBodies[1] != "hello-world" || gotBodies[2] != "chunk-end" {
		t.Errorf("unexpected bodies: %#v", gotBodies)
	}

	snap := stats.snapshot(true)
	if snap.HTTPRewritten != 3 || snap.UniqueUAs != 3 {
		t.Errorf("unexpected stats: rewritten=%d unique=%d", snap.HTTPRewritten, snap.UniqueUAs)
	}
	if snap.UAFamilies["Android"] != 1 || snap.UAFamilies["iOS"] != 1 || snap.UAFamilies["Windows"] != 1 {
		t.Errorf("unexpected families: %#v", snap.UAFamilies)
	}
}

func TestFFFModePreservesLength(t *testing.T) {
	orig := "Dalvik/2.1.0 (Linux; U; Android 14)"
	raw := []byte("GET / HTTP/1.1\r\nHost: a.com\r\nUser-Agent: " + orig + "\r\n\r\n")
	meta, ok := rewriteHTTPHead(raw, rewriteConfig{fffMode: true, stripCH: true})
	if !ok {
		t.Fatal("rewriteHTTPHead failed")
	}
	wantLine := "User-Agent: " + strings.Repeat("F", len(orig)) + "\r\n"
	if !bytes.Contains(meta.rewrittenHead, []byte(wantLine)) {
		t.Fatalf("expected %q in %q", wantLine, string(meta.rewrittenHead))
	}
}

func TestNonHTTPBinaryPassthrough(t *testing.T) {
	// Echo server for arbitrary binary traffic (e.g. TLS ClientHello on port 80)
	eln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer eln.Close()
	go func() {
		c, err := eln.Accept()
		if err != nil {
			return
		}
		defer c.Close()
		_, _ = io.Copy(c, c)
	}()

	proxyAddr, stats, stop := startTestProxy(t, eln.Addr().String(), rewriteConfig{
		targetUA: defaultWindowsUA,
		peekWait: 150 * time.Millisecond,
	})
	defer stop()

	conn, err := net.Dial("tcp4", proxyAddr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()

	payload := []byte{0x16, 0x03, 0x01, 0x00, 0x10, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff}
	if _, err := conn.Write(payload); err != nil {
		t.Fatal(err)
	}
	_ = conn.(*net.TCPConn).CloseWrite()
	got, err := io.ReadAll(conn)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got, payload) {
		t.Fatalf("binary payload altered: got %x want %x", got, payload)
	}
	if stats.passthrough.Load() != 1 || stats.httpRewritten.Load() != 0 {
		t.Fatalf("unexpected stats: passthrough=%d rewritten=%d", stats.passthrough.Load(), stats.httpRewritten.Load())
	}
}

func TestServerSpeaksFirstPassthrough(t *testing.T) {
	sln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer sln.Close()
	go func() {
		c, err := sln.Accept()
		if err != nil {
			return
		}
		defer c.Close()
		_, _ = c.Write([]byte("SSH-2.0-TestBanner\r\n"))
		buf := make([]byte, 4)
		if _, err := io.ReadFull(c, buf); err != nil {
			return
		}
		_, _ = c.Write(buf)
	}()

	proxyAddr, stats, stop := startTestProxy(t, sln.Addr().String(), rewriteConfig{
		targetUA: defaultWindowsUA,
		peekWait: 80 * time.Millisecond,
	})
	defer stop()

	conn, err := net.Dial("tcp4", proxyAddr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()

	br := bufio.NewReader(conn)
	banner, err := br.ReadString('\n')
	if err != nil {
		t.Fatal(err)
	}
	if banner != "SSH-2.0-TestBanner\r\n" {
		t.Fatalf("unexpected banner %q", banner)
	}
	// Wait past peekWait so the timeout passthrough path is exercised.
	time.Sleep(110 * time.Millisecond)
	_, _ = conn.Write([]byte("ping"))
	reply := make([]byte, 4)
	if _, err := io.ReadFull(br, reply); err != nil {
		t.Fatal(err)
	}
	if string(reply) != "ping" {
		t.Fatalf("unexpected echo %q", string(reply))
	}
	if stats.passthrough.Load() != 1 {
		t.Fatalf("expected passthrough=1, got %d", stats.passthrough.Load())
	}
}

func TestWebSocketUpgradeSplice(t *testing.T) {
	wln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer wln.Close()

	var seenUA string
	go func() {
		c, err := wln.Accept()
		if err != nil {
			return
		}
		defer c.Close()
		br := bufio.NewReader(c)
		req, err := http.ReadRequest(br)
		if err != nil {
			return
		}
		seenUA = req.Header.Get("User-Agent")
		_, _ = c.Write([]byte("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"))
		_, _ = io.Copy(c, br)
	}()

	targetUA := "Mozilla/5.0 (Windows NT 10.0; Win64; x64) WSBrowser/1.0"
	proxyAddr, _, stop := startTestProxy(t, wln.Addr().String(), rewriteConfig{
		targetUA: targetUA,
		peekWait: 150 * time.Millisecond,
	})
	defer stop()

	conn, err := net.Dial("tcp4", proxyAddr)
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	_, _ = conn.Write([]byte("GET /ws HTTP/1.1\r\nHost: ws.example\r\nUser-Agent: iPhoneApp/1.0\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"))
	br := bufio.NewReader(conn)
	head, ok, err := readHTTPHead(br)
	if err != nil || !ok || !bytes.Contains(head, []byte("101 Switching Protocols")) {
		t.Fatalf("bad upgrade response: ok=%v err=%v head=%q", ok, err, string(head))
	}
	_, _ = conn.Write([]byte("frame-data"))
	_ = conn.(*net.TCPConn).CloseWrite()
	echoed, _ := io.ReadAll(br)
	if string(echoed) != "frame-data" {
		t.Fatalf("websocket splice failed: got %q", string(echoed))
	}
	if seenUA != targetUA {
		t.Fatalf("upgrade UA not rewritten: got %q want %q", seenUA, targetUA)
	}
}

func TestBlockedTargetGuard(t *testing.T) {
	blocked := []string{"127.0.0.1", "10.1.110.2", "192.168.1.1", "172.16.0.1", "169.254.1.1", "100.64.0.1", "3.3.3.3", "224.0.0.1"}
	for _, s := range blocked {
		if !isBlockedTarget(net.ParseIP(s)) {
			t.Errorf("expected %s blocked", s)
		}
	}
	allowed := []string{"1.1.1.1", "93.184.216.34", "223.5.5.5"}
	for _, s := range allowed {
		if isBlockedTarget(net.ParseIP(s)) {
			t.Errorf("expected %s allowed", s)
		}
	}
}

func TestStatsAtomicWriteAndSanitizeUA(t *testing.T) {
	if got := sanitizeUA("Mozilla/5.0\r\nEvil: 1"); got != "Mozilla/5.0Evil: 1" {
		t.Fatalf("sanitizeUA did not strip CRLF: %q", got)
	}
	if got := sanitizeUA("   "); got != defaultWindowsUA {
		t.Fatalf("blank UA should fallback to default, got %q", got)
	}

	dir := t.TempDir()
	path := filepath.Join(dir, "stats.json")
	st := newStatsTracker("0.0.0.0:10880", defaultWindowsUA, false)
	st.recordRewrite("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)")
	st.passthrough.Add(2)
	if err := st.writeFile(path, true); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var snap statsSnapshot
	if err := json.Unmarshal(raw, &snap); err != nil {
		t.Fatal(err)
	}
	if !snap.Running || snap.HTTPRewritten != 1 || snap.Passthrough != 2 || snap.UAFamilies["iOS"] != 1 {
		t.Fatalf("unexpected snapshot: %+v", snap)
	}
}
