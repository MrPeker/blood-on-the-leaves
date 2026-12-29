package main

import (
	"context"
	"encoding/json"
	"log"
	"net/http"
	"regexp"
	"time"
)

// Observe the final response, including rejections before the proxy runs.
// Never use a request path, request body or client-provided header as a label.
type traceKey struct{}

type requestEvent struct {
	Time       time.Time `json:"time"`
	ID         string    `json:"request_id"`
	Method     string    `json:"method"`
	Route      string    `json:"route"`
	ReadSource string    `json:"read_source,omitempty"`
	Status     int       `json:"status"`
	Duration   float64   `json:"duration_seconds"`
	Bytes      int64     `json:"bytes"`
	Aborted    bool      `json:"aborted"`
}

type observedResponse struct {
	http.ResponseWriter
	gateway  *gateway
	event    requestEvent
	finished bool
}

func (w *observedResponse) Unwrap() http.ResponseWriter { return w.ResponseWriter }

func (w *observedResponse) WriteHeader(status int) {
	if w.event.Status == 0 && (status >= 200 || status == http.StatusSwitchingProtocols) {
		w.event.Status = status
	}
	w.ResponseWriter.WriteHeader(status)
	// The socket can outlive an ordinary request by hours. Measure its handshake.
	if status == http.StatusSwitchingProtocols {
		w.finish(true)
	}
}

func (w *observedResponse) Write(p []byte) (int, error) {
	if w.event.Status == 0 {
		w.event.Status = http.StatusOK
	}
	n, err := w.ResponseWriter.Write(p)
	w.event.Bytes += int64(n)
	if err != nil {
		w.event.Aborted = true
	}
	return n, err
}

func (w *observedResponse) finish(completed bool) {
	if w.finished {
		return
	}
	w.finished = true
	event := w.event
	event.Duration = time.Since(event.Time).Seconds()
	event.Aborted = event.Aborted || !completed
	if event.Status == 0 {
		if completed {
			event.Status = http.StatusOK
		} else {
			event.Status = http.StatusInternalServerError
		}
	}
	if m := w.gateway.metrics; m != nil {
		m.record(event)
	}
	if logger := w.gateway.access; logger != nil {
		data, err := json.Marshal(event)
		if err != nil || logger.Output(1, string(data)) != nil {
			log.Print("cannot write gateway request event")
		}
	}
}

func (g *gateway) observe(w http.ResponseWriter, r *http.Request) {
	e := requestEvent{Time: time.Now(), ID: w.Header().Get("X-Request-Id"), Method: r.Method, Route: "gateway"}
	switch r.Method {
	case "GET", "POST", "PUT", "PATCH", "DELETE":
	default:
		e.Method = "OTHER"
	}
	switch r.URL.Path {
	case "/signin", "/session", "/cable", "/favicon.ico", "/_leaves/relay":
		e.Route = r.URL.Path
	}
	if g.metrics != nil {
		g.metrics.inFlight.Add(1)
	}
	out := &observedResponse{ResponseWriter: w, gateway: g, event: e}
	completed := false
	defer func() { out.finish(completed) }()
	g.serve(out, r.WithContext(context.WithValue(r.Context(), traceKey{}, &out.event)))
	completed = true
}

// The application sends its registered pattern only to a trusted gateway.
var routePattern = regexp.MustCompile(`^(?:assets|application|unmatched|/[a-zA-Z0-9_{}./-]{0,255})$`)

func captureRoute(res *http.Response) {
	pattern := res.Header.Get("X-Leaves-Route")
	source := res.Header.Get("X-Leaves-Read-Source")
	res.Header.Del("X-Leaves-Read-Source")
	res.Header.Del("X-Leaves-Route")
	res.Header.Del("X-Request-Id")
	if e, ok := res.Request.Context().Value(traceKey{}).(*requestEvent); ok {
		e.Route = "application"
		if routePattern.MatchString(pattern) {
			e.Route = pattern
		}
		switch source {
		case "replica", "lag", "unavailable":
			e.ReadSource = source
		}
	}
}
