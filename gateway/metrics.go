package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"maps"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type requestClass struct {
	method, route string
	status        int
}

var latencyLimits = [...]time.Duration{5 * time.Millisecond, 10 * time.Millisecond, 25 * time.Millisecond, 50 * time.Millisecond, 100 * time.Millisecond, 250 * time.Millisecond, 500 * time.Millisecond, time.Second, 2500 * time.Millisecond, 5 * time.Second, 10 * time.Second}

type histogram struct {
	buckets [len(latencyLimits)]uint64
	count   uint64
	sum     float64
}

type gatewayMetrics struct {
	inFlight  atomic.Int64
	sockets   atomic.Int64
	failures  atomic.Uint64
	aborted   atomic.Uint64
	bytes     atomic.Int64
	mu        sync.Mutex
	requests  map[requestClass]uint64
	durations map[string]histogram
	actions   map[int]uint64
	reads     [len(readSources)]uint64
}

var readSources = [...]string{"replica", "lag", "unavailable"}

func newMetrics() *gatewayMetrics {
	return &gatewayMetrics{requests: make(map[requestClass]uint64), durations: make(map[string]histogram), actions: make(map[int]uint64)}
}

func (m *gatewayMetrics) record(e requestEvent) {
	m.inFlight.Add(-1)
	if e.Aborted {
		m.aborted.Add(1)
	}
	m.bytes.Add(e.Bytes)
	m.mu.Lock()
	defer m.mu.Unlock()
	// Bound memory even if a custom backend returns dynamic route names.
	if _, ok := m.durations[e.Route]; !ok && len(m.durations) >= 512 {
		e.Route = "other"
	}
	m.requests[requestClass{e.Method, e.Route, e.Status}]++
	for i, source := range readSources {
		if e.ReadSource == source {
			m.reads[i]++
		}
	}
	h := m.durations[e.Route]
	h.count++
	h.sum += e.Duration
	for i, limit := range latencyLimits {
		if e.Duration <= limit.Seconds() {
			h.buckets[i]++
		}
	}
	m.durations[e.Route] = h
}

func (m *gatewayMetrics) action(status int) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.actions[status]++
}

func (m *gatewayMetrics) render(queues map[string]*int64) string {
	m.mu.Lock()
	counts, durations, actions := maps.Clone(m.requests), maps.Clone(m.durations), maps.Clone(m.actions)
	reads := m.reads
	m.mu.Unlock()
	var b strings.Builder
	gauge := func(name string, value int64) {
		fmt.Fprintf(&b, "# TYPE leaves_%s gauge\nleaves_%s %d\n", name, name, value)
	}
	counter := func(name string, value uint64) {
		fmt.Fprintf(&b, "# TYPE leaves_%s_total counter\nleaves_%s_total %d\n", name, name, value)
	}
	gauge("http_in_flight", m.inFlight.Load())
	gauge("websocket_connections", m.sockets.Load())
	counter("http_aborted", m.aborted.Load())
	counter("http_response_bytes", uint64(m.bytes.Load()))
	counter("proxy_errors", m.failures.Load())
	fmt.Fprintln(&b, "# TYPE leaves_database_reads_total counter")
	for i, source := range readSources {
		fmt.Fprintf(&b, "leaves_database_reads_total{source=%q} %d\n", source, reads[i])
	}
	fmt.Fprintln(&b, "# TYPE leaves_http_requests_total counter")
	for k, n := range counts {
		fmt.Fprintf(&b, "leaves_http_requests_total{method=%q,route=%q,status=\"%d\"} %d\n", k.method, k.route, k.status, n)
	}
	fmt.Fprintln(&b, "# TYPE leaves_http_request_duration_seconds histogram")
	for route, h := range durations {
		for i, limit := range latencyLimits {
			fmt.Fprintf(&b, "leaves_http_request_duration_seconds_bucket{route=%q,le=\"%g\"} %d\n", route, limit.Seconds(), h.buckets[i])
		}
		fmt.Fprintf(&b, "leaves_http_request_duration_seconds_bucket{route=%q,le=\"+Inf\"} %d\n", route, h.count)
		fmt.Fprintf(&b, "leaves_http_request_duration_seconds_sum{route=%q} %g\n", route, h.sum)
		fmt.Fprintf(&b, "leaves_http_request_duration_seconds_count{route=%q} %d\n", route, h.count)
	}
	fmt.Fprintln(&b, "# TYPE leaves_channel_actions_total counter")
	for status, count := range actions {
		fmt.Fprintf(&b, "leaves_channel_actions_total{status=\"%d\"} %d\n", status, count)
	}
	if queues == nil {
		gauge("queue_scrape_success", 0)
	} else {
		gauge("queue_scrape_success", 1)
		fmt.Fprintln(&b, "# TYPE leaves_jobs gauge")
		for _, state := range []string{"ready", "delayed", "failed"} {
			fmt.Fprintf(&b, "leaves_jobs{state=%q} %d\n", state, *queues[state])
		}
		gauge("job_schedules", *queues["schedules"])
		fmt.Fprintln(&b, "# TYPE leaves_mail gauge")
		for _, state := range []string{"pending", "claimed", "held", "failed", "suppressed", "callback"} {
			if count := queues["mail_"+state]; count != nil {
				fmt.Fprintf(&b, "leaves_mail{state=%q} %d\n", state, *count)
			}
		}
	}
	return b.String()
}

