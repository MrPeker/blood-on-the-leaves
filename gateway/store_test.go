package main

import (
	"bytes"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os/exec"
	"strings"
	"testing"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

// Independent TLS listeners behind a common public origin, with no shared
// in-process accounts, rate counters or socket tracking.
func checkSharedGateways(t *testing.T, target *url.URL, key string, users []byte, password string, app func(...string) *exec.Cmd) {
	ctx := t.Context()
	var host string
	start := func(data []byte, backend *url.URL) (*httptest.Server, *sessionStore) {
		t.Helper()
		auth, err := newAccounts(data)
		if err != nil {
			t.Fatal(err)
		}
		gate := newGateway(host, key, backend, auth)
		srv := httptest.NewUnstartedServer(gate)
		if host == "" {
			host = srv.Listener.Addr().String()
			gate.host = host
		}
		if gate.configureSessions("invalid") == nil {
			t.Fatal("accepted unknown session store")
		}
		if err := gate.configureSessions("database"); err != nil {
			t.Fatal(err)
		}
		srv.StartTLS()
		t.Cleanup(srv.Close)
		t.Cleanup(auth.db.client.CloseIdleConnections)
		srv.Client().CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
		go gate.watch(ctx)
		return srv, auth.db
	}
	first, a := start(users, target)
	second, b := start(users, target)
	request := func(srv *httptest.Server, method, path, body, cookie string, want int) (string, string) {
		t.Helper()
		req, err := http.NewRequestWithContext(ctx, method, srv.URL+path, strings.NewReader(body))
		if err != nil {
			t.Fatal(err)
		}
		req.Host = host
		req.Header.Set("Cookie", cookie)
		req.Header.Set("Origin", first.URL)
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		if path == "/_leaves/sessions" {
			req.Header.Set("Content-Type", "application/json")
			req.Header.Set("X-Leaves-Store", "delete")
		}
		res, err := srv.Client().Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		data, err := io.ReadAll(res.Body)
		if err != nil || res.StatusCode != want {
			t.Fatalf("%s %s got %d, want %d (%v)", method, path, res.StatusCode, want, err)
		}
		return string(data), strings.Split(res.Header.Get("Set-Cookie"), ";")[0]
	}
	readerForm := "user=reader&password=" + password
	editorForm := "user=editor&password=" + password
	_, reader := request(first, "POST", "/session", readerForm, "", 303)
	request(second, "GET", "/board", "", reader, 200)
	request(second, "POST", "/projects", "name=Draft", reader, 403)
	_, old := request(second, "POST", "/session", editorForm, "", 303)
	_, editor := request(first, "POST", "/session", editorForm, old, 303)
	request(second, "GET", "/session", "", old, 401)
	id := a.digest("session", strings.TrimPrefix(editor, cookieName+"="))
	request(first, "POST", "/_leaves/sessions", `["`+id+`"]`, editor, 404)
	request(first, "POST", "/tasks", "title=Share&project_id=1&done=false", editor, 303)
	for i, srv := range []*httptest.Server{second, first} {
		body, _ := request(srv, "GET", "/session", "", editor, 200)
		if strings.Contains(body, `"notice":true`) != (i == 0) {
			t.Fatal("notice did not cross gateways exactly once")
		}
	}
	roleChange, _ := start(bytes.Replace(users, []byte("editor:editor:"), []byte("editor:reader:"), 1), target)
	request(roleChange, "GET", "/session", "", editor, 401)
	// Use the other valid bcrypt hash to simulate a credential replacement.
	rows := strings.Split(strings.TrimSpace(string(users)), "\n")
	swapped := []byte("editor:editor:" + strings.Split(rows[0], ":")[2])
	hashChange, _ := start(swapped, target)
	request(hashChange, "GET", "/board", "", editor, 401)
	down := httptest.NewServer(http.NotFoundHandler())
	unavailable, _ := url.Parse(down.URL)
	down.Close()
	offline, _ := start(users, unavailable)
	request(offline, "GET", "/session", "", editor, 503)
	request(offline, "POST", "/session", editorForm, "", 503)
	request(offline, "DELETE", "/session", "", editor, 503)
	request(first, "GET", "/session", "", editor, 200)

	// A second gateway starts with an empty in-memory message log. It must
	// restore the retained interval from the database before confirming.
	const board = `{"channel":"BoardChannel"}`
	connect := func(srv *httptest.Server) *websocket.Conn {
		t.Helper()
		c, _, err := websocket.Dial(ctx, "wss://"+srv.Listener.Addr().String()+"/cable", &websocket.DialOptions{
			Host: host, HTTPClient: srv.Client(), Subprotocols: []string{cableProtocol},
			HTTPHeader: http.Header{"Origin": {first.URL}, "Cookie": {reader}},
		})
		if err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { c.CloseNow() })
		receive(t, c, "welcome", "")
		return c
	}
	original := connect(first)
	resumeSubscription(t, original, board, "start", false)
	receive(t, original, "", board)
	idle := readRecovery(t, original, board, "ping").Cursors[board]
	original.CloseNow()
	for _, payload := range []string{`"first"`, `"second"`} {
		if out, err := app("publish", "BoardChannel", payload).CombinedOutput(); err != nil {
			t.Fatalf("publish %s: %v", out, err)
		}
	}
	resumed := connect(second)
	resumeSubscription(t, resumed, board, idle, false)
	recoverMessage(t, resumed, board, `"first"`)
	recoverMessage(t, resumed, board, `"second"`)
	receive(t, resumed, "", board)

	c, _, err := websocket.Dial(ctx, "wss://"+host+"/cable", &websocket.DialOptions{
		HTTPClient: first.Client(), Subprotocols: []string{cableProtocol},
		HTTPHeader: http.Header{"Origin": {first.URL}, "Cookie": {reader}},
	})
	if err != nil {
		t.Fatal(err)
	}
	defer c.CloseNow()
	receive(t, c, "welcome", "")
	const tasks = `{"channel":"TasksChannel"}`
	if err := wsjson.Write(ctx, c, map[string]string{"command": "subscribe", "identifier": tasks}); err != nil {
		t.Fatal(err)
	}
	receive(t, c, "confirm_subscription", tasks)
	receive(t, c, "", tasks)
	request(second, "DELETE", "/session", "", reader, 204)
	expectClosed(t, ctx, c)
	expectClosed(t, ctx, resumed)
	request(first, "GET", "/board", "", reader, 401)

	stores := []*sessionStore{a, b}
	for op, arg := range map[string]string{"attempt": a.digest("address", "192.0.2.1"), "action": id} {
		limit := 10
		if op == "action" {
			limit = 60
		}
		for i := 0; i < limit; i++ {
			if status := stores[i%2].call(ctx, op, []string{arg}, nil); status != 204 {
				t.Fatalf("%s %d: %d", op, i, status)
			}
		}
		if status := a.call(ctx, op, []string{arg}, nil); status != 429 {
			t.Fatalf("%s ignored shared limit: %d", op, status)
		}
	}
	_, reader = request(second, "POST", "/session", readerForm, "", 303)
	if err := app("sessions:revoke", "editor").Run(); err != nil {
		t.Fatal(err)
	}
	request(first, "GET", "/session", "", reader, 200)
	request(second, "GET", "/session", "", editor, 401)
	if status := a.call(ctx, "action", []string{id}, nil); status != 401 {
		t.Fatalf("action after revocation: %d", status)
	}
	if err := app("sessions:clear").Run(); err != nil {
		t.Fatal(err)
	}
	request(second, "GET", "/session", "", reader, 401)
}
