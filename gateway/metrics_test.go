package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
	"time"
)

func monitorCall(t *testing.T, monitor http.Handler, method, path, host string, status int) string {
	t.Helper()
	req := httptest.NewRequest(method, path, nil)
	req.Host = host
	out := httptest.NewRecorder()
	monitor.ServeHTTP(out, req)
	if out.Code != status || out.Header().Get("Cache-Control") != "no-store" {
		t.Fatalf("%s %s: expected %d, received %d", method, path, status, out.Code)
	}
	return out.Body.String()
}

func TestMonitorPortAndOutage(t *testing.T) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	addr := listener.Addr().String()
	target, _ := url.Parse("http://" + addr)
	gate := newGateway("app.example", "unused", target, &accounts{})
	ctx, cancel := context.WithCancel(t.Context())
	defer cancel()
	_, port, _ := net.SplitHostPort(addr)
	for _, value := range []string{"0", "65536", "localhost:9280", "0.0.0.0:9200", "0899", port} {
		if srv, err := gate.startMonitor(ctx, value); err == nil {
			srv.Close()
			t.Fatalf("accepted invalid or occupied port %s", value)
		}
	}
	if gate.metrics != nil {
		t.Fatal("enabled metrics after failure")
	}
	listener.Close()
	gate.metrics = newMetrics()
	m := gate.monitor(ctx, addr)
	monitorCall(t, m, "GET", "/live", addr, 200)
	monitorCall(t, m, "GET", "/live", "other.example", 421)
	monitorCall(t, m, "GET", "/ready", addr, 503)
	monitorCall(t, m, "GET", "/unknown", addr, 404)
	monitorCall(t, m, "POST", "/metrics", addr, 405)
	body := monitorCall(t, m, "GET", "/metrics", addr, 200)
	if !strings.Contains(body, "leaves_queue_scrape_success 0\n") || strings.Contains(body, "leaves_jobs{") {
		t.Fatal("unavailable queue reported a value")
	}
	cancel()
	monitorCall(t, m, "GET", "/live", addr, 503)
}

func TestRequestLog(t *testing.T) {
	g := newGateway("example.test", "unused", &url.URL{}, &accounts{})
	var data bytes.Buffer
	g.access = log.New(&data, "", 0)
	r := httptest.NewRequest("SENSITIVE", "/hidden-123?payload=private", strings.NewReader("confidential"))
	r.Host = g.host
	for _, name := range []string{"Cookie", "Authorization", "X-Request-Id", "X-Leaves-Route"} {
		r.Header.Set(name, "untrusted")
	}
	w := httptest.NewRecorder()
	g.ServeHTTP(w, r)
	var event requestEvent
	if err := json.Unmarshal(data.Bytes(), &event); err != nil {
		t.Fatal(err)
	}
	if event.Status != 405 || event.Method != "OTHER" || event.Route != "gateway" || event.ID == "" || event.ID != w.Header().Get("X-Request-Id") || event.Bytes != int64(w.Body.Len()) || event.Aborted || event.Duration < 0 || event.Time.IsZero() {
		t.Fatal("request event did not match response")
	}
	for _, value := range []string{"SENSITIVE", "hidden-123", "private", "confidential", "untrusted"} {
		if strings.Contains(data.String(), value) {
			t.Fatal("raw input in access log")
		}
	}
}

func TestMonitorConcurrency(t *testing.T) {
	m := newMetrics()
	const clients = 12
	done := make(chan struct{}, clients)
	for i := range clients {
		go func() {
			for j := range 75 {
				m.inFlight.Add(1)
				m.record(requestEvent{Route: fmt.Sprintf("/route-%d", i*75+j), Method: "GET", Status: 200, Duration: 0.02})
				m.action(200)
			}
			done <- struct{}{}
		}()
	}
	for range clients {
		_ = m.render(nil)
		<-done
	}
	if len(m.durations) > 513 || m.actions[200] != 900 || m.inFlight.Load() != 0 {
		t.Fatal("unbounded labels or lost events")
	}
	var count uint64
	for _, h := range m.durations {
		if h.buckets[1] != 0 || h.buckets[2] != h.count || h.buckets[len(h.buckets)-1] != h.count {
			t.Fatal("non-cumulative histogram")
		}
		count += h.count
	}
	if count != 900 {
		t.Fatal("requests lost")
	}
}

func TestUpstreamTimeoutAndInvalidQueueData(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/up" {
			<-r.Context().Done()
			return
		}
		io.WriteString(w, `{"ready":0,"delayed":0,"failed":0,"schedules":0,"mail_pending":0,"mail_claimed":null}`)
	}))
	defer server.Close()
	u, _ := url.Parse(server.URL)
	g := newGateway("example.test", "unused", u, &accounts{})
	if queues, ok := g.probe(t.Context(), true); ok || queues != nil {
		t.Fatal("invalid queue data accepted")
	}
	ctx, cancel := context.WithTimeout(t.Context(), 50*time.Millisecond)
	defer cancel()
	if _, ok := g.probe(ctx, false); ok {
		t.Fatal("readiness ignored deadline")
	}
}

func TestDeliveryCounters(t *testing.T) {
	const counts = `{"ready":0,"delayed":0,"failed":0,"schedules":0,"mail_pending":3,"mail_claimed":1`
	for _, test := range []struct {
		extra string
		valid bool
	}{
		{"", true},
		{`,"mail_failed":1,"mail_held":2`, true},
		{`,"mail_failed":1,"mail_held":2,"mail_callback":4,"mail_suppressed":5`, true},
		{`,"mail_failed":1,"mail_held":2,"mail_callback":4`, false},
		{`,"mail_suppressed":-1,"mail_callback":0`, false},
		{`,"mail_failed":1`, false},
		{`,"mail_failed":-1,"mail_held":2`, false},
		{`,"mail_failed":null,"mail_held":2`, false},
	} {
		expected := counts + test.extra + "}"
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, expected) }))
		u, _ := url.Parse(server.URL)
		gate := newGateway("test.invalid", "unused", u, &accounts{})
		values, ok := gate.probe(t.Context(), true)
		server.Close()
		if ok != test.valid {
			t.Fatal("unexpected scrape status", test)
		}
		body := newMetrics().render(values)
		if strings.Contains(body, `leaves_mail{state="held"} 2`) != (test.valid && test.extra != "") {
			t.Fatal("unexpected held count", test)
		}
		if strings.Contains(body, `leaves_mail{state="callback"} 4`) != (test.valid && strings.Contains(test.extra, "mail_callback")) {
			t.Fatal("unexpected callback count", test)
		}
		if !test.valid && strings.Contains(body, "leaves_mail{") {
			t.Fatal("partial data published")
		}
	}
}
