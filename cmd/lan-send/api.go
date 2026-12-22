package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"hash/crc32"
	"io"
	"maps"
	"net"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

var copyBuffers = sync.Pool{New: func() any { return new([128 << 10]byte) }}

type file struct {
	ID   string `json:"id"`
	Name string `json:"fileName"`
	Size int64  `json:"size"`
	Type string `json:"fileType"`
}
type offer struct {
	Info  device          `json:"info"`
	Files map[string]file `json:"files"`
}
type ticket struct {
	ID    string            `json:"sessionId"`
	Files map[string]string `json:"files"`
}
type session struct {
	owner, target   string
	offer           offer
	ctx             context.Context
	stop            context.CancelFunc
	last            time.Time
	ready, received chan struct{}
	accepted        bool
	tokens          map[string]string
	streams         chan *stream
	remaining       int
	remote          *http.Client
	base, remoteID  string
}
type stream struct {
	file file
	body io.ReadCloser
	done chan error
}

func reply(w http.ResponseWriter, v any) {
	http.NewResponseController(w).SetWriteDeadline(time.Now().Add(10 * time.Second))
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(v)
}
func decode(w http.ResponseWriter, r *http.Request, v any) bool {
	rc := http.NewResponseController(w)
	rc.SetReadDeadline(time.Now().Add(10 * time.Second))
	defer rc.SetReadDeadline(time.Time{})
	return json.NewDecoder(http.MaxBytesReader(w, r.Body, 256<<10)).Decode(v) == nil
}
func (b *bridge) native(w http.ResponseWriter, r *http.Request) {
	ip, _, _ := net.SplitHostPort(r.RemoteAddr)
	if !b.lan.Contains(net.ParseIP(ip)) || r.Header.Get("Origin") != "" {
		w.WriteHeader(403)
		return
	}
	if r.Method == "GET" && r.URL.Path == api+"info" {
		reply(w, b.self)
		return
	}
	if r.Method != "POST" || !strings.HasPrefix(r.URL.Path, api) {
		w.WriteHeader(404)
		return
	}
	if r.URL.Path == api+"register" {
		var d device
		if !decode(w, r, &d) {
			w.WriteHeader(400)
			return
		}
		if r.TLS != nil && len(r.TLS.PeerCertificates) > 0 && !strings.EqualFold(d.Fingerprint, fingerprint(r.TLS.PeerCertificates[0].Raw)) {
			w.WriteHeader(403)
			return
		}
		b.remember(ip, d)
		reply(w, b.self)
		return
	}
	b.transfer(w, r, ip, "", strings.TrimPrefix(r.URL.Path, api))
}
func (b *bridge) web(w http.ResponseWriter, r *http.Request) {
	ip, _, _ := net.SplitHostPort(r.RemoteAddr)
	if r.Host != b.ip+":53318" || r.Header.Get("Origin") != b.origin || !b.lan.Contains(net.ParseIP(ip)) {
		w.WriteHeader(403)
		return
	}
	h := w.Header()
	h.Set("Access-Control-Allow-Origin", b.origin)
	h.Set("Access-Control-Allow-Headers", "Content-Type,X-Page,X-Key")
	h.Set("Access-Control-Allow-Methods", "POST")
	h.Set("Access-Control-Expose-Headers", "X-File")
	h.Set("Access-Control-Max-Age", "600")
	h.Set("Cache-Control", "no-store")
	if r.Method == "OPTIONS" {
		w.WriteHeader(204)
		return
	}
	id := r.Header.Get("X-Page")
	if _, err := hex.DecodeString(id); err != nil || len(id) != 32 || r.Method != "POST" {
		w.WriteHeader(403)
		return
	}
	raw, err := os.ReadFile(b.root + id + ".json")
	var p struct{ Key, IP, Name string }
	if err != nil || json.Unmarshal(raw, &p) != nil || p.IP != ip || p.Key == "" || p.Key != r.Header.Get("X-Key") {
		w.WriteHeader(403)
		return
	}
	if r.URL.Path == "/poll" {
		b.Lock()
		b.pages[id] = time.Now()
		switch r.URL.Query().Get("receive") {
		case "on":
			if b.receiver == "" || b.receiver == id {
				b.receiver = id
			} else {
				b.Unlock()
				w.WriteHeader(409)
				return
			}
		case "off":
			if b.receiver == id {
				b.receiver = ""
			}
		}
		offers := map[string]offer{}
		for sid, s := range b.sessions {
			if s.target == id && !s.accepted && s.ctx.Err() == nil {
				offers[sid] = s.offer
			}
		}
		state := map[string]any{"peers": maps.Clone(b.peers), "pages": maps.Clone(b.pages), "offers": offers, "receiving": b.receiver == id}
		b.Unlock()
		reply(w, state)
		return
	}
	b.transfer(w, r, id, p.Name, strings.TrimPrefix(r.URL.Path, "/"))
}
func (b *bridge) transfer(w http.ResponseWriter, r *http.Request, owner, name, op string) {
	q := r.URL.Query()
	if op == "prepare-upload" {
		var o offer
		if !decode(w, r, &o) || len(o.Info.Alias) > 128 || len(o.Files) == 0 || len(o.Files) > 300 {
			w.WriteHeader(400)
			return
		}
		var total int64
		for k, f := range o.Files {
			if k == "" || len(k) > 256 || k != f.ID || f.Size < 0 || f.Size > (1<<53)-1-total || len(f.Name) == 0 || len(f.Name) > 1024 {
				w.WriteHeader(400)
				return
			}
			total += f.Size
		}
		b.Lock()
		target := b.receiver
		var dest peer
		if name != "" {
			target = q.Get("to")
			o.Info = b.self
			o.Info.Alias = name
			dest = b.peers[target]
		}
		for sid, old := range b.sessions {
			if old.ctx.Err() != nil {
				delete(b.sessions, sid)
			}
		}
		if target == "" || target == owner || len(b.sessions) >= 4 || (dest.IP == "" && time.Since(b.pages[target]) > 25*time.Second) {
			b.Unlock()
			w.WriteHeader(409)
			return
		}
		id := token()
		s := newSession(owner, target, o)
		s.remaining = len(o.Files)
		if dest.IP != "" {
			s.setup(dest, b.cert)
		}
		b.sessions[id] = s
		b.Unlock()
		if s.remote != nil {
			body, _ := json.Marshal(o)
			resp, err := s.request(r.Context(), op, bytes.NewReader(body), int64(len(body)))
			if err != nil {
				s.stop()
				w.WriteHeader(502)
				return
			}
			defer resp.Body.Close()
			if resp.StatusCode != 200 {
				s.stop()
				w.WriteHeader(resp.StatusCode)
				return
			}
			var t ticket
			if json.NewDecoder(io.LimitReader(resp.Body, 256<<10)).Decode(&t) != nil || t.ID == "" || len(t.Files) == 0 {
				s.stop()
				w.WriteHeader(502)
				return
			}
			for k, v := range t.Files {
				if _, ok := o.Files[k]; !ok || v == "" || len(v) > 1024 {
					s.stop()
					w.WriteHeader(502)
					return
				}
			}
			b.Lock()
			s.remoteID = t.ID
			s.last = time.Now()
			s.tokens = maps.Clone(t.Files)
			s.accepted = true
			s.remaining = len(t.Files)
			b.Unlock()
			reply(w, ticket{id, t.Files})
			return
		}
		select {
		case <-s.ready:
			b.Lock()
			tokens := maps.Clone(s.tokens)
			b.Unlock()
			reply(w, ticket{id, tokens})
		case <-s.ctx.Done():
			w.WriteHeader(403)
		case <-r.Context().Done():
			s.stop()
		case <-time.After(125 * time.Second):
			s.stop()
			w.WriteHeader(408)
		}
		return
	}
	b.Lock()
	s := b.sessions[q.Get("sessionId")]
	if s == nil || s.ctx.Err() != nil || (s.owner != owner && s.target != owner) {
		b.Unlock()
		w.WriteHeader(403)
		return
	}
	s.last = time.Now()
	switch {
	case op == "cancel":
		s.stop()
		remoteID := s.remoteID
		b.Unlock()
		if remoteID != "" {
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			if resp, err := s.request(ctx, "cancel?sessionId="+url.QueryEscape(remoteID), nil, 0); err == nil {
				resp.Body.Close()
			}
		}
	case op == "accept" && s.target == owner && !s.accepted:
		for k := range s.offer.Files {
			s.tokens[k] = token()
		}
		s.accepted = true
		close(s.ready)
		b.Unlock()
	case op == "received" && s.accepted && s.target == owner && len(s.tokens) == 0:
		select {
		case <-s.received:
		default:
			close(s.received)
		}
		b.Unlock()
	case op == "next" && s.target == owner && s.accepted:
		b.Unlock()
		select {
		case st := <-s.streams:
			w.Header().Set("X-File", hex.EncodeToString([]byte(st.file.ID)))
			w.Header().Set("Content-Type", "application/octet-stream")
			w.Header().Set("Content-Length", strconv.FormatInt(st.file.Size+4, 10))
			rc := http.NewResponseController(w)
			sum := crc32.NewIEEE()
			writer := &liveWriter{Writer: w, rc: rc}
			// One bounded buffer per active transfer. Keep it across files to reduce GC on MIPS.
			scratch := copyBuffers.Get().(*[128 << 10]byte)
			n, err := io.CopyBuffer(io.MultiWriter(writer, sum), io.LimitReader(st.body, st.file.Size), scratch[:])
			copyBuffers.Put(scratch)
			if err == nil && n != st.file.Size {
				err = io.ErrUnexpectedEOF
			}
			if err == nil {
				// Chunked native uploads must also end at exactly the advertised size.
				var extra [1]byte
				if n, e := st.body.Read(extra[:]); n != 0 || e != io.EOF {
					err = errors.New("size mismatch")
				}
			}
			if err == nil {
				_, err = writer.Write(binary.BigEndian.AppendUint32(nil, sum.Sum32()))
			}
			st.done <- err
			if err != nil {
				panic(http.ErrAbortHandler)
			}
		case <-s.ctx.Done():
			w.WriteHeader(410)
		case <-r.Context().Done():
			s.stop()
		case <-time.After(45 * time.Second):
			s.stop()
			w.WriteHeader(408)
		}
	case op == "upload" && s.owner == owner && s.accepted:
		k := q.Get("fileId")
		f, ok := s.offer.Files[k]
		if !ok || (name != "" && r.ContentLength < 0) || s.tokens[k] == "" || s.tokens[k] != q.Get("token") || (r.ContentLength != f.Size && r.ContentLength != -1) {
			b.Unlock()
			w.WriteHeader(403)
			return
		}
		delete(s.tokens, k)
		b.Unlock()
		if err := b.upload(w, r, s, f); err != nil {
			s.stop()
			w.WriteHeader(502)
			return
		}
		b.Lock()
		s.remaining--
		last := s.remaining == 0
		b.Unlock()
		if last {
			if s.remote != nil {
				s.remote.CloseIdleConnections()
			} else {
				// Confirm receipt only after the page has verified the final CRC.
				select {
				case <-s.received:
				case <-s.ctx.Done():
					w.WriteHeader(410)
				case <-r.Context().Done():
				case <-time.After(45 * time.Second):
					w.WriteHeader(408)
				}
			}
			b.Lock()
			delete(b.sessions, q.Get("sessionId"))
			s.stop()
			b.Unlock()
		}
	default:
		b.Unlock()
		w.WriteHeader(403)
	}
}

