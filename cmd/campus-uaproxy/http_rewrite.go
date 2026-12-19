package main

import (
	"bufio"
	"bytes"
	"errors"
	"io"
	"net"
	"strconv"
	"strings"
	"time"
)

const (
	maxHeaderBytes = 64 * 1024
	maxChunkLine   = 8 * 1024
	peekTimeout    = 250 * time.Millisecond
)

type rewriteConfig struct {
	targetUA string
	fffMode  bool
	stripCH  bool
	idleWait time.Duration
	peekWait time.Duration
}

type rewriteHooks struct {
	onRewrite     func(origUA string)
	onPassthrough func()
}

var httpMethods = [][]byte{
	[]byte("GET "),
	[]byte("POST "),
	[]byte("HEAD "),
	[]byte("PUT "),
	[]byte("DELETE "),
	[]byte("OPTIONS "),
	[]byte("PATCH "),
	[]byte("TRACE "),
	[]byte("PROPFIND "),
	[]byte("REPORT "),
}

// isHTTPRequestPrefix returns true if b starts with a known HTTP/1.x request method.
// CONNECT is intentionally excluded so tunnel requests pass through unmodified.
func isHTTPRequestPrefix(b []byte) bool {
	for _, m := range httpMethods {
		if bytes.HasPrefix(b, m) {
			return true
		}
	}
	return false
}

// couldBeHTTPPrefix returns true if b is shorter than the longest method prefix
// and still matches a prefix of at least one method.
func couldBeHTTPPrefix(b []byte) bool {
	if len(b) == 0 {
		return true
	}
	for _, m := range httpMethods {
		if len(b) >= len(m) {
			if bytes.HasPrefix(b, m) {
				return true
			}
		} else if bytes.HasPrefix(m, b) {
			return true
		}
	}
	return false
}

func classifyUAFamily(ua string) string {
	l := strings.ToLower(strings.TrimSpace(ua))
	if l == "" {
		return "Other"
	}
	switch {
	case strings.Contains(l, "iphone") || strings.Contains(l, "ipad") ||
		strings.Contains(l, "ipod") || strings.Contains(l, "cfnetwork") ||
		strings.Contains(l, "darwin") && !strings.Contains(l, "macintosh"):
		return "iOS"
	case strings.Contains(l, "android") || strings.Contains(l, "dalvik") ||
		strings.Contains(l, "okhttp") || strings.Contains(l, "harmonyos") ||
		strings.Contains(l, "miui"):
		return "Android"
	case strings.Contains(l, "windows nt") || strings.Contains(l, "win64") ||
		strings.Contains(l, "wow64") || strings.Contains(l, "windows-update") ||
		strings.Contains(l, "microsoft-cryptoapi") || strings.Contains(l, "microsoft ncsi"):
		return "Windows"
	case strings.Contains(l, "macintosh") || strings.Contains(l, "mac os x"):
		return "macOS"
	case strings.Contains(l, "linux") || strings.Contains(l, "ubuntu") ||
		strings.Contains(l, "debian") || strings.Contains(l, "curl/") ||
		strings.Contains(l, "wget/"):
		return "Linux"
	default:
		return "Other"
	}
}

func shouldStripHeader(lowerName string) bool {
	switch lowerName {
	case "sec-ch-ua", "sec-ch-ua-mobile", "sec-ch-ua-platform",
		"sec-ch-ua-platform-version", "sec-ch-ua-model",
		"sec-ch-ua-full-version", "sec-ch-ua-full-version-list",
		"sec-ch-ua-arch", "sec-ch-ua-bitness", "x-requested-with":
		return true
	}
	return false
}

type parsedMeta struct {
	rewrittenHead []byte
	origUA        string
	hadUA         bool
	contentLength int64 // -1 if absent
	chunked       bool
	upgrade       bool
	ambiguousBody bool
}

