package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// TestMain keeps tests from opening real apps, tabs or pages.
func TestMain(m *testing.M) {
	fail := func(string) error { return errors.New("disabled in tests") }
	newTerminalTab, openApp, openURL, copyText = fail, fail, fail, fail
	appDirs = func() []string { return nil }
	os.Exit(m.Run())
}

func TestRefs(t *testing.T) {
	work := t.TempDir()
	sub := filepath.Join(work, "ccmd")
	os.MkdirAll(filepath.Join(sub, "docs"), 0o755)
	os.WriteFile(filepath.Join(sub, "docs", "design.md"), []byte("x"), 0o644)
	c := &Config{Roots: map[string]string{"work": work, "ccmd": sub}}

	cases := map[string]string{
		filepath.Join(sub, "docs", "design.md"): "ccmd:/docs/design.md", // most specific root
		"docs/design.md":                        "ccmd:/docs/design.md", // relative to cwd
		filepath.Join(work, "other.txt"):        "work:/other.txt",
		"/elsewhere/file.go":                    "/elsewhere/file.go",
		"https://github.com/nt-1/ccmd/pull/1":   "https://github.com/nt-1/ccmd/pull/1",
		"branch claude/v1":                      "branch claude/v1",
		"work:/already/ref.md":                  "work:/already/ref.md",
	}
	for in, want := range cases {
		if got := c.toRef(in, sub); got != want {
			t.Errorf("toRef(%q) = %q, want %q", in, got, want)
		}
	}
	if got := c.fromRef("work:/a/b.md"); got != filepath.Join(work, "a", "b.md") {
		t.Errorf("fromRef = %q", got)
	}
	for _, keep := range []string{"other:/x", "https://x.y/z", "plain"} {
		if got := c.fromRef(keep); got != keep {
			t.Errorf("fromRef(%q) = %q", keep, got)
		}
	}
}

func TestBlocks(t *testing.T) {
	doc := "# Mine\n\nkeep me\n"
	once := upsertBlock(doc, mdBegin, mdEnd, "hello")
	twice := upsertBlock(once, mdBegin, mdEnd, "hello")
	if once != twice {
		t.Fatalf("upsert not idempotent:\n%q\n%q", once, twice)
	}
	if !strings.Contains(once, "keep me") || !strings.Contains(once, "hello") {
		t.Fatal(once)
	}
	if got := removeBlock(once, mdBegin, mdEnd); got != doc {
		t.Fatalf("remove did not restore:\n%q\n%q", got, doc)
	}
	if got := removeBlock(upsertBlock("", mdBegin, mdEnd, "x"), mdBegin, mdEnd); got != "" {
		t.Fatalf("got %q", got)
	}
	updated := upsertBlock(once, mdBegin, mdEnd, "bye")
	if strings.Contains(updated, "hello") || !strings.Contains(updated, "bye") {
		t.Fatal(updated)
	}
}

func TestConnectDisconnect(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("PATH", t.TempDir()) // no claude/codex binaries
	os.MkdirAll(filepath.Join(home, ".claude"), 0o755)
	os.MkdirAll(filepath.Join(home, ".codex"), 0o755)
	settings := `{"model": "opus", "env": {"FOO": "bar"}}`
	os.WriteFile(filepath.Join(home, ".claude", "settings.json"), []byte(settings), 0o644)
	codexCfg := "model = \"gpt-5.5\"\n\n[profiles.fast]\nmodel = \"mini\"\n"
	os.WriteFile(filepath.Join(home, ".codex", "config.toml"), []byte(codexCfg), 0o644)

	var out bytes.Buffer
	if err := run([]string{"connect"}, &out); err != nil {
		t.Fatal(err, out.String())
	}
	if err := run([]string{"connect"}, &out); err != nil { // idempotent
		t.Fatal(err)
	}
	toml, _ := os.ReadFile(filepath.Join(home, ".codex", "config.toml"))
	if strings.Count(string(toml), "[mcp_servers.ccmd]") != 1 || !strings.Contains(string(toml), "[otel.exporter.otlp-http]") {
		t.Fatalf("codex config:\n%s", toml)
	}
	var s map[string]any
	data, _ := os.ReadFile(filepath.Join(home, ".claude", "settings.json"))
	json.Unmarshal(data, &s)
	env := s["env"].(map[string]any)
	if env["FOO"] != "bar" || env["CLAUDE_CODE_ENABLE_TELEMETRY"] != "1" || s["model"] != "opus" {
		t.Fatalf("claude settings: %s", data)
	}
	for _, f := range []string{".claude/CLAUDE.md", ".codex/AGENTS.md"} {
		d, _ := os.ReadFile(filepath.Join(home, f))
		if strings.Count(string(d), mdBegin) != 1 {
			t.Fatalf("%s:\n%s", f, d)
		}
	}

	if err := run([]string{"disconnect"}, &out); err != nil {
		t.Fatal(err)
	}
	toml, _ = os.ReadFile(filepath.Join(home, ".codex", "config.toml"))
	if string(toml) != codexCfg {
		t.Fatalf("codex config not restored:\n%q", toml)
	}
	data, _ = os.ReadFile(filepath.Join(home, ".claude", "settings.json"))
	json.Unmarshal(data, &s)
	if len(s["env"].(map[string]any)) != 1 {
		t.Fatalf("claude settings not restored: %s", data)
	}
}

