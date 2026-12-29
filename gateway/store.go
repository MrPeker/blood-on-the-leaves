package main

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"sync"
	"time"
)

// Keep database credentials in the app. The gateway uses the same restricted
// loopback connection as the other internal requests, with its own pool so
// saving a one-time notice cannot wait on a response that it is holding.
type sessionStore struct {
	client              *http.Client
	key, host, endpoint string
	mu                  sync.Mutex
	sockets             map[*session]bool
}

func (g *gateway) configureSessions(mode string) error {
	switch mode {
	case "", "memory":
		return nil
	case "database":
		g.auth.db = &sessionStore{
			client: &http.Client{Timeout: 3 * time.Second, Transport: gatewayTransport(), CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }},
			key:    g.key, host: g.host, endpoint: g.target.String() + "/_leaves/sessions",
			sockets: make(map[*session]bool),
		}
		return nil
	default:
		return errors.New("LEAVES_SESSION_STORE must be memory or database")
	}
}

// Each operation has a distinct purpose. The stored account stamp changes
// when an operator replaces a credential or changes the user's role.
func (d *sessionStore) digest(purpose string, fields ...string) string {
	return hex.EncodeToString(gatewayMAC(d.key, d.host, purpose, fields...))
}

func gatewayMAC(key, host, purpose string, fields ...string) []byte {
	mac := hmac.New(sha256.New, []byte(key))
	for _, s := range append([]string{purpose, host}, fields...) {
		mac.Write([]byte(s))
		mac.Write([]byte{0})
	}
	return mac.Sum(nil)
}

func (d *sessionStore) stamp(id, user string, entry account) string {
	return d.digest("account", id, user, entry.role, string(entry.hash))
}

func (d *sessionStore) call(ctx context.Context, op string, args []string, out any) int {
	data, err := json.Marshal(args)
	if err != nil {
		return 503
	}
	req, err := http.NewRequestWithContext(ctx, "POST", d.endpoint, bytes.NewReader(data))
	if err != nil {
		return 503
	}
	req.Header.Set("Content-Type", "application/json")
	backendIdentity(req, d.key, d.host, "editor")
	req.Header.Set("X-Leaves-Store", op)
	res, err := d.client.Do(req)
	if err != nil {
		return 503
	}
	defer res.Body.Close()
	body, err := io.ReadAll(io.LimitReader(res.Body, 32769))
	if err != nil || len(body) > 32768 {
		return 503
	}
	switch res.StatusCode {
	case 401, 429:
		return res.StatusCode
	case 204:
		if out == nil {
			return 204
		}
	case 200:
		if out != nil && json.Unmarshal(body, out) == nil {
			return 200
		}
	}
	return 503
}

func (a *accounts) sharedLookup(r *http.Request, token string) (*session, int) {
	d := a.db
	id := d.digest("session", token)
	op := "lookup"
	if r.Method == "GET" && r.URL.Path == "/session" {
		op = "consume"
	}
	var row struct {
		Username, Stamp string
		Expires         int64
		Notice          int
	}
	status := d.call(r.Context(), op, []string{id}, &row)
	if status != 200 {
		return nil, status
	}
	entry, ok := a.users[row.Username]
	if !ok || !hmac.Equal([]byte(row.Stamp), []byte(d.stamp(id, row.Username, entry))) || row.Expires <= time.Now().Unix() {
		return nil, 401
	}
	s := &session{digest: id, user: row.Username, role: entry.role, until: time.Unix(row.Expires, 0), revoked: make(chan struct{})}
	s.notice.Store(row.Notice == 1)
	return s, 200
}

// A database lookup creates a new session handle for each request. Only
// handles with open sockets need to remain registered between requests.
func (d *sessionStore) track(s *session, named bool) func() {
	d.mu.Lock()
	d.sockets[s] = named
	d.mu.Unlock()
	return func() { d.mu.Lock(); delete(d.sockets, s); d.mu.Unlock() }
}

func (d *sessionStore) invalidate(id string) {
	d.mu.Lock()
	defer d.mu.Unlock()
	for s := range d.sockets {
		if s.digest == id {
			delete(d.sockets, s)
			close(s.revoked)
		}
	}
}

// Recheck the sockets that were present at the start of the batch. Never
// send a new snapshot to a session we cannot confirm. New sockets still
// require a fresh HTTP lookup and the next subscription poll.
func (d *sessionStore) revalidate(ctx context.Context, named bool) {
	d.mu.Lock()
	current := make([]*session, 0, len(d.sockets))
	ids := make([]string, 0, len(d.sockets))
	for s, mode := range d.sockets {
		if mode == named {
			current = append(current, s)
			ids = append(ids, s.digest)
		}
	}
	d.mu.Unlock()
	if len(current) == 0 {
		return
	}
	var rows []struct{ Digest string }
	live := make(map[string]bool, len(current))
	if d.call(ctx, "active", ids, &rows) == 200 {
		for _, row := range rows {
			live[row.Digest] = true
		}
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	for _, s := range current {
		if _, stillOpen := d.sockets[s]; stillOpen && !live[s.digest] {
			delete(d.sockets, s)
			close(s.revoked)
		}
	}
}