// rewriteHTTPHead parses a raw HTTP/1.x request head (including terminating \r\n\r\n)
// and rewrites User-Agent / optional Client-Hints headers while preserving wire order.
func rewriteHTTPHead(raw []byte, cfg rewriteConfig) (parsedMeta, bool) {
	meta := parsedMeta{contentLength: -1}
	idx := bytes.Index(raw, []byte("\r\n\r\n"))
	if idx < 0 {
		return meta, false
	}
	headBytes := raw[:idx]
	lines := bytes.Split(headBytes, []byte("\r\n"))
	if len(lines) == 0 {
		return meta, false
	}
	// Validate request line: METHOD SP TARGET SP HTTP/1.x
	reqLine := lines[0]
	if !bytes.Contains(reqLine, []byte(" HTTP/1.")) {
		return meta, false
	}

	var out bytes.Buffer
	out.Grow(len(raw) + 128)
	out.Write(reqLine)
	out.WriteString("\r\n")

	var hasTE bool
	var teChunked bool
	var clCount int
	var hasCL bool

	for _, line := range lines[1:] {
		colon := bytes.IndexByte(line, ':')
		if colon <= 0 {
			// Folded or malformed line: preserve safely.
			out.Write(line)
			out.WriteString("\r\n")
			continue
		}
		name := string(line[:colon])
		lower := strings.ToLower(strings.TrimSpace(name))
		val := strings.TrimSpace(string(line[colon+1:]))

		switch lower {
		case "user-agent":
			meta.hadUA = true
			if meta.origUA == "" {
				meta.origUA = val
			}
			out.WriteString("User-Agent: ")
			if cfg.fffMode {
				n := len(val)
				if n < 1 {
					n = 1
				}
				out.Write(bytes.Repeat([]byte{'F'}, n))
			} else {
				out.WriteString(cfg.targetUA)
			}
			out.WriteString("\r\n")
			continue
		case "content-length":
			clCount++
			hasCL = true
			n, err := strconv.ParseInt(val, 10, 64)
			if err != nil || n < 0 {
				meta.ambiguousBody = true
			} else if clCount == 1 {
				meta.contentLength = n
			} else if meta.contentLength != n {
				meta.ambiguousBody = true
			}
		case "transfer-encoding":
			hasTE = true
			if strings.EqualFold(val, "chunked") {
				teChunked = true
			} else {
				meta.ambiguousBody = true
			}
		case "upgrade":
			if val != "" {
				meta.upgrade = true
			}
		default:
			if cfg.stripCH && shouldStripHeader(lower) {
				continue
			}
		}

		out.Write(line)
		out.WriteString("\r\n")
	}

	if hasTE && hasCL {
		meta.ambiguousBody = true
	}
	if hasTE && teChunked && !meta.ambiguousBody {
		meta.chunked = true
		meta.contentLength = -1
	}

	out.WriteString("\r\n")
	meta.rewrittenHead = out.Bytes()
	return meta, true
}

// readHTTPHead reads up to \r\n\r\n or maxHeaderBytes.
// Returns (data, foundEnd, err). On !foundEnd, data contains all bytes read so far.
func readHTTPHead(br *bufio.Reader) ([]byte, bool, error) {
	var buf bytes.Buffer
	for buf.Len() < maxHeaderBytes {
		line, err := br.ReadSlice('\n')
		if len(line) > 0 {
			buf.Write(line)
			if bytes.HasSuffix(buf.Bytes(), []byte("\r\n\r\n")) {
				return buf.Bytes(), true, nil
			}
		}
		if err != nil {
			if errors.Is(err, bufio.ErrBufferFull) {
				continue
			}
			return buf.Bytes(), false, err
		}
	}
	return buf.Bytes(), false, nil
}

// ReadSlice bounds memory even if a size extension or trailer never ends.
// The caller must consume the slice before the next buffered read.
func chunkLine(br *bufio.Reader) ([]byte, error) {
	line, err := br.ReadSlice('\n')
	if err != nil {
		return nil, err
	}
	if len(line) > maxChunkLine || !bytes.HasSuffix(line, []byte("\r\n")) {
		return nil, errors.New("invalid chunk line")
	}
	return line, nil
}

// copyChunkedBody forwards an HTTP/1.1 chunked request body from br to dst.
func copyChunkedBody(dst io.Writer, br *bufio.Reader) error {
	for {
		sizeLine, err := chunkLine(br)
		if err != nil {
			return err
		}
		trimmed := strings.TrimSpace(string(sizeLine))
		if semi := strings.IndexByte(trimmed, ';'); semi >= 0 {
			trimmed = strings.TrimSpace(trimmed[:semi])
		}
		chunkSize, err := strconv.ParseUint(trimmed, 16, 63)
		if err != nil {
			return errors.New("invalid chunk size")
		}
		if _, err := dst.Write(sizeLine); err != nil {
			return err
		}
		if chunkSize == 0 {
			remaining := maxHeaderBytes
			for {
				tline, err := chunkLine(br)
				if err != nil {
					return err
				}
				remaining -= len(tline)
				if remaining < 0 {
					return errors.New("chunk trailers too large")
				}
				if _, err := dst.Write(tline); err != nil {
					return err
				}
				if len(tline) == 2 {
					return nil
				}
			}
		}
		if _, err := io.CopyN(dst, br, int64(chunkSize)); err != nil {
			return err
		}
		var crlf [2]byte
		if _, err := io.ReadFull(br, crlf[:]); err != nil || crlf != [2]byte{'\r', '\n'} {
			return errors.New("invalid chunk terminator")
		}
		if _, err := dst.Write(crlf[:]); err != nil {
			return err
		}
	}
}