// fakeAPI records requests and answers like the CCMD API.
func fakeAPI(t *testing.T) (*httptest.Server, *[]string) {
	var seen []string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		seen = append(seen, r.Method+" "+r.URL.Path+" "+string(body))
		w.Header().Set("Content-Type", "application/json")
		switch {
		case r.Method == "POST" && r.URL.Path == "/v1/handoffs":
			var h map[string]any
			json.Unmarshal(body, &h)
			h["id"], h["status"] = "hof_test", "open"
			json.NewEncoder(w).Encode(h)
		case r.Method == "GET" && r.URL.Path == "/v1/handoffs":
			io.WriteString(w, `[{"id":"hof_test","status":"open","from":{"agent":"claude-code"},"to":{"agent":"codex"},"project":"p","goal":"g"}]`)
		case r.Method == "GET" && r.URL.Path == "/v1/handoffs/hof_test":
			io.WriteString(w, `{"id":"hof_test","status":"open","from":{"agent":"claude-code"},"to":{"agent":"codex"},"project":"p","goal":"Ship v1"}`)
		case r.URL.Path == "/v1/handoffs/hof_test/pickup":
			io.WriteString(w, `{"id":"hof_test","status":"picked_up","from":{"agent":"claude-code","person":"alice"},"to":{"agent":"codex"},"project":"p","goal":"Ship v1","done_means":"tests pass","context":{"decisions":[{"what":"Go CLI","why":"startup"}],"constraints":[],"tried":[]},"artifacts":["work:/ccmd/README.md"],"open_questions":[]}`)
		case r.Method == "POST" && r.URL.Path == "/v1/handoffs/hof_test/links":
			io.WriteString(w, `{"handoff_id":"hof_test","agent":"gemini","path":"/h/tok","url":"https://ccmd.example.ts.net/h/tok","expires_at":"2026-12-22T13:00:00Z"}`)
		case r.Method == "DELETE" && r.URL.Path == "/v1/handoffs/hof_test/links":
			io.WriteString(w, `{"revoked":1}`)
		case r.URL.Path == "/v1/memory" && r.Method == "GET":
			io.WriteString(w, `[{"id":"mem_1","scope":"project","scope_name":"p","kind":"decision","text":"Postgres is the SSOT","refs":[]}]`)
		default:
			w.WriteHeader(404)
			io.WriteString(w, `{"detail":"nope"}`)
		}
	}))
	t.Cleanup(srv.Close)
	return srv, &seen
}

