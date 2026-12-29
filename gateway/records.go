package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strconv"
	"strings"
	"time"
)

type recordKey struct {
	channel string
	id      int64 // zero selects the whole channel
}

// UseNumber preserves signed 64-bit IDs. Reject duplicate and unknown fields.
func parseIdentifier(identifier string) (recordKey, bool) {
	d := json.NewDecoder(strings.NewReader(identifier))
	d.UseNumber()
	var key recordKey
	if tok, err := d.Token(); err != nil || tok != json.Delim('{') {
		return key, false
	}
	for d.More() {
		name, err := d.Token()
		if err != nil {
			return key, false
		}
		value, err := d.Token()
		if err != nil {
			return key, false
		}
		switch name {
		case "channel":
			label, ok := value.(string)
			if !ok || label == "" || key.channel != "" {
				return key, false
			}
			key.channel = label
		case "id":
			text, ok := value.(string)
			if n, number := value.(json.Number); number {
				text, ok = n.String(), true
			}
			id, err := strconv.ParseInt(text, 10, 64)
			if !ok || err != nil || id <= 0 || key.id != 0 || strconv.FormatInt(id, 10) != text {
				return key, false
			}
			key.id = id
		default:
			return key, false
		}
	}
	if tok, err := d.Token(); err != nil || tok != json.Delim('}') {
		return key, false
	}
	_, err := d.Token()
	return key, key.channel != "" && err == io.EOF
}

func (h *hub) track(key recordKey, delta int) {
	h.Lock()
	defer h.Unlock()
	if h.records == nil {
		h.records = make(map[recordKey]int)
	}
	h.records[key] += delta
	if h.records[key] <= 0 {
		delete(h.records, key)
	}
}

func (h *hub) groupedIDs() map[string][]int64 {
	h.Lock()
	defer h.Unlock()
	groups := make(map[string][]int64)
	for key := range h.records {
		groups[key.channel] = append(groups[key.channel], key.id)
	}
	return groups
}

func (g *gateway) pollRecords(ctx context.Context, client *http.Client, r *http.Request, state *snapshot) {
	groups := g.updates.groupedIDs()
	if len(groups) == 0 {
		return
	}
	ctx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	state.records = make(map[recordKey]int64)
	for name, ids := range groups {
		if !state.channels[name].Record {
			continue
		}
		for len(ids) > 0 {
			if ctx.Err() != nil {
				return
			}
			n := min(len(ids), 128)
			req := r.Clone(ctx)
			req.Header.Set("X-Leaves-Channel", name)
			pollRecordBatch(client, req, ids[:n], state.records)
			ids = ids[n:]
		}
	}
}

// Only a complete, valid response can report a deletion. A server failure or
// an interrupted read leaves the subscription unchanged until the next poll.
func pollRecordBatch(client *http.Client, r *http.Request, ids []int64, records map[recordKey]int64) {
	parts := make([]string, len(ids))
	pending := make(map[int64]int64, len(ids))
	for i, id := range ids {
		parts[i] = strconv.FormatInt(id, 10)
		pending[id] = -1
	}
	r.Header.Set("X-Leaves-Ids", strings.Join(parts, ","))
	res, err := client.Do(r)
	if err != nil {
		return
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return
	}
	var rows []struct {
		ID       int64
		Revision *int64
	}
	body, err := io.ReadAll(io.LimitReader(res.Body, 16385))
	if err != nil || len(body) > 16384 || json.Unmarshal(body, &rows) != nil || rows == nil {
		return
	}
	for _, row := range rows {
		old, exists := pending[row.ID]
		if !exists || old != -1 || row.Revision == nil || *row.Revision < 0 {
			return
		}
		pending[row.ID] = *row.Revision
	}
	channel := r.Header.Get("X-Leaves-Channel")
	for id, seq := range pending {
		records[recordKey{channel, id}] = seq
	}
}
