package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/coder/websocket"
	"github.com/coder/websocket/wsjson"
)

const cableProtocol = "actioncable-v1-json"
const maxSubscriptions = 16

type channelState struct {
	Name     string
	Editor   bool
	Revision int64
	Record   bool
}

type snapshot struct {
	started  time.Time
	messages messageLog
	revision int64
	channels map[string]channelState
	records  map[recordKey]int64
}

// Each socket consumes immutable snapshots. Replace a queued snapshot when a
// newer one arrives so a slow subscriber cannot block other connections.
type hub struct {
	sync.Mutex
	listeners map[chan snapshot]bool
	records   map[recordKey]int
}

func (h *hub) add(ch chan snapshot, named bool) bool {
	h.Lock()
	defer h.Unlock()
	if len(h.listeners) >= 256 {
		return false
	}
	if h.listeners == nil {
		h.listeners = make(map[chan snapshot]bool)
	}
	h.listeners[ch] = named
	return true
}

func (h *hub) remove(ch chan snapshot) {
	h.Lock()
	defer h.Unlock()
	delete(h.listeners, ch)
}

func (h *hub) active(named bool) bool {
	h.Lock()
	defer h.Unlock()
	for _, mode := range h.listeners {
		if mode == named {
			return true
		}
	}
	return false
}

func (h *hub) publish(named bool, state snapshot) {
	h.Lock()
	defer h.Unlock()
	for ch, mode := range h.listeners {
		if mode != named {
			continue
		}
		select {
		case <-ch:
		default:
		}
		ch <- state
	}
}

func (g *gateway) poll(ctx context.Context, client *http.Client, named bool, history *messageLog) {
	if !g.updates.active(named) {
		return
	}
	// Check revocation after fetching updates and before letting sockets
	// consume them. A failed poll must still enforce remote sign-out.
	var ready bool
	var state snapshot
	defer func() {
		if g.auth.db != nil {
			g.auth.db.revalidate(ctx, named)
		}
		if ready {
			g.updates.publish(named, state)
		}
	}()
	path := "/_leaves/revision"
	if named {
		path = "/_leaves/channels"
	}
	r, err := http.NewRequestWithContext(ctx, "GET", g.target.String()+path, nil)
	if err != nil {
		return
	}
	backendIdentity(r, g.key, g.host, "reader")
	if named {
		r.Header.Set("X-Leaves-Poll", "channels")
	}
	state.started = time.Now()
	res, err := client.Do(r)
	if err != nil {
		return
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return
	}
	dec := json.NewDecoder(io.LimitReader(res.Body, 1<<20))
	if named {
		var rows []channelState
		if err := dec.Decode(&rows); err != nil || rows == nil {
			return
		}
		state.channels = make(map[string]channelState, len(rows))
		for _, row := range rows {
			if _, exists := state.channels[row.Name]; exists || row.Name == "" || row.Revision < 0 {
				return
			}
			state.channels[row.Name] = row
		}
		g.pollRecords(ctx, client, r, &state)
		log, ok := history.poll(client, r)
		if !ok {
			return
		}
		*history = log
		state.messages = log
	} else if err := dec.Decode(&state.revision); err != nil {
		return
	}
	ready = true
}

func (g *gateway) watch(ctx context.Context) {
	var history messageLog
	client := &http.Client{Timeout: 3 * time.Second, Transport: g.proxy.Transport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	tick := time.NewTicker(time.Second)
	defer tick.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case now := <-tick.C:
			g.auth.cleanup(now)
			g.poll(ctx, client, true, &history)
			g.poll(ctx, client, false, nil)
		}
	}
}

type cableCommand struct {
	Command    string
	Identifier string
	Data       string
	Resume     string
}

type subscription struct {
	recordKey
	revision  int64
	cursor    int64
	requested time.Time
	codec     *cursorCodec
	resume    string
}

func (g *gateway) subscribe(w http.ResponseWriter, r *http.Request, s *session) {
	protocols := r.Header.Values("Sec-WebSocket-Protocol")
	named := false
	for _, header := range protocols {
		for _, p := range strings.Split(header, ",") {
			if strings.TrimSpace(p) == cableProtocol {
				named = true
			}
		}
	}
	if len(protocols) > 0 && !named {
		http.Error(w, "Unsupported protocol", http.StatusBadRequest)
		return
	}
	ch := make(chan snapshot, 1)
	if !g.updates.add(ch, named) {
		http.Error(w, "Channel full", http.StatusServiceUnavailable)
		return
	}
	defer g.updates.remove(ch)
	if g.auth.db != nil {
		detach := g.auth.db.track(s, named)
		defer detach()
	}
	conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{Subprotocols: []string{cableProtocol}})
	if err != nil {
		return
	}
	defer conn.CloseNow()
	if g.metrics != nil {
		g.metrics.sockets.Add(1)
		defer g.metrics.sockets.Add(-1)
	}
	ctx, cancel := context.WithCancel(r.Context())
	defer cancel()
	if named {
		conn.SetReadLimit(4096)
		g.runChannels(ctx, conn, s, ch)
		return
	}
	// Older clients expect an unframed application revision and send no data.
	ctx = conn.CloseRead(ctx)
	last := int64(-1)
	ping := time.NewTicker(20 * time.Second)
	defer ping.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-s.revoked:
			return
		case <-ping.C:
			wait, done := context.WithTimeout(ctx, 5*time.Second)
			err = conn.Ping(wait)
			done()
			if err != nil {
				return
			}
		case state := <-ch:
			if state.revision != last {
				last = state.revision
				if !writeFrame(ctx, conn, s, map[string]int64{"revision": last}) {
					return
				}
			}
		}
	}
}

