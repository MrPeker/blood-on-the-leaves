package main

import (
	"bytes"
	"encoding/json"
	"log"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

const mailFrom = "ada@example.invalid"
const mailTo = "tasks+23@inbox.example.invalid"
const sampleMail = "From: Ada <" + mailFrom + ">\r\nTo: other@example.invalid\r\nSubject: =?UTF-8?Q?=C3=87ay?=\r\nMessage-ID: <abc@example.invalid>\r\n"

func testMailPolicy(t *testing.T) *mailPolicy {
	t.Helper()
	p, err := newMailPolicy("inbox.example.invalid", mailFrom+", test@example.invalid")
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func TestDecodeMail(t *testing.T) {
	policy := testMailPolicy(t)
	decode := func(from, to, raw string) inboundMail {
		t.Helper()
		data, err := policy.decode(from, to, strings.NewReader(raw))
		if err != nil {
			t.Fatal(err)
		}
		var result inboundMail
		if err := json.Unmarshal(data, &result); err != nil {
			t.Fatal(err)
		}
		if string(result.Source) != raw || result.Recipient != strings.ToLower(to) || result.Sender != from || len(result.Digest) != 64 {
			t.Fatal("lost envelope or source")
		}
		return result
	}
	raw := sampleMail + "Content-Type: multipart/mixed; boundary=msg\r\n\r\n" +
		"--msg\r\nContent-Disposition: attachment; filename=x.txt\r\n\r\nignore\r\n" +
		"--msg\r\nContent-Type: multipart/alternative; boundary=sub\r\n\r\n" +
		"--sub\r\nContent-Type: text/html\r\n\r\n<b>ignore</b>\r\n" +
		"--sub\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\n=C3=A7ay\r\nnext\r\n--sub--\r\n--msg--\r\n"
	parsed := decode(mailFrom, mailTo, raw)
	if parsed.Subject != "Çay" || parsed.Body != "çay\nnext" {
		t.Fatal("wrong text")
	}
	encoded := sampleMail + "Content-Transfer-Encoding: base64\r\n\r\nVGVzdA=="
	other := decode(mailFrom, "tasks+23@INBOX.EXAMPLE.INVALID", encoded)
	if other.Body != "Test" || other.Digest != parsed.Digest {
		t.Fatal("changed idempotency key")
	}
	if decode(mailFrom, "tasks@inbox.example.invalid", raw).Digest == parsed.Digest || decode("test@example.invalid", mailTo, strings.Replace(raw, mailFrom, "test@example.invalid", 1)).Digest == parsed.Digest {
		t.Fatal("different envelopes must not collide")
	}
	simple := "From: " + mailFrom + "\n\nTest"
	first := decode(mailFrom, mailTo, simple).Digest
	if first != decode(mailFrom, mailTo, simple).Digest || first == decode(mailFrom, mailTo, simple+"2").Digest {
		t.Fatal("raw message identity")
	}
}

func TestMailRejection(t *testing.T) {
	for _, addr := range []string{"", "*", "a", "Ada <" + mailFrom + ">", mailFrom + ",", mailFrom + "\nBcc: test"} {
		if _, err := newMailPolicy("example.invalid", addr); err == nil {
			t.Fatalf("accepted sender %q", addr)
		}
	}
	for _, domain := range []string{"", "*", "localhost", "inbox..invalid", "a@b.example"} {
		if _, err := newMailPolicy(domain, mailFrom); err == nil {
			t.Fatal("accepted domain", domain)
		}
	}
	policy := testMailPolicy(t)
	for _, addr := range []string{"tasks+023", "tasks+-1", "tasks+0", "tasks++2", "Tasks+2", "tasks+2@other.invalid"} {
		if _, err := policy.decode(mailFrom, addr+"@inbox.example.invalid", strings.NewReader(sampleMail+"\r\nok")); err != invalidEnvelope {
			t.Fatal("accepted address", addr)
		}
	}
	for _, suffix := range []string{
		"From: " + mailFrom + "\r\n\r\nTest", "Subject: Test\r\n\r\nTest", "Message-ID: <other@example.invalid>\r\n\r\nTest",
		"Content-Type: text/html\r\n\r\nTest", "Content-Type: text/plain; charset=us-ascii\r\n\r\nü",
		"Content-Transfer-Encoding: base64\r\n\r\n###", "Content-Disposition: attachment\r\n\r\nTest",
		"Content-Type: multipart/mixed; boundary=x\r\n\r\n--x\r\n\r\nTest",
		"Content-Type: multipart/mixed; boundary=x\r\n\r\n" + strings.Repeat("--x\r\n\r\nTest\r\n", 40) + "--x--",
		"\r\n", "\r\nbody\x00",
	} {
		if _, err := policy.decode(mailFrom, mailTo, strings.NewReader(sampleMail+suffix)); err != invalidMessage {
			t.Fatalf("bad message accepted or wrong error %v", err)
		}
	}
}

func TestRelay(t *testing.T) {
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Error(w, "internal error", http.StatusInternalServerError)
	}))
	defer backend.Close()
	target, _ := url.Parse(backend.URL)
	g := newGateway("example.invalid", "internal", target, nil)
	var logs bytes.Buffer
	g.access = log.New(&logs, "", 0)
	check := func(want int, raw string, headers ...string) {
		t.Helper()
		r := httptest.NewRequest("POST", "/_leaves/relay", strings.NewReader(raw))
		r.Host = g.host
		r.Header.Set("Authorization", "Bearer mail-key")
		r.Header.Set("X-Leaves-Envelope-From", mailFrom)
		r.Header.Set("X-Leaves-Envelope-To", mailTo)
		r.Header.Set("Content-Type", "message/rfc822")
		for _, key := range headers {
			r.Header.Add(key, "extra")
		}
		w := httptest.NewRecorder()
		g.ServeHTTP(w, r)
		if w.Code != want || w.Body.Len() != 0 {
			t.Fatalf("got %d, want %d", w.Code, want)
		}
	}
	raw := sampleMail + "\r\nSecret body"
	check(http.StatusNotFound, raw)
	g.mailbox = testMailPolicy(t)
	g.mailbox.key = "mail-key"
	check(401, raw, "Authorization")
	check(403, raw, "Origin")
	check(403, raw, "X-Leaves-Envelope-To")
	check(403, strings.Replace(raw, mailFrom, "test@example.invalid", 1))
	check(415, raw, "Content-Type")
	check(413, strings.Repeat("x", maxMailBytes+1))
	check(413, sampleMail+"\r\n"+strings.Repeat("a", maxTextBytes+1))
	check(413, "From: "+mailFrom+"\r\nSubject: "+strings.Repeat("a", 1025)+"\r\n\r\nTest")
	check(422, "invalid")
	check(503, raw)
	backend.Close()
	check(503, raw)
	for _, secret := range []string{"Secret body", mailFrom, mailTo, "mail-key"} {
		if strings.Contains(logs.String(), secret) {
			t.Fatal("mail in access log")
		}
	}
}
