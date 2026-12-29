package main

import (
	"bytes"
	"encoding/base64"
	"io"
	"mime/multipart"
	"regexp"
	"strings"
	"unicode/utf8"
)

const (
	mailMixed       = "multipart/mixed; boundary=\"=_Leaves_mixed\""
	mailAlternative = "multipart/alternative; boundary=\"=_Leaves_alt\""
	mailRelated     = "multipart/related; type=\"text/html\"; boundary=\"=_Leaves_related\""
	mailPlain       = "text/plain; charset=utf-8"
	mailHTML        = "text/html; charset=utf-8"
)

var attachmentName = regexp.MustCompile("^[a-zA-Z0-9_. -]{1,96}$")

// Accept only the tree emitted by mail_content. Reconstruct the canonical
// form to exclude extra headers, folded values, preambles and trailing data.
type mailTree struct {
	names map[string]bool
	html  []byte
}

func validMultipart(kind string, body []byte) bool {
	if kind != mailMixed && kind != mailAlternative {
		return false
	}
	tree := mailTree{names: make(map[string]bool)}
	return tree.container(kind, body)
}

func (t *mailTree) container(kind string, body []byte) bool {
	boundary := map[string]string{mailMixed: "=_Leaves_mixed", mailAlternative: "=_Leaves_alt", mailRelated: "=_Leaves_related"}[kind]
	reader := multipart.NewReader(bytes.NewReader(body), boundary)
	var canonical bytes.Buffer
	for n := 0; ; n++ {
		part, err := reader.NextRawPart()
		if err == io.EOF {
			canonical.WriteString("--" + boundary + "--\r\n")
			return n >= 2 && bytes.Equal(body, canonical.Bytes())
		}
		if err != nil || n > 16 {
			return false
		}
		data, err := io.ReadAll(part)
		if err != nil {
			return false
		}
		media := part.Header.Get("Content-Type")
		canonical.WriteString("--" + boundary + "\r\nContent-Type: " + media + "\r\n")
		nested := kind == mailMixed && n == 0 && media == mailAlternative ||
			kind == mailAlternative && n == 1 && media == mailRelated
		if nested {
			canonical.WriteString("\r\n")
			canonical.Write(data)
			canonical.WriteString("\r\n")
			if !t.container(media, append(data, '\r', '\n')) {
				return false
			}
			continue
		}
		decoded, err := base64.StdEncoding.Strict().DecodeString(string(data))
		if err != nil {
			return false
		}
		if n == 0 || kind == mailAlternative {
			html := kind == mailRelated || n == 1
			if n > 1 || html && media != mailHTML || !html && media != mailPlain || !utf8.Valid(decoded) || bytes.IndexByte(decoded, 0) >= 0 {
				return false
			}
			if html {
				t.html = decoded
			}
		} else if !t.file(&canonical, part, media, kind == mailRelated) {
			return false
		}
		canonical.WriteString("Content-Transfer-Encoding: base64\r\n\r\n")
		encoded := base64.StdEncoding.EncodeToString(decoded)
		for len(encoded) > 76 {
			canonical.WriteString(encoded[:76] + "\r\n")
			encoded = encoded[76:]
		}
		canonical.WriteString(encoded + "\r\n")
	}
}

func (t *mailTree) file(out *bytes.Buffer, part *multipart.Part, media string, inline bool) bool {
	name := part.FileName()
	key := strings.ToLower(name)
	if !attachmentName.MatchString(name) || strings.Trim(name, " .") != name || strings.Contains(name, "..") ||
		len(t.names) >= 16 || t.names[key] {
		return false
	}
	t.names[key] = true
	switch media {
	case "image/jpeg", "image/png", "image/gif", "image/webp":
	case "application/octet-stream", "text/plain", "text/csv", "application/json", "application/pdf":
		if inline {
			return false
		}
	default:
		return false
	}
	if inline {
		id := name + "@leaves.invalid"
		if strings.Contains(name, " ") || !bytes.Contains(t.html, []byte("cid:"+id)) {
			return false
		}
		out.WriteString("Content-Disposition: inline; filename=\"" + name + "\"\r\nContent-ID: <" + id + ">\r\n")
	} else {
		out.WriteString("Content-Disposition: attachment; filename=\"" + name + "\"\r\n")
	}
	return true
}
