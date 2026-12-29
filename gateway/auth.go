package main

import (
	"bytes"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"regexp"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"golang.org/x/crypto/bcrypt"
)

const cookieName = "__Host-leaves"
const loginPage = `<!doctype html><html lang="%[1]s"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>%[2]s</title><style>
body{max-width:22rem;margin:14vh auto;padding:0 1rem;font:1.1rem system-ui;color:#181817}h1{font:3.6rem Georgia;letter-spacing:-.05em}input,button{box-sizing:border-box;width:100%%;font:inherit;padding:.8rem;margin:.4rem 0 1.4rem;border:1px solid #999;border-radius:6px}button{color:white;background:#181817;cursor:pointer}</style>
<form action="/session" method="post"><h1>%[2]s</h1><label>%[3]s<input name="user" autocomplete="username" required></label><label>%[4]s<input type="password" name="password" autocomplete="current-password" required></label><button>%[2]s</button></form></html>`

var username = regexp.MustCompile("^[a-zA-Z0-9_.-]{1,64}$")
var invalidAccount = errors.New("invalid user, role or password hash")

type account struct {
	role string
	hash []byte
}
type session struct {
	digest     string
	user, role string
	until      time.Time
	notice     atomic.Bool
	revoked    chan struct{}
	actionMu   sync.Mutex
	actions    window
}
type window struct {
	count int
	until time.Time
}
type accounts struct {
	db       *sessionStore
	users    map[string]account
	dummy    []byte
	mu       sync.Mutex
	sessions map[string]*session
	attempts map[string]window
	slots    chan struct{}
}

func validLogin(user, role string) bool {
	return username.MatchString(user) && (role == "reader" || role == "editor")
}

func userLine(user, role string, source io.Reader, out io.Writer) error {
	if !validLogin(user, role) {
		return invalidAccount
	}
	password, err := io.ReadAll(io.LimitReader(source, 75))
	if err != nil {
		return err
	}
	password = bytes.TrimSuffix(password, []byte("\n"))
	if len(password) < 14 || len(password) > 72 || bytes.ContainsAny(password, "\r\n") {
		return errors.New("use a single password of 14 to 72 bytes")
	}
	hash, err := bcrypt.GenerateFromPassword(password, 12)
	if err != nil {
		return err
	}
	_, err = fmt.Fprintf(out, "%s:%s:%s\n", user, role, hash)
	return err
}

func newAccounts(data []byte) (*accounts, error) {
	a := &accounts{users: map[string]account{}, sessions: map[string]*session{}, attempts: map[string]window{}, slots: make(chan struct{}, 4)}
	for _, row := range strings.Split(strings.TrimSpace(string(data)), "\n") {
		parts := strings.Split(row, ":")
		if len(parts) != 3 || !validLogin(parts[0], parts[1]) {
			return nil, invalidAccount
		}
		if _, ok := a.users[parts[0]]; ok {
			return nil, invalidAccount
		}
		hash := []byte(parts[2])
		if cost, err := bcrypt.Cost(hash); err != nil || cost != 12 || len(hash) != 60 {
			return nil, invalidAccount
		}
		a.users[parts[0]] = account{parts[1], hash}
		a.dummy = hash
	}
	return a, nil
}

func (a *accounts) cleanup(now time.Time) {
	a.mu.Lock()
	defer a.mu.Unlock()
	for k, v := range a.sessions {
		if !now.Before(v.until) {
			close(v.revoked)
			delete(a.sessions, k)
		}
	}
	for k, v := range a.attempts {
		if !now.Before(v.until) {
			delete(a.attempts, k)
		}
	}
}

func (a *accounts) allow(ip string, now time.Time) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	v, ok := a.attempts[ip]
	if !ok && len(a.attempts) >= 4096 {
		return false
	}
	if !now.Before(v.until) {
		v = window{until: now.Add(time.Minute)}
	}
	if v.count >= 10 {
		return false
	}
	v.count++
	a.attempts[ip] = v
	return true
}

