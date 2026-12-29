package main

import (
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"encoding/base64"
	"encoding/binary"
)

// The sequence spans every channel, including editor-only channels. Keep it
// opaque. A fresh salt gives each connection its own key for issuing tokens.
type cursorCodec struct {
	host, key string
	session   *session
	salt      [16]byte
	writer    cipher.AEAD
}

func newCursorCodec(g *gateway, s *session) (*cursorCodec, error) {
	c := &cursorCodec{host: g.host, key: g.key, session: s}
	rand.Read(c.salt[:])
	writer, err := c.aead(c.salt[:])
	if err != nil {
		return nil, err
	}
	c.writer = writer
	return c, nil
}

func (c *cursorCodec) aead(salt []byte) (cipher.AEAD, error) {
	s := c.session
	key := gatewayMAC(c.key, c.host, "cable-cursor-v1", s.digest, s.user, s.role, string(salt))
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	return cipher.NewGCMWithRandomNonce(block)
}

func (c *cursorCodec) seal(id string, seq int64) string {
	data := binary.BigEndian.AppendUint64(nil, uint64(seq))
	token := c.writer.Seal(c.salt[:], nil, data, []byte(id))
	return base64.RawURLEncoding.EncodeToString(token)
}

func (c *cursorCodec) open(id, token string) (int64, bool) {
	size := len(c.salt) + c.writer.Overhead() + 8
	if len(token) != base64.RawURLEncoding.EncodedLen(size) {
		return 0, false
	}
	buf, err := base64.RawURLEncoding.Strict().DecodeString(token)
	if err != nil || len(buf) != size {
		return 0, false
	}
	reader, err := c.aead(buf[:len(c.salt)])
	if err != nil {
		return 0, false
	}
	data, err := reader.Open(nil, nil, buf[len(c.salt):], []byte(id))
	if err != nil || len(data) != 8 {
		return 0, false
	}
	seq := int64(binary.BigEndian.Uint64(data))
	return seq, seq >= 0
}
