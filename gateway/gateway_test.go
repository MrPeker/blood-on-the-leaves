package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

func TestAccounts(t *testing.T) {
	for _, line := range []string{"", "user:admin:invalid", "user:reader:invalid"} {
		if _, err := newAccounts([]byte(line)); err == nil {
			t.Fatal("accepted malformed accounts")
		}
	}
	if userLine("a", "reader", strings.NewReader("short"), io.Discard) == nil {
		t.Fatal("accepted short password")
	}
	a := accounts{attempts: map[string]window{}}
	now := time.Now()
	for i := 0; i < 10; i++ {
		if !a.allow("client", now) {
			t.Fatal("unexpected limit")
		}
	}
	if a.allow("client", now) || !a.allow("client", now.Add(time.Minute)) {
		t.Fatal("login limit failed")
	}
}

func TestBoard(t *testing.T) {
	dir := os.Getenv("LEAVES_TEST_BOARD")
	if dir == "" {
		t.Skip("use make test-production to build the board")
	}
	tmp := t.TempDir()
	buf := make([]byte, 32)
	rand.Read(buf)
	key := hex.EncodeToString(buf)
	file := filepath.Join(tmp, "gate")
	if err := os.WriteFile(file, []byte(key), 0600); err != nil {
		t.Fatal(err)
	}
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	host := listener.Addr().String()
	listener.Close()
	_, port, _ := net.SplitHostPort(host)
	target, _ := url.Parse("http://" + host)
	env := []string{"LEAVES_ENV=production", "LEAVES_TIME_ZONES=America/New_York,Asia/Kathmandu", "LEAVES_DATABASE=" + filepath.Join(tmp, "board.sqlite3"), "LEAVES_GATE_FILE=" + file, "PORT=" + port}
	app := func(args ...string) *exec.Cmd {
		cmd := exec.Command(filepath.Join(dir, "app-server"), args...)
		cmd.Dir = dir
		cmd.Env = env
		return cmd
	}
	if out, err := app("db:migrate").CombinedOutput(); err != nil {
		t.Fatalf("migrate: %s %v", out, err)
	}
	child := app()
	child.Stderr = os.Stderr
	if err := child.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		child.Process.Signal(os.Interrupt)
		if err := child.Wait(); err != nil {
			t.Error(err)
		}
	}()
	for i := 0; ; i++ {
		res, err := http.Get(target.String() + "/up")
		if err == nil {
			res.Body.Close()
			if res.StatusCode != 401 {
				t.Fatal("backend open")
			}
			break
		}
		if i > 80 {
			t.Fatal(err)
		}
		time.Sleep(50 * time.Millisecond)
	}
	var users bytes.Buffer
	password := rand.Text()
	for _, role := range []string{"reader", "editor"} {
		if err := userLine(role, role, strings.NewReader(password), &users); err != nil {
			t.Fatal(err)
		}
	}
	auth, err := newAccounts(users.Bytes())
	if err != nil {
		t.Fatal(err)
	}
	gate := newGateway("", key, target, auth)
	gate.metrics = newMetrics()
	monitor := gate.monitor(t.Context(), "127.0.0.1:9380")
	scrape := func() string {
		return monitorCall(t, monitor, "GET", "/metrics", "127.0.0.1:9380", 200)
	}
	monitorCall(t, monitor, "GET", "/ready", "127.0.0.1:9380", 200)
	srv := httptest.NewUnstartedServer(gate)
	gate.host = srv.Listener.Addr().String()
	srv.StartTLS()
	defer srv.Close()
	client := srv.Client()
	client.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	ctx, cancel := context.WithTimeout(context.Background(), 120*time.Second)
	defer cancel()
	go gate.watch(ctx)
	request := func(method, path, body, origin, cookie string, status int) (string, string) {
		t.Helper()
		req, err := http.NewRequestWithContext(ctx, method, srv.URL+path, strings.NewReader(body))
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Content-Type", "application/json")
		if path == "/session" || strings.HasPrefix(body, "title=") || strings.HasPrefix(body, "time_zone=") {
			req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		}
		if origin != "" {
			req.Header.Set("Origin", origin)
		}
		req.Header.Set("Cookie", cookie)
		req.Header.Set("X-Leaves-Role", "editor")
		req.Header.Set("X-Leaves-User", "editor")
		req.Header.Set("X-Request-Id", "untrusted")
		req.Header.Set("X-Leaves-Measure", "1")
		req.Header.Set("X-Leaves-Route", "/forged")
		req.Header.Set("X-Leaves-Read-Source", "replica")
		req.Header.Set("X-Leaves-Host", "desk.localhost")
		req.Header.Set("X-Forwarded-Host", "desk.localhost")
		if path == "/_leaves/metrics" {
			req.Header.Set("X-Leaves-Poll", "metrics")
		} else {
			req.Header.Set("X-Leaves-Poll", "channels")
		}
		req.Header.Set("X-Leaves-Channel", "TasksChannel")
		req.Header.Set("X-Leaves-Ids", "1")
		req.Header.Set("X-Leaves-Record", "1")
		req.Header.Set("X-Leaves-Action", "set_done")
		res, err := client.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		data, _ := io.ReadAll(res.Body)
		if res.StatusCode != status {
			t.Fatalf("%s %s got %d, want %d: %.80s", method, path, res.StatusCode, status, data)
		}
		if res.Header.Get("Referrer-Policy") != "same-origin" {
			t.Fatal("form submissions must preserve the same-site origin")
		}
		if res.Header.Get("Cache-Control") != "private, no-store" {
			t.Fatal("cache policy missing")
		}
		if id := res.Header.Get("X-Request-Id"); id == "" || id == "untrusted" || res.Header.Get("X-Leaves-Route") != "" || res.Header.Get("X-Leaves-Read-Source") != "" {
			t.Fatal("unexpected request ID or internal response header")
		}
		if path == "/session" && status == 303 {
			c := res.Cookies()[0]
			if !c.Secure || !c.HttpOnly || c.SameSite != http.SameSiteStrictMode {
				t.Fatal("invalid session cookie")
			}
			return string(data), c.Name + "=" + c.Value
		}
		return string(data), ""
	}
	request("GET", "/board", "", "", "", 401)
	request("POST", "/session", "user=reader&password=x", srv.URL, "", 401)
	request("POST", "/session", "user=reader&password=x", "https://elsewhere.invalid", "", 403)
	_, reader := request("POST", "/session", "user=reader&password="+password, srv.URL, "", 303)
	_, editor := request("POST", "/session", "user=editor&password="+password, srv.URL, "", 303)
	for _, path := range []string{"/metrics", "/live", "/ready", "/_leaves/metrics"} {
		request("GET", path, "", "", editor, 404)
	}
	board, _ := request("GET", "/board", "", "", reader, 200)
	checkAssets(t, client, srv.URL, reader, board)
	request("GET", "/assets/leaves.js", "", "", reader, 200)
	request("POST", "/projects", "{}", srv.URL, reader, 403)
	request("POST", "/projects", "{}", "", editor, 403)
	request("POST", "/projects", strings.Repeat("x", 1048577), srv.URL, editor, 413)
	batch := `{"name":"Draft","tasks_attributes":[{"title":"Sketch","done":false}]}`
	request("POST", "/projects", batch, srv.URL, reader, 403)
	request("POST", "/projects", batch, "", editor, 403)
	request("POST", "/projects", `{"name":"Review"}`, srv.URL, editor, 201)
	request("POST", "/projects", batch, srv.URL, editor, 201)
	const settings = "/_leaves/time-zone"
	choose := func(cookie, zone string) {
		t.Helper()
		request("POST", settings, "time_zone="+url.QueryEscape(zone), srv.URL, cookie, 303)
	}
	request("POST", settings, "time_zone=Asia%2FKathmandu", srv.URL, "", 401)
	request("POST", settings, "time_zone=Asia%2FKathmandu", "", reader, 403)
	request("PUT", settings, "time_zone=Asia%2FKathmandu", srv.URL, reader, 403)
	request("POST", settings, "{}", srv.URL, reader, 415)
	request("POST", settings, "time_zone=Europe%2FLondon", srv.URL, reader, 422)
	request("POST", settings, "time_zone=&time_zone=", srv.URL, reader, 422)
	request("POST", settings, "time_zone=Asia%2FKathmandu&username=editor", srv.URL, reader, 422)
	choose(reader, "Asia/Kathmandu")
	choose(editor, "America/New_York")
	for cookie, zone := range map[string]string{reader: "Asia/Kathmandu", editor: "America/New_York"} {
		data, _ := request("GET", settings, "", "", cookie, 200)
		if !strings.Contains(data, `"time_zone":"`+zone+`"`) {
			t.Fatal("wrong user preference")
		}
	}
	const deadlines = "/projects/1/milestones"
	form := "title=Review&due_at=2024-11-03T01%3A30&_fold_due_at=later&_leaves_zone=America%2FNew_York"
	request("POST", deadlines, form, srv.URL, reader, 403)
	request("POST", deadlines, form, srv.URL, editor, 303)
	choose(editor, "Asia/Kathmandu")
	request("POST", deadlines, form, srv.URL, editor, 409)
	saved, _ := request("GET", deadlines, "", "", reader, 200)
	if strings.Count(saved, `"due_at"`) != 1 || !strings.Contains(saved, "2024-11-03T06:30:00Z") {
		t.Fatal("unexpected timestamp or stale form write")
	}
	choose(editor, "")
	reset, _ := request("GET", settings, "", "", editor, 200)
	if !strings.Contains(reset, `"time_zone":""`) {
		t.Fatal("application default was not restored")
	}
	request("GET", "/review/projects/1/tasks", "", "", reader, 404)
	items, _ := request("GET", "/tasks", "", "", reader, 200)
	if !strings.Contains(items, `"title":"Sketch"`) {
		t.Fatal("nested task missing")
	}
	brief := "/projects/1/brief"
	readOnlyBrief := "/api/v1" + brief
	request("POST", brief, `{"summary":"Initial"}`, srv.URL, editor, 201)
	request("PATCH", brief, `{"summary":"Changed"}`, srv.URL, reader, 403)
	request("PATCH", brief, `{"summary":"Changed"}`, srv.URL, editor, 200)
	request("PATCH", readOnlyBrief, `{"summary":"Blocked"}`, srv.URL, reader, 403)
	request("PATCH", readOnlyBrief, `{"summary":"Blocked"}`, srv.URL, editor, 405)
	summary, _ := request("GET", readOnlyBrief, "", "", reader, 200)
	if !strings.Contains(summary, `"summary":"Changed"`) {
		t.Fatal("the read-only route returned the wrong project brief")
	}
	childPath := "/projects/1/tasks"
	request("POST", childPath, `{"title":"Print","done":false}`, srv.URL, reader, 403)
	request("POST", childPath, `{"title":"Print","done":false}`, srv.URL, editor, 201)
	request("GET", childPath+"/1", "", "", reader, 404)
	request("DELETE", childPath+"/1", "", srv.URL, editor, 404)
	request("POST", "/api/v1/tasks", `{"title":"Ship","done":false}`, srv.URL, editor, 405)
	visible, _ := request("GET", childPath+"?q=Print", "", "", reader, 200)
	if !strings.Contains(visible, `"title":"Print"`) || strings.Contains(visible, `"title":"Sketch"`) {
		t.Fatal("nested list returned the wrong tasks")
	}
	named := checkChannels(t, ctx, client, gate.host, reader, editor, request, app)
	ws, _, err := websocket.Dial(ctx, "wss://"+gate.host+"/cable", &websocket.DialOptions{HTTPClient: client, HTTPHeader: http.Header{"Origin": {srv.URL}, "Cookie": {reader}}})
	if err != nil {
		t.Fatal(err)
	}
	defer ws.CloseNow()
	revision := func() int64 {
		var state struct{ Revision int64 }
		if err := wsjson.Read(ctx, ws, &state); err != nil {
			t.Fatal(err)
		}
		return state.Revision
	}
	initial := revision()
	request("POST", "/tasks", "title=Review&project_id=1&done=false", srv.URL, editor, 303)
	if revision() <= initial {
		t.Fatal("no WebSocket update")
	}
	for _, state := range []string{"true", "false"} {
		result, _ := request("GET", "/session", "", "", editor, 200)
		if !strings.Contains(result, `"notice":`+state) {
			t.Fatal("flash lifetime")
		}
	}
	if out, err := app("jobs:enqueue", "close_project", "1").CombinedOutput(); err != nil {
		t.Fatalf("enqueue: %s %v", out, err)
	}
	report := scrape()
	for _, field := range []string{
		"leaves_database_reads_total{source=\"replica\"} 0\n",
		"leaves_queue_scrape_success 1\n", "leaves_jobs{state=\"ready\"} 1\n",
		"leaves_channel_actions_total{status=\"403\"} 1\n",
		"leaves_http_request_duration_seconds_bucket{route=\"/projects/{id}/tasks\",le=\"+Inf\"}",
		"leaves_http_requests_total{method=\"GET\",route=\"/cable\",status=\"101\"}",
	} {
		if !strings.Contains(report, field) {
			t.Errorf("missing metric %s", field)
		}
	}
	if gate.metrics.sockets.Load() < 2 || gate.metrics.inFlight.Load() != 0 {
		t.Fatal("active sockets counted as pending HTTP requests")
	}
	for _, private := range []string{key, password, editor, "Print", "Sketch", "/projects/1/", "/forged"} {
		if strings.Contains(report, private) {
			t.Fatal("sensitive data in metrics")
		}
	}
	if out, err := app("jobs:work").CombinedOutput(); err != nil {
		t.Fatalf("work: %s %v", out, err)
	}
	if revision() <= initial+1 {
		t.Fatal("no job update")
	}
	if !strings.Contains(scrape(), "leaves_jobs{state=\"ready\"} 0\n") {
		t.Fatal("stale queue count")
	}
	result, _ := request("GET", "/tasks", "", "", reader, 200)
	if !strings.Contains(result, `"done":true`) {
		t.Fatal("job did not persist")
	}
	request("DELETE", "/session", "", srv.URL, reader, 204)
	request("GET", "/board", "", "", reader, 401)
	expectClosed(t, ctx, named)
	if _, _, err := ws.Read(ctx); err == nil {
		t.Fatal("socket survived revocation")
	}
	t.Run("shared sessions", func(t *testing.T) {
		checkSharedGateways(t, target, key, users.Bytes(), password, app)
	})
}
