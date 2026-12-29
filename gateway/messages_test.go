package main

import (
	"encoding/json"
	"strconv"
	"testing"
)

func TestMessageWindow(t *testing.T) {
	batch := func(start, end int64) messageLog {
		b := messageLog{Head: end, Rows: []publication{}}
		for n := start; n <= end; n++ {
			b.Rows = append(b.Rows, publication{n, "TasksChannel", 1, strconv.FormatInt(n, 10)})
		}
		return b
	}
	var log messageLog
	old, ok := log.merge(batch(1, 200))
	if !ok {
		t.Fatal("valid first poll rejected")
	}
	next, ok := old.merge(batch(201, 280))
	if !ok || len(next.Rows) != messageWindow || next.Rows[0].Seq != 25 || old.Rows[0].Seq != 1 || len(old.Rows) != 200 {
		t.Fatal("invalid immutable message window")
	}
	sub := subscription{recordKey: recordKey{"TasksChannel", 1}, cursor: 23}
	never := func(any) bool { t.Fatal("unexpected message"); return false }
	if next.deliver(sub, "test", never) {
		t.Fatal("socket fell behind without closing")
	}
	sub.cursor = 24
	expected := int64(25)
	if !next.deliver(sub, "test", func(v any) bool {
		payload := v.(map[string]any)["message"].(map[string]any)["broadcast"].(json.RawMessage)
		if string(payload) != strconv.FormatInt(expected, 10) {
			t.Fatal("out of order", string(payload))
		}
		expected++
		return true
	}) || expected != 281 {
		t.Fatal("lost a retained message")
	}
	sub.cursor = 280
	if !next.deliver(sub, "test", never) {
		t.Fatal("an idle poll disrupted the stream")
	}
	sub.cursor = 279
	if next.deliver(sub, "test", func(any) bool { return false }) {
		t.Fatal("failed write ignored")
	}
	for _, key := range []recordKey{{"TasksChannel", 0}, {"TasksChannel", 2}, {"OtherChannel", 1}} {
		sub.recordKey = key
		if !next.deliver(sub, "test", never) {
			t.Fatal("unrelated messages closed the socket")
		}
	}
	restored, ok := next.merge(messageLog{Head: 1, Rows: []publication{}})
	if !ok || restored.deliver(sub, "test", never) {
		t.Fatal("old cursor survived a restore")
	}
	skipped, ok := next.merge(batch(500, 755))
	if !ok || skipped.deliver(sub, "test", never) {
		t.Fatal("missed publications not detected")
	}
	for _, bad := range []messageLog{
		{Head: 280}, batch(282, 282), batch(278, 281), batch(281, 537),
		{281, []publication{{0, "TasksChannel", 1, "true"}}},
		{281, []publication{{281, "TasksChannel", 1, "{"}}},
		{281, []publication{{281, "", -1, "true"}}},
	} {
		if _, ok := next.merge(bad); ok {
			t.Fatalf("accepted corrupt poll with head %d", bad.Head)
		}
	}
}
