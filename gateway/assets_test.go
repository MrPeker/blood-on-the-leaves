package main

import (
	"crypto/sha256"
	"encoding/hex"
	"io"
	"net/http"
	"strings"
	"testing"
)

func checkAssets(t *testing.T, client *http.Client, origin, cookie, page string) {
	t.Helper()
	fetch := func(path, token, etag string, status int) ([]byte, http.Header) {
		t.Helper()
		req, err := http.NewRequestWithContext(t.Context(), "GET", origin+path, nil)
		if err != nil {
			t.Fatal(err)
		}
		req.Header.Set("Cookie", token)
		req.Header.Set("If-None-Match", etag)
		res, err := client.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		defer res.Body.Close()
		data, err := io.ReadAll(res.Body)
		if err != nil || res.StatusCode != status {
			t.Fatalf("asset %s got %d want %d: %v", path, res.StatusCode, status, err)
		}
		return data, res.Header
	}
	for _, name := range []string{"application", "leaves", "favicon"} {
		part := "/assets/" + name + "-"
		_, tail, ok := strings.Cut(page, part)
		if !ok {
			t.Fatalf("missing %s URL", name)
		}
		path := part + strings.Split(tail, "'")[0]
		_, denied := fetch(path, "", "", 401)
		if denied.Get("Cache-Control") != "private, no-store" {
			t.Fatal("cached authentication failure")
		}
		data, headers := fetch(path, cookie, "", 200)
		sum := sha256.Sum256(data)
		hash := hex.EncodeToString(sum[:])
		etag := "\"" + hash + "\""
		if !strings.Contains(path, hash) || headers.Get("ETag") != etag {
			t.Fatal("asset digest mismatch")
		}
		empty, validation := fetch(path, cookie, etag, 304)
		if len(empty) > 0 || validation.Get("ETag") != etag {
			t.Fatal("invalid revalidation")
		}
		for _, h := range []http.Header{headers, validation} {
			if values := h.Values("X-Content-Type-Options"); len(values) != 1 || values[0] != "nosniff" {
				t.Fatalf("content type protection: %v", values)
			}
			if len(h.Values("Cache-Control")) != 1 || h.Get("Cache-Control") != "private, max-age=31536000, immutable" {
				t.Fatalf("cache headers: %v", h.Values("Cache-Control"))
			}
		}
	}
}
