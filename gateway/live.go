package main

import (
	"context"
	"encoding/json"
	"net/http"
	"sync"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

// Coalesce writes. A slow subscriber needs only the most recent revision.
type hub struct {
	sync.Mutex
	listeners map[chan int64]struct{}
}

func (h *hub) broadcast(seq int64) {
	h.Lock()
	defer h.Unlock()
	for c := range h.listeners {
		select {
		case <-c:
		default:
		}
		c <- seq
	}
}
func (h *hub) active() bool { h.Lock(); defer h.Unlock(); return len(h.listeners) > 0 }

func (g *gateway) watch(ctx context.Context) {
	client := &http.Client{Timeout: 3 * time.Second, Transport: g.proxy.Transport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	tick := time.NewTicker(time.Second)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case now := <-tick.C:
			g.auth.cleanup(now)
			if !g.updates.active() {
				continue
			}
			r, _ := http.NewRequestWithContext(ctx, "GET", g.target.String()+"/_leaves/revision", nil)
			r.Header.Set("Authorization", "Gateway "+g.key)
			r.Header.Set("X-Leaves-Role", "reader")
			res, err := client.Do(r)
			if err != nil {
				continue
			}
			var seq int64
			err = json.NewDecoder(res.Body).Decode(&seq)
			res.Body.Close()
			if err == nil && res.StatusCode == 200 {
				g.updates.broadcast(seq)
			}
		}
	}
}

func (g *gateway) subscribe(w http.ResponseWriter, r *http.Request, s *session) {
	h := &g.updates
	ch := make(chan int64, 1)
	h.Lock()
	if len(h.listeners) >= 256 {
		h.Unlock()
		http.Error(w, "Channel full", 503)
		return
	}
	if h.listeners == nil {
		h.listeners = make(map[chan int64]struct{})
	}
	h.listeners[ch] = struct{}{}
	h.Unlock()
	defer func() { h.Lock(); delete(h.listeners, ch); h.Unlock() }()
	conn, err := websocket.Accept(w, r, nil)
	if err != nil {
		return
	}
	defer conn.CloseNow()
	ctx := conn.CloseRead(r.Context())
	last := int64(-1)
	ping := time.NewTicker(20 * time.Second)
	defer ping.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-s.revoked:
			return
		case <-ping.C:
			wait, cancel := context.WithTimeout(ctx, 5*time.Second)
			err = conn.Ping(wait)
			cancel()
			if err != nil {
				return
			}
		case revision := <-ch:
			if revision == last {
				continue
			}
			last = revision
			wait, cancel := context.WithTimeout(ctx, 5*time.Second)
			err = wsjson.Write(wait, conn, map[string]int64{"revision": revision})
			cancel()
			if err != nil {
				return
			}
		}
	}
}
