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

// The client must reconnect and fetch its current records if the database
// has rolled back or the socket has fallen behind the retained window.
func (log messageLog) deliver(sub subscription, id string, send func(any) bool) bool {
	offset := log.Head - sub.cursor
	if offset < 0 || offset > int64(len(log.Rows)) {
		return false
	}
	for _, row := range log.Rows[int64(len(log.Rows))-offset:] {
		if row.Channel != sub.channel || row.Item != sub.id {
			continue
		}
		if !send(map[string]any{"identifier": id, "message": map[string]any{"broadcast": json.RawMessage(row.Payload)}}) {
			return false
		}
	}
	return true
}