func TestHandoffAndPickupCLI(t *testing.T) {
	srv, seen := fakeAPI(t)
	t.Setenv("CCMD_HOME", t.TempDir())
	t.Setenv("CCMD_URL", srv.URL)
	t.Setenv("CCMD_PROJECT", "p")
	t.Setenv("CCMD_PERSON", "alice")
	t.Setenv("CCMD_AGENT", "claude-code")

	var out bytes.Buffer
	err := run([]string{"handoff", "--to", "codex", "--goal", "Ship v1", "--done", "tests pass",
		"--decision", "Go CLI | startup time", "--tried", "cobra | too heavy", "--artifact", "branch claude/v1"}, &out)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "hof_test") {
		t.Fatal(out.String())
	}
	var sent map[string]any
	json.Unmarshal([]byte(strings.SplitN((*seen)[0], " ", 3)[2]), &sent)
	ctx := sent["context"].(map[string]any)
	if sent["project"] != "p" || sent["from"].(map[string]any)["agent"] != "claude-code" ||
		ctx["decisions"].([]any)[0].(map[string]any)["why"] != "startup time" {
		t.Fatalf("sent %v", sent)
	}

	t.Setenv("CCMD_AGENT", "codex")
	out.Reset()
	if err := run([]string{"pickup"}, &out); err != nil {
		t.Fatal(err)
	}
	b := out.String()
	for _, want := range []string{"## Goal\nShip v1", "Go CLI. Why: startup", "Postgres is the SSOT", "You (codex) have picked this up"} {
		if !strings.Contains(b, want) {
			t.Errorf("briefing lacks %q:\n%s", want, b)
		}
	}
}

func TestMCP(t *testing.T) {
	srv, _ := fakeAPI(t)
	t.Setenv("CCMD_HOME", t.TempDir())
	t.Setenv("CCMD_URL", srv.URL)
	t.Setenv("CCMD_PROJECT", "p")
	t.Setenv("CCMD_AGENT", "codex")
	app, err := newApp()
	if err != nil {
		t.Fatal(err)
	}
	in := strings.Join([]string{
		`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}`,
		`{"jsonrpc":"2.0","method":"notifications/initialized"}`,
		`{"jsonrpc":"2.0","id":2,"method":"tools/list"}`,
		`{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"pickup","arguments":{}}}`,
		`{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"nope","arguments":{}}}`,
		`{"jsonrpc":"2.0","id":5,"method":"bogus"}`,
	}, "\n")
	var out bytes.Buffer
	if err := serveMCP(app, strings.NewReader(in), &out); err != nil {
		t.Fatal(err)
	}
	lines := strings.Split(strings.TrimSpace(out.String()), "\n")
	if len(lines) != 5 { // the notification gets no reply
		t.Fatalf("got %d replies:\n%s", len(lines), out.String())
	}
	var list struct {
		Result struct{ Tools []mcpTool } `json:"result"`
	}
	json.Unmarshal([]byte(lines[1]), &list)
	if len(list.Result.Tools) != 7 {
		t.Fatalf("tools: %s", lines[1])
	}
	if !strings.Contains(lines[2], "Ship v1") || strings.Contains(lines[2], "isError") {
		t.Fatalf("pickup: %s", lines[2])
	}
	if !strings.Contains(lines[3], `"isError":true`) || !strings.Contains(lines[4], "-32601") {
		t.Fatalf("errors: %s / %s", lines[3], lines[4])
	}
}

func TestPortsFromEnv(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("PATH", t.TempDir())
	t.Setenv("CCMD_HOME", t.TempDir())
	t.Setenv("CCMD_API_PORT", "18787")
	t.Setenv("CCMD_OTLP_GRPC_PORT", "14317")
	t.Setenv("CCMD_OTLP_HTTP_PORT", "14318")
	cfg, err := loadConfig()
	if err != nil || cfg.Endpoint != "http://127.0.0.1:18787" {
		t.Fatalf("endpoint %q, %v", cfg.Endpoint, err)
	}
	var out bytes.Buffer
	if err := run([]string{"connect"}, &out); err != nil {
		t.Fatal(err)
	}
	settings, _ := os.ReadFile(filepath.Join(home, ".claude", "settings.json"))
	toml, _ := os.ReadFile(filepath.Join(home, ".codex", "config.toml"))
	if !strings.Contains(string(settings), "localhost:14317") || !strings.Contains(string(toml), "localhost:14318/v1/logs") {
		t.Fatalf("settings:\n%s\ntoml:\n%s", settings, toml)
	}
}