// Call the app directly with reader privileges. Never forward probe headers
// or credentials to a redirect target.
func (g *gateway) probe(ctx context.Context, queues bool) (map[string]*int64, bool) {
	path := "/up"
	if queues {
		path = "/_leaves/metrics"
	}
	ctx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	r, err := http.NewRequestWithContext(ctx, http.MethodGet, g.target.String()+path, nil)
	if err != nil {
		return nil, false
	}
	backendIdentity(r, g.key, g.host, "reader")
	if queues {
		r.Header.Set("X-Leaves-Poll", "metrics")
	}
	res, err := g.proxy.Transport.RoundTrip(r)
	if err != nil {
		return nil, false
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return nil, false
	}
	data, err := io.ReadAll(io.LimitReader(res.Body, 2049))
	if err != nil || len(data) > 2048 {
		return nil, false
	}
	if !queues {
		return nil, true
	}
	var values map[string]*int64
	if json.Unmarshal(data, &values) != nil {
		return nil, false
	}
	for _, name := range []string{"ready", "delayed", "failed", "schedules", "mail_pending", "mail_claimed"} {
		n := values[name]
		if n == nil || *n < 0 {
			return nil, false
		}
	}
	// Optional pairs were added in successive queue versions. Never report
	// a missing measurement as zero when reading an older application.
	for _, pair := range [][2]string{{"mail_held", "mail_failed"}, {"mail_suppressed", "mail_callback"}} {
		_, first := values[pair[0]]
		_, second := values[pair[1]]
		if first || second {
			for _, name := range pair {
				if n := values[name]; n == nil || *n < 0 {
					return nil, false
				}
			}
		}
	}
	return values, true
}

func (g *gateway) monitor(ctx context.Context, host string) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		if r.Host != host || r.URL.IsAbs() {
			http.Error(w, "Invalid host", 421)
			return
		}
		if r.Method != "GET" {
			w.Header().Set("Allow", "GET")
			http.Error(w, "GET required", 405)
			return
		}
		if ctx.Err() != nil {
			http.Error(w, "Stopping", 503)
			return
		}
		switch r.URL.Path {
		case "/live":
			w.WriteHeader(200)
		case "/ready":
			if _, ok := g.probe(r.Context(), false); !ok {
				http.Error(w, "Unavailable", 503)
				return
			}
			w.WriteHeader(200)
		case "/metrics":
			queues, _ := g.probe(r.Context(), true)
			w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
			io.WriteString(w, g.metrics.render(queues))
		default:
			http.NotFound(w, r)
		}
	})
}

func (g *gateway) startMonitor(ctx context.Context, port string) (*http.Server, error) {
	n, err := strconv.ParseUint(port, 10, 16)
	if err != nil || n == 0 || strconv.FormatUint(n, 10) != port {
		return nil, errors.New("LEAVES_MONITOR_PORT must be a decimal port from 1 through 65535")
	}
	host := "127.0.0.1:" + port
	listener, err := net.Listen("tcp4", host)
	if err != nil {
		return nil, errors.New("cannot bind the local monitoring port")
	}
	g.metrics = newMetrics()
	srv := &http.Server{Handler: g.monitor(ctx, host), ReadHeaderTimeout: 3 * time.Second, ReadTimeout: 5 * time.Second, WriteTimeout: 5 * time.Second, IdleTimeout: 15 * time.Second, MaxHeaderBytes: 8192}
	go func() {
		if err := srv.Serve(listener); !errors.Is(err, http.ErrServerClosed) {
			log.Fatal("local monitoring server stopped")
		}
	}()
	return srv, nil
}
