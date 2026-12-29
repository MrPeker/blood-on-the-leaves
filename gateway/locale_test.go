package main

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestLanguagePreference(t *testing.T) {
	for header, expected := range map[string]string{
		"":                                 "en",
		"en-GB, tr;q=0.9":                  "en",
		"TR-tr, en;q=0.9":                  "tr",
		"tr;q=0.01, en;q=0.001":            "tr",
		"de, en;q=0.2, tr-TR;q=0.8":        "tr",
		"de, tr;q=0.3, en;q=0.3":           "tr",
		"tr;q=0, *;q=1":                    "en",
		"en;q=0, *":                        "tr",
		"tr;q=0.1234":                      "en",
		"tr;q=1.000":                       "tr",
		"tr;q=1.1":                         "en",
		"tr;q=bogus":                       "en",
		"tr-<tag>":                         "en",
		"tr, " + strings.Repeat("a", 4096): "en",
	} {
		if got := preferredLanguage(header); got != expected {
			t.Fatalf("%.50q: got %s, want %s", header, got, expected)
		}
	}
}

func TestLocalizedSignIn(t *testing.T) {
	g := &gateway{host: "example.com"}
	for _, lang := range []string{"tr", "en", "tr"} {
		req := httptest.NewRequest(http.MethodGet, "/signin", nil)
		req.Header.Set("Accept-Language", lang)
		w := httptest.NewRecorder()
		g.ServeHTTP(w, req)
		label := "Username"
		if lang == "tr" {
			label = "Kullanıcı adı"
		}
		if w.Code != 200 || w.Header().Get("Content-Language") != lang || w.Header().Get("Vary") != "Accept-Language" ||
			!strings.Contains(w.Body.String(), "lang=\""+lang+"\"") || !strings.Contains(w.Body.String(), label) || strings.Contains(w.Body.String(), "%!") {
			t.Fatal("Sign-in form language or response headers", w)
		}
	}
}