func TestReconnectFollowsPortChange(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("PATH", t.TempDir())
	t.Setenv("CCMD_HOME", t.TempDir())
	var out bytes.Buffer
	if err := run([]string{"connect", "claude"}, &out); err != nil {
		t.Fatal(err)
	}
	t.Setenv("CCMD_OTLP_GRPC_PORT", "14317")
	if err := run([]string{"connect", "claude"}, &out); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(home, ".claude", "settings.json")
	data, _ := os.ReadFile(path)
	if !strings.Contains(string(data), "localhost:14317") {
		t.Fatalf("not updated:\n%s", data)
	}
	t.Setenv("CCMD_OTLP_GRPC_PORT", "")
	if err := run([]string{"disconnect", "claude"}, &out); err != nil {
		t.Fatal(err)
	}
	data, _ = os.ReadFile(path)
	if strings.Contains(string(data), "OTEL") || strings.Contains(string(data), "CLAUDE_CODE") {
		t.Fatalf("not removed:\n%s", data)
	}
	// A value the person set themselves is left alone.
	os.WriteFile(path, []byte(`{"env":{"OTEL_EXPORTER_OTLP_ENDPOINT":"http://collector.example:4317"}}`), 0o644)
	if err := run([]string{"connect", "claude"}, &out); err != nil {
		t.Fatal(err)
	}
	data, _ = os.ReadFile(path)
	if !strings.Contains(string(data), "collector.example") {
		t.Fatalf("overwrote the person's value:\n%s", data)
	}
}

func TestClaudeDesktop(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", "") // so os.UserConfigDir follows HOME on Linux
	t.Setenv("PATH", t.TempDir())
	t.Setenv("CCMD_HOME", t.TempDir())
	path := claudeDesktopConfig(home)
	os.MkdirAll(filepath.Dir(path), 0o755)
	os.WriteFile(path, []byte(`{"mcpServers":{"other":{"command":"x"}},"theme":"dark"}`), 0o644)

	var out bytes.Buffer
	if err := run([]string{"connect"}, &out); err != nil { // "all" picks it up when installed
		t.Fatal(err, out.String())
	}
	var cfg map[string]any
	data, _ := os.ReadFile(path)
	json.Unmarshal(data, &cfg)
	servers := cfg["mcpServers"].(map[string]any)
	ccmd, ok := servers["ccmd"].(map[string]any)
	if !ok || servers["other"] == nil || cfg["theme"] != "dark" {
		t.Fatalf("config:\n%s", data)
	}
	if ccmd["env"].(map[string]any)["CCMD_AGENT"] != "claude-desktop" || ccmd["args"].([]any)[0] != "mcp" {
		t.Fatalf("ccmd entry: %v", ccmd)
	}
	if err := run([]string{"disconnect", "desktop"}, &out); err != nil {
		t.Fatal(err)
	}
	data, _ = os.ReadFile(path)
	if strings.Contains(string(data), "ccmd") || !strings.Contains(string(data), "other") {
		t.Fatalf("after disconnect:\n%s", data)
	}
	if err := run([]string{"connect", "chatgpt"}, &out); err == nil {
		t.Fatal("unknown target accepted")
	}
}

func TestDoctorFindsCodexWithoutBinary(t *testing.T) {
	srv, _ := fakeAPI(t)
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", "")
	t.Setenv("PATH", t.TempDir())
	t.Setenv("CCMD_HOME", t.TempDir())
	t.Setenv("CCMD_URL", srv.URL)
	os.MkdirAll(filepath.Join(home, ".codex"), 0o755) // e.g. only the ChatGPT desktop app
	var out bytes.Buffer
	run([]string{"doctor"}, &out)
	if !strings.Contains(out.String(), "Codex: MCP server") || !strings.Contains(out.String(), "Claude Desktop: not found") {
		t.Fatal(out.String())
	}
	out.Reset()
	run([]string{"connect", "codex"}, &out)
	out.Reset()
	run([]string{"doctor"}, &out)
	if !strings.Contains(out.String(), "ok   Codex: MCP server") {
		t.Fatal(out.String())
	}
}

func TestNoProjectOutsideRepo(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("CCMD_PROJECT", "")
	if p := detectProject("/"); p != "" {
		t.Fatalf("project at / = %q", p)
	}
	if p := detectProject(home); p != "" {
		t.Fatalf("project at home = %q", p)
	}
	app := &App{cfg: &Config{Person: "alice"}, project: ""}
	if _, err := app.Remember(MemoryItem{Text: "x"}); err == nil || !strings.Contains(err.Error(), "name the project") {
		t.Fatalf("err = %v", err)
	}
}

