package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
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
		if kind == "deleted" && frame.Identifier == id && frame.Type == "" && string(frame.Message) == `{"deleted":true}` {
			return -1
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

func broadcastPayload(t *testing.T, c *websocket.Conn, id string) json.RawMessage {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	for {
		var frame received
		if err := wsjson.Read(ctx, c, &frame); err != nil {
			t.Fatal(err)
		}
		if frame.Type == "ping" {
			continue
		}
		var msg struct{ Broadcast json.RawMessage }
		if frame.Type != "" || frame.Identifier != id || json.Unmarshal(frame.Message, &msg) != nil || msg.Broadcast == nil {
			t.Fatalf("expected a broadcast on %s, got %+v %s", id, frame, frame.Message)
		}
		return msg.Broadcast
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

func TestRecordIdentifier(t *testing.T) {
	for _, id := range []string{"1", `"1"`, "9223372036854775807", `"9007199254740993"`} {
		key, ok := parseIdentifier(`{"id":` + id + `,"channel":"A"}`)
		if !ok || key.channel != "A" || strconv.FormatInt(key.id, 10) != strings.Trim(id, `"`) {
			t.Fatal(id)
		}
	}
	for _, id := range []string{"null", "-1", "0", "1e2", `"01"`, "9223372036854775808", "1.5", "true", `"1","id":2`, `1,"other":2`, `1,"channel":"B"`} {
		if _, ok := parseIdentifier(`{"channel":"A","id":` + id + `}`); ok {
			t.Fatal(id)
		}
	}
}

func TestActionInput(t *testing.T) {
	for _, raw := range []string{`null`, `[]`, `{}{}`, `{"action":null}`, `{"action":"go","action":"stop"}`, `{"done":1,"done":2}`, `{"action":"a/b"}`} {
		if _, _, ok := parseAction(raw); ok {
			t.Fatal("accepted", raw)
		}
	}
	for _, raw := range []string{`{"id":9223372036854775807}`, `{"action":"receive","id":9223372036854775807}`} {
		if name, args, ok := parseAction(raw); !ok || name != "receive" || strings.TrimSpace(string(args)) != `{"id":9223372036854775807}` {
			t.Fatal("bad payload", raw)
		}
	}
	s := new(session)
	now := time.Now()
	for i := 0; i < 60; i++ {
		if !s.allowAction(now) {
			t.Fatal("early throttle")
		}
	}
	if s.allowAction(now) || !s.allowAction(now.Add(time.Minute)) {
		t.Fatal("session action limit")
	}
}

func perform(t *testing.T, conn *websocket.Conn, id, data string, want int) string {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 8*time.Second)
	defer cancel()
	if err := wsjson.Write(ctx, conn, map[string]string{"command": "message", "identifier": id, "data": data}); err != nil {
		t.Fatal(err)
	}
	for {
		var frame received
		if err := wsjson.Read(ctx, conn, &frame); err != nil {
			t.Fatal(err)
		}
		if frame.Type == "ping" {
			continue
		}
		var reply struct {
			Action string
			Status int
			Result json.RawMessage
		}
		if frame.Identifier != id || frame.Type != "" || json.Unmarshal(frame.Message, &reply) != nil || reply.Status != want {
			t.Fatalf("wanted action status %d, received %+v %s", want, frame, frame.Message)
		}
		if want != 200 && reply.Result != nil {
			t.Fatal("failure exposed a result")
		}
		if want == 200 && (reply.Result == nil || reply.Action == "") {
			t.Fatal("missing action result")
		}
		return string(reply.Result)
	}
}

func TestRecordPolling(t *testing.T) {
	g := new(gateway)
	key := recordKey{"TasksChannel", 1}
	for id := int64(1); id <= 129; id++ {
		g.updates.track(recordKey{key.channel, id}, 1)
	}
	g.updates.track(key, 1)
	g.updates.track(key, -1)
	if len(g.updates.groupedIDs()[key.channel]) != 129 {
		t.Fatal("lost a shared subscription")
	}
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if len(strings.Split(r.Header.Get("X-Leaves-Ids"), ",")) > 128 {
			t.Error("unbounded batch")
		}
		switch r.URL.Path {
		case "/ok":
			w.Write([]byte("[]"))
		case "/down":
			w.WriteHeader(503)
		case "/bad":
			w.Write([]byte(`[{"id":1}]`))
		case "/short":
			w.Write([]byte(`[{"id":1,"revision":2}`))
		}
	}))
	defer srv.Close()
	for _, path := range []string{"/down", "/bad", "/short", "/ok"} {
		r, err := http.NewRequest("GET", srv.URL+path, nil)
		if err != nil {
			t.Fatal(err)
		}
		s := snapshot{channels: map[string]channelState{key.channel: {Record: true}}}
		g.pollRecords(t.Context(), srv.Client(), r, &s)
		if path == "/ok" {
			if len(s.records) != 129 || s.records[key] != -1 {
				t.Fatal("missing batch")
			}
		} else if len(s.records) > 0 {
			t.Fatal("failure signaled a deletion")
		}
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
	publish := func(args ...string) {
		t.Helper()
		if out, err := app(append([]string{"publish"}, args...)...).CombinedOutput(); err != nil {
			t.Fatalf("publish: %s %v", out, err)
		}
	}
	publish("BoardChannel", `"before subscription"`)
	public, _ := request("GET", "/_leaves/channels", "", "", reader, 200)
	if strings.Contains(public, "ReviewChannel") || !strings.Contains(public, "TasksChannel") {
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
	publish("BoardChannel", `{"notice":"Review"}`)
	publish("ReviewChannel", `{"draft":true}`)
	publish("BoardChannel", `[1,2]`)
	if string(broadcastPayload(t, c, board)) != `{"notice":"Review"}` || string(broadcastPayload(t, c, board)) != "[1,2]" {
		t.Fatal("broadcast order or isolation failed")
	}
	if string(broadcastPayload(t, staff, review)) != `{"draft":true}` {
		t.Fatal("editor-only message missing")
	}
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
	const one = `{"channel":"TasksChannel","id":1}`
	const two = `{"channel":"TasksChannel","id":"2"}`
	// A client can disconnect after a broadcast and before the next revision.
	// Use its last processed frame, including when a different stream advanced.
	publish("TasksChannel", "1", `"already sent"`)
	saved := resumeSubscription(t, c, one, "start", false)
	receive(t, c, "", one)
	command(c, "unsubscribe", one)
	command(c, "subscribe", review)
	receive(t, c, "reject_subscription", review)
	publish("TasksChannel", "1", `"missed one"`)
	publish("TasksChannel", "2", `"different record"`)
	publish("TasksChannel", `"list only"`)
	publish("TasksChannel", "1", `"missed two"`)
	partial := dial(reader, origin, cableProtocol, 101)
	resumeSubscription(t, partial, one, saved, false)
	afterOne := recoverMessage(t, partial, one, `"missed one"`)
	partial.CloseNow()
	resumeSubscription(t, c, one, afterOne, false)
	recoverMessage(t, c, one, `"missed two"`)
	receive(t, c, "", one)
	// A duplicate subscribe cannot rewind an active listener.
	resumeSubscription(t, c, one, saved, false)
	publish("TasksChannel", "1", `"live"`)
	recoverMessage(t, c, one, `"live"`)
	readRecovery(t, c, one, "ping")
	command(c, "unsubscribe", one)
	resumeSubscription(t, c, two, saved, true)
	receive(t, c, "", two)
	command(c, "unsubscribe", two)
	resumeSubscription(t, staff, one, saved, true)
	receive(t, staff, "", one)
	command(staff, "unsubscribe", one)
	if err := wsjson.Write(ctx, c, map[string]string{"command": "subscribe", "identifier": review, "resume": saved}); err != nil {
		t.Fatal(err)
	}
	readRecovery(t, c, review, "reject_subscription")
	for _, bad := range []string{`{"channel":"TasksChannel","id":999}`, `{"channel":"TasksChannel","id":"0"}`, `{"channel":"ReviewChannel","id":1}`} {
		command(c, "subscribe", bad)
		receive(t, c, "reject_subscription", bad)
	}
	base := sub(c, one)
	second := sub(c, two)
	publish("TasksChannel", `"list only"`)
	publish("TasksChannel", "2", `{"notice":"only two"}`)
	if string(broadcastPayload(t, c, two)) != `{"notice":"only two"}` {
		t.Fatal("record publication not scoped")
	}
	request("POST", "/_leaves/actions", `{"done":true}`, origin, editor, 404)
	perform(t, c, one, `{"action":"set_done","done":true}`, 403)
	if err := wsjson.Write(ctx, staff, map[string]string{"command": "message", "identifier": one, "data": `{"action":"set_done","done":true}`}); err != nil {
		t.Fatal(err)
	}
	receive(t, staff, "reject_subscription", one)
	if sub(staff, one) != base {
		t.Fatal("unconfirmed or reader action wrote data")
	}
	perform(t, staff, one, `{"action":"other"}`, 404)
	perform(t, staff, one, `{"action":"move_task","task_id":"2","done":true}`, 422)
	perform(t, staff, one, `{"action":"set_done","done":true,"id":2}`, 422)
	perform(t, staff, one, `{"action":"set_done","done":"true"}`, 422)
	perform(t, staff, one, `{"action":"set_done","done":true,"done":false}`, 400)
	if result := perform(t, staff, one, `{"action":"set_done","done":true}`, 200); result != `{"done":true}` {
		t.Fatal(result)
	}
	base++
	for _, conn := range []*websocket.Conn{c, staff} {
		var task struct {
			TaskID string `json:"task_id"`
			Done   bool
		}
		if err := json.Unmarshal(broadcastPayload(t, conn, one), &task); err != nil || task.TaskID != "1" || !task.Done {
			t.Fatalf("missing committed task broadcast: %+v (%v)", task, err)
		}
	}
	if receive(t, c, "", one) != base || receive(t, staff, "", one) != base {
		t.Fatal("action revision or isolation failed")
	}
	command(staff, "unsubscribe", one)
	perform(t, staff, review, `{"action":"set_done","done":true}`, 404)
	task, _ := request("GET", "/tasks/1", "", "", reader, 200)
	if !strings.Contains(task, `"done":true`) {
		t.Fatal("action was not persisted")
	}
	request("PATCH", "/projects/1", `{"tasks_attributes":[{"id":2,"title":"Rollback"},{}]}`, origin, editor, 422)
	request("PATCH", "/tasks/2", `{"title":"Changed"}`, origin, editor, 200)
	if receive(t, c, "", two) != second+1 {
		t.Fatal("record revision includes rolled-back write")
	}
	if out, err := app("broadcast", "TasksChannel", "1").CombinedOutput(); err != nil {
		t.Fatalf("targeted broadcast: %s %v", out, err)
	}
	if receive(t, c, "", one) != base+1 {
		t.Fatal("targeted broadcast changed another subscriber")
	}
	command(c, "unsubscribe", one)
	command(c, "subscribe", review)
	receive(t, c, "reject_subscription", review)
	request("PATCH", "/tasks/1", `{"title":"Unsubscribed"}`, origin, editor, 200)
	request("DELETE", "/tasks/2", "", origin, editor, 204)
	receive(t, c, "deleted", two)
	receive(t, c, "reject_subscription", two)
	command(c, "subscribe", two)
	receive(t, c, "reject_subscription", two)
	// A client message must never be relayed to another subscriber.
	command(staff, "message", review)
	expectClosed(t, ctx, staff)
	return c
}
