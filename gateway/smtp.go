package main

import (
	"bytes"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"fmt"
	"io"
	"mime"
	"mime/quotedprintable"
	"net"
	"net/mail"
	"net/smtp"
	"net/textproto"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

const maxLetter = 8 << 20
const (
	accepted  = 0
	rejected  = 1
	uncertain = 2
	permanent = 3
)

var simpleAddress = regexp.MustCompile("^[a-zA-Z0-9_+.\\-]+@[a-zA-Z0-9.\\-]+$")
var replyID = regexp.MustCompile("^<[a-zA-Z0-9_+.\\-]+@[a-zA-Z0-9.\\-]+>$")

func validAddress(value string) bool {
	if len(value) > 254 || !simpleAddress.MatchString(value) {
		return false
	}
	addr, err := mail.ParseAddress(value)
	if err != nil || addr.Address != value {
		return false
	}
	local, domain, _ := strings.Cut(value, "@")
	return len(local) <= 64 && mailDomain.MatchString(strings.ToLower(domain))
}

type smtpSettings struct {
	addr, host, from, user, password string
	implicit                         bool
	tls                              *tls.Config
}

func smtpConfig() (*smtpSettings, error) {
	c := &smtpSettings{addr: os.Getenv("LEAVES_SMTP_ADDR"), from: os.Getenv("LEAVES_SMTP_FROM"), user: os.Getenv("LEAVES_SMTP_USER")}
	host, port, err := net.SplitHostPort(c.addr)
	n, badPort := strconv.ParseUint(port, 10, 16)
	if err != nil || badPort != nil || n == 0 || host == "" || !cleanHeader(host) || !validAddress(c.from) {
		return nil, errors.New("check LEAVES_SMTP_ADDR and LEAVES_SMTP_FROM")
	}
	c.host = host
	c.tls = &tls.Config{ServerName: host, MinVersion: tls.VersionTLS12}
	switch os.Getenv("LEAVES_SMTP_TLS") {
	case "", "starttls":
	case "implicit":
		c.implicit = true
	default:
		return nil, errors.New("LEAVES_SMTP_TLS must be starttls or implicit")
	}
	if path := os.Getenv("LEAVES_SMTP_CA_FILE"); path != "" {
		pem, err := os.ReadFile(path)
		c.tls.RootCAs = x509.NewCertPool()
		if err != nil || !filepath.IsAbs(path) || !c.tls.RootCAs.AppendCertsFromPEM(pem) {
			return nil, errors.New("check LEAVES_SMTP_CA_FILE")
		}
	}
	path := os.Getenv("LEAVES_SMTP_PASSWORD_FILE")
	if c.user != "" || path != "" {
		if c.user == "" || !cleanHeader(c.user) || !filepath.IsAbs(path) {
			return nil, errors.New("set both LEAVES_SMTP_USER and LEAVES_SMTP_PASSWORD_FILE")
		}
		c.password = strings.TrimSuffix(strings.TrimSuffix(string(privateFile("LEAVES_SMTP_PASSWORD_FILE")), "\n"), "\r")
		if c.password == "" || !cleanHeader(c.password) {
			return nil, errors.New("invalid SMTP password file")
		}
	}
	return c, nil
}

type submission struct {
	from string
	to   []string
	data []byte
}

// One line on the worker pipe describes To, Cc and Bcc. Message headers
// alone cannot add recipients to a group or change the visible lists.
func parseEnvelope(line string) (to []string, cc []string, all []string, err error) {
	if len(line) > 25600 || strings.Count(line, "|") != 2 {
		return nil, nil, nil, invalidMessage
	}
	seen := make(map[string]bool)
	for i, field := range strings.Split(line, "|") {
		if field == "" {
			continue
		}
		list := strings.Split(field, ",")
		for _, addr := range list {
			key := strings.ToLower(addr)
			if len(all) >= 100 || !validAddress(addr) || seen[key] {
				return nil, nil, nil, invalidMessage
			}
			seen[key] = true
			all = append(all, addr)
		}
		switch i {
		case 0:
			to = list
		case 1:
			cc = list
		}
	}
	if len(all) == 0 || len(all) == 1 && len(to) == 1 {
		return nil, nil, nil, invalidMessage
	}
	if len(to) == 0 {
		to = []string{"undisclosed-recipients:;"}
	}
	return to, cc, all, nil
}

// Rebuild just the fields produced by queue_letter. Headers in the body
// cannot change the envelope. Encode UTF-8 and long lines for 7-bit relays.
func (c *smtpSettings) letter(src io.Reader, grouped bool) (*submission, error) {
	limit := int64(maxLetter + 1)
	if grouped {
		limit += 25602
	}
	raw, err := io.ReadAll(io.LimitReader(src, limit))
	if err != nil || int64(len(raw)) == limit || !utf8.Valid(raw) || bytes.IndexByte(raw, 0) >= 0 {
		return nil, invalidMessage
	}
	var to, cc, all []string
	if grouped {
		header, data, ok := bytes.Cut(raw, []byte("\r\n"))
		if !ok || len(data) > maxLetter {
			return nil, invalidMessage
		}
		to, cc, all, err = parseEnvelope(string(header))
		if err != nil {
			return nil, err
		}
		raw = data
	}
	m, err := mail.ReadMessage(bytes.NewReader(raw))
	if err != nil {
		return nil, invalidMessage
	}
	h := textproto.MIMEHeader(m.Header)
	for key, values := range h {
		switch key {
		case "To", "Cc", "Subject", "Mime-Version", "Content-Type", "Content-Transfer-Encoding", "Auto-Submitted", "X-Auto-Response-Suppress", "In-Reply-To":
		default:
			return nil, invalidMessage
		}
		if len(values) != 1 || !cleanHeader(values[0]) {
			return nil, invalidMessage
		}
	}
	if grouped {
		if h.Get("To") != strings.Join(to, ", ") || h.Get("Cc") != strings.Join(cc, ", ") || (h["Cc"] != nil) != (len(cc) > 0) {
			return nil, invalidMessage
		}
	} else {
		if !validAddress(h.Get("To")) || h["Cc"] != nil {
			return nil, invalidMessage
		}
		to = []string{h.Get("To")}
		all = to
	}
	subject, err := new(mime.WordDecoder).DecodeHeader(h.Get("Subject"))
	if err != nil || !cleanHeader(subject) || len(subject) > 45 || strings.TrimSpace(subject) == "" ||
		h.Get("Mime-Version") != "1.0" {
		return nil, invalidMessage
	}
	var b bytes.Buffer
	_, domain, _ := strings.Cut(c.from, "@")
	fmt.Fprintf(&b, "From: %s\r\nTo: %s\r\n", c.from, strings.Join(to, ",\r\n "))
	if len(cc) > 0 {
		fmt.Fprintf(&b, "Cc: %s\r\n", strings.Join(cc, ",\r\n "))
	}
	fmt.Fprintf(&b, "Date: %s\r\nMessage-ID: <%s@%s>\r\nSubject: %s\r\n", time.Now().UTC().Format(time.RFC1123Z), rand.Text(), domain, mime.BEncoding.Encode("UTF-8", subject))
	sender := c.from
	if h["Auto-Submitted"] != nil || h["X-Auto-Response-Suppress"] != nil || h["In-Reply-To"] != nil {
		// A receipt must not elicit another reply or bounce.
		sender = ""
		if h.Get("Auto-Submitted") != "auto-replied" || h.Get("X-Auto-Response-Suppress") != "All" || grouped || strings.EqualFold(c.from, to[0]) {
			return nil, invalidMessage
		}
		b.WriteString("Auto-Submitted: auto-replied\r\nX-Auto-Response-Suppress: All\r\n")
		if id := h.Get("In-Reply-To"); h["In-Reply-To"] != nil {
			if len(id) > 254 || !replyID.MatchString(id) {
				return nil, invalidMessage
			}
			fmt.Fprintf(&b, "In-Reply-To: %s\r\n", id)
		}
	}
	kind := h.Get("Content-Type")
	b.WriteString("MIME-Version: 1.0\r\nContent-Type: " + kind + "\r\n")
	if kind == mailPlain {
		if h.Get("Content-Transfer-Encoding") != "8bit" {
			return nil, invalidMessage
		}
		b.WriteString("Content-Transfer-Encoding: quoted-printable\r\n\r\n")
		w := quotedprintable.NewWriter(&b)
		if _, err = io.Copy(w, m.Body); err != nil || w.Close() != nil {
			return nil, invalidMessage
		}
	} else {
		body, err := io.ReadAll(m.Body)
		if err != nil || h["Content-Transfer-Encoding"] != nil || !validMultipart(kind, body) {
			return nil, invalidMessage
		}
		b.WriteString("\r\n")
		b.Write(body)
	}
	return &submission{from: sender, to: all, data: b.Bytes()}, nil
}

func submissionError(err error, fallback int) int {
	var reply *textproto.Error
	if errors.As(err, &reply) {
		if reply.Code >= 500 && reply.Code < 600 {
			return permanent
		}
		if reply.Code >= 400 && reply.Code < 500 {
			return rejected
		}
	}
	return fallback
}

func (c *smtpSettings) submit(letter *submission) int {
	conn, err := net.DialTimeout("tcp", c.addr, 5*time.Second)
	if err != nil {
		return rejected
	}
	defer conn.Close()
	if conn.SetDeadline(time.Now().Add(20*time.Second)) != nil {
		return rejected
	}
	if c.implicit {
		conn = tls.Client(conn, c.tls)
	}
	client, err := smtp.NewClient(conn, c.host)
	if err != nil {
		return rejected
	}
	defer client.Close()
	_, domain, _ := strings.Cut(c.from, "@")
	if client.Hello(domain) != nil {
		return rejected
	}
	if !c.implicit {
		if ok, _ := client.Extension("STARTTLS"); !ok || client.StartTLS(c.tls) != nil {
			return rejected
		}
	}
	if state, ok := client.TLSConnectionState(); !ok || len(state.VerifiedChains) == 0 {
		return rejected
	}
	if c.user != "" {
		ok, methods := client.Extension("AUTH")
		plain := false
		for _, method := range strings.Fields(methods) {
			if strings.EqualFold(method, "PLAIN") {
				plain = true
			}
		}
		if !ok || !plain || client.Auth(smtp.PlainAuth("", c.user, c.password, c.host)) != nil {
			return rejected
		}
	}
	if err = client.Mail(letter.from); err != nil {
		return submissionError(err, rejected)
	}
	// Abort before DATA on any refusal. No recipient has received the body,
	// so the worker can apply the retry decision to this one queue row.
	for _, address := range letter.to {
		if err = client.Rcpt(address); err != nil {
			return submissionError(err, rejected)
		}
	}
	w, err := client.Data()
	if err != nil {
		return submissionError(err, rejected)
	}
	if _, err = w.Write(letter.data); err != nil {
		return rejected
	}
	// From the terminating dot until the relay's final response the
	// message might already be queued. Only an explicit refusal is safe to retry.
	if err = w.Close(); err != nil {
		return submissionError(err, uncertain)
	}
	// A lost QUIT response does not undo the DATA acknowledgement.
	_ = client.Quit()
	return accepted
}

func sendSMTP(command string) int {
	c, err := smtpConfig()
	if err != nil {
		fmt.Fprintln(os.Stderr, err)
		return rejected
	}
	if command == "smtp-check" {
		return accepted
	}
	letter, err := c.letter(os.Stdin, command == "smtp-envelope")
	if err != nil {
		return permanent
	}
	return c.submit(letter)
}
