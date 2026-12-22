package main

import (
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"hash/crc32"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

func fixture(t *testing.T) (*bridge, string) {
	_, lan, _ := net.ParseCIDR("192.168.2.1/24")
	id := token()
	b := &bridge{ip: "192.168.2.1", origin: "http://192.168.2.1:8080", root: t.TempDir() + "/", lan: lan, peers: map[string]peer{}, pages: map[string]time.Time{}, sessions: map[string]*session{}}
	if err := os.WriteFile(b.root+id+".json", []byte(`{"key":"secret","ip":"192.168.2.2","name":"Browser"}`), 0600); err != nil {
		t.Fatal(err)
	}
	return b, id
}
func (b *bridge) post(id, path string, data []byte) *httptest.ResponseRecorder {
	r := httptest.NewRequest("POST", "http://"+b.ip+":53318/"+path, bytes.NewReader(data))
	w := httptest.NewRecorder()
	r.RemoteAddr = "192.168.2.2:12345"
	if id == "" {
		r.URL.Path = api + r.URL.Path[1:]
		b.native(w, r)
	} else {
		r.Header.Set("Origin", b.origin)
		r.Header.Set("X-Page", id)
		r.Header.Set("X-Key", "secret")
		b.web(w, r)
	}
	return w
}
func TestNativeUpload(t *testing.T) {
	b, id := fixture(t)
	payload := bytes.Repeat([]byte("test"), 1<<20)
	meta, _ := json.Marshal(offer{Info: device{Alias: "Phone"}, Files: map[string]file{"f": {ID: "f", Name: "test", Size: int64(len(payload)), Type: "application/octet-stream"}}})
	if b.post("", "prepare-upload", meta).Code != 409 {
		t.Fatal("no active receiver")
	}
	if b.post(token(), "poll?receive=on", nil).Code != 403 {
		t.Fatal("unknown page accepted")
	}
	if b.post(id, "poll?receive=on", nil).Code != 200 {
		t.Fatal("poll")
	}
	result := make(chan *httptest.ResponseRecorder, 1)
	go func() { result <- b.post("", "prepare-upload", meta) }()
	var sid string
	for i := 0; i < 100 && sid == ""; i++ {
		var status struct{ Offers map[string]offer }
		json.Unmarshal(b.post(id, "poll", nil).Body.Bytes(), &status)
		for key := range status.Offers {
			sid = key
		}
		time.Sleep(time.Millisecond)
	}
	if sid == "" || b.post(id, "accept?sessionId="+sid, nil).Code != 200 {
		t.Fatal("offer missing")
	}
	var ticket ticket
	if err := json.Unmarshal((<-result).Body.Bytes(), &ticket); err != nil || ticket.ID != sid || ticket.Files["f"] == "" {
		t.Fatal("invalid ticket", err)
	}
	path := "upload?sessionId=" + sid + "&fileId=f&token="
	if b.post("", path+"bad", payload).Code != 403 {
		t.Fatal("wrong token accepted")
	}
	path += ticket.Files["f"]
	if b.post("", path, payload[:1]).Code != 403 {
		t.Fatal("wrong size accepted")
	}
	go func() { result <- b.post("", path, payload) }()
	got := b.post(id, "next?sessionId="+sid, nil)
	if got.Code != 200 || got.Body.Len() != len(payload)+4 || !bytes.Equal(got.Body.Bytes()[:len(payload)], payload) || binary.BigEndian.Uint32(got.Body.Bytes()[len(payload):]) != crc32.ChecksumIEEE(payload) {
		t.Fatal("data or CRC mismatch")
	}
	if b.post(id, "received?sessionId="+sid, nil).Code != 200 {
		t.Fatal("receipt")
	}
	if (<-result).Code != 200 || b.post("", path, payload).Code != 403 {
		t.Fatal("upload/replay")
	}
}
func TestPinnedTLS(t *testing.T) {
	data := []byte("hello")
	server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		if !bytes.Equal(body, data) || r.URL.Path != api+"upload" {
			t.Error("wrong body or route")
		}
	}))
	defer server.Close()
	for _, valid := range []bool{true, false} {
		hash := fingerprint(server.Certificate().Raw)
		if !valid {
			hash = strings.Repeat("0", 64)
		}
		var s session
		s.setup(peer{device: device{Fingerprint: hash}}, certificate())
		s.base = server.URL + api
		resp, err := s.request(context.Background(), "upload", bytes.NewReader(data), int64(len(data)))
		if resp != nil {
			resp.Body.Close()
		}
		if (err == nil) != valid {
			t.Fatal("pin check", err)
		}
	}
}
func TestDiscoveryAndCancel(t *testing.T) {
	b, id := fixture(t)
	d := device{"phone", "2.2", strings.Repeat("A", 64), "https", 53317, "mobile", true}
	if _, ok := b.remember("192.168.3.10", d); ok {
		t.Fatal("outside LAN")
	}
	if _, ok := b.remember("192.168.2.10", d); !ok {
		t.Fatal("missing peer")
	}
	s := newSession("192.168.2.2", id, offer{})
	b.sessions["sid"] = s
	if b.post(id, "cancel?sessionId=sid", nil).Code != 200 || s.ctx.Err() == nil {
		t.Fatal("cancel")
	}
	if b.post(id, "accept?sessionId=sid", nil).Code != 403 {
		t.Fatal("accepted cancelled session")
	}
}
