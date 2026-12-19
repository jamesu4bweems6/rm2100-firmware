package main

import (
	"bufio"
	"bytes"
	"encoding/binary"
	"io"
	"net"
	"strings"
	"testing"
	"time"
)

func TestChunkedMetadataBounds(t *testing.T) {
	for name, input := range map[string]string{
		"extension":      "1;" + strings.Repeat("x", maxChunkLine) + "\r\na\r\n0\r\n\r\n",
		"trailer":        "0\r\nX: " + strings.Repeat("x", maxChunkLine) + "\r\n\r\n",
		"all trailers":   "0\r\n" + strings.Repeat("X: 123\r\n", maxHeaderBytes/8) + "\r\n",
		"bad terminator": "2\r\nabxx0\r\n\r\n",
		"oversized":      "ffffffffffffffff\r\n",
	} {
		t.Run(name, func(t *testing.T) {
			br := bufio.NewReaderSize(strings.NewReader(input), maxChunkLine)
			if copyChunkedBody(io.Discard, br) == nil {
				t.Fatal("accepted malformed or oversized chunk metadata")
			}
		})
	}
	// Reject a line before reading the entire input.
	source := strings.NewReader(strings.Repeat("1", 4*maxChunkLine))
	err := copyChunkedBody(io.Discard, bufio.NewReaderSize(source, maxChunkLine))
	if err == nil || source.Len() < 3*maxChunkLine {
		t.Fatalf("unbounded read: remaining=%d err=%v", source.Len(), err)
	}
	input := "3;ext=test\r\nabc\r\n0\r\nX-Trailer: yes\r\n\r\n"
	var dst bytes.Buffer
	br := bufio.NewReader(strings.NewReader(input + "GET /next"))
	if err := copyChunkedBody(&dst, br); err != nil || dst.String() != input {
		t.Fatalf("chunk or trailer altered: %q, %v", dst.String(), err)
	}
	rest, _ := io.ReadAll(br)
	if string(rest) != "GET /next" {
		t.Fatalf("consumed following request: %q", rest)
	}
}

func TestChunkedIdleDeadline(t *testing.T) {
	for _, stall := range []bool{false, true} {
		client, writer := net.Pipe()
		upstream, reader := net.Pipe()
		deadline := time.Now().Add(4 * time.Second)
		_ = writer.SetDeadline(deadline)
		_ = reader.SetDeadline(deadline)
		go func() {
			defer client.Close()
			defer upstream.Close()
			proxyStream(client, upstream, rewriteConfig{idleWait: 300 * time.Millisecond, peekWait: time.Second}, rewriteHooks{})
		}()
		head := "POST / HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n"
		if _, err := io.WriteString(writer, head+"5\r\n"); err != nil {
			t.Fatal(err)
		}
		buf := make([]byte, len(head)+3)
		if _, err := io.ReadFull(reader, buf); err != nil {
			t.Fatal(err)
		}
		if stall {
			// net.Pipe has no CloseWrite, so unblock the server-to-client copy.
			reader.Close()
			if _, err := writer.Read(buf); err != io.EOF {
				t.Fatalf("stalled body did not time out: %v", err)
			}
		} else {
			for _, part := range []string{"a", "b", "c", "d", "e\r\n", "0\r\n\r\n"} {
				time.Sleep(85 * time.Millisecond)
				if _, err := io.WriteString(writer, part); err != nil {
					t.Fatalf("active upload prematurely closed: %v", err)
				}
				if _, err := io.ReadFull(reader, buf[:len(part)]); err != nil || string(buf[:len(part)]) != part {
					t.Fatalf("chunk data %q: %v", part, err)
				}
			}
		}
		reader.Close()
		writer.Close()
	}
}

// Local UDP responders exercise the real resolver with a successful A reply,
// SERVFAIL and a silent listener. No external DNS or Internet access is needed.
func dnsResponder(t *testing.T, rcode int) string {
	t.Helper()
	pc, err := net.ListenPacket("udp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { pc.Close() })
	go func() {
		var packet [2048]byte
		for {
			n, from, err := pc.ReadFrom(packet[:])
			if err != nil {
				return
			}
			if rcode < 0 || n < 17 {
				continue
			}
			end := bytes.IndexByte(packet[12:n], 0)
			if end < 0 || end+17 > n {
				continue
			}
			reply := packet[:end+17]
			binary.BigEndian.PutUint16(reply[2:4], 0x8180|uint16(rcode))
			clear(reply[6:12])
			if rcode == 0 {
				reply[7] = 1
				reply = append(reply, 0xc0, 12, 0, 1, 0, 1, 0, 0, 0, 30, 0, 4, 192, 0, 2, 1)
			}
			_, _ = pc.WriteTo(reply, from)
		}
	}()
	_, port, _ := net.SplitHostPort(pc.LocalAddr().String())
	return port
}

func TestHealthyDNSPorts(t *testing.T) {
	good, bad, silent := dnsResponder(t, 0), dnsResponder(t, 2), dnsResponder(t, -1)
	for _, tc := range []struct{ ports, want string }{
		{good, good}, {bad, ""}, {silent, ""}, {bad + "," + good, good}, {good + "," + silent, good},
	} {
		got := healthyDNSPorts(tc.ports, 400*time.Millisecond)
		if strings.Join(got, ",") != tc.want {
			t.Errorf("healthyDNSPorts(%s) = %v, want %q", tc.ports, got, tc.want)
		}
	}
}
