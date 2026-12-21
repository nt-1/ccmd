package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// `ccmd connect` wires each agent to CCMD in one command:
//   1. registers `ccmd mcp` as an MCP server, with CCMD_AGENT set
//   2. adds a short CCMD block to the agent's global instructions file
//   3. points the agent's OpenTelemetry at the local collector
// Everything it writes sits between ccmd markers, so `ccmd disconnect` can
// take it out again.

const instructions = `## CCMD (shared memory and handoffs between agents)
This machine runs CCMD. Use its MCP tools (` + "`handoff`, `pickup`, `remember`, `recall`, `usage`" + `),
or the ` + "`ccmd`" + ` command if the tools are not available.
- When the user says "pick up" or names a handoff (hof_...), call ` + "`pickup`" + ` first and follow
  the briefing. Do not reopen its decisions without a reason.
- When the user asks to hand work to another agent, or you must stop mid-task, call ` + "`handoff`" + `
  with: goal, done_means, decisions and why, constraints, what was tried, artifacts (absolute
  paths, branches, PRs) and open questions. Write it so nobody has to re-explain anything.
- To hand work to Gemini web (no CCMD connector there), call ` + "`handoff`" + ` with to=gemini, then
  ` + "`handoff_link`" + ` and give the user the prompt it returns to paste into Gemini.
- Save durable decisions and facts with ` + "`remember`" + `. Use ` + "`recall`" + ` before asking the user
  something they may already have told another agent.`

func claudeTelemetry() map[string]string {
	return map[string]string{
		"CLAUDE_CODE_ENABLE_TELEMETRY": "1",
		"OTEL_LOGS_EXPORTER":           "otlp",
		"OTEL_EXPORTER_OTLP_PROTOCOL":  "grpc",
		"OTEL_EXPORTER_OTLP_ENDPOINT":  "http://localhost:" + port("CCMD_OTLP_GRPC_PORT", "4317"),
	}
}

type connector struct {
	dryRun bool
	out    io.Writer
	home   string
	exe    string
}

func cmdConnect(args []string, out io.Writer, connect bool) error {
	name := "connect"
	if !connect {
		name = "disconnect"
	}
	fs := flag.NewFlagSet(name, flag.ContinueOnError)
	dry := fs.Bool("dry-run", false, "show what would change")
	pos, err := parse(fs, args)
	if err != nil {
		return err
	}
	target := "all"
	if len(pos) > 0 {
		target = pos[0]
	}
	if target == "desktop" {
		target = "claude-desktop"
	}
	targets := []string{"claude", "claude-desktop", "codex"}
	known := target == "all"
	for _, t := range targets {
		known = known || t == target
	}
	if !known {
		return fmt.Errorf("unknown agent %q: claude, claude-desktop, codex or all (Gemini comes later)", target)
	}
	home, _ := os.UserHomeDir()
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	if p, err := filepath.EvalSymlinks(exe); err == nil {
		exe = p
	}
	c := &connector{dryRun: *dry, out: out, home: home, exe: exe}
	var errs []error
	for _, t := range targets {
		if target != "all" && target != t {
			continue
		}
		if t == "claude-desktop" && target == "all" && !claudeDesktopInstalled(home) {
			continue
		}
		var err error
		switch {
		case t == "claude" && connect:
			err = c.connectClaude()
		case t == "claude":
			err = c.disconnectClaude()
		case t == "claude-desktop":
			err = c.claudeDesktop(connect)
		case t == "codex" && connect:
			err = c.connectCodex()
		default:
			err = c.disconnectCodex()
		}
		if err != nil {
			errs = append(errs, fmt.Errorf("%s: %w", t, err))
		}
	}
	if connect && len(errs) == 0 {
		fmt.Fprintln(out, "\nDone. Restart running agents so they load CCMD. Check with: ccmd doctor")
	}
	return errors.Join(errs...)
}

func (c *connector) say(f string, a ...any) { fmt.Fprintf(c.out, f+"\n", a...) }