func writeFrame(ctx context.Context, conn *websocket.Conn, s *session, frame any) bool {
	select {
	case <-s.revoked:
		return false
	default:
	}
	if !time.Now().Before(s.until) {
		return false
	}
	wait, done := context.WithTimeout(ctx, 5*time.Second)
	defer done()
	return wsjson.Write(wait, conn, frame) == nil
}

func readCommands(ctx context.Context, conn *websocket.Conn, commands chan<- cableCommand) {
	defer close(commands)
	for {
		kind, data, err := conn.Read(ctx)
		var cmd cableCommand
		if err != nil || kind != websocket.MessageText || json.Unmarshal(data, &cmd) != nil || len(cmd.Identifier) > 512 || len(cmd.Resume) > 128 {
			return
		}
		select {
		case commands <- cmd:
		case <-ctx.Done():
			return
		}
	}
}

func (g *gateway) runChannels(ctx context.Context, conn *websocket.Conn, s *session, updates <-chan snapshot) {
	h := &g.updates
	var catalog map[string]channelState
	select {
	case state := <-updates:
		catalog = state.channels
	case <-s.revoked:
		return
	case <-ctx.Done():
		return
	case <-time.After(5 * time.Second):
		return
	}
	send := func(frame any) bool { return writeFrame(ctx, conn, s, frame) }
	if !send(map[string]string{"type": "welcome"}) {
		return
	}
	commands := make(chan cableCommand)
	go readCommands(ctx, conn, commands)
	subscribed := make(map[string]subscription)
	forget := func(id string) {
		if key := subscribed[id].recordKey; key.id > 0 {
			h.track(key, -1)
		}
		delete(subscribed, id)
	}
	defer func() {
		for id := range subscribed {
			forget(id)
		}
	}()
	reject := func(id string) bool {
		forget(id)
		return send(map[string]string{"type": "reject_subscription", "identifier": id})
	}
	var codec *cursorCodec
	allowed := func(row channelState) bool { return row.Name != "" && (!row.Editor || s.role == "editor") }
	ping := time.NewTicker(3 * time.Second)
	defer ping.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-s.revoked:
			return
		case now := <-ping.C:
			// Advance quiet subscriptions without exposing the timing of
			// messages on other channels. Each cursor follows its writes.
			pulse := map[string]any{"type": "ping", "message": now.Unix()}
			if codec != nil {
				cursors := make(map[string]string)
				for id, sub := range subscribed {
					if sub.codec != nil && sub.revision >= 0 {
						cursors[id] = sub.codec.seal(id, sub.cursor)
					}
				}
				if len(cursors) > 0 {
					pulse["cursors"] = cursors
				}
			}
			if !send(pulse) {
				return
			}
		case state := <-updates:
			catalog = state.channels
			for id, sub := range subscribed {
				if sub.revision < 0 && state.started.Before(sub.requested) {
					continue
				}
				row := catalog[sub.channel]
				if !allowed(row) || (sub.id > 0 && !row.Record) {
					if !reject(id) {
						return
					}
					continue
				}
				revision := row.Revision
				if sub.id > 0 {
					value, checked := state.records[sub.recordKey]
					if !checked {
						continue
					}
					if value < 0 {
						if sub.revision >= 0 && !send(map[string]any{"identifier": id, "message": map[string]bool{"deleted": true}}) {
							return
						}
						if !reject(id) {
							return
						}
						continue
					}
					revision = value
				}
				if sub.revision < 0 {
					if !send(sub.start(state.messages, id)) {
						return
					}
				}
				if !state.messages.deliver(sub, id, send) {
					return
				}
				if revision != sub.revision && !send(sub.frame(id, state.messages.Head, map[string]string{"revision": strconv.FormatInt(revision, 10)})) {
					return
				}
				sub.cursor = state.messages.Head
				sub.revision = revision
				subscribed[id] = sub
			}
		case cmd, open := <-commands:
			if !open {
				return
			}
			id := cmd.Identifier
			switch cmd.Command {
			case "unsubscribe":
				forget(id)
			case "subscribe":
				key, valid := parseIdentifier(id)
				row := catalog[key.channel]
				previous, exists := subscribed[id]
				if !valid || !allowed(row) || (key.id > 0 && !row.Record) || (!exists && len(subscribed) >= maxSubscriptions) {
					if !reject(id) {
						return
					}
					continue
				}
				if !exists {
					// A fresh poll sets the starting cursor and checks record existence.
					sub := subscription{recordKey: key, revision: -1, requested: time.Now()}
					if cmd.Resume != "" {
						if s.digest == "" {
							return
						}
						if codec == nil {
							var err error
							codec, err = newCursorCodec(g, s)
							if err != nil {
								return
							}
						}
						sub.codec, sub.resume = codec, cmd.Resume
					}
					if key.id > 0 {
						h.track(key, 1)
					}
					subscribed[id] = sub
					continue
				}
				if previous.revision < 0 {
					continue
				}
				if !send(previous.confirm(id)) {
					return
				}
			case "message":
				if cmd.Data == "" {
					return
				}
				sub, ok := subscribed[id]
				if !ok || sub.revision < 0 || !allowed(catalog[sub.channel]) {
					if !reject(id) {
						return
					}
					continue
				}
				name, args, valid := parseAction(cmd.Data)
				status := http.StatusBadRequest
				var result json.RawMessage
				if valid {
					status, result = g.perform(ctx, s, sub.recordKey, name, args)
				}
				if g.metrics != nil {
					g.metrics.action(status)
				}
				message := map[string]any{"action": name, "status": status}
				if status == http.StatusOK {
					message["result"] = result
				}
				if !send(map[string]any{"identifier": id, "message": message}) {
					return
				}
			default:
				return
			}
		}
	}
}
