package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

type Client struct {
	base  string
	token string
	http  *http.Client
}

func newClient(c *Config) *Client {
	return &Client{
		base:  strings.TrimRight(c.Endpoint, "/"),
		token: c.Token,
		http:  &http.Client{Timeout: 10 * time.Second},
	}
}

type APIError struct {
	Status int
	Detail string
}

func (e *APIError) Error() string { return fmt.Sprintf("%s (HTTP %d)", e.Detail, e.Status) }

func (cl *Client) do(method, path string, query url.Values, body, out any) error {
	u := cl.base + path
	if len(query) > 0 {
		u += "?" + query.Encode()
	}
	var rd io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return err
		}
		rd = bytes.NewReader(b)
	}
	req, err := http.NewRequest(method, u, rd)
	if err != nil {
		return err
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if cl.token != "" {
		req.Header.Set("Authorization", "Bearer "+cl.token)
	}
	resp, err := cl.http.Do(req)
	if err != nil {
		return fmt.Errorf("cannot reach the CCMD API at %s (is it running? `docker compose up -d`): %w", cl.base, err)
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(resp.Body)
	if resp.StatusCode >= 300 {
		var e struct {
			Detail any `json:"detail"`
		}
		_ = json.Unmarshal(data, &e)
		detail := fmt.Sprint(e.Detail)
		if e.Detail == nil {
			detail = strings.TrimSpace(string(data))
		}
		return &APIError{Status: resp.StatusCode, Detail: detail}
	}
	if out != nil {
		return json.Unmarshal(data, out)
	}
	return nil
}
