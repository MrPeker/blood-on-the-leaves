package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"
)

var actionName = regexp.MustCompile("^[a-z][a-z0-9_]{0,62}$")

// Parse the envelope once. Only the subscriber's confirmed identifier and the
// server session supply routing and identity, even when the payload has IDs.
func parseAction(payload string) (string, []byte, bool) {
	d := json.NewDecoder(strings.NewReader(payload))
	if tok, err := d.Token(); err != nil || tok != json.Delim('{') {
		return "", nil, false
	}
	args := make(map[string]json.RawMessage)
	for d.More() {
		token, err := d.Token()
		field, ok := token.(string)
		if err != nil || !ok || !actionName.MatchString(field) {
			return "", nil, false
		}
		if _, duplicate := args[field]; duplicate {
			return "", nil, false
		}
		var value json.RawMessage
		if d.Decode(&value) != nil {
			return "", nil, false
		}
		args[field] = value
	}
	if tok, err := d.Token(); err != nil || tok != json.Delim('}') {
		return "", nil, false
	}
	if _, err := d.Token(); err != io.EOF {
		return "", nil, false
	}
	name := "receive"
	if raw, ok := args["action"]; ok {
		name = ""
		if json.Unmarshal(raw, &name) != nil || !actionName.MatchString(name) {
			return "", nil, false
		}
		delete(args, "action")
	}
	var b bytes.Buffer
	encoder := json.NewEncoder(&b)
	encoder.SetEscapeHTML(false)
	if encoder.Encode(args) != nil || b.Len() > 4096 {
		return "", nil, false
	}
	return name, b.Bytes(), true
}

func (s *session) allowAction(now time.Time) bool {
	s.actionMu.Lock()
	defer s.actionMu.Unlock()
	if !now.Before(s.actions.until) {
		s.actions = window{until: now.Add(time.Minute)}
	}
	if s.actions.count >= 60 {
		return false
	}
	s.actions.count++
	return true
}

func (g *gateway) perform(ctx context.Context, s *session, key recordKey, name string, args []byte) (int, json.RawMessage) {
	if s.role != "editor" {
		return http.StatusForbidden, nil
	}
	now := time.Now()
	if !now.Before(s.until) {
		return http.StatusUnauthorized, nil
	}
	select {
	case <-s.revoked:
		return http.StatusUnauthorized, nil
	default:
	}
	if g.auth.db != nil {
		if status := g.auth.db.call(ctx, "action", []string{s.digest}, nil); status != 204 {
			if status == 401 {
				g.auth.db.invalidate(s.digest)
			}
			return status, nil
		}
	} else if !s.allowAction(now) {
		return http.StatusTooManyRequests, nil
	}
	// Bound a slow handler so that the next heartbeat can still be sent.
	client := http.Client{Transport: g.proxy.Transport, Timeout: 3 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	req, err := http.NewRequestWithContext(ctx, "POST", g.target.String()+"/_leaves/actions", bytes.NewReader(args))
	if err != nil {
		return http.StatusInternalServerError, nil
	}
	req.Header.Set("Authorization", "Gateway "+g.key)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-Leaves-User", s.user)
	req.Header.Set("X-Leaves-Role", s.role)
	req.Header.Set("X-Leaves-Channel", key.channel)
	req.Header.Set("X-Leaves-Record", strconv.FormatInt(key.id, 10))
	req.Header.Set("X-Leaves-Action", name)
	res, err := client.Do(req)
	if err != nil {
		return http.StatusServiceUnavailable, nil
	}
	defer res.Body.Close()
	switch res.StatusCode {
	case 200:
		body, err := io.ReadAll(io.LimitReader(res.Body, 16385))
		if err != nil || len(body) > 16384 || !json.Valid(body) {
			return http.StatusBadGateway, nil
		}
		return http.StatusOK, body
	case 400, 403, 404, 409, 413, 422, 429, 500, 503:
		return res.StatusCode, nil
	default:
		return http.StatusBadGateway, nil
	}
}
