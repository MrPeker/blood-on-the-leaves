package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"mime/multipart"
	"mime/quotedprintable"
	"net/mail"
	"net/textproto"
	"regexp"
	"strings"
	"unicode/utf8"
)

const maxMailBytes = 256 << 10
const maxTextBytes = 64 << 10

var invalidMessage = errors.New("invalid or unsupported email")
var invalidEnvelope = errors.New("unapproved mail envelope")
var largeMessage = errors.New("email too large")
var localMailbox = regexp.MustCompile(`^[a-z][a-z0-9_]{0,43}(\+[1-9][0-9]{0,18})?$`)
var mailDomain = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$`)
var messageID = regexp.MustCompile(`^<[^<>\s@]+@[^<>\s@]+>$`)

type mailPolicy struct {
	domain   string
	receipts bool
	senders  map[string]bool
	key      string
}

type inboundMail struct {
	Sender    string  `json:"sender"`
	Recipient string  `json:"recipient"`
	Subject   string  `json:"subject"`
	Body      string  `json:"body"`
	Source    []byte  `json:"source"`
	Digest    string  `json:"digest"`
	ReplyID   *string `json:"reply_id,omitempty"`
}

func newMailPolicy(domain, senders string) (*mailPolicy, error) {
	if !isASCII([]byte(domain)) {
		return nil, invalidEnvelope
	}
	domain = strings.ToLower(domain)
	if len(domain) > 253 || !mailDomain.MatchString(domain) {
		return nil, invalidEnvelope
	}
	p := &mailPolicy{domain: domain, senders: make(map[string]bool)}
	for _, address := range strings.Split(senders, ",") {
		address = strings.TrimSpace(address)
		parsed, err := mail.ParseAddress(address)
		if err != nil || len(address) > 254 || parsed.Address != address || !cleanHeader(address) {
			return nil, invalidEnvelope
		}
		p.senders[address] = true
	}
	return p, nil
}

func cleanHeader(value string) bool {
	return utf8.ValidString(value) && !strings.ContainsAny(value, "\r\n\x00")
}

// The relay authenticates the envelope sender. A From or To field cannot grant access.
func (p *mailPolicy) decode(from, to string, src io.Reader) ([]byte, error) {
	local, domain, ok := strings.Cut(to, "@")
	if !ok || !p.senders[from] || len(to) > 254 || !localMailbox.MatchString(local) || !isASCII([]byte(domain)) || !strings.EqualFold(domain, p.domain) {
		return nil, invalidEnvelope
	}
	to = local + "@" + p.domain
	raw, err := io.ReadAll(io.LimitReader(src, maxMailBytes+1))
	if err != nil {
		return nil, invalidMessage
	}
	if len(raw) > maxMailBytes {
		return nil, largeMessage
	}
	msg, err := mail.ReadMessage(bytes.NewReader(raw))
	if err != nil {
		return nil, invalidMessage
	}
	h := textproto.MIMEHeader(msg.Header)
	if len(h.Values("From")) != 1 || len(h.Values("Subject")) > 1 || len(h.Values("Message-ID")) > 1 {
		return nil, invalidMessage
	}
	author, err := mail.ParseAddress(h.Get("From"))
	if err != nil || author.Address != from {
		return nil, invalidEnvelope
	}
	subject, err := new(mime.WordDecoder).DecodeHeader(h.Get("Subject"))
	if err != nil || !cleanHeader(subject) {
		return nil, invalidMessage
	}
	if len(subject) > 1024 {
		return nil, largeMessage
	}
	var parts int
	body, err := plainText(h, msg.Body, 0, &parts)
	if err != nil {
		return nil, err
	}
	if body == "" {
		return nil, invalidMessage
	}
	id := h.Get("Message-ID")
	if len(h.Values("Message-ID")) != 0 && (len(id) > 998 || !cleanHeader(id) || !messageID.MatchString(id)) {
		return nil, invalidMessage
	}
	// The same message can be addressed to more than one mailbox.
	digest := sha256.New()
	io.WriteString(digest, from+"\x00"+to+"\x00")
	if id == "" {
		digest.Write([]byte("raw\x00"))
		digest.Write(raw)
	} else {
		io.WriteString(digest, "id\x00"+id)
	}
	envelope := inboundMail{Sender: from, Recipient: to, Subject: subject, Body: body, Source: raw, Digest: hex.EncodeToString(digest.Sum(nil))}
	if p.receipts && receiptAllowed(h, from, p.domain, id) {
		envelope.ReplyID = &id
	}
	payload, err := json.Marshal(envelope)
	if err != nil || len(payload) > 1<<20 {
		return nil, largeMessage
	}
	return payload, nil
}

// Only use the authenticated envelope sender. Suppress receipts for
// automation, lists, bounces and addresses routed back to this mailbox.
func receiptAllowed(h textproto.MIMEHeader, from, domain, id string) bool {
	if !validAddress(from) || (id != "" && (len(id) > 254 || !replyID.MatchString(id))) {
		return false
	}
	local, senderDomain, _ := strings.Cut(strings.ToLower(from), "@")
	if senderDomain == domain || local == "mailer-daemon" || local == "postmaster" {
		return false
	}
	if v := h.Values("Auto-Submitted"); len(v) > 1 || (len(v) == 1 && !strings.EqualFold(v[0], "no")) {
		return false
	}
	if v := h.Values("Return-Path"); len(v) > 1 || (len(v) == 1 && v[0] != "<"+from+">") {
		return false
	}
	for key := range h {
		if strings.HasPrefix(key, "List-") {
			return false
		}
		switch key {
		case "Precedence", "X-Auto-Response-Suppress", "X-Autoreply", "X-Autorespond", "Mailing-List":
			return false
		}
	}
	return true
}

// Extract the first plain text body. Preserve attachments only in the raw source.
func plainText(h textproto.MIMEHeader, src io.Reader, depth int, parts *int) (string, error) {
	*parts++
	if depth > 5 || *parts > 40 || len(h.Values("Content-Type")) > 1 || len(h.Values("Content-Disposition")) > 1 || len(h.Values("Content-Transfer-Encoding")) > 1 {
		return "", invalidMessage
	}
	if v := h.Get("Content-Disposition"); v != "" {
		d, p, err := mime.ParseMediaType(v)
		if err != nil {
			return "", invalidMessage
		}
		if d != "inline" || p["filename"] != "" {
			return "", nil
		}
	}
	kind := h.Get("Content-Type")
	if kind == "" {
		kind = "text/plain"
	}
	media, params, err := mime.ParseMediaType(kind)
	if err != nil {
		return "", invalidMessage
	}
	if params["name"] != "" {
		return "", nil
	}
	switch media {
	case "multipart/alternative", "multipart/mixed", "multipart/related":
		if params["boundary"] == "" {
			return "", invalidMessage
		}
		r := multipart.NewReader(src, params["boundary"])
		var body string
		for {
			part, err := r.NextRawPart()
			if err == io.EOF {
				return body, nil
			}
			if err != nil {
				return "", invalidMessage
			}
			value, err := plainText(part.Header, part, depth+1, parts)
			if err != nil {
				return "", err
			}
			if body == "" {
				body = value
			}
		}
	case "text/plain":
	default:
		return "", nil
	}
	charset := strings.ToLower(params["charset"])
	if charset != "" && charset != "utf-8" && charset != "us-ascii" {
		return "", invalidMessage
	}
	switch strings.ToLower(h.Get("Content-Transfer-Encoding")) {
	case "", "8bit", "7bit":
	case "quoted-printable":
		src = quotedprintable.NewReader(src)
	case "base64":
		src = base64.NewDecoder(base64.StdEncoding, src)
	default:
		return "", invalidMessage
	}
	data, err := io.ReadAll(io.LimitReader(src, maxTextBytes+1))
	if len(data) > maxTextBytes {
		return "", largeMessage
	}
	if err != nil || !utf8.Valid(data) || bytes.IndexByte(data, 0) >= 0 {
		return "", invalidMessage
	}
	if charset == "us-ascii" && !isASCII(data) {
		return "", invalidMessage
	}
	return strings.TrimSpace(strings.ReplaceAll(string(data), "\r\n", "\n")), nil
}

func isASCII(data []byte) bool {
	for _, b := range data {
		if b >= 128 {
			return false
		}
	}
	return true
}