func (s *session) setup(p peer, cert tls.Certificate) {
	s.base = "https://" + p.IP + ":53317" + api
	// LocalSend uses self-signed certificates. Pin the discovered DER hash on every connection.
	s.remote = &http.Client{CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		Transport: &http.Transport{IdleConnTimeout: 15 * time.Second, TLSHandshakeTimeout: 6 * time.Second, ResponseHeaderTimeout: 125 * time.Second, MaxResponseHeaderBytes: 8192,
			TLSClientConfig: &tls.Config{Certificates: []tls.Certificate{cert}, InsecureSkipVerify: true, VerifyConnection: func(c tls.ConnectionState) error {
				if len(c.PeerCertificates) == 0 || fingerprint(c.PeerCertificates[0].Raw) != p.Fingerprint {
					return errors.New("LocalSend certificate mismatch")
				}
				return nil
			}}}}
}
func (s *session) request(ctx context.Context, path string, body io.Reader, size int64) (*http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, "POST", s.base+path, body)
	if err != nil {
		return nil, err
	}
	req.ContentLength = size
	if size == 0 {
		req.Body = http.NoBody
	}
	req.Header.Set("Content-Type", "application/octet-stream")
	if path == "prepare-upload" || path == "register" {
		req.Header.Set("Content-Type", "application/json")
	}
	return s.remote.Do(req)
}
func (b *bridge) upload(w http.ResponseWriter, r *http.Request, s *session, f file) error {
	rc := http.NewResponseController(w)
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	interrupted := make(chan struct{})
	stop := context.AfterFunc(s.ctx, func() { cancel(); rc.SetReadDeadline(time.Now()); close(interrupted) })
	defer func() {
		if !stop() {
			<-interrupted
		}
	}()
	// Refresh inactivity timers at most once a second, outside the per-chunk hot path.
	var refreshed time.Time
	body := &liveReader{r.Body, func() {
		if time.Since(refreshed) < time.Second {
			return
		}
		refreshed = time.Now()
		rc.SetReadDeadline(refreshed.Add(60 * time.Second))
		if ctx.Err() != nil {
			rc.SetReadDeadline(time.Now())
		}
		b.Lock()
		s.last = time.Now()
		b.Unlock()
	}}
	if s.remote != nil {
		path := "upload?" + url.Values{"sessionId": {s.remoteID}, "fileId": {f.ID}, "token": {r.URL.Query().Get("token")}}.Encode()
		resp, err := s.request(ctx, path, body, f.Size)
		if err != nil {
			return err
		}
		resp.Body.Close()
		if resp.StatusCode != 200 && resp.StatusCode != 204 {
			return errors.New("upload rejected")
		}
		return nil
	}
	st := &stream{f, body, make(chan error, 1)}
	select {
	case s.streams <- st:
	case <-ctx.Done():
		return ctx.Err()
	case <-time.After(60 * time.Second):
		return errors.New("receiver unavailable")
	}
	// Keep the upload handler alive until the other handler stops reading its body.
	return <-st.done
}

type liveWriter struct {
	io.Writer
	rc        *http.ResponseController
	refreshed time.Time
}

func (l *liveWriter) Write(p []byte) (int, error) {
	if time.Since(l.refreshed) >= time.Second {
		l.refreshed = time.Now()
		l.rc.SetWriteDeadline(l.refreshed.Add(45 * time.Second))
	}
	return l.Writer.Write(p)
}

type liveReader struct {
	io.ReadCloser
	touch func()
}

func (l *liveReader) Read(p []byte) (int, error) { l.touch(); return l.ReadCloser.Read(p) }