func TestPickupGeminiLink(t *testing.T) {
	srv, seen := fakeAPI(t)
	t.Setenv("CCMD_HOME", t.TempDir())
	t.Setenv("CCMD_URL", srv.URL)
	t.Setenv("CCMD_AGENT", "claude-code")
	var copied, opened string
	oldCopy, oldOpen := copyText, openURL
	copyText = func(s string) error { copied = s; return nil }
	openURL = func(u string) error { opened = u; return nil }
	t.Cleanup(func() { copyText, openURL = oldCopy, oldOpen })

	var out strings.Builder
	if err := run([]string{"pickup", "hof_test", "--gemini"}, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "https://ccmd.example.ts.net/h/tok") {
		t.Fatalf("output: %s", out.String())
	}
	if !strings.Contains(copied, "https://ccmd.example.ts.net/h/tok") || opened != "https://gemini.google.com/app" {
		t.Fatalf("copied %q, opened %q", copied, opened)
	}
	last := (*seen)[len(*seen)-1]
	if !strings.Contains(last, `"agent":"gemini"`) {
		t.Fatalf("link request: %s", last)
	}
	out.Reset()
	if err := run([]string{"unlink", "hof_test"}, &out); err != nil || !strings.Contains(out.String(), "1 link") {
		t.Fatalf("unlink: %v %s", err, out.String())
	}
}

func TestSetupFindsAndConnects(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("CCMD_HOME", filepath.Join(home, ".ccmd"))
	t.Setenv("CCMD_URL", "http://127.0.0.1:1") // not running
	t.Setenv("PATH", t.TempDir())
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(home, ".config"))
	apps := t.TempDir()
	os.MkdirAll(filepath.Join(apps, "Antigravity.app"), 0o755)
	old := appDirs
	appDirs = func() []string { return []string{apps} }
	t.Cleanup(func() { appDirs = old })
	os.MkdirAll(filepath.Join(home, ".codex"), 0o755)

	var out bytes.Buffer
	if err := run([]string{"setup", "--yes"}, &out); err != nil {
		t.Fatal(err, out.String())
	}
	o := out.String()
	for _, want := range []string{"not running", "Codex (CLI, app, IDE)", "found", "Antigravity", "Claude desktop", "not found", "/hooks"} {
		if !strings.Contains(o, want) {
			t.Errorf("setup output lacks %q:\n%s", want, o)
		}
	}
	for _, f := range []string{".codex/config.toml", ".codex/hooks.json", ".gemini/config/mcp_config.json", ".gemini/AGENTS.md"} {
		if _, err := os.Stat(filepath.Join(home, f)); err != nil {
			t.Errorf("setup did not write %s", f)
		}
	}
	if !jsonHasServer(antigravityMCPConfig(home)) {
		t.Error("antigravity MCP server missing")
	}
	cfg, _ := loadConfig()
	if !cfg.SetupDone {
		t.Error("setup_done not saved")
	}
}

func TestStartHooks(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("CCMD_HOME", filepath.Join(home, ".ccmd"))
	t.Setenv("PATH", t.TempDir())
	os.MkdirAll(filepath.Join(home, ".claude"), 0o755)
	mine := `{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "echo hi"}]}]}}`
	path := filepath.Join(home, ".claude", "settings.json")
	os.WriteFile(path, []byte(mine), 0o644)

	var out bytes.Buffer
	for i := 0; i < 2; i++ { // twice: must not add a second hook
		if err := run([]string{"connect", "claude"}, &out); err != nil {
			t.Fatal(err)
		}
	}
	data, _ := os.ReadFile(path)
	if strings.Count(string(data), "inbox --hook --agent claude-code") != 1 || !strings.Contains(string(data), "echo hi") {
		t.Fatalf("settings: %s", data)
	}
	if err := run([]string{"disconnect", "claude"}, &out); err != nil {
		t.Fatal(err)
	}
	data, _ = os.ReadFile(path)
	if strings.Contains(string(data), "inbox --hook") || !strings.Contains(string(data), "echo hi") {
		t.Fatalf("after disconnect: %s", data)
	}

	os.MkdirAll(filepath.Join(home, ".codex"), 0o755)
	run([]string{"connect", "codex"}, &out)
	hooks := filepath.Join(home, ".codex", "hooks.json")
	if !hasStartHook(hooks) {
		t.Fatal("codex hook missing")
	}
	run([]string{"disconnect", "codex"}, &out)
	if _, err := os.Stat(hooks); err == nil {
		t.Fatal("codex hooks.json should be gone when only ours was in it")
	}
}

