// Command leaves-gateway serves one Leaves app over HTTPS.
package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/tls"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"
)

func required(name string) string {
	value := os.Getenv(name)
	if value == "" {
		log.Fatal("missing ", name)
	}
	return value
}

func secretFile(name string) []byte {
	return bytes.TrimSpace(privateFile(name))
}

func privateFile(name string) []byte {
	file, err := os.Open(required(name))
	if err != nil {
		log.Fatal("cannot open ", name)
	}
	defer file.Close()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || info.Size() > 1<<20 {
		log.Fatal(name, " must refer to a private regular file (mode 0600)")
	}
	data, err := io.ReadAll(file)
	if err != nil {
		log.Fatal("cannot read ", name)
	}
	return data
}

func main() {
	if len(os.Args) == 2 && (os.Args[1] == "smtp" || os.Args[1] == "smtp-envelope" || os.Args[1] == "smtp-check") {
		os.Exit(sendSMTP(os.Args[1]))
	}
	if len(os.Args) == 2 && os.Args[1] == "receive" {
		receiveLocal()
		return
	}
	if len(os.Args) > 1 {
		if len(os.Args) != 4 || os.Args[1] != "user" {
			log.Fatal("usage: leaves-gateway user NAME reader|editor < password-file or leaves-gateway receive|smtp < message.eml or leaves-gateway smtp-check")
		}
		if err := userLine(os.Args[2], os.Args[3], os.Stdin, os.Stdout); err != nil {
			log.Fatal(err)
		}
		return
	}
	origin := required("LEAVES_ORIGIN")
	u, err := url.Parse(origin)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" || origin != "https://"+u.Host {
		log.Fatal("LEAVES_ORIGIN must be an HTTPS origin without a trailing slash")
	}
	key := string(secretFile("LEAVES_GATE_FILE"))
	if value, err := hex.DecodeString(key); err != nil || len(value) != 32 {
		log.Fatal("expected a 32-byte hex gateway key")
	}
	port, err := strconv.ParseUint(required("PORT"), 10, 16)
	if err != nil || port == 0 {
		log.Fatal("invalid loopback PORT")
	}
	target := &url.URL{Scheme: "http", Host: fmt.Sprintf("127.0.0.1:%d", port)}
	auth, err := newAccounts(secretFile("LEAVES_USERS"))
	if err != nil {
		log.Fatal(err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	gate := newGateway(u.Host, key, target, auth)
	if os.Getenv("LEAVES_MAILBOX_KEY_FILE") != "" {
		gate.enableRelay()
	}
	if err := gate.configureSessions(os.Getenv("LEAVES_SESSION_STORE")); err != nil {
		log.Fatal(err)
	}
	switch os.Getenv("LEAVES_ACCESS_LOG") {
	case "":
	case "json":
		gate.access = log.New(os.Stderr, "", 0)
	default:
		log.Fatal("LEAVES_ACCESS_LOG must be json or empty")
	}
	if port := os.Getenv("LEAVES_MONITOR_PORT"); port != "" {
		monitor, err := gate.startMonitor(ctx, port)
		if err != nil {
			log.Fatal(err)
		}
		defer monitor.Close()
	}
	go gate.watch(ctx)
	server := &http.Server{Addr: required("LEAVES_LISTEN"), Handler: gate, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 20 * time.Second, WriteTimeout: 30 * time.Second, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 16384, TLSConfig: &tls.Config{MinVersion: tls.VersionTLS12}}
	done := make(chan struct{})
	go func() {
		<-ctx.Done()
		wait, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		if err := server.Shutdown(wait); err != nil {
			log.Print("shutdown timed out")
		}
		close(done)
	}()
	if err := server.ListenAndServeTLS(required("LEAVES_CERT"), required("LEAVES_KEY")); !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
	<-done
}

type gateway struct {
	host, key string
	target    *url.URL
	auth      *accounts
	proxy     *httputil.ReverseProxy
	updates   hub
	access    *log.Logger
	metrics   *gatewayMetrics
	mailbox   *mailPolicy
}

func gatewayTransport() *http.Transport {
	return &http.Transport{DialContext: (&net.Dialer{Timeout: 3 * time.Second}).DialContext, ResponseHeaderTimeout: 12 * time.Second, MaxConnsPerHost: 32, DisableCompression: true}
}

// Only a content-addressed application asset may outlive the request in
// a browser cache. Never enable shared caching for an authenticated route.
func proxyCache(res *http.Response) string {
	const immutable = "private, max-age=31536000, immutable"
	const noStore = "private, no-store"
	path := res.Request.URL.Path
	if res.Request.Method != "GET" || !strings.HasPrefix(path, "/assets/") ||
		(res.StatusCode != 200 && res.StatusCode != 304) || res.Header.Get("Cache-Control") != immutable {
		return noStore
	}
	tag := res.Header.Get("ETag")
	dot := strings.LastIndexByte(path, '.')
	if len(tag) != 66 || tag[0] != '"' || tag[65] != '"' || dot < 0 || !strings.HasSuffix(path[:dot], "-"+tag[1:65]) {
		return noStore
	}
	if _, err := hex.DecodeString(tag[1:65]); err != nil {
		return noStore
	}
	return immutable
}

// The origin belongs to this gateway. Never copy a shard selector from
// client headers, including for internal calls that have no browser request.
func backendIdentity(r *http.Request, key, host, role string) {
	r.Header.Set("Authorization", "Gateway "+key)
	r.Header.Set("X-Leaves-Host", host)
	r.Header.Set("X-Leaves-Role", role)
}

func newGateway(host, key string, target *url.URL, auth *accounts) *gateway {
	g := &gateway{host: host, key: key, target: target, auth: auth}
	g.proxy = &httputil.ReverseProxy{
		Transport: gatewayTransport(),
		Rewrite: func(p *httputil.ProxyRequest) {
			p.SetURL(target)
			p.Out.Host = target.Host
			// Only pass fields used by the Blood app. Never pass client-supplied identity or cookies.
			p.Out.Header = make(http.Header)
			for _, name := range []string{"Accept", "Content-Type", "If-None-Match", "Accept-Language"} {
				if value := p.In.Header.Get(name); value != "" {
					p.Out.Header.Set(name, value)
				}
			}
			if event, ok := p.In.Context().Value(traceKey{}).(*requestEvent); ok {
				p.Out.Header.Set("X-Leaves-Measure", "1")
				p.Out.Header.Set("X-Request-Id", event.ID)
			}
			p.Out.Header.Set("Origin", "http://"+target.Host)
			s := p.In.Context().Value(identity{}).(*session)
			backendIdentity(p.Out, key, g.host, s.role)
			p.Out.Header.Set("X-Leaves-User", s.user)
			p.Out.Trailer = nil
		},
		ModifyResponse: func(res *http.Response) error {
			captureRoute(res)
			res.Header.Del("Set-Cookie")
			// ServeHTTP already sets nosniff on every gateway response.
			res.Header.Del("X-Content-Type-Options")
			res.Header.Set("Cache-Control", proxyCache(res))
			if res.StatusCode == 303 && res.Request.Method == "POST" {
				s := res.Request.Context().Value(identity{}).(*session)
				if auth.db == nil {
					s.notice.Store(true)
				} else if auth.db.call(res.Request.Context(), "notice", []string{s.digest}, nil) != 204 {
					// The form was already committed. Preserve the redirect.
					log.Print("could not save the session notice")
				}
			}
			return nil
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			if g.metrics != nil {
				g.metrics.failures.Add(1)
			}
			if event, ok := r.Context().Value(traceKey{}).(*requestEvent); ok {
				event.Route = "proxy"
			}
			w.Header().Set("Cache-Control", "private, no-store")
			http.Error(w, "Service unavailable", 503)
		},
	}
	return g
}

type identity struct{}

func (g *gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Strict-Transport-Security", "max-age=31536000")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("X-Frame-Options", "DENY")
	w.Header().Set("Referrer-Policy", "same-origin")
	w.Header().Set("Cache-Control", "private, no-store")
	w.Header().Set("X-Request-Id", rand.Text())
	if g.metrics != nil || g.access != nil {
		g.observe(w, r)
		return
	}
	g.serve(w, r)
}

func (g *gateway) serve(w http.ResponseWriter, r *http.Request) {
	if r.Host != g.host || r.URL.IsAbs() {
		http.Error(w, "Invalid host", 421)
		return
	}
	if r.URL.Path == "/_leaves/relay" {
		g.relay(w, r)
		return
	}
	if r.Method != "GET" && r.Method != "POST" && r.Method != "PUT" && r.Method != "PATCH" && r.Method != "DELETE" {
		http.Error(w, "Method not allowed", 405)
		return
	}
	if r.Method != "GET" || r.URL.Path == "/cable" {
		if origins := r.Header.Values("Origin"); len(origins) != 1 || origins[0] != "https://"+g.host {
			http.Error(w, "Invalid origin", 403)
			return
		}
	}
	if r.Method == "GET" && r.URL.Path == "/favicon.ico" {
		w.WriteHeader(http.StatusNoContent)
		return
	}
	if r.Method == "GET" && r.URL.Path == "/signin" {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
		language := signInLanguage(w, r)
		if language == "tr" {
			fmt.Fprintf(w, loginPage, language, "Giriş yap", "Kullanıcı adı", "Parola")
		} else {
			fmt.Fprintf(w, loginPage, language, "Sign in", "Username", "Password")
		}
		return
	}
	if r.URL.Path == "/session" && r.Method == "POST" {
		g.auth.login(w, r)
		return
	}
	s, status := g.auth.lookup(r)
	if status != 200 && status != 401 {
		http.Error(w, "Session service unavailable", 503)
		return
	}
	if s == nil {
		if r.Method == "GET" && strings.Contains(r.Header.Get("Accept"), "text/html") {
			http.Redirect(w, r, "/signin", 303)
			return
		}
		http.Error(w, "Sign in required", 401)
		return
	}
	switch r.URL.Path {
	case "/session":
		g.auth.manage(w, r, s)
		return
	case "/cable":
		if r.Method != "GET" {
			http.Error(w, "GET required", 405)
			return
		}
		g.subscribe(w, r, s)
		return
	}
	personal := r.Method == "POST" && r.URL.EscapedPath() == "/_leaves/time-zone"
	if r.Method != "GET" && s.role != "editor" && !personal {
		http.Error(w, "Read only", 403)
		return
	}
	if r.Header.Get("Upgrade") != "" || r.Method == "GET" && r.ContentLength != 0 {
		http.Error(w, "Invalid request", 400)
		return
	}
	if r.Method != "GET" {
		data, err := io.ReadAll(http.MaxBytesReader(w, r.Body, 1<<20))
		if err != nil {
			http.Error(w, "Invalid or oversized request", 413)
			return
		}
		r.Body = io.NopCloser(bytes.NewReader(data))
		r.ContentLength = int64(len(data))
		r.TransferEncoding = nil
	}
	// The proxy supplies one definitive cache policy in both response paths.
	w.Header().Del("Cache-Control")
	g.proxy.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identity{}, s)))
}
