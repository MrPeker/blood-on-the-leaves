package main

import (
	"net/http"
	"regexp"
	"strings"
)

// The gateway serves the sign-in form before the app has an authenticated request.
// Match the language weights and tie order used by the generated app.
var rangePattern = regexp.MustCompile("^([a-z]{1,8})(-[a-z0-9]{1,8})*$")
var qualityPattern = regexp.MustCompile("^q=\\s*(0(\\.[0-9]{0,3})?|1(\\.0{0,3})?)$")

func preferredLanguage(header string) string {
	if len(header) > 4096 {
		return "en"
	}
	choices := strings.Split(strings.ToLower(header), ",")
	best, score, position := "en", 0, len(choices)
	for _, lang := range []string{"en", "tr"} {
		explicit, rank, index := false, -1, len(choices)
		for i, choice := range choices {
			tag, param, weighted := strings.Cut(choice, ";")
			tag = strings.TrimSpace(tag)
			exact := tag != "*"
			if exact {
				parts := rangePattern.FindStringSubmatch(tag)
				if parts == nil || parts[1] != lang {
					continue
				}
			} else if explicit {
				continue
			}
			q := 1000
			if weighted {
				match := qualityPattern.FindStringSubmatch(strings.TrimSpace(param))
				if match == nil {
					continue
				}
				if match[1][0] == '0' {
					_, fraction, _ := strings.Cut(match[1], ".")
					q = 0
					for _, c := range (fraction + "000")[:3] {
						q = 10*q + int(c-'0')
					}
				}
			}
			if exact && !explicit || q > rank {
				explicit, rank, index = exact, q, i
			}
		}
		if rank > 0 && (rank > score || rank == score && index < position) {
			best, score, position = lang, rank, index
		}
	}
	return best
}

func signInLanguage(w http.ResponseWriter, r *http.Request) string {
	lang := preferredLanguage(r.Header.Get("Accept-Language"))
	w.Header().Set("Content-Language", lang)
	w.Header().Set("Vary", "Accept-Language")
	return lang
}

func signInError(w http.ResponseWriter, r *http.Request, english, turkish string, status int) {
	message := english
	if signInLanguage(w, r) == "tr" {
		message = turkish
	}
	http.Error(w, message, status)
}
