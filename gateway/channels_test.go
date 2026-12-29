package main

import (
	"context"
	"encoding/json"
	"net/http"
	"os/exec"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

type received struct {
	Type       string
	Identifier string
	Message    json.RawMessage
}

func receive(t *testing.T, c *websocket.Conn, kind, id string) int64 {
	t.Helper()
	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	for {
		var frame received
		if err := wsjson.Read(ctx, c, &frame); err != nil {
			t.Fatal(err)
		}
		if frame.Type == "ping" {
			continue
		}
		if frame.Type != kind || frame.Identifier != id {
			t.Fatalf("unexpected channel frame: %+v", frame)
		}
		if kind != "" {
			return -1
		}
		var body map[string]string
		if err := json.Unmarshal(frame.Message, &body); err != nil || len(body) != 1 {
			t.Fatalf("invalid revision %q", frame.Message)
		}
		n, err := strconv.ParseInt(body["revision"], 10, 64)
		if err != nil || n < 0 {
			t.Fatal("invalid revision")
		}
		return n
	}
}

// A heartbeat can already be queued when the server closes the session.
func expectClosed(t *testing.T, ctx context.Context, c *websocket.Conn) {
	t.Helper()
	limit, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	for {
		_, data, err := c.Read(limit)
		if err != nil {
			if limit.Err() != nil {
				t.Fatal("socket did not close in time")
			}
			return
		}
		var frame received
		if json.Unmarshal(data, &frame) != nil || frame.Type != "ping" {
			t.Fatalf("unexpected frame before close: %q", data)
		}
		t.Logf("heartbeat before close: %q", data)
	}
}

func TestSnapshotCoalescing(t *testing.T) {
	var h hub
	updates := make(chan snapshot, 1)
	if !h.add(updates, true) {
		t.Fatal("could not register")
	}
	h.publish(true, snapshot{revision: 1})
	h.publish(true, snapshot{revision: 2})
	h.publish(false, snapshot{revision: 3})
	if (<-updates).revision != 2 {
		t.Fatal("wrong protocol or stale snapshot")
	}
	h.remove(updates)
	if h.active(true) {
		t.Fatal("subscriber leaked")
	}
}

// Use the real app and account sessions from TestBoard. The session stays
// connected so the caller can check revocation on both socket protocols.
func checkChannels(t *testing.T, ctx context.Context, client *http.Client, host, reader, editor string,
	request func(string, string, string, string, string, int) (string, string), app func(...string) *exec.Cmd) *websocket.Conn {
	t.Helper()
	origin := "https://" + host
	dial := func(cookie, source, protocol string, status int) *websocket.Conn {
		t.Helper()
		conn, res, err := websocket.Dial(ctx, "wss://"+host+"/cable", &websocket.DialOptions{
			HTTPClient: client, HTTPHeader: http.Header{"Origin": {source}, "Cookie": {cookie}}, Subprotocols: []string{protocol},
		})
		if status != 101 {
			if err == nil || res == nil || res.StatusCode != status {
				t.Fatalf("expected HTTP %d, got %v (%v)", status, res, err)
			}
			return nil
		}
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { conn.CloseNow() })
		if conn.Subprotocol() != cableProtocol {
			t.Fatal("missing protocol")
		}
		receive(t, conn, "welcome", "")
		return conn
	}
	command := func(c *websocket.Conn, action, id string) {
		t.Helper()
		if err := wsjson.Write(ctx, c, map[string]string{"command": action, "identifier": id}); err != nil {
			t.Fatal(err)
		}
	}
	dial("", origin, cableProtocol, 401)
	dial(reader, "https://wrong.invalid", cableProtocol, 403)
	dial(reader, origin, "unknown", 400)
	c := dial(reader, origin, cableProtocol, 101)
	staff := dial(editor, origin, cableProtocol, 101)
	defer staff.CloseNow()
	const board = `{"channel":"BoardChannel"}`
	const tasks = `{"channel":"TasksChannel"}`
	const review = `{"channel":"ReviewChannel"}`
	public, _ := request("GET", "/_leaves/channels", "", "", reader, 200)
	if strings.Contains(public, "ReviewChannel") {
		t.Fatal("reader could see the editor channel")
	}
	for _, bad := range []string{review, `{"channel":"MissingChannel"}`, `{"channel":"BoardChannel","id":"1"}`, "bad"} {
		command(c, "subscribe", bad)
		receive(t, c, "reject_subscription", bad)
	}
	sub := func(conn *websocket.Conn, id string) int64 {
		command(conn, "subscribe", id)
		receive(t, conn, "confirm_subscription", id)
		return receive(t, conn, "", id)
	}
	first := sub(c, board)
	previous := sub(c, tasks)
	only := sub(staff, review)
	// A retry must not register a second listener for the same identifier.
	command(c, "subscribe", tasks)
	receive(t, c, "confirm_subscription", tasks)
	request("PATCH", "/projects/1", `{"name":"Will roll back","tasks_attributes":[{"title":"Good","done":false},{}]}`, origin, editor, 422)
	request("PATCH", "/projects/1", `{"name":"Updated"}`, origin, editor, 200)
	if receive(t, c, "", board) != first+1 {
		t.Fatal("a rejected write changed the channel")
	}
	request("POST", "/projects/1/tasks", `{"title":"Observe","done":false}`, origin, editor, 201)
	if receive(t, c, "", tasks) != previous+1 {
		t.Fatal("task channel did not isolate the transaction")
	}
	command(c, "unsubscribe", tasks)
	command(c, "subscribe", review)
	receive(t, c, "reject_subscription", review)
	for _, name := range []string{"TasksChannel", "ReviewChannel", "BoardChannel"} {
		if out, err := app("broadcast", name).CombinedOutput(); err != nil {
			t.Fatalf("broadcast: %s %v", out, err)
		}
	}
	if receive(t, c, "", board) != first+2 || receive(t, staff, "", review) != only+1 {
		t.Fatal("wrong delivery after unsubscribe")
	}
	if sub(c, tasks) != previous+2 {
		t.Fatal("resubscribe did not synchronize")
	}
	command(c, "unsubscribe", tasks)
	command(c, "unsubscribe", board)
	command(c, "subscribe", review)
	receive(t, c, "reject_subscription", review)
	// A client message must never be relayed to another subscriber.
	command(staff, "message", review)
	expectClosed(t, ctx, staff)
	return c
}
