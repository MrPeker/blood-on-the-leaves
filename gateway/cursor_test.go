package main

import (
	"context"
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

func TestCursorBoundary(t *testing.T) {
	const id = "example"
	codec := func(host, key, digest, role string) *cursorCodec {
		c, err := newCursorCodec(&gateway{host: host, key: key}, &session{user: "one", role: role, digest: digest})
		if err != nil {
			t.Fatal(err)
		}
		return c
	}
	first := codec("dev", "key", "login", "reader")
	next := codec("dev", "key", "login", "reader")
	for _, seq := range []int64{0, 1, 1<<53 + 1, 1<<63 - 1} {
		token := first.seal(id, seq)
		if token == first.seal(id, seq) {
			t.Fatal("repeated cursor on idle interval")
		}
		if n, ok := next.open(id, token); !ok || n != seq {
			t.Fatal("cursor lost precision", seq)
		}
		if _, ok := next.open("other", token); ok {
			t.Fatal("cursor transferred across subscriptions")
		}
		for _, other := range []*cursorCodec{
			codec("dev", "key", "other", "reader"),
			codec("dev", "key", "login", "editor"),
			codec("elsewhere", "key", "login", "reader"),
			codec("dev", "other", "login", "reader"),
		} {
			if _, ok := other.open(id, token); ok {
				t.Fatal("cursor transferred between sessions, roles, hosts or keys")
			}
		}
	}

	// A cursor immediately before the first retained row still covers all 256.
	log := messageLog{Head: 1000, Rows: make([]publication, messageWindow)}
	token := first.seal(id, 744)
	sub := subscription{codec: next, resume: token}
	frame := sub.start(log, id)
	if frame["reset"] != nil || sub.cursor != 744 {
		t.Fatal("lost first available message")
	}
	tampered := []byte(token)
	if tampered[20] == 'A' {
		tampered[20] = 'B'
	} else {
		tampered[20] = 'A'
	}
	for _, bad := range []string{first.seal(id, 743), first.seal(id, 1001), string(tampered), token[:20], strings.Repeat("!", len(token))} {
		sub.resume = bad
		frame = sub.start(log, id)
		if frame["reset"] != true || sub.cursor != log.Head {
			t.Fatal("incomplete recovery accepted")
		}
		if !log.deliver(sub, id, func(any) bool { t.Fatal("sent partial history"); return false }) {
			t.Fatal("cannot recover after gap")
		}
		if n, ok := next.open(id, frame["cursor"].(string)); !ok || n != log.Head {
			t.Fatal("no fresh position after gap")
		}
	}
}

type recoveryFrame struct {
	Type, Identifier, Cursor string
	Reset                    bool
	Message                  json.RawMessage
	Cursors                  map[string]string
}

func readRecovery(t *testing.T, c *websocket.Conn, id, kind string) recoveryFrame {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	for {
		var f recoveryFrame
		if err := wsjson.Read(ctx, c, &f); err != nil {
			t.Fatal(err)
		}
		if f.Type == "ping" {
			if kind != "ping" {
				continue
			}
			if f.Cursors[id] == "" {
				t.Fatal("missing idle checkpoint")
			}
			return f
		}
		if f.Type != kind || f.Identifier != id {
			t.Fatalf("unexpected recovery frame %q, identifier %q", f.Type, f.Identifier)
		}
		if kind != "reject_subscription" && f.Cursor == "" {
			t.Fatal("missing recovery cursor")
		}
		return f
	}
}

func resumeSubscription(t *testing.T, c *websocket.Conn, id, token string, reset bool) string {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	if err := wsjson.Write(ctx, c, map[string]string{"command": "subscribe", "identifier": id, "resume": token}); err != nil {
		t.Fatal(err)
	}
	f := readRecovery(t, c, id, "confirm_subscription")
	if f.Reset != reset {
		t.Fatal("unexpected gap signal", f.Reset)
	}
	return f.Cursor
}

func recoverMessage(t *testing.T, c *websocket.Conn, id, expected string) string {
	t.Helper()
	f := readRecovery(t, c, id, "")
	var body struct{ Broadcast json.RawMessage }
	if json.Unmarshal(f.Message, &body) != nil || string(body.Broadcast) != expected {
		t.Fatalf("want %s got %s", expected, f.Message)
	}
	return f.Cursor
}
