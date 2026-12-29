package main

import (
	"bytes"
	"context"
	"crypto/subtle"
	"encoding/hex"
	"errors"
	"io"
	"log"
	"mime"
	"net/http"
	"os"
	"os/exec"
	"strings"
	"time"
)

func configuredMail() *mailPolicy {
	policy, err := newMailPolicy(required("LEAVES_MAILBOX_DOMAIN"), required("LEAVES_MAILBOX_SENDERS"))
	if err != nil {
		log.Fatal("check LEAVES_MAILBOX_DOMAIN and LEAVES_MAILBOX_SENDERS")
	}
	switch os.Getenv("LEAVES_MAILBOX_RECEIPTS") {
	case "", "0":
	case "1":
		policy.receipts = true
	default:
		log.Fatal("LEAVES_MAILBOX_RECEIPTS must be 0 or 1")
	}
	return policy
}

func receiveLocal() {
	policy := configuredMail()
	data, err := policy.decode(required("LEAVES_ENVELOPE_FROM"), required("LEAVES_ENVELOPE_TO"), os.Stdin)
	if err != nil {
		log.Fatal(err)
	}
	cmd := exec.Command("./app-server", "mailbox:receive")
	cmd.Stdin = bytes.NewReader(data)
	cmd.Stdout = os.Stdout
	if err := cmd.Run(); err != nil {
		log.Fatal("could not queue message. Check the database and mailbox route.")
	}
}

func (g *gateway) enableRelay() {
	policy := configuredMail()
	policy.key = string(secretFile("LEAVES_MAILBOX_KEY_FILE"))
	if key, err := hex.DecodeString(policy.key); err != nil || len(key) != 32 || strings.EqualFold(policy.key, g.key) {
		log.Fatal("expected a separate 32-byte hex mail relay key")
	}
	g.mailbox = policy
}

// Authenticate the relay independently of browser sessions. Only the normalized
// message and the gateway's own credentials can cross the loopback boundary.
func (g *gateway) relay(w http.ResponseWriter, r *http.Request) {
	if g.mailbox == nil {
		w.WriteHeader(http.StatusNotFound)
		return
	}
	if r.Method != http.MethodPost {
		w.Header().Set("Allow", "POST")
		w.WriteHeader(http.StatusMethodNotAllowed)
		return
	}
	if len(r.Header.Values("Origin")) != 0 {
		w.WriteHeader(http.StatusForbidden)
		return
	}
	auth := r.Header.Values("Authorization")
	if len(auth) != 1 || subtle.ConstantTimeCompare([]byte(auth[0]), []byte("Bearer "+g.mailbox.key)) != 1 {
		w.WriteHeader(http.StatusUnauthorized)
		return
	}
	kind, _, err := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if err != nil || kind != "message/rfc822" || len(r.Header.Values("Content-Type")) != 1 || len(r.Header.Values("Content-Encoding")) != 0 {
		w.WriteHeader(http.StatusUnsupportedMediaType)
		return
	}
	from := r.Header.Values("X-Leaves-Envelope-From")
	to := r.Header.Values("X-Leaves-Envelope-To")
	if len(from) != 1 || len(to) != 1 {
		w.WriteHeader(http.StatusForbidden)
		return
	}
	data, err := g.mailbox.decode(from[0], to[0], r.Body)
	if err != nil {
		switch {
		case errors.Is(err, invalidEnvelope):
			w.WriteHeader(http.StatusForbidden)
		case errors.Is(err, largeMessage):
			w.WriteHeader(http.StatusRequestEntityTooLarge)
		default:
			w.WriteHeader(http.StatusUnprocessableEntity)
		}
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 8*time.Second)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, g.target.String()+"/_leaves/inbound", bytes.NewReader(data))
	if err != nil {
		w.WriteHeader(http.StatusServiceUnavailable)
		return
	}
	req.Header.Set("X-Leaves-Relay", "1")
	backendIdentity(req, g.key, g.host, "editor")
	req.Header.Set("Content-Type", "application/json")
	res, err := g.proxy.Transport.RoundTrip(req)
	if err != nil {
		w.WriteHeader(http.StatusServiceUnavailable)
		return
	}
	defer res.Body.Close()
	_, err = io.Copy(io.Discard, io.LimitReader(res.Body, 4096))
	if err == nil {
		switch res.StatusCode {
		case 200, 202, 422:
			w.WriteHeader(res.StatusCode)
			return
		}
	}
	w.WriteHeader(http.StatusServiceUnavailable)
}