func (c *connector) writeFile(path, content string) error {
	if c.dryRun {
		c.say("  would write %s", path)
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	return os.WriteFile(path, []byte(content), 0o644)
}

func readOrEmpty(path string) (string, error) {
	b, err := os.ReadFile(path)
	if errors.Is(err, os.ErrNotExist) {
		return "", nil
	}
	return string(b), err
}

// upsertBlock replaces (or appends) the text between begin and end markers.
func upsertBlock(doc, begin, end, body string) string {
	block := begin + "\n" + body + "\n" + end
	doc = removeBlock(doc, begin, end)
	if doc != "" && !strings.HasSuffix(doc, "\n") {
		doc += "\n"
	}
	if doc != "" {
		doc += "\n"
	}
	return doc + block + "\n"
}

func removeBlock(doc, begin, end string) string {
	i := strings.Index(doc, begin)
	if i < 0 {
		return doc
	}
	j := strings.Index(doc[i:], end)
	if j < 0 {
		return doc
	}
	rest := strings.TrimPrefix(doc[i+j+len(end):], "\n")
	return strings.TrimRight(doc[:i], "\n") + func() string {
		if rest == "" {
			if strings.TrimSpace(doc[:i]) == "" {
				return ""
			}
			return "\n"
		}
		return "\n\n" + rest
	}()
}

const (
	mdBegin   = "<!-- ccmd:begin (managed by `ccmd connect`) -->"
	mdEnd     = "<!-- ccmd:end -->"
	tomlBegin = "# ccmd:begin (managed by `ccmd connect`)"
	tomlEnd   = "# ccmd:end"
)

func (c *connector) setInstructions(path string, on bool) error {
	doc, err := readOrEmpty(path)
	if err != nil {
		return err
	}
	next := removeBlock(doc, mdBegin, mdEnd)
	if on {
		next = upsertBlock(doc, mdBegin, mdEnd, instructions)
	}
	if next == doc {
		return nil
	}
	c.say("  instructions: %s", path)
	return c.writeFile(path, next)
}

// --- Claude Code ---

func (c *connector) connectClaude() error {
	c.say("Claude Code")
	if _, err := exec.LookPath("claude"); err != nil {
		c.say("  `claude` not found on PATH. Register the MCP server yourself later:")
		c.say("    claude mcp add --scope user ccmd -e CCMD_AGENT=claude-code -- %s mcp", c.exe)
	} else if c.dryRun {
		c.say("  would run: claude mcp add --scope user ccmd -e CCMD_AGENT=claude-code -- %s mcp", c.exe)
	} else {
		_ = exec.Command("claude", "mcp", "remove", "--scope", "user", "ccmd").Run()
		out, err := exec.Command("claude", "mcp", "add", "--scope", "user", "ccmd",
			"-e", "CCMD_AGENT=claude-code", "--", c.exe, "mcp").CombinedOutput()
		if err != nil {
			return fmt.Errorf("claude mcp add: %v: %s", err, out)
		}
		c.say("  MCP server: registered (user scope)")
	}
	if err := c.setInstructions(filepath.Join(c.home, ".claude", "CLAUDE.md"), true); err != nil {
		return err
	}
	return c.claudeSettings(true)
}

func (c *connector) disconnectClaude() error {
	c.say("Claude Code")
	if _, err := exec.LookPath("claude"); err == nil && !c.dryRun {
		_ = exec.Command("claude", "mcp", "remove", "--scope", "user", "ccmd").Run()
		c.say("  MCP server: removed")
	}
	if err := c.setInstructions(filepath.Join(c.home, ".claude", "CLAUDE.md"), false); err != nil {
		return err
	}
	return c.claudeSettings(false)
}

// claudeSettings adds or removes the telemetry variables in the "env" map of
// ~/.claude/settings.json, leaving every other setting alone.
func (c *connector) claudeSettings(on bool) error {
	path := filepath.Join(c.home, ".claude", "settings.json")
	doc, err := readOrEmpty(path)
	if err != nil {
		return err
	}
	settings := map[string]any{}
	if strings.TrimSpace(doc) != "" {
		if err := json.Unmarshal([]byte(doc), &settings); err != nil {
			return fmt.Errorf("%s is not valid JSON; fix it or set telemetry by hand (docs/agent-telemetry.md): %w", path, err)
		}
	}
	env, _ := settings["env"].(map[string]any)
	if env == nil {
		env = map[string]any{}
	}
	// Remember what ccmd wrote, so a later connect (say, after a port
	// change) can update it and disconnect can remove it, without touching
	// values the person set themselves.
	ledgerPath := filepath.Join(ccmdHome(), "connected-claude-env.json")
	wrote := map[string]string{}
	if data, err := os.ReadFile(ledgerPath); err == nil {
		_ = json.Unmarshal(data, &wrote)
	}
	ours := func(k string, cur any) bool {
		return cur == claudeTelemetry()[k] || (wrote[k] != "" && cur == wrote[k])
	}
	changed := false
	for k, v := range claudeTelemetry() {
		cur, has := env[k]
		switch {
		case on && cur == v:
			wrote[k] = v
		case on && (!has || ours(k, cur)):
			env[k] = v
			wrote[k] = v
			changed = true
		case on:
			c.say("  telemetry: leaving your %s=%v as it is", k, cur)
		case !on && has && ours(k, cur):
			delete(env, k)
			delete(wrote, k)
			changed = true
		}
	}
	if !c.dryRun {
		if !on {
			wrote = map[string]string{}
		}
		if err := os.MkdirAll(filepath.Dir(ledgerPath), 0o700); err == nil {
			data, _ := json.Marshal(wrote)
			_ = os.WriteFile(ledgerPath, data, 0o600)
		}
	}
	if !changed {
		return nil
	}
	if len(env) == 0 {
		delete(settings, "env")
	} else {
		settings["env"] = env
	}
	data, _ := json.MarshalIndent(settings, "", "  ")
	c.say("  telemetry: %s (env)", path)
	return c.writeFile(path, string(data)+"\n")
}

// --- Claude Desktop ---
//
// Claude Desktop launches local MCP servers listed in
// claude_desktop_config.json. It has no global instructions file and no
// OpenTelemetry, so CCMD gives it the tools (with their own instructions)
// but cannot count its usage.

func claudeDesktopConfig(home string) string {
	dir, err := os.UserConfigDir() // ~/Library/Application Support on macOS
	if err != nil {
		dir = filepath.Join(home, "Library", "Application Support")
	}
	return filepath.Join(dir, "Claude", "claude_desktop_config.json")
}

func claudeDesktopInstalled(home string) bool {
	if _, err := os.Stat(filepath.Dir(claudeDesktopConfig(home))); err == nil {
		return true
	}
	_, err := os.Stat("/Applications/Claude.app")
	return err == nil
}

func (c *connector) claudeDesktop(on bool) error {
	c.say("Claude Desktop")
	path := claudeDesktopConfig(c.home)
	doc, err := readOrEmpty(path)
	if err != nil {
		return err
	}
	cfg := map[string]any{}
	if strings.TrimSpace(doc) != "" {
		if err := json.Unmarshal([]byte(doc), &cfg); err != nil {
			return fmt.Errorf("%s is not valid JSON; fix it first: %w", path, err)
		}
	}
	servers, _ := cfg["mcpServers"].(map[string]any)
	if servers == nil {
		servers = map[string]any{}
	}
	if on {
		servers["ccmd"] = map[string]any{
			"command": c.exe,
			"args":    []string{"mcp"},
			"env":     map[string]string{"CCMD_AGENT": "claude-desktop"},
		}
	} else {
		if _, ok := servers["ccmd"]; !ok {
			return nil
		}
		delete(servers, "ccmd")
	}
	if len(servers) == 0 {
		delete(cfg, "mcpServers")
	} else {
		cfg["mcpServers"] = servers
	}
	data, _ := json.MarshalIndent(cfg, "", "  ")
	next := string(data) + "\n"
	if next == doc {
		return nil
	}
	c.say("  MCP server: %s", path)
	if on {
		c.say("  usage: not tracked (Claude Desktop sends no telemetry)")
	}
	return c.writeFile(path, next)
}

// --- Codex (CLI, IDE extension, and Codex in the ChatGPT desktop app) ---
//
// All three read ~/.codex/config.toml, so one block covers them.

func (c *connector) codexBlock(doc string) string {
	outside := removeBlock(doc, tomlBegin, tomlEnd)
	var b strings.Builder
	if strings.Contains(outside, "[mcp_servers.ccmd]") {
		c.say("  MCP server: [mcp_servers.ccmd] already in config.toml, leaving it")
	} else {
		fmt.Fprintf(&b, "[mcp_servers.ccmd]\ncommand = %q\nargs = [\"mcp\"]\nenv = { CCMD_AGENT = \"codex\" }\n", c.exe)
	}
	if strings.Contains(outside, "[otel") {
		c.say("  telemetry: [otel] already in config.toml, leaving it (see docs/agent-telemetry.md)")
	} else {
		if b.Len() > 0 {
			b.WriteString("\n")
		}
		b.WriteString("[otel]\nlog_user_prompt = false\n\n[otel.exporter.otlp-http]\nendpoint = \"http://localhost:" + port("CCMD_OTLP_HTTP_PORT", "4318") + "/v1/logs\"\nprotocol = \"binary\"\n")
	}
	return strings.TrimRight(b.String(), "\n")
}

func (c *connector) connectCodex() error {
	c.say("Codex (CLI, IDE extension, ChatGPT desktop app)")
	path := filepath.Join(c.home, ".codex", "config.toml")
	doc, err := readOrEmpty(path)
	if err != nil {
		return err
	}
	// TOML: our tables must come after any top-level keys, so the block
	// always goes at the end of the file.
	if body := c.codexBlock(doc); body != "" {
		next := upsertBlock(doc, tomlBegin, tomlEnd, body)
		if next != doc {
			c.say("  MCP server and telemetry: %s", path)
			if err := c.writeFile(path, next); err != nil {
				return err
			}
		}
	}
	return c.setInstructions(filepath.Join(c.home, ".codex", "AGENTS.md"), true)
}

func (c *connector) disconnectCodex() error {
	c.say("Codex (CLI, IDE extension, ChatGPT desktop app)")
	path := filepath.Join(c.home, ".codex", "config.toml")
	doc, err := readOrEmpty(path)
	if err != nil {
		return err
	}
	if next := removeBlock(doc, tomlBegin, tomlEnd); next != doc {
		c.say("  MCP server and telemetry: %s", path)
		if err := c.writeFile(path, next); err != nil {
			return err
		}
	}
	return c.setInstructions(filepath.Join(c.home, ".codex", "AGENTS.md"), false)
}

// --- Doctor ---

func cmdDoctor(app *App, out io.Writer) error {
	ok := true
	check := func(good bool, label, fix string) {
		mark := "ok  "
		if !good {
			mark, ok = "FIX ", false
		}
		fmt.Fprintf(out, "%s %s", mark, label)
		if !good && fix != "" {
			fmt.Fprintf(out, "\n     -> %s", fix)
		}
		fmt.Fprintln(out)
	}
	var health map[string]any
	err := app.api.do("GET", "/healthz", nil, nil, &health)
	check(err == nil, "API reachable at "+app.cfg.Endpoint, "start it: docker compose up -d (from the ccmd repo)")
	if err == nil {
		var hs []Handoff
		err = app.api.do("GET", "/v1/handoffs", map[string][]string{"limit": {"1"}}, nil, &hs)
		check(err == nil, "API accepts requests", "check CCMD_TOKEN / token in "+app.cfg.path)
	}
	fmt.Fprintf(out, "     person %q, project %q, agent %q\n", app.cfg.Person, app.project, orDash(app.agent))
	for n, p := range app.cfg.Roots {
		_, err := os.Stat(p)
		check(err == nil, fmt.Sprintf("root %s:/ -> %s", n, p), "ccmd root rm "+n)
	}
	if len(app.cfg.Roots) == 0 {
		fmt.Fprintln(out, "     no named roots (optional): ccmd root add ~/Documents/Work --as work")
	}
	home, _ := os.UserHomeDir()
	has := func(path, s string) bool {
		d, _ := readOrEmpty(path)
		return strings.Contains(d, s)
	}
	skip := func(label, why string) { fmt.Fprintf(out, "--   %s: %s\n", label, why) }
	exists := func(paths ...string) bool {
		for _, p := range paths {
			if _, err := os.Stat(p); err == nil {
				return true
			}
		}
		return false
	}
	_, claudeErr := exec.LookPath("claude")
	if claudeErr == nil || exists(filepath.Join(home, ".claude")) {
		check(has(filepath.Join(home, ".claude", "CLAUDE.md"), mdBegin), "Claude Code: instructions", "ccmd connect claude")
		check(has(filepath.Join(home, ".claude", "settings.json"), "CLAUDE_CODE_ENABLE_TELEMETRY"), "Claude Code: telemetry", "ccmd connect claude")
		if claudeErr == nil {
			mcpOut, _ := exec.Command("claude", "mcp", "get", "ccmd").CombinedOutput()
			check(strings.Contains(string(mcpOut), "mcp"), "Claude Code: MCP server", "ccmd connect claude")
		} else {
			skip("Claude Code: MCP server", "cannot check, `claude` is not on PATH")
		}
	} else {
		skip("Claude Code", "not found")
	}
	if claudeDesktopInstalled(home) {
		d, _ := readOrEmpty(claudeDesktopConfig(home))
		var cfg struct {
			MCPServers map[string]any `json:"mcpServers"`
		}
		_ = json.Unmarshal([]byte(d), &cfg)
		_, on := cfg.MCPServers["ccmd"]
		check(on, "Claude Desktop: MCP server", "ccmd connect claude-desktop, then restart Claude Desktop")
		skip("Claude Desktop: usage", "not tracked (no telemetry)")
	} else {
		skip("Claude Desktop", "not found")
	}
	// Codex CLI, its IDE extension and the ChatGPT desktop app share
	// ~/.codex/config.toml, so look for any of them, not just the binary.
	_, codexErr := exec.LookPath("codex")
	if codexErr == nil || exists(filepath.Join(home, ".codex"), "/Applications/ChatGPT.app", "/Applications/Codex.app") {
		cfg := filepath.Join(home, ".codex", "config.toml")
		check(has(cfg, "[mcp_servers.ccmd]"), "Codex: MCP server", "ccmd connect codex")
		check(has(cfg, "[otel"), "Codex: telemetry", "ccmd connect codex")
		check(has(filepath.Join(home, ".codex", "AGENTS.md"), mdBegin), "Codex: instructions", "ccmd connect codex")
	} else {
		skip("Codex", "not found (no codex on PATH, no ~/.codex, no ChatGPT or Codex app)")
	}
	if !ok {
		return errors.New("some checks failed")
	}
	return nil
}

func orDash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}
