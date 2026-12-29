package main

import (
	"bytes"
	"encoding/json"
	"io"
	"mime"
	"mime/quotedprintable"
	"net/mail"
	"strings"
	"testing"
)

func TestReceiptEligibility(t *testing.T) {
	p := testMailPolicy(t)
	check := func(source string, want *string) {
		t.Helper()
		raw, err := p.decode(mailFrom, mailTo, strings.NewReader(source+"\r\nBody\r\n"))
		if err != nil {
			t.Fatal(err)
		}
		var env inboundMail
		if json.Unmarshal(raw, &env) != nil {
			t.Fatal("invalid envelope")
		}
		if want == nil {
			if env.ReplyID != nil || bytes.Contains(raw, []byte("reply_id")) {
				t.Fatal("unsolicited reply")
			}
		} else if env.ReplyID == nil || *env.ReplyID != *want {
			t.Fatal("missing original message ID")
		}
	}
	check(sampleMail, nil)
	p.receipts = true
	id, empty := "<abc@example.invalid>", ""
	check(sampleMail, &id)
	check("From: "+mailFrom+"\r\n", &empty)
	check(sampleMail+"Auto-Submitted: no\r\nReturn-Path: <"+mailFrom+">\r\nReply-To: other@example.invalid\r\n", &id)
	for _, field := range []string{"Auto-Submitted: auto-replied", "Auto-Submitted: auto-generated", "Auto-Submitted: no\r\nAuto-Submitted: no", "Return-Path: <>", "Return-Path: <other@example.invalid>", "List-Id: test", "Precedence: bulk", "X-Auto-Response-Suppress: All", "X-Autoreply: yes", "X-Autorespond: true"} {
		check(sampleMail+field+"\r\n", nil)
	}
	for _, from := range []string{"mailer-daemon@example.invalid", "postmaster@example.invalid", "comments+1@inbox.example.invalid"} {
		if receiptAllowed(nil, from, p.domain, id) {
			t.Error("bounce or loop allowed")
		}
	}
}

const testLetter = "To: ada@example.invalid\r\nSubject: =?UTF-8?B?w4dheQ==?=\r\nMIME-Version: 1.0\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 8bit\r\n\r\n"

func TestSMTPEnvelope(t *testing.T) {
	c := smtpSettings{from: "sender@example.invalid"}
	body := "Çay\r\n.\r\nBcc: extra@example.invalid\r\n" + strings.Repeat("ü", 500) + "\r\n"
	letter, err := c.letter(strings.NewReader(testLetter+body), false)
	if err != nil || len(letter.to) != 1 || letter.to[0] != mailFrom || letter.from != c.from || !isASCII(letter.data) {
		t.Fatal("invalid envelope", err)
	}
	msg, err := mail.ReadMessage(bytes.NewReader(letter.data))
	if err != nil {
		t.Fatal(err)
	}
	title, err := new(mime.WordDecoder).DecodeHeader(msg.Header.Get("Subject"))
	if err != nil || title != "Çay" || msg.Header.Get("From") != c.from || msg.Header.Get("Bcc") != "" || msg.Header.Get("Date") == "" || !messageID.MatchString(msg.Header.Get("Message-ID")) {
		t.Fatal("unexpected headers")
	}
	got, err := io.ReadAll(quotedprintable.NewReader(msg.Body))
	if err != nil || string(got) != body {
		t.Fatal("altered message body")
	}
	for _, bad := range []string{
		"Bcc: extra@example.invalid\r\n" + testLetter, "From: extra@example.invalid\r\n" + testLetter,
		"To: ada@example.invalid\r\n" + testLetter, "In-Reply-To: <one@example.invalid>\r\n" + testLetter,
		strings.Replace(testLetter, mailFrom, "ada@example.invalid, other@example.invalid", 1),
		strings.Replace(testLetter, "w4dheQ==", "Cg==", 1), testLetter + "bad\x00text", testLetter + strings.Repeat("x", maxLetter),
	} {
		if _, err := c.letter(strings.NewReader(bad), false); err == nil {
			t.Fatal("accepted unexpected header or invalid content")
		}
	}
}

func TestSMTPConfig(t *testing.T) {
	t.Setenv("LEAVES_SMTP_ADDR", "localhost:587")
	t.Setenv("LEAVES_SMTP_FROM", "sender@example.invalid")
	for _, key := range []string{"TLS", "CA_FILE", "USER", "PASSWORD_FILE"} {
		t.Setenv("LEAVES_SMTP_"+key, "")
	}
	if c, err := smtpConfig(); err != nil || c.implicit || c.tls.InsecureSkipVerify {
		t.Fatal("invalid STARTTLS settings")
	}
	for key, value := range map[string]string{"ADDR": "localhost:0", "FROM": "a@example.invalid\n", "USER": "test", "PASSWORD_FILE": "relative", "TLS": "none", "CA_FILE": "missing"} {
		t.Run(key, func(t *testing.T) {
			t.Setenv("LEAVES_SMTP_"+key, value)
			if _, err := smtpConfig(); err == nil {
				t.Error("accepted invalid configuration")
			}
		})
	}
}