func TestOpenAgent(t *testing.T) {
	t.Setenv("CCMD_HOME", t.TempDir())
	t.Setenv("CCMD_NO_OPEN", "")
	app, err := newApp()
	if err != nil {
		t.Fatal(err)
	}
	app.cwd = t.TempDir()
	var tab, page string
	oldTab, oldURL, oldLook := newTerminalTab, openURL, lookPath
	newTerminalTab = func(c string) error { tab = c; return nil }
	openURL = func(u string) error { page = u; return nil }
	lookPath = func(name string) (string, error) {
		if name == "codex" {
			return "/bin/codex", nil
		}
		return "", errors.New("no")
	}
	t.Cleanup(func() { newTerminalTab, openURL, lookPath = oldTab, oldURL, oldLook })

	msg := app.OpenAgent(&Handoff{ID: "hof_1", To: Party{Agent: "codex"}, Project: "p"}, true)
	if !strings.Contains(msg, "Opened Codex in a new Terminal tab") ||
		!strings.Contains(tab, "codex 'Pick up CCMD handoff hof_1 and continue the work.'") || !strings.HasPrefix(tab, "cd ") {
		t.Fatalf("msg %q, tab %q", msg, tab)
	}
	msg = app.OpenAgent(&Handoff{ID: "hof_2", To: Party{Agent: "chatgpt"}}, true)
	if page != "https://chatgpt.com/?q=Pick%20up%20CCMD%20handoff%20hof_2%20and%20continue%20the%20work." || !strings.Contains(msg, "ChatGPT") {
		t.Fatalf("msg %q, page %q", msg, page)
	}
	tab = ""
	msg = app.OpenAgent(&Handoff{ID: "hof_3", To: Party{Agent: "codex"}}, false)
	if tab != "" || !strings.Contains(msg, `say "continue"`) {
		t.Fatalf("no-open: %q %q", msg, tab)
	}
	msg = app.OpenAgent(&Handoff{ID: "hof_4", To: Party{Agent: "codex"}, Checkpoint: "approve"}, true)
	if tab != "" || !strings.Contains(msg, "ccmd approve hof_4") {
		t.Fatalf("approve: %q %q", msg, tab)
	}
}

func TestInboxHook(t *testing.T) {
	srv, _ := fakeAPI(t)
	t.Setenv("CCMD_HOME", t.TempDir())
	t.Setenv("CCMD_URL", srv.URL)
	t.Setenv("CCMD_PROJECT", "p")
	var out bytes.Buffer
	if err := run([]string{"inbox", "--hook", "--agent", "codex"}, &out); err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(out.String(), "hof_test from claude-code") {
		t.Fatalf("note: %s", out.String())
	}
	t.Setenv("CCMD_URL", "http://127.0.0.1:1")
	out.Reset()
	if err := run([]string{"inbox", "--hook", "--agent", "codex"}, &out); err != nil || out.Len() != 0 {
		t.Fatalf("API down: err %v, out %q", err, out.String())
	}
}

func TestPickupWithoutAgent(t *testing.T) {
	srv, seen := fakeAPI(t)
	t.Setenv("CCMD_HOME", t.TempDir())
	t.Setenv("CCMD_URL", srv.URL)
	t.Setenv("CCMD_PROJECT", "p")
	t.Setenv("CCMD_AGENT", "")
	t.Setenv("CLAUDECODE", "")
	for _, kv := range os.Environ() {
		if strings.HasPrefix(kv, "CODEX_") {
			t.Setenv(strings.SplitN(kv, "=", 2)[0], "")
			os.Unsetenv(strings.SplitN(kv, "=", 2)[0])
		}
	}
	var out bytes.Buffer
	if err := run([]string{"pickup"}, &out); err != nil {
		t.Fatal(err)
	}
	last := (*seen)[len(*seen)-2] // the pickup, before the memory read
	if !strings.Contains(last, "/pickup") || !strings.Contains(last, `"agent":"codex"`) {
		t.Fatalf("picked up as: %v", *seen)
	}
}
