package main

import (
	"encoding/json"
	"io"
	"net/http"
	"strconv"
)

const messageWindow = 256

type publication struct {
	Seq     int64
	Channel string
	Item    int64
	Payload string
}

type messageLog struct {
	Head int64
	Rows []publication
}

// Every snapshot owns an immutable window. A slow socket can skip revision
// snapshots and still receive each message in its subscription once.
func (old messageLog) merge(batch messageLog) (messageLog, bool) {
	if batch.Rows == nil || batch.Head < 0 || len(batch.Rows) > messageWindow {
		return old, false
	}
	if batch.Head < old.Head {
		// A restored database requires new subscriptions. Start at its current head.
		if len(batch.Rows) != 0 {
			return old, false
		}
		return messageLog{Head: batch.Head}, true
	}
	start := max(old.Head, batch.Head-messageWindow)
	if int64(len(batch.Rows)) != batch.Head-start {
		return old, false
	}
	if len(batch.Rows) == 0 {
		return old, true
	}
	for i, row := range batch.Rows {
		if row.Seq != start+1+int64(i) || row.Item < 0 || row.Channel == "" || len(row.Payload) > 4096 || !json.Valid([]byte(row.Payload)) {
			return old, false
		}
	}
	keep := min(len(old.Rows), messageWindow-len(batch.Rows))
	rows := make([]publication, 0, keep+len(batch.Rows))
	rows = append(rows, old.Rows[len(old.Rows)-keep:]...)
	rows = append(rows, batch.Rows...)
	return messageLog{Head: batch.Head, Rows: rows}, true
}

func (old messageLog) poll(client *http.Client, r *http.Request) (messageLog, bool) {
	req := r.Clone(r.Context())
	req.Header.Set("X-Leaves-Poll", "messages")
	req.Header.Set("X-Leaves-After", strconv.FormatInt(old.Head, 10))
	res, err := client.Do(req)
	if err != nil {
		return old, false
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return old, false
	}
	var batch messageLog
	const limit = 8 << 20
	body, err := io.ReadAll(io.LimitReader(res.Body, limit+1))
	if err != nil || len(body) > limit || json.Unmarshal(body, &batch) != nil {
		return old, false
	}
	return old.merge(batch)
}

func (log messageLog) covers(seq int64) bool {
	return seq >= log.Head-int64(len(log.Rows)) && seq <= log.Head
}

// Start only after a fresh access and existence check. Never deliver a
// partial suffix when the start of the requested interval is missing.
func (sub *subscription) start(log messageLog, id string) map[string]any {
	sub.cursor = log.Head
	reset := false
	if sub.codec != nil && sub.resume != "start" {
		seq, valid := sub.codec.open(id, sub.resume)
		if valid && log.covers(seq) {
			sub.cursor = seq
		} else {
			reset = true
		}
	}
	sub.resume = ""
	frame := sub.confirm(id)
	if reset {
		frame["reset"] = true
	}
	return frame
}

func (sub subscription) confirm(id string) map[string]any {
	frame := map[string]any{"type": "confirm_subscription", "identifier": id}
	if sub.codec != nil {
		frame["cursor"] = sub.codec.seal(id, sub.cursor)
	}
	return frame
}

func (sub subscription) frame(id string, seq int64, message any) map[string]any {
	frame := map[string]any{"identifier": id, "message": message}
	if sub.codec != nil {
		frame["cursor"] = sub.codec.seal(id, seq)
	}
	return frame
}

func (log messageLog) deliver(sub subscription, id string, send func(any) bool) bool {
	if !log.covers(sub.cursor) {
		return false
	}
	offset := log.Head - sub.cursor
	for _, row := range log.Rows[int64(len(log.Rows))-offset:] {
		if row.Channel != sub.channel || row.Item != sub.id {
			continue
		}
		if !send(sub.frame(id, row.Seq, map[string]any{"broadcast": json.RawMessage(row.Payload)})) {
			return false
		}
	}
	return true
}