func TestSMTPMultipart(t *testing.T) {
	c := smtpSettings{from: "sender@example.invalid"}
	header, _, _ := strings.Cut(testLetter, "Content-Type:")
	alternative := "Content-Type: " + mailAlternative + "\r\n\r\n"
	plain := "--=_Leaves_alt\r\nContent-Type: " + mailPlain + "\r\nContent-Transfer-Encoding: base64\r\n\r\nSGk=\r\n"
	html := "--=_Leaves_alt\r\nContent-Type: " + mailHTML + "\r\nContent-Transfer-Encoding: base64\r\n\r\nPHA+SGk8L3A+\r\n"
	message := alternative + plain + html + "--=_Leaves_alt--\r\n"
	receipt := "Auto-Submitted: auto-replied\r\nX-Auto-Response-Suppress: All\r\n"
	file := "--=_Leaves_mixed\r\nContent-Type: application/pdf\r\nContent-Disposition: attachment; filename=\"saved.pdf\"\r\nContent-Transfer-Encoding: base64\r\n\r\nAP8=\r\n"
	mixed := "Content-Type: " + mailMixed + "\r\n\r\n--=_Leaves_mixed\r\n" + message + file + "--=_Leaves_mixed--\r\n"
	for _, content := range []string{message, mixed} {
		for _, extra := range []string{"", receipt} {
			got, err := c.letter(strings.NewReader(header+extra+content), false)
			if err != nil || !bytes.HasSuffix(got.data, []byte(content)) || (got.from == "") != (extra != "") {
				t.Fatal("changed MIME data or incorrect envelope", err)
			}
		}
	}
	for i, bad := range []string{
		"In-Reply-To: <x@example.invalid>\r\n" + message,
		"Auto-Submitted: auto-replied\r\n" + message,
		"Content-Transfer-Encoding: 8bit\r\n" + message,
		message + "trailer", strings.Replace(message, plain, "preamble\r\n"+plain, 1),
		strings.Replace(message, html, "", 1), strings.Replace(message, html, html+html, 1),
		strings.Replace(message, "SGk=", "/w==", 1), strings.Replace(message, "SGk=", "SGk!", 1),
		strings.Replace(message, mailHTML, mailHTML+"\r\nBcc: extra@example.invalid", 1),
		strings.Replace(message, mailHTML, mailPlain, 1), strings.Replace(message, "--=_Leaves_alt--", "--=_Leaves_alt", 1),
		strings.Replace(mixed, "saved.pdf", "../saved.pdf", 1),
		strings.Replace(mixed, "attachment;", "inline;", 1),
		strings.Replace(mixed, file, file+strings.Replace(file, "saved.pdf", "Saved.PDF", 1), 1),
		strings.Replace(mixed, "application/pdf", "message/rfc822", 1),
	} {
		if _, err := c.letter(strings.NewReader(header+bad), false); err == nil {
			t.Errorf("accepted malformed message %d", i)
		}
	}
}

func TestGroupedSubmission(t *testing.T) {
	c := smtpSettings{from: "sender@example.invalid"}
	visible := "ada@example.invalid,eli@example.invalid"
	carbon := "editor@example.invalid"
	blind := "archive@example.invalid"
	envelope := visible + "|" + carbon + "|" + blind + "\r\n"
	message := strings.Replace(testLetter, mailFrom, strings.Replace(visible, ",", ",\r\n ", 1)+"\r\nCc: "+carbon, 1) + "Body\r\n"
	submit := func(raw string) *submission {
		t.Helper()
		letter, err := c.letter(strings.NewReader(raw), true)
		if err != nil {
			t.Fatal(err)
		}
		if bytes.Contains(letter.data, []byte(blind)) || bytes.Contains(letter.data, []byte("Bcc:")) {
			t.Fatal("revealed blind recipient")
		}
		return letter
	}
	letter := submit(envelope + message)
	if strings.Join(letter.to, ",") != visible+","+carbon+","+blind {
		t.Fatal("wrong envelope")
	}
	msg, err := mail.ReadMessage(bytes.NewReader(letter.data))
	if err != nil || msg.Header.Get("Cc") != carbon || msg.Header.Get("To") != strings.Replace(visible, ",", ", ", 1) {
		t.Fatal("wrong visible addresses")
	}
	hidden := strings.Replace(testLetter, mailFrom, "undisclosed-recipients:;", 1)
	letter = submit("||" + blind + "\r\n" + hidden)
	if len(letter.to) != 1 || letter.to[0] != blind {
		t.Fatal("blind copy only")
	}
	for i, raw := range []string{
		testLetter, "||\r\n" + hidden, "||bad\r\n" + hidden,
		"||" + strings.Repeat(blind+",", 101) + "\r\n" + hidden,
		envelope + testLetter, envelope + strings.Replace(message, carbon, blind, 1),
		strings.Replace(envelope, blind, strings.ToUpper(carbon), 1) + message,
		envelope + "Auto-Submitted: auto-replied\r\nX-Auto-Response-Suppress: All\r\n" + message,
		envelope + "Bcc: " + blind + "\r\n" + message, envelope + "Cc: " + blind + "\r\n" + message,
		envelope + message + strings.Repeat("x", maxLetter),
	} {
		if _, err := c.letter(strings.NewReader(raw), true); err == nil {
			t.Errorf("accepted invalid envelope %d", i)
		}
	}
	for _, raw := range []string{envelope + message, message, "Cc: " + carbon + "\r\n" + testLetter} {
		if _, err := c.letter(strings.NewReader(raw), false); err == nil {
			t.Fatal("single-recipient input accepted group")
		}
	}
}