// Keep the absolute header deadline. During a streamed upload allow a full
// idle interval for each new socket read, including reads within one chunk.
type requestReader struct {
	conn net.Conn
	idle time.Duration
}

func (r *requestReader) Read(b []byte) (int, error) {
	if r.idle > 0 {
		if err := r.conn.SetReadDeadline(time.Now().Add(r.idle)); err != nil {
			return 0, err
		}
	}
	return r.conn.Read(b)
}

func closeWrite(c net.Conn) {
	if tc, ok := c.(interface{ CloseWrite() error }); ok {
		_ = tc.CloseWrite()
	}
}

// proxyStream handles client <-> upstream streaming.
// Server-to-client flows directly; client-to-server inspects HTTP/1.x heads and
// rewrites User-Agent headers, falling back to zero-modification splice on any
// non-HTTP, server-speaks-first, upgraded, or ambiguous traffic.
func proxyStream(client, upstream net.Conn, cfg rewriteConfig, hooks rewriteHooks) {
	if cfg.peekWait <= 0 {
		cfg.peekWait = peekTimeout
	}
	if cfg.idleWait <= 0 {
		cfg.idleWait = 60 * time.Second
	}

	done := make(chan struct{})
	go func() {
		defer close(done)
		_, _ = io.Copy(client, upstream)
		closeWrite(client)
	}()

	input := &requestReader{conn: client}
	br := bufio.NewReaderSize(input, maxChunkLine)
	firstReq := true

	spliceRest := func(prefix []byte) {
		_ = client.SetReadDeadline(time.Time{})
		if len(prefix) > 0 {
			if n := br.Buffered(); n > 0 {
				if extra, err := br.Peek(n); err == nil {
					combined := make([]byte, 0, len(prefix)+len(extra))
					combined = append(combined, prefix...)
					combined = append(combined, extra...)
					_, _ = br.Discard(n)
					prefix = combined
				}
			}
			if _, err := upstream.Write(prefix); err != nil {
				return
			}
		}
		_, _ = io.Copy(upstream, br)
	}

	for {
		if firstReq {
			_ = client.SetReadDeadline(time.Now().Add(cfg.peekWait))
		} else {
			_ = client.SetReadDeadline(time.Now().Add(cfg.idleWait))
		}

		// Read enough initial bytes to distinguish HTTP/1.x from binary protocols.
		var prefix []byte
		timedOut := false
		for len(prefix) < 9 {
			b, err := br.ReadByte()
			if err != nil {
				var ne net.Error
				if firstReq && errors.As(err, &ne) && ne.Timeout() {
					timedOut = true
					break
				}
				if len(prefix) > 0 {
					_, _ = upstream.Write(prefix)
				}
				closeWrite(upstream)
				<-done
				return
			}
			prefix = append(prefix, b)
			if isHTTPRequestPrefix(prefix) {
				break
			}
			if !couldBeHTTPPrefix(prefix) {
				break
			}
		}

		if timedOut || !isHTTPRequestPrefix(prefix) {
			if firstReq && hooks.onPassthrough != nil {
				hooks.onPassthrough()
			}
			spliceRest(prefix)
			break
		}

		// Confirmed HTTP method prefix; allow normal header read deadline.
		_ = client.SetReadDeadline(time.Now().Add(cfg.idleWait))
		rest, foundEnd, err := readHTTPHead(br)
		fullHead := append(prefix, rest...)
		if !foundEnd {
			if firstReq && hooks.onPassthrough != nil {
				hooks.onPassthrough()
			}
			if len(fullHead) > 0 {
				_, _ = upstream.Write(fullHead)
			}
			if err == nil {
				spliceRest(nil)
			}
			break
		}

		meta, ok := rewriteHTTPHead(fullHead, cfg)
		if !ok {
			if firstReq && hooks.onPassthrough != nil {
				hooks.onPassthrough()
			}
			spliceRest(fullHead)
			break
		}

		if hooks.onRewrite != nil {
			hooks.onRewrite(meta.origUA)
		}
		firstReq = false

		if _, err := upstream.Write(meta.rewrittenHead); err != nil {
			break
		}

		if meta.upgrade || meta.ambiguousBody {
			spliceRest(nil)
			break
		}

		if meta.chunked {
			input.idle = cfg.idleWait
			if err := copyChunkedBody(upstream, br); err != nil {
				break
			}
			input.idle = 0
			continue
		}

		if meta.contentLength > 0 {
			_ = client.SetReadDeadline(time.Time{})
			if _, err := io.CopyN(upstream, br, meta.contentLength); err != nil {
				break
			}
		}
	}

	closeWrite(upstream)
	<-done
}