func (a *accounts) login(w http.ResponseWriter, r *http.Request) {
	ip, _, _ := net.SplitHostPort(r.RemoteAddr)
	if a.db != nil {
		if status := a.db.call(r.Context(), "attempt", []string{a.db.digest("address", ip)}, nil); status != 204 {
			if status == 429 {
				signInError(w, r, "Try again later", "Daha sonra yeniden deneyin.", 429)
			} else {
				signInError(w, r, "Session service unavailable", "Oturum hizmeti kullanılamıyor.", 503)
			}
			return
		}
	} else if !a.allow(ip, time.Now()) {
		signInError(w, r, "Try again later", "Daha sonra yeniden deneyin.", 429)
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 4096)
	if err := r.ParseForm(); err != nil {
		signInError(w, r, "Invalid form", "Geçersiz form", 400)
		return
	}
	user, password := r.PostForm.Get("user"), r.PostForm.Get("password")
	select {
	case a.slots <- struct{}{}:
		defer func() { <-a.slots }()
	default:
		signInError(w, r, "Try again later", "Daha sonra yeniden deneyin.", 429)
		return
	}
	entry, found := a.users[user]
	hash := entry.hash
	if !found {
		hash = a.dummy
	}
	if bcrypt.CompareHashAndPassword(hash, []byte(password)) != nil || !found || len(password) > 72 {
		signInError(w, r, "Invalid credentials", "Kullanıcı adı veya parola hatalı.", 401)
		return
	}
	id := rand.Text()
	if a.db != nil {
		previous := ""
		if old, err := r.Cookie(cookieName); err == nil {
			previous = a.db.digest("session", old.Value)
		}
		digest := a.db.digest("session", id)
		if a.db.call(r.Context(), "create", []string{digest, user, a.db.stamp(digest, user, entry), previous}, nil) != 204 {
			signInError(w, r, "Session service unavailable", "Oturum hizmeti kullanılamıyor.", 503)
			return
		}
		if previous != "" {
			a.db.invalidate(previous)
		}
		setCookie(w, id, 3600)
		http.Redirect(w, r, "/", 303)
		return
	}
	a.mu.Lock()
	if len(a.sessions) >= 4096 {
		a.mu.Unlock()
		signInError(w, r, "Try again later", "Daha sonra yeniden deneyin.", 503)
		return
	}
	if old, err := r.Cookie(cookieName); err == nil {
		a.remove(old.Value)
	}
	// A private session identity binds recovery tokens without using the cookie.
	a.sessions[id] = &session{digest: rand.Text(), user: user, role: entry.role, until: time.Now().Add(time.Hour), revoked: make(chan struct{})}
	a.mu.Unlock()
	setCookie(w, id, 3600)
	http.Redirect(w, r, "/", 303)
}

func setCookie(w http.ResponseWriter, value string, age int) {
	http.SetCookie(w, &http.Cookie{Name: cookieName, Value: value, MaxAge: age, HttpOnly: true, Secure: true, Path: "/", SameSite: http.SameSiteStrictMode})
}
func (a *accounts) lookup(r *http.Request) (*session, int) {
	c, err := r.Cookie(cookieName)
	if err != nil || c.Value == "" {
		return nil, 401
	}
	if a.db != nil {
		return a.sharedLookup(r, c.Value)
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	s := a.sessions[c.Value]
	if s == nil || !time.Now().Before(s.until) {
		return nil, 401
	}
	return s, 200
}

// Caller holds a.mu.
func (a *accounts) remove(id string) {
	if s := a.sessions[id]; s != nil {
		close(s.revoked)
		delete(a.sessions, id)
	}
}
func (a *accounts) manage(w http.ResponseWriter, r *http.Request, s *session) {
	switch r.Method {
	case "GET":
		w.Header().Set("Content-Type", "application/json")
		json.NewEncoder(w).Encode(map[string]any{"role": s.role, "user": s.user, "notice": s.notice.Swap(false)})
	case "DELETE":
		if a.db != nil {
			if a.db.call(r.Context(), "delete", []string{s.digest}, nil) != 204 {
				signInError(w, r, "Session service unavailable", "Oturum hizmeti kullanılamıyor.", 503)
				return
			}
			a.db.invalidate(s.digest)
		} else {
			c, _ := r.Cookie(cookieName)
			a.mu.Lock()
			a.remove(c.Value)
			a.mu.Unlock()
		}
		setCookie(w, "", -1)
		w.WriteHeader(204)
	default:
		http.Error(w, "Method not allowed", 405)
	}
}
